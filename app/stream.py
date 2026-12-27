"""Video that websites deliver as a list of many small parts (HLS .m3u8 and DASH .mpd): downloads all parts at once
over many connections and puts them together into one ordinary .mp4 file.

Protected video (DRM) is refused, never opened. Cookies and keys stay in memory.
"""
import base64
import binascii
import copy
import ctypes
import errno
import gzip
import hashlib
import http.client
import json
import os
import re
import select
import shutil
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from collections import deque

from . import core, mp4, net, subs
from .core import UserError

WORKERS, WORKERS_MAX = 8, 32      # connections of the computer: at first, and when more of them are faster
HELPER_WORKERS = 4                # connections of every other device
PART = 8 * 1024 * 1024            # longer segments are fetched in parts of this size
BLOCK = 256 * 1024
TIMEOUT = 15                      # seconds without any data until a connection counts as broken
PLAYLIST_MAX = 32 * 1024 * 1024
KEEP_AWAY = 0x02                  # Windows: hidden


class _Stopped(Exception):
    pass


class _Refused(Exception):
    def __init__(self, code, wait=0):
        super().__init__(code)
        self.code, self.wait = code, wait


# ---------------------------------------------------------------- web

_addresses, _good, _tls = {}, {}, None


def _dial(address, timeout=TIMEOUT, source=None):
    """Connect to the first address that answers. Waiting for a dead IPv6 route would take many seconds."""
    known = _addresses.get(address)
    if not known or time.time() - known[0] > 120:
        found = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
        known = _addresses[address] = time.time(), found
    first = _good.get(address)
    found = sorted(known[1], key=lambda a: a[4] != first)
    end, waiting, last = time.time() + min(timeout, 10), {}, 0.0
    problem = OSError("no address")
    try:
        while time.time() < end and (found or waiting):
            if found and (not waiting or time.time() - last > 0.25):
                family, kind, protocol, _, place = found.pop(0)
                s, last = socket.socket(family, kind, protocol), time.time()
                waiting[s] = place
                s.setblocking(False)
                error = s.connect_ex(place)
                if error not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK, 10035):       # no such route
                    problem = OSError(error, "no connection")
                    del waiting[s]
                    s.close()
                    continue
            _, ready, broken = select.select([], list(waiting), list(waiting), 0.25 if found else 1)
            for s in {*ready, *broken}:
                place, error = waiting.pop(s), s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if error or s in broken:
                    problem = OSError(error, "no connection")
                    s.close()
                    continue
                s.settimeout(timeout)
                _good[address] = place
                return s
    finally:
        for s in waiting:
            s.close()
    _addresses.pop(address, None)
    raise problem


class _Web:
    """Keeps connections open and uses them again: with hundreds of small files that is what makes it fast."""

    def __init__(self, visitor=None):
        self.visitor = core.Visitor()
        if visitor:
            self.visitor.referer, self.visitor.agent = visitor.referer, visitor.agent
            self.visitor.cookies, self.visitor.login, self.visitor.knock = list(visitor.cookies), visitor.login, visitor.knock
        self.lock, self.idle, self.busy, self.closed = threading.Lock(), {}, set(), False

    def headers(self, url, cookies=True):
        h = self.visitor.headers(url, cookies)
        page, there = urllib.parse.urlsplit(self.visitor.referer), urllib.parse.urlsplit(url)
        if page.netloc and page.netloc != there.netloc:
            h["Origin"] = f"{page.scheme}://{page.netloc}"
        return h

    def _connect(self, scheme, host, port):
        global _tls
        way = net.proxy(f"{scheme}://{f'[{host}]' if ':' in host else host}")
        socks = way and way.startswith("socks")
        via = urllib.parse.urlsplit(way) if way and not socks else None
        word = net.login(way) if via else None
        there = (via.hostname, via.port) if via else (host, port)
        if scheme == "https":
            _tls = _tls or ssl.create_default_context()
            c = http.client.HTTPSConnection(*there, timeout=TIMEOUT, context=_tls)
            if via:
                c.set_tunnel(host, port, {"Proxy-Authorization": word} if word else None)
        else:
            c = http.client.HTTPConnection(*there, timeout=TIMEOUT)
        c._create_connection = (lambda place, timeout=TIMEOUT, source=None: net.socks(way, place, timeout)) if socks else _dial
        c.whole = bool(via) and scheme == "http"        # such a proxy wants the full address
        c.word = {"Proxy-Authorization": word} if word and c.whole else {}
        return c

    def open(self, url, span=None, cookies=True):
        """GET, following redirects. Returns (connection, response, last address). Give the connection back with done()."""
        for _ in range(10):
            p = urllib.parse.urlsplit(url)
            if p.scheme not in ("http", "https") or not p.hostname:
                raise UserError("bad_link")
            place = p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)
            path = urllib.parse.quote(p.path or "/", safe="/%:@!$&'()*+,;=~-._[]|") + ("?" + p.query if p.query else "")
            path = path.replace(" ", "%20").encode("utf-8", "replace").decode("latin-1")
            path = re.sub(r"[^\x21-\x7e]", lambda m: "%%%02X" % ord(m[0]), path)
            headers = {**self.headers(url, cookies), "Accept": "*/*", "Accept-Encoding": "identity",
                       **({"Range": f"bytes={span}"} if span else {})}
            for attempt in range(2):
                with self.lock:
                    if self.closed:
                        raise _Stopped()
                    spare = self.idle.get(place) or []
                    c, used = (spare.pop(), True) if spare and not attempt else (None, False)
                c = c or self._connect(*place)
                c.place = place
                with self.lock:
                    self.busy.add(c)
                try:
                    c.request("GET", url.partition("#")[0] if c.whole else path, headers={**headers, **c.word})
                    r = c.getresponse()
                    break
                except (OSError, http.client.HTTPException, ValueError, AttributeError) as e:
                    self.done(c, False)
                    if not used:
                        raise UserError("no_connection") from e
                except BaseException:
                    self.done(c, False)
                    raise
            self._cookies(r, p)
            if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                url = urllib.parse.urljoin(url, r.headers["Location"])
                self.done(c, self._drain(r))
                continue
            return c, r, url
        raise UserError("bad_link")

    @staticmethod
    def _drain(r):
        """Read the rest of a short reply, so that the connection can be used again."""
        try:
            return (r.length or 0) < 65536 and len(r.read(65536)) < 65536 and not r.will_close
        except (OSError, http.client.HTTPException, ValueError, AttributeError):
            return False

    def _cookies(self, r, p):
        """Some sites hand out the ticket for the parts together with the list."""
        for line in r.headers.get_all("Set-Cookie") or ():
            first, *more = line.split(";")
            name, _, value = first.strip().partition("=")
            facts = {k.strip().lower(): v.strip() for k, _, v in (m.partition("=") for m in more)}
            host = p.hostname.lower()
            domain = facts.get("domain", "").lstrip(".").lower()
            if domain and (not host.endswith("." + domain) and host != domain or "." not in domain):
                continue
            below = facts.get("path", "")
            entry = core.Visitor([{"name": name, "value": value, "domain": domain or host, "hostOnly": not domain,
                                   "path": below if below.startswith("/") else p.path.rpartition("/")[0] or "/",
                                   "secure": "secure" in facts}]).cookies
            with self.lock:
                old = [c for c in self.visitor.cookies if not entry or (c[0], c[2], c[4]) != (entry[0][0], entry[0][2], entry[0][4])]
                self.visitor.cookies = old + entry

    def done(self, c, again):
        with self.lock:
            self.busy.discard(c)
            if again and not self.closed:
                self.idle.setdefault(c.place, []).append(c)
                return
        c.close()

    def read(self, url, most=PLAYLIST_MAX):
        """(address after redirects, content) of a list or a key."""
        for attempt in range(3):
            try:
                c, r, url = self.open(url)
                good = False
                try:
                    if r.status != 200:
                        if r.status >= 500 and attempt < 2:
                            continue
                        raise core.status_error(r.status, False)
                    data = r.read(65536)
                    if most > 65536 and data[:2] != b"\x1f\x8b" and not _is_list(data):
                        return url, data
                    data += r.read(most)
                    good = not r.length and not r.will_close
                finally:
                    self.done(c, good)
                if data[:2] == b"\x1f\x8b":
                    data = zlib.decompressobj(31).decompress(data, most)
                return url, data
            except (OSError, http.client.HTTPException, ValueError, AttributeError, zlib.error) as e:
                if attempt == 2:
                    raise UserError("no_connection") from e
            except UserError as e:
                if attempt == 2 or e.key != "no_connection":
                    raise
            time.sleep(0.5 * (attempt + 1))

    def rest(self):
        """Hang up connections that nobody uses now."""
        with self.lock:
            idle, self.idle = self.idle, {}
        for spare in idle.values():
            for c in spare:
                c.close()

    def close(self):
        """The end. Wakes everybody who waits for data."""
        self.closed = True
        self.rest()
        with self.lock:
            busy = list(self.busy)
        for c in busy:
            try:
                if c.sock:
                    socket.socket.shutdown(c.sock, socket.SHUT_RDWR)
            except (OSError, AttributeError):
                pass


# ---------------------------------------------------------------- AES, by the system

def _aes_cbc(data, key, iv):
    """AES-128-CBC without the padding at the end."""
    if not data or len(data) % 16:
        raise mp4.Damaged()
    out = ctypes.create_string_buffer(len(data))
    if core.WINDOWS:
        lib, algorithm, handle, got = ctypes.WinDLL("bcrypt"), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_ulong()
        mode = "ChainingModeCBC\0".encode("utf-16-le")
        try:
            bad = lib.BCryptOpenAlgorithmProvider(ctypes.byref(algorithm), ctypes.c_wchar_p("AES"), None, 0) \
                or lib.BCryptSetProperty(algorithm, ctypes.c_wchar_p("ChainingMode"), mode, len(mode), 0) \
                or lib.BCryptGenerateSymmetricKey(algorithm, ctypes.byref(handle), None, 0, key, len(key), 0) \
                or lib.BCryptDecrypt(handle, data, len(data), None, ctypes.create_string_buffer(iv, 16), 16,
                                     out, len(data), ctypes.byref(got), 0)
        finally:
            if handle:
                lib.BCryptDestroyKey(handle)
            if algorithm:
                lib.BCryptCloseAlgorithmProvider(algorithm, 0)
    elif sys.platform == "darwin":
        lib, size = ctypes.CDLL("/usr/lib/libSystem.dylib"), ctypes.c_size_t
        bad = lib.CCCrypt(1, 0, 0, key, size(16), iv, data, size(len(data)), out, size(len(data)), ctypes.byref(size()))
    else:
        raise UserError("stream_unsupported")
    if bad:
        raise mp4.Damaged()
    plain = out.raw
    return plain[:-plain[-1]] if 1 <= plain[-1] <= 16 else plain


# ---------------------------------------------------------------- lists

class _Segment:
    """One part of the video as the list names it. mp4.join() reads it through open() and init()."""

    def __init__(self, url, duration=0.0, lo=0, hi=None, key=None, map=None, shift=0.0, optional=False):
        self.url, self.duration, self.lo, self.hi = url, duration, lo, hi
        self.key, self.map = key, map                   # key: (address, iv); map: the segment with the setup
        self.shift, self.optional = shift, optional     # seconds to take off; the site may not have it
        self.track = self.n = self.period = 0
        self.begin = 0.0                                # when it is played, in seconds from the start of the video
        self.name, self.parts, self.job = "", [], None
        self.missing, self.bad, self.data, self.known = False, 0, None, False

    def open(self):
        return self.job.wait_for(self)

    def init(self):
        if self.map and self.map.data is None:
            source = self.job.wait_for(self.map)
            if not source:
                raise UserError("not_found")
            self.map.data = source.read(0, source.size)
            source.close()
        return self.map.data if self.map else None


class _Plan:
    """Everything to download for one quality. `periods`: parts of the video with their own clock, each a list of
    tracks (kinds, [segments])."""

    def __init__(self, periods, mixed=False):
        self.periods, self.mixed = [p for p in periods if any(s for _, s in p)], mixed
        self.count = max((len(p) for p in self.periods), default=0)
        self.duration = sum(max(sum(s.duration for s in segments) for _, segments in p) for p in self.periods)
        if not self.periods:
            raise UserError("not_found")

    def segments(self):
        """(track, number, segment) in the order in which they are played."""
        out, start = [], 0.0
        numbers = [0] * self.count
        for i, p in enumerate(self.periods):
            for track, (_, segments) in enumerate(p):
                at = start
                for s in segments:
                    s.begin, s.period = at, i
                    out.append((at, track, numbers[track], s))
                    numbers[track] += 1
                    at += s.duration
            start += max(sum(s.duration for s in segments) for _, segments in p)
        return [o[1:] for o in sorted(out, key=lambda o: o[:3])]


# A video whose sound lies in a file of its own: the address of the picture, then "#sound=" with that of the sound.
_SOUND = re.compile(r"^(https?://[^#\s]+)#sound=(https?%3A%2F%2F[^&\s]+)(?:&length=(\d+(?:\.\d+)?))?$", re.I)


def _is_list(data):
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    return head.startswith(b"#EXTM3U") or b"<MPD" in head


def is_stream(url="", content_type=""):
    """Does a link look like a list of video parts?"""
    kind = content_type.lower().split(";")[0].strip()
    return bool(re.search(r"\.(m3u8|mpd)$", urllib.parse.urlsplit(url).path, re.I) or _SOUND.search(url)) or kind in (
        "application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl", "audio/x-mpegurl",
        "application/mpegurl", "application/dash+xml")


def _number(value, other=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return other


class _Choice:
    """One quality."""

    def __init__(self, width, height, fps, bandwidth, codecs, load, name=""):
        self.width, self.height, self.fps, self.bandwidth, self.load = width, height, fps, bandwidth, load
        first = [c.strip()[:4].lower() for c in codecs.split(",") if c.strip()]
        self.video = next((v for c, v in (("avc", "h264"), ("hvc", "h265"), ("hev", "h265"), ("av01", "av1"), ("vp0", "vp9"),
                                          ("vp8", "vp8"), ("dvh", "dolby"), ("dva", "dolby")) for f in first if f.startswith(c)), "")
        self.audio = next((f for f in first if f[:4] in ("mp4a", "ac-3", "ec-3", "opus", "flac")), "")
        self.only_sound = bool(self.audio and not self.video and not height)
        self.others = []                                # the same at another address
        self.alone, self.group = False, None            # the sound of a video, which has pictures as well
        self.texts = None                               # its group of subtitles

    @property
    def lines(self):
        """The usual name of a size, also for wide and upright video."""
        short, long = sorted((self.width, self.height))
        near, most = max(short, long * 9 / 16), 0.13 if long > short * 1.85 else 0.05
        size = min((144, 240, 360, 480, 540, 720, 1080, 1440, 2160, 4320), key=lambda n: abs(n - near) / n)
        return size if abs(size - near) < size * most else short

    @property
    def label(self):
        if self.only_sound:
            return "audio"
        if self.height:
            return f"{self.lines}p" + (str(round(self.fps)) if self.fps > 45 else "")
        return f"{self.bandwidth / 1e6:.1f} Mbps" if self.bandwidth else ""

    @property
    def score(self):
        """Among equal sizes: what plays everywhere first, then the best picture."""
        return ({"h264": 4, "": 4, "h265": 3, "av1": 2, "vp9": 1}.get(self.video, 0),
                self.audio not in ("ac-3", "ec-3"), self.bandwidth)


def _sound_alone(group=None, bandwidth=0):
    c = _Choice(0, 0, 0, bandwidth, "mp4a", None)
    c.alone, c.group = True, group
    return c


def _sort(choices):
    """The best one of every size, the largest first, sound alone last."""
    best = {}
    for c in choices:
        old = best.get(c.label)
        if not old or c.score > old.score:
            best[c.label] = c
        elif c.score == old.score:
            old.others.append(c)
    return sorted(best.values(), key=lambda c: (not c.only_sound, c.lines, c.fps, c.bandwidth), reverse=True)


# ---- HLS

def _attributes(text):
    return {k: v[1:-1] if v[:1] == '"' else v.strip() for k, v in re.findall(r'([A-Z0-9-]+)\s*=\s*("[^"]*"|[^,]*)', text)}


class _Hls:
    live = False

    def __init__(self, web, url, text):
        self.web, self.url, self.text, self.names = web, url, text, {}
        self.sounds, self.languages, self.direct = {}, [], None
        choices, waiting, texts = [], None, []
        lines = self._lines(url, text)
        for line in lines:
            if line.startswith("#EXT-X-MEDIA:"):
                a = _attributes(line[13:])
                if a.get("TYPE") == "AUDIO":
                    self.sounds.setdefault(a.get("GROUP-ID", ""), []).append(a)
                elif a.get("TYPE") == "SUBTITLES" and a.get("URI"):
                    texts.append(a)
            elif line.startswith("#EXT-X-STREAM-INF:"):
                waiting = _attributes(line[18:])
            elif waiting is not None and not line.startswith("#"):
                choices.append(self._choice(waiting, urllib.parse.urljoin(url, line)))
                waiting = None
        for group in self.sounds.values():
            for a in group:
                if a.get("NAME") and a["NAME"] not in self.languages:
                    self.languages.append(a["NAME"])
        if not choices:
            if not re.search(r"^#EXTINF|^#EXT-X-TARGETDURATION", text, re.M):
                raise UserError("stream_unsupported")
            self.direct = self._media(url, text)        # not a choice of qualities but one of them
            choices = [_Choice(0, 0, 0, 0, "", None)]
        if any(a.get("URI") for g in self.sounds.values() for a in g) and not any(c.only_sound for c in choices):
            choices.append(_sound_alone(next(c.group for c in choices if c.group in self.sounds) if any(c.group in self.sounds for c in choices) else ""))
        self.choices = _sort(choices)
        if not self.languages or len(self.languages) == 1:
            self.languages = []
        self.subtitles = subs.offers((a.get("LANGUAGE"), a.get("NAME"), a.get("FORCED") == "YES", a) for a in texts)

    def _choice(self, a, url):
        size = re.match(r"(\d+)x(\d+)", a.get("RESOLUTION", ""))
        c = _Choice(*(map(int, size.groups()) if size else (0, 0)), _number(a.get("FRAME-RATE")),
                    _number(a.get("AVERAGE-BANDWIDTH")) or _number(a.get("BANDWIDTH")), a.get("CODECS", ""), None)
        c.url, c.group, c.texts = url, a.get("AUDIO"), a.get("SUBTITLES")
        return c

    def _lines(self, url, text):
        names, query = dict(self.names), urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        out = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if names and "{$" in line:
                line = re.sub(r"\{\$([\w-]+)\}", lambda m: names.get(m[1], m[0]), line)
            if line.startswith("#EXT-X-DEFINE:"):
                a = _attributes(line[14:])
                if "NAME" in a:
                    names[a["NAME"]] = a.get("VALUE", "")
                elif "QUERYPARAM" in a:
                    names[a["QUERYPARAM"]] = query.get(a["QUERYPARAM"], [""])[0]
            out.append(line)
        if url == self.url:
            self.names = names
        return out

    def sound(self, choice, language):
        group = self.sounds.get(choice.group) or []
        if choice.alone:
            group = [a for a in group if a.get("URI")] or [a for g in self.sounds.values() for a in g if a.get("URI")]
        ranked = sorted(group, key=lambda a: (a.get("NAME") == language, a.get("DEFAULT") == "YES", a.get("AUTOSELECT") == "YES"),
                        reverse=True)
        return ranked[0] if ranked else None

    def load(self, choice, language=None):
        if self.direct:
            media, self.direct = self.direct, None
            return _Plan([[(("video", "audio"), p)] for p in media])
        if choice.load is None and not hasattr(choice, "url") and not choice.alone:          # asked again: the addresses may have changed
            url, data = self.web.read(self.url)
            return _Plan([[(("video", "audio"), p)] for p in self._media(url, data.decode("utf-8", "replace"))])
        if choice.alone:
            sound = self.sound(choice, language)
            return _Plan([[(("audio",), p)] for p in self._fetch(urllib.parse.urljoin(self.url, sound["URI"]))])
        problem = None
        for c in (choice, *choice.others):
            try:
                pictures = self._fetch(c.url)
                break
            except UserError as e:
                if e.key in ("protected", "live_stream"):
                    raise
                problem = problem or e
        else:
            raise problem
        sound = self.sound(choice, language)
        if not sound or not sound.get("URI"):
            return _Plan([[(("video", "audio"), p)] for p in pictures])
        address = urllib.parse.urljoin(self.url, sound["URI"])
        if address == c.url:
            return _Plan([[(("audio",), p)] for p in pictures])
        sounds = self._fetch(address)
        if len(sounds) == len(pictures):
            return _Plan([[(("video",), p), (("audio",), s)] for p, s in zip(pictures, sounds)])
        # The clocks of both change at different places. The joiner notices that by itself.
        flat = lambda periods: [s for p in periods for s in p]
        return _Plan([[(("video",), flat(pictures)), (("audio",), flat(sounds))]], mixed=True)

    def text_plan(self, key, choice):
        """([segments of every period], False) of the subtitles with this key, see subs.py."""
        places = next((o["at"] for o in self.subtitles if o["key"] == key), None)
        if not places:
            raise UserError("stream_unsupported")
        a = next((a for a in places if a.get("GROUP-ID") == choice.texts), places[0])
        return self._fetch(urllib.parse.urljoin(self.url, a["URI"]), True), False

    def _fetch(self, url, text=False):
        url, data = self.web.read(url)
        if not _is_list(data):
            raise UserError("not_found")
        return self._media(url, data.decode("utf-8", "replace"), text)

    def _media(self, url, text, aside=False):
        """The segments of one list, cut where a new clock begins. `aside`: it does not tell whether this is a broadcast."""
        if not aside:
            self.live = not re.search(r"^#EXT-X-ENDLIST", text, re.M) and not re.search(r"^#EXT-X-PLAYLIST-TYPE:\s*VOD", text, re.M)
        full = lambda u: urllib.parse.urljoin(url, u)
        periods, now, number = [], [], 0
        keys, map_, maps, duration, span, ends, gap = {}, None, {}, None, None, {}, False

        def range_(value, address):
            size, _, at = value.partition("@")
            lo = int(at) if at else ends.get(address, 0)
            ends[address] = lo + int(size)
            return lo, lo + int(size) - 1

        def key(n):
            if not keys:
                return None
            a = keys.get("identity")
            if not a or a.get("METHOD") != "AES-128" or not a.get("URI"):
                raise UserError("protected")
            iv = a.get("IV", "")
            iv = bytes.fromhex(iv[2:].rjust(32, "0")) if iv[:2].lower() == "0x" else n.to_bytes(16, "big")
            return full(a["URI"]) if not a["URI"].startswith("data:") else a["URI"], iv

        try:
            fresh = False                               # has a segment come since the last key line?
            for line in self._lines(url, text):
                if line.startswith("#EXTINF:"):
                    duration = max(_number(line[8:].partition(",")[0]), 0.0)
                elif line.startswith("#EXT-X-BYTERANGE:"):
                    span = line[17:]
                elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
                    number = int(_number(line[22:]))
                elif line.startswith("#EXT-X-KEY:"):
                    a = _attributes(line[11:])
                    if fresh:                           # several lines together offer the same key in several ways
                        keys, fresh = {}, False
                    if a.get("METHOD") == "NONE":
                        keys = {}
                    else:
                        keys[a.get("KEYFORMAT", "identity")] = a
                elif line.startswith("#EXT-X-MAP:"):
                    a = _attributes(line[11:])
                    address = full(a["URI"])
                    lo, hi = range_(a["BYTERANGE"], address) if a.get("BYTERANGE") else (0, None)
                    map_ = maps.setdefault((address, lo, hi), _Segment(address, 0, lo, hi, key(number)))
                elif line == "#EXT-X-DISCONTINUITY":
                    if now:
                        periods.append(now)
                    now = []
                elif line == "#EXT-X-GAP":
                    gap = True
                elif not line.startswith("#"):
                    address = full(line)
                    lo, hi = range_(span, address) if span else (0, None)
                    fresh = True
                    if not gap:
                        now.append(_Segment(address, duration or 0.0, lo, hi, key(number), map_))
                        now[-1].number = number
                    number, duration, span, gap = number + 1, None, None, False
        except (KeyError, ValueError) as e:
            raise UserError("stream_unsupported") from e
        return [p for p in (*periods, now) if p]


# ---- DASH

def _tag(e):
    return e.tag.rpartition("}")[2]


def _child(e, name):
    return next((c for c in e if _tag(c) == name), None)


def _children(e, name):
    return [c for c in e if _tag(c) == name]


def _seconds(text):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", text or "")
    return sum(_number(v) * f for v, f in zip(m.groups(), (86400, 3600, 60, 1))) if m else None


class _Dash:
    live = False

    def __init__(self, web, url, text):
        self.web, self.url, self.languages = web, url, []
        self.fresh = True
        self._read(text)

    def _read(self, text):
        try:
            root = ET.fromstring(text)
        except ET.ParseError as e:
            raise UserError("stream_unsupported") from e
        if root.get("type") == "dynamic":
            raise UserError("live_stream")
        whole, base, start = _seconds(root.get("mediaPresentationDuration")), self._base(root, self.url), 0.0
        texts, self.periods = [], []                    # [(video sets, audio sets), ...]; a set entry is a dict
        found = _children(root, "Period")
        for i, p in enumerate(found):
            begin = _seconds(p.get("start"))
            begin = start if begin is None else begin
            length = _seconds(p.get("duration"))
            if length is None:
                after = _seconds(found[i + 1].get("start")) if i + 1 < len(found) else whole
                length = after - begin if after is not None else 0.0
            start = begin + length
            self.periods.append(self._period(p, self._base(p, base), length))
            texts.append(self._texts(p, self._base(p, base), length))
        locked = any(r["locked"] for period in self.periods for kind in period.values() for r in kind)
        for period in self.periods:
            for kind, found in period.items():
                period[kind] = [r for r in found if not r["locked"]]
                if found and not period[kind]:
                    raise UserError("protected")
        texts = [t for t, p in zip(texts, self.periods) if p["video"] or p["audio"]]
        self.periods = [p for p in self.periods if p["video"] or p["audio"]]
        if not self.periods:
            raise UserError("protected" if locked else "stream_unsupported")
        main = max(self.periods, key=lambda p: (p["video"] or p["audio"])[0]["length"])
        choices = []
        for r in main["video"] or main["audio"]:
            sound = self._sound(main, None) if main["video"] else None
            c = _Choice(r["width"], r["height"], r["fps"], r["bandwidth"] + (sound["bandwidth"] if sound else 0),
                        r["codecs"] or ("" if main["video"] else "mp4a"), None)
            choices.append(c)
        if main["video"] and main["audio"]:
            choices.append(_sound_alone(bandwidth=self._sound(main, None)["bandwidth"]))
        self.choices = _sort(choices)
        names = list(dict.fromkeys(r["language"] for r in main["audio"] if r["language"]))
        self.languages = names if len(names) > 1 else []
        self.subtitles = subs.offers((*facts, (i, r)) for i, t in enumerate(texts) for facts, r in t)

    def _texts(self, p, base, length):
        """[((language, name, forced), entry)] of the subtitles of a period."""
        out = []
        for s in _children(p, "AdaptationSet"):
            for r in _children(s, "Representation"):
                facts = subs.of_dash(s, r, any(_child(e, "ContentProtection") is not None for e in (p, s, r)))
                if facts:                               # one of each set is enough
                    out.append((facts, {"nodes": (p, s, r), "base": self._base(r, self._base(s, base)), "length": length,
                                        "bandwidth": _number(r.get("bandwidth"))}))
                    break
        return out

    def text_plan(self, key, choice):
        """([segments of every period], True) of the subtitles with this key, see subs.py."""
        places = dict(next((o["at"] for o in self.subtitles if o["key"] == key), ()))
        if not places:
            raise UserError("stream_unsupported")
        return [self._segments(places[i]) if i in places else [] for i in range(len(self.periods))], True

    @staticmethod
    def _base(e, base):
        c = _child(e, "BaseURL")
        return urllib.parse.urljoin(base, (c.text or "").strip()) if c is not None else base

    def _period(self, p, base, length):
        out = {"video": [], "audio": []}
        for s in _children(p, "AdaptationSet"):
            for r in _children(s, "Representation"):
                get = lambda name, other="": r.get(name) or s.get(name) or other
                mime = get("mimeType").lower()
                kind = (get("contentType") or mime.partition("/")[0]).lower()
                if kind not in out:
                    continue
                locked = any(_child(e, "ContentProtection") is not None for e in (p, s, r))
                if "webm" in mime:
                    continue
                rate = get("frameRate", "0").partition("/")
                roles = [c.get("value") for c in _children(s, "Role")]
                out[kind].append({
                    "locked": locked, "width": int(_number(get("width"))), "height": int(_number(get("height"))),
                    "fps": _number(rate[0]) / (_number(rate[2]) or 1), "bandwidth": _number(r.get("bandwidth")),
                    "codecs": get("codecs"), "language": s.get("lang") or "", "main": not roles or "main" in roles,
                    "nodes": (p, s, r), "base": self._base(r, self._base(s, base)), "length": length})
        return out

    @staticmethod
    def _sound(period, language):
        return max(period["audio"], default=None, key=lambda r: (
            r["language"] == language, r["main"], r["codecs"][:4].lower() not in ("ac-3", "ec-3"), r["bandwidth"]))

    def load(self, choice, language=None):
        if not self.fresh:                              # asked again: the addresses may have changed
            self.url, data = self.web.read(self.url)
            self._read(data.decode("utf-8", "replace"))
        self.fresh = False
        periods, main = [], None
        for p in self.periods:
            tracks = []
            if p["video"] and not choice.alone:
                like = lambda r: _Choice(r["width"], r["height"], r["fps"], r["bandwidth"], r["codecs"], None)
                r = max(p["video"], key=lambda r: ((c := like(r)).video == choice.video, -abs(c.height - choice.height),
                                                   -abs(c.fps - choice.fps), c.bandwidth))
                tracks.append((("video",) if p["audio"] else ("video", "audio"), self._segments(r)))
            if p["audio"]:
                tracks.append((("audio",), self._segments(self._sound(p, language))))
            periods.append(tracks)
        return _Plan(periods)

    def _segments(self, r):
        nodes, base, length = r["nodes"], r["base"], r["length"]
        kind, found = next(((n, f) for n in ("SegmentTemplate", "SegmentList", "SegmentBase")
                            if (f := [c for e in nodes if (c := _child(e, n)) is not None])), (None, None))
        if not found:                                   # the whole track is one file
            return [_Segment(base, length)]
        get = lambda name, other=None: next((f.get(name) for f in reversed(found) if f.get(name) is not None), other)
        inner = lambda name: next((c for f in reversed(found) if (c := _child(f, name)) is not None), None)
        scale = _number(get("timescale"), 1.0) or 1.0
        shift = _number(get("presentationTimeOffset")) / scale
        if kind == "SegmentBase":
            return [_Segment(base, length, shift=shift)]
        first = int(_number(get("startNumber"), 1))
        times, line = [], inner("SegmentTimeline")      # (start, length) of every segment
        if line is not None:
            t, rows = 0, _children(line, "S")
            for i, s in enumerate(rows):
                t, d, again = int(s.get("t") or t), int(s.get("d")), int(s.get("r") or 0)
                if again < 0:                           # until the next line, or the end
                    end = int(rows[i + 1].get("t")) if i + 1 < len(rows) and rows[i + 1].get("t") else (length + shift) * scale
                    again = max(0, -int(-(end - t) // d) - 1)
                for _ in range(min(again, 200000) + 1):
                    times.append((t, d))
                    t += d
        step = _number(get("duration"))

        def span(value):
            lo, _, hi = (value or "").partition("-")
            return (int(lo), int(hi)) if lo and hi else (0, None)

        if kind == "SegmentList":
            head, urls = inner("Initialization"), [u for f in found for u in _children(f, "SegmentURL")]
            map_ = None
            if head is not None:
                map_ = _Segment(urllib.parse.urljoin(base, head.get("sourceURL") or ""), 0, *span(head.get("range")))
            out = []
            for i, u in enumerate(urls):
                d = times[i][1] if i < len(times) else step
                out.append(_Segment(urllib.parse.urljoin(base, u.get("media") or ""), d / scale or length / len(urls),
                                    *span(u.get("mediaRange")), map=map_, shift=shift))
            return out
        media, head = get("media"), get("initialization")
        if not media:
            raise UserError("stream_unsupported")
        fixed = {"RepresentationID": nodes[2].get("id") or "", "Bandwidth": int(r["bandwidth"])}

        def fill(text, **more):
            def value(m):
                v = {**fixed, **more}.get(m[1])
                return "$" if not m[1] else m[0] if v is None else m[2] % v if m[2] else str(v)
            return urllib.parse.urljoin(base, re.sub(r"\$(\w*)(%0?\d*d)?\$", value, text))

        map_ = _Segment(fill(head)) if head else None
        if times:
            return [_Segment(fill(media, Number=first + i, Time=t), d / scale, map=map_, shift=shift)
                    for i, (t, d) in enumerate(times)]
        if not step:
            return [_Segment(fill(media, Number=first, Time=0), length, map=map_, shift=shift)]
        count = max(1, -int(-(length * scale / step - 0.001) // 1))
        if get("endNumber"):
            count = min(count, int(get("endNumber")) - first + 1) if length else int(get("endNumber")) - first + 1
        if count > 1_000_000:
            raise UserError("stream_unsupported")
        out = [_Segment(fill(media, Number=first + i, Time=int(i * step)), step / scale, map=map_, shift=shift)
               for i in range(count)]
        out[-1].optional = count > 1                    # rounding may promise one too many
        out[-1].duration = min(out[-1].duration, max(length - (count - 1) * step / scale, 0.01)) if length else out[-1].duration
        return out


class _Pair:
    """Picture and sound in two whole files."""
    live, languages, subtitles = False, (), ()

    def __init__(self, web, url, sound, length):
        self.web, self.url, self.addresses, self.length = web, url, (url, sound), length
        self.choices = [_Choice(0, 0, 0, 0, "", None)]

    def load(self, choice, language=None):
        tracks = []
        for kind, url in zip(("video", "audio"), self.addresses):
            c, r, _ = self.web.open(url, "0-0")
            size = re.match(r"bytes 0-0/(\d+)$", r.headers.get("Content-Range") or "")
            status = r.status
            self.web.done(c, self.web._drain(r) if size else False)
            if status not in (200, 206):
                raise core.status_error(status, False)
            tracks.append(((kind,), [_Segment(url, self.length or 1.0, 0, int(size[1]) - 1 if size else None)]))
        return _Plan([tracks])


# ---------------------------------------------------------------- looking up

class RemoteStream:
    """A video behind a list. Offers `qualities` and `languages`; behaves like core.RemoteFile otherwise."""
    stream, ranges, sha256, git_sha1, etag, private = True, True, None, None, None, False

    def __init__(self, page_url, path, web, source, visitor):
        self.page_url, self.path, self.web, self.source, self.visitor = page_url, path, web, source, visitor
        self.chosen, self.choice, self.language, self.plan, self.duration = False, None, None, None, 0.0
        self.identity, self.exact, self.rate = page_url, 0, 0.0
        self.subtitle = None                            # the key of the subtitles to save besides, "*": all

    @property
    def live(self):
        """A broadcast that is still going on: it is recorded, not downloaded."""
        return self.source.live

    @property
    def qualities(self):
        """[{"key", "label", "size"}], the best one first. One entry without a name if there is no choice."""
        return [{"key": c.label, "label": c.label, "size": self._size(c)} for c in self.source.choices]

    @property
    def quality(self):
        return self.choice.label

    @property
    def languages(self):
        return list(self.source.languages)

    @property
    def subtitles(self):
        """[{"key", "label", "forced"}], see subs.py. None of a broadcast."""
        there = [] if self.live or all(c.only_sound for c in self.source.choices) else self.source.subtitles
        return [{k: o[k] for k in ("key", "label", "forced")} for o in there]

    @property
    def size(self):
        """An estimate; the lists only give the average data rate, if at all."""
        return self._size(self.choice)

    def _size(self, choice):
        if self.live:
            return 0
        if choice is self.choice and self.exact:
            return self.exact
        return int((choice.bandwidth or self.rate) * self.duration / 8)

    def twin(self):
        """The same video, to choose something else of it: a download that has this one keeps its quality and its connections."""
        new = copy.copy(self)
        new.source = copy.copy(self.source)
        new.web = new.source.web = _Web(self.web.visitor)
        return new

    def choose(self, quality=None, language=None, subtitle=None):
        """Take another quality or language, or subtitles ("": none). Asks the site, so not from the window's thread."""
        if subtitle is not None:
            self.subtitle = subtitle or None
        choice = next((c for c in self.source.choices if c.label == quality), None) or self.choice
        language = language or self.language
        if self.web.closed:                             # a download has used it and is over
            self.web = self.source.web = _Web(self.web.visitor)
        if (choice, language) != (self.choice, self.language) or not self.plan:
            try:
                self.load(choice, language)
            finally:
                self.web.rest()
        self.path = os.path.splitext(self.path)[0] + (".m4a" if self.choice.only_sound else ".mp4")
        self.chosen = True

    def load(self, choice, language=None):
        plan = self.source.load(choice, language)
        self.choice, self.language, self.plan, self.duration = choice, language, plan, plan.duration
        segments = [s for _, _, s in plan.segments()]
        self.exact = sum(s.hi - s.lo + 1 for s in segments) if all(s.hi is not None for s in segments) else 0
        if not self.exact and not choice.bandwidth and not self.live:
            self.rate = self._ask(segments)

    def _ask(self, segments):
        """The list says nothing about the size: ask for that of a few segments. Returns bits per second."""
        size = time_ = 0
        for s in {segments[len(segments) * i // 4] for i in (1, 2, 3)}:
            try:
                c, r, _ = self.web.open(s.url, "0-0")
                m = re.match(r"bytes 0-0/(\d+)$", r.headers.get("Content-Range") or "")
                length = int(m[1]) if m else r.length if r.status == 200 else 0
                self.web.done(c, self.web._drain(r) if m else False)
            except (UserError, _Stopped, OSError):
                break
            if length and s.duration:
                size, time_ = size + length, time_ + s.duration
        return size * 8 / time_ if time_ else 0.0

    def link_for(self, quality=None, language=None, subtitle=None):
        """This link with the choice noted at its end, for remembering it. look_up() understands it."""
        facts = {k: v for k, v in (("quality", quality), ("language", language), ("subtitles", subtitle)) if v}
        return self.page_url + ("#" + urllib.parse.urlencode(facts) if facts else "")


def facts_of(link):
    """(address, {"quality", "language", "subtitles"}) of a link that link_for() has made."""
    page, _, facts = link.partition("#")
    return page, dict(urllib.parse.parse_qsl(facts)) if re.match(r"(quality|language|subtitles)=", facts) else {}


_DULL = re.compile(r"^(index|master|playlist|main|manifest|stream|video|chunklist.*|prog_index|media|hls|dash|vod|play|\d{1,3}|.{0,2})$", re.I)


def _name(url, name):
    if name:
        name = re.sub(r"\.(m3u8|mpd|mp4|ts|m4s|mkv|webm)$", "", name.strip(), flags=re.I)
    else:
        p = urllib.parse.urlsplit(url)
        parts = [urllib.parse.unquote(s) for s in p.path.split("/") if s]
        parts = [re.sub(r"\.(m3u8|mpd|ism|isml|mp4|smil|urlset)$", "", s, flags=re.I) for s in parts]
        name = next((s for s in reversed(parts) if not _DULL.match(s)), "video")
    name = re.sub(r"\s+", " ", re.sub(r"[/\\]+", " ", name)).strip()[:120]
    return os.path.basename(core.safe_path(name or "video"))


def look_up(url, visitor=None, name=None):
    """Return ("", [RemoteStream]) for the address of an HLS or DASH list. Raises UserError."""
    url = url.strip().strip('"<>')
    if not re.match(r"^https?://[^/\s]+", url, re.I) or re.search(r"\s", url):
        raise UserError("bad_link")
    if m := _SOUND.match(url):
        web = _Web(visitor)
        try:
            source = _Pair(web, m[1], urllib.parse.unquote(m[2]), float(m[3] or 0))
            remote = RemoteStream(url, _name(m[1], name) + ".mp4", web, source, visitor)
            remote.load(source.choices[0])
            return "", [remote]
        except _Stopped:
            raise UserError("no_connection")
        finally:
            web.rest()
    page, facts = facts_of(url)
    web = _Web(visitor)
    try:
        final, data = web.read(page)
        if not _is_list(data):
            head = data[:1024].lstrip().lower()
            if head.startswith((b"<!doctype html", b"<html")):
                raise UserError("network_login" if net.login_page(page, final) else "web_page")
            return core.look_up(page, visitor)          # perhaps an ordinary file after all
        text = data.decode("utf-8", "replace").lstrip("\ufeff \t\r\n")
        source = (_Hls if text.startswith("#EXTM3U") else _Dash)(web, final, text)
        remote = RemoteStream(page, "", web, source, visitor)
        wanted = next((c for c in source.choices if c.label == facts.get("quality")), None)
        problem = None
        for c in [wanted] if wanted else source.choices:
            try:
                remote.load(c, facts.get("language"))
                break
            except UserError as e:                      # a site may offer a quality that it does not have
                problem = problem or e
                if e.key not in ("not_found", "denied", "site_error"):
                    break
        if not remote.plan:
            raise problem
        remote.chosen, remote.subtitle = bool(wanted), facts.get("subtitles")
        only_sound = remote.choice.only_sound
        remote.path = _name(final if _DULL.match(page.rpartition("/")[2]) else page, name) + (".m4a" if only_sound else ".mp4")
        return "", [remote]
    except _Stopped:
        raise UserError("no_connection")
    finally:
        web.rest()


# ---------------------------------------------------------------- the download

class _Part:
    """What one request fetches: a whole segment, or a piece of a long one."""

    def __init__(self, segment, name, lo, hi, whole=True):
        self.segment, self.name, self.lo, self.hi, self.whole = segment, name, lo, hi, whole
        self.done, self.size = False, hi - lo + 1 if hi is not None else None
        self.tries, self.owner = {}, None               # attempt -> bytes on disk; who writes the file that is kept
        self.fails, self.began, self.old = 0, 0.0, 0    # old: bytes of an earlier attempt that can go on


class _Track:
    """Numbers for the estimate of the size."""

    def __init__(self, share):
        self.duration = self.known_time = 0.0
        self.known = 0
        self.guess = share                              # bytes per second, as the list says


class _Entry:
    def __init__(self, remote, folder):
        self.remote = remote
        self.target = os.path.join(folder, remote.path)
        self.finished = False

    @property
    def work(self):
        return self.target + ".parts"


class StreamDownload:
    """Same surface as core.Download: start(), stop(), snapshot(), thread, entries, stage, error."""

    def __init__(self, files, folder, mode="auto"):
        self.mode = mode
        self.entries = [_Entry(files[0], folder)]
        self.remote = files[0]
        self.total, self.done = self.remote.size, 0
        self.lock = threading.RLock()
        self.news = threading.Condition(self.lock)
        self.halt = threading.Event()
        self.bytes, self.useful, self.by = {"pc": 0}, {"pc": 0}, {}
        self.phones, self.phone_note, self.looking = [], "standby", False
        self.stage, self.error, self.checked, self.missing = "downloading", None, 0, 0
        self.fail_since, self.last_fail, self.failed = None, None, 0.0
        self.offline, self.awake = None, True           # since when the network is gone; is the computer kept from sleeping?
        self.web = None
        self.queue, self.active, self.left = deque(), set(), 0
        self.tracks, self.fraction, self.base = [], 0.0, 0
        self.limit, self.calm, self.rest_until, self.fixed = WORKERS, 0.0, 0.0, 0
        self.times = deque(maxlen=50)                   # how long the last parts took
        self.keys, self.key_lock = {}, threading.Lock()
        self.renewed, self.renew_lock, self.inherit = 0.0, threading.Lock(), False
        self.procs, self.settled, self.joined = {}, False, False
        self.turned_away, self.advice, self.next_id = {}, "alone", 0
        self.advisor = core.Advisor()
        self.cap = core.Limiter(core.limit)        # what this download alone may take per second
        self.plan, self.ready, self.pieces, self.maps = None, False, [], []       # pieces: the segments of each track
        self.again, self.beside = {}, None              # subtitles: what is there from before (see subs.redo), and those that come
        self.marks, self.paths, self.unsaved = [], None, ""        # for them: the clocks of the video; all files at the end; what is missing
        self.aims, self.hold = [], None                 # what is played, see play.py; keeps the parts when they are still needed
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.halt.set()
        if self.web:
            self.web.close()
        with self.news:
            procs = list(self.procs.values())
            self.news.notify_all()
        for p in procs:
            core._kill(p)

    def snapshot(self):
        with self.lock:
            now = self.base + sum(max(p.tries.values(), default=p.old) for p in self.active if not p.done)
            self.done = max(self.done, now)
            if self.tracks and self.stage not in ("finished", "checking"):
                total = 0
                for t in self.tracks:
                    trust = min(t.known_time / 30, 1.0) if t.guess else 1.0     # the list's word counts less and less
                    rate = t.known / t.known_time if t.known_time else 0
                    rate = rate * trust + t.guess * (1 - trust)
                    total += t.known + rate * max(t.duration - t.known_time, 0)
                total = max(total, self.done)
                # The bar never goes back, whatever we learn about the size.
                if total and self.done / total < self.fraction:
                    total = self.done / self.fraction
                self.fraction = max(self.fraction, self.done / total if total else 0)
                self.total = int(total)
            elif self.stage in ("finished", "checking"):
                self.total = self.done
            return {"stage": self.stage, "error": self.error, "total": self.total, "done": self.done,
                    "bytes": dict(self.bytes), "useful": dict(self.useful), "by": dict(self.by), "phones": list(self.phones),
                    "looking": self.looking, "note": self.phone_note, "checked": self.checked, "missing": self.missing,
                    "last_fail": self.last_fail}

    # ---- main thread

    def _run(self):
        core._keep_awake(True)
        guard = None
        try:
            entry = self.entries[0]
            os.makedirs(os.path.dirname(entry.target), exist_ok=True)
            self.beside = subs.Beside(self, self.again.get("keep"))
            if self.again.get("video"):                 # it is there, only its subtitles are not
                entry.target = self.again["video"]
            else:
                self._free_name(entry, self.beside.endings)
            self.work = entry.work
            os.makedirs(self.work, exist_ok=True)
            if core.WINDOWS:
                ctypes.windll.kernel32.SetFileAttributesW(ctypes.c_wchar_p(self.work), KEEP_AWAY)
            guard = core._lock(os.path.join(self.work, "lock"))
            self.web = _Web(self.remote.web.visitor)    # with the cookies that came with the list
            if self.halt.is_set():
                self.web.close()
            self.remote.web.close()
            self.remote.web = self.remote.source.web = self.web
            if self.again.get("video"):
                self.beside.start()
                self.beside.wait()
                self.marks = self.again["marks"]
                self._done(entry)
                return
            self._prepare()
            if shutil.disk_usage(self.work).free < 2 * self.remote.size - self.base + 200 * 1024 * 1024:
                raise UserError("disk_full", size=f"{2 * self.remote.size / 1e9:.1f} GB")
            self.fixed = core.connections(self.remote.page_url)
            self.limit = self.fixed or WORKERS
            threads = [self._spawn("pc", i) for i in range(self.limit)]
            for work in (self._grow, self._watch):
                threading.Thread(target=self._safely, args=(work, threads), daemon=True).start()
            self.beside.start()
            kind = self._join(entry)
            self.beside.wait()
            self._finish(entry, kind)
        except _Stopped:
            self.stage = "error" if self.error else "paused"
        except UserError as e:
            self.error, self.stage = self.error or e, "error"
        except OSError as e:
            full = e.errno == errno.ENOSPC
            self.error = UserError("disk_full_now") if full else UserError("file_error", detail=e.strerror or str(e))
            self.stage = "error"
        except Exception as e:  # never leave the window waiting for a dead thread
            self.error, self.stage = UserError("unexpected", detail=f"{type(e).__name__}: {e}"), "error"
        finally:
            self.stop()
            end = time.time() + 3
            for t in [t for t in threading.enumerate() if getattr(t, "job", None) is self]:
                t.join(max(0, end - time.time()))
            if guard:
                guard.close()
            if self.stage == "finished" and not (self.hold and self.aims and self.hold(self)):
                _clear(self.work)
            core._keep_awake(False)

    def _safely(self, work, *args):
        try:
            work(*args)
        except _Stopped:
            pass
        except Exception as e:
            self._fatal(UserError("unexpected", detail=f"{type(e).__name__}: {e}"))

    @staticmethod
    def _free_name(entry, endings=()):
        """`endings`: of the files that will lie next to it."""
        stem, ext = os.path.splitext(entry.target)
        k = 0
        while any(os.path.exists(p) for p in (entry.target, *(os.path.splitext(entry.target)[0] + e for e in endings))) \
                and not getattr(entry.remote, "replace", False):
            k += 1
            entry.target = f"{stem} ({k}){ext}"

    def _prepare(self):
        """Work out what to fetch and what is already there from an earlier try."""
        remote, state = self.remote, {}
        try:
            with open(os.path.join(self.work, "state.json"), encoding="utf-8") as f:
                state = json.load(f)
            if not remote.chosen and state["quality"] != remote.quality:    # go on with what was begun
                net.patiently(lambda: remote.choose(state["quality"], state.get("language")), remote.page_url, self.halt.is_set,
                              self._gone, core.SITE_PATIENCE)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        plan = remote.plan
        all_ = plan.segments()
        facts = [remote.quality, remote.language, [(t, round(s.duration, 2), s.lo, s.hi) for t, _, s in all_]]
        identity = hashlib.sha256(json.dumps(facts).encode()).hexdigest()
        if state.get("id") != identity:
            _clear(self.work, keep=("lock",), folder=False)
            state = {}
        self.by = {str(k): int(v) for k, v in (state.get("by") or {}).items()}
        self.state = {"id": identity, "quality": remote.quality, "language": remote.language}
        self._save()
        there = {}                                      # name of the segment -> {file name: bytes}
        for f in os.scandir(self.work):
            there.setdefault(f.name.partition(".")[0], {})[f.name] = f.stat().st_size
        self.plan = plan
        self.tracks = [_Track(remote.size / max(plan.duration, 1) if not i and not remote.exact else 0) for i in range(plan.count)]
        maps = {}
        for track, n, s in all_:
            if s.map and id(s.map) not in maps:
                maps[id(s.map)] = s.map
                s.map.track, s.map.n = track, len(maps)
                self._plan_segment(s.map, f"m{len(maps)}", there)
            s.track, s.n = track, n
            self.tracks[track].duration += s.duration
            self._plan_segment(s, f"{track}-{n:05d}", there)
        self.maps = list(maps.values())
        self.pieces = [[s for track, _, s in all_ if track == i] for i in range(plan.count)]
        self.ready = True
        self.limit_missing = max(1, len(all_) // 50)

    def _save(self):
        with self.lock:
            data = json.dumps({**self.state, "by": self.by})
        path = os.path.join(self.work, "state.json")
        with open(path + ".new", "w", encoding="utf-8") as f:
            f.write(data)
        _move(path + ".new", path)

    def _plan_segment(self, s, name, there):
        s.job, s.name = self, name                      # also when an earlier download used the same list
        s.missing, s.bad, s.data, s.known = False, 0, None, False
        files = there.get(name, {})
        size = s.hi - s.lo + 1 if s.hi is not None else None
        # A name like 0-00012.3-20971520 is the fourth part of a segment with that many bytes.
        cut = next((int(m[1]) for f in files if (m := re.search(r"\.\d+-(\d+)(\.new)?$", f))), None)
        if cut or size and size > PART * 1.5 and not s.key:
            self._cut(s, cut or size)
        else:
            s.parts = [_Part(s, name, s.lo, s.hi)]
        for p in s.parts:
            if p.name in files:
                p.done, p.size = True, files[p.name]
                self.base += p.size
            else:
                p.old = files.get(p.name + ".new", 0)
                self.queue.append(p)
                self.left += 1
        if all(p.size for p in s.parts):
            self._known(s, sum(p.size for p in s.parts))

    def _cut(self, s, size):
        s.parts = [_Part(s, f"{s.name}.{k}-{size}", s.lo + at, s.lo + min(at + PART, size) - 1, False)
                   for k, at in enumerate(range(0, size, PART))]

    def _known(self, s, size):
        """The size of a segment is known now. Call only once for each."""
        if not s.duration or s.known:
            return
        t = self.tracks[s.track]
        t.known += size
        t.known_time += s.duration
        s.known = True

    # ---- putting it together, while the rest is still coming

    def wait_for(self, segment):
        with self.news:
            while not segment.missing and not all(p.done for p in segment.parts):
                if self.halt.is_set():
                    raise _Stopped()
                self.news.wait(1)
                core.doze(self)
            if self.halt.is_set():
                raise _Stopped()
        return None if segment.missing else mp4.Source([os.path.join(self.work, p.name) for p in segment.parts],
                                                       segment.lo)

    def _step(self, seconds):
        self.joined = True
        if self.halt.is_set():
            raise _Stopped()
        with self.lock:
            if not self.left and self.stage == "downloading":
                self.stage = "checking"

    def _join(self, entry):
        """Returns "mp4", or "ts" if there is something inside that mp4 files can't hold."""
        while True:
            try:
                mp4.join(os.path.join(self.work, "video"), self.plan.periods, self._step, self.plan.mixed, self.marks)
                return "mp4"
            except mp4.Damaged as e:                    # fetch it once more, then go on without it
                s = e.segment
                if s is None:
                    raise UserError("not_found" if self.missing else "stream_unsupported")
                s = s.map if s.map and s.map.bad < 1 and not self.joined else s
                s.bad += 1
                if s.bad > 1:
                    if s.key and not self.joined:       # opened with the key, but it is no video
                        raise UserError("protected")
                    if not self.joined:
                        raise UserError("stream_unsupported")
                    self._miss(s)
                else:
                    self._again(s)
            except mp4.Protected:
                raise UserError("protected")
            except mp4.Unsupported:
                if self.plan.count > 1 or not self._all_ts():
                    raise UserError("stream_unsupported")
                return "ts"

    def _all_ts(self):
        for _, _, s in self.plan.segments():
            if s.map:
                return False
            source = s.open()
            if source:
                try:
                    return mp4.reader_for(source.read(0, 65536)) is mp4.TsReader
                except (mp4.Damaged, mp4.Unsupported):
                    return False
                finally:
                    source.close()
        return False

    def _again(self, s):
        with self.news:
            for p in s.parts:
                if p.done:
                    core._remove(os.path.join(self.work, p.name))
                    p.done, p.old = False, 0
                    self.base -= p.size or 0
                    self.left += 1
                    self.queue.appendleft(p)
            s.data = None
            self.news.notify_all()

    def _finish(self, entry, kind):
        self.stage = "checking"
        path = os.path.join(self.work, "video")
        if kind == "ts":                                # MPEG-TS segments may simply follow each other
            entry.target = os.path.splitext(entry.target)[0] + ".ts"
            self._free_name(entry, self.beside.endings if self.beside else ())
            if self.beside and self.beside.languages:
                self.marks = subs.ts_marks(self.plan)
            with open(path, "wb") as out:
                for _, _, s in self.plan.segments():
                    source = s.open()
                    at = 0
                    while source and (data := source.read(at, 4 << 20)):
                        out.write(data)
                        at += len(data)
                    if source:
                        source.close()
                    self._step(0)
        _move(path, entry.target, 5)
        self._done(entry)

    def _done(self, entry):
        """The video is there. Whatever happens to its subtitles, it stays finished."""
        if self.beside and self.beside.keys:
            try:
                files = self.beside.write(entry.target, self.marks, getattr(self.remote, "replace", False))
                self.unsaved, self.paths = self.beside.unsaved, [entry.target, *(p for _, p in files)]
                self.titles = {"keys": [k for k, _ in files], "marks": self.marks if len(self.marks) <= subs.MOST_MARKS else None}
            except Exception:
                self.unsaved = "failed"
        with self.lock:
            self.done = self.total = max(self.done, self.base)
            entry.finished, self.stage = True, "finished"

    titles = None

    # ---- workers

    def _spawn(self, device, number=0):
        t = threading.Thread(target=self._safely, args=(self._worker, device, number), daemon=True)
        t.job = self
        t.start()
        return t

    def _grow(self, threads):
        """Add connections while that makes it clearly faster."""
        def rate():
            before = self.bytes["pc"]
            over = self.halt.wait(core.GROW_WAIT / 2)
            return 0 if over or not self.left else (self.bytes["pc"] - before) / core.GROW_WAIT * 2
        if self.fixed:                                  # the user has set the number
            self.settled = True
            return
        self.halt.wait(1)
        while self.cap.holding() and self.left and not self.halt.wait(1):
            pass
        speed = rate()
        while speed and not self.cap.holding() and len(threads) < WORKERS_MAX and self.limit >= len(threads):
            threads.extend(self._spawn("pc", len(threads) + i) for i in range(WORKERS))
            self.limit = len(threads)
            self.halt.wait(0.7)
            now = rate()
            if now < speed * 1.15:
                break
            speed = now
        self.settled = True

    def _take(self, device):
        """The next part, or at the end one that somebody else is slow with."""
        with self.lock:
            part = self._needed() if self.aims else None
            if part:
                pass
            elif self.queue:
                part = self.queue.popleft()
            elif self.active and not self.cap.holding():
                usual = sorted(self.times)[len(self.times) // 2] if self.times else 5
                slow = [p for p in self.active if len(p.tries) == 1 and time.time() - p.began > max(2, 2.5 * usual)]
                part = min(slow, key=lambda p: p.began, default=None)
            if not part:
                return None, None
            self.next_id += 1
            attempt = self.next_id
            if not part.tries:
                part.began = time.time()
            if part.owner not in part.tries:
                part.owner = attempt
            part.tries[attempt] = 0
            self.active.add(part)
            return part, attempt

    # ---- a video that is played meanwhile, see play.py

    def plan_ready(self):
        """Could a player follow the list of its parts? Not when a part is the whole film, and not when the number of tracks changes."""
        plan = self.plan or self.remote.plan
        return bool(plan) and not self.remote.live and plan.count <= 2 and all(
            len(p) == plan.count and all(len(segments) > 1 and max(s.duration for s in segments) < 60 for _, segments in p) for p in plan.periods)

    def piece(self, track, n):
        """A segment by its number, "m": the setup of others. None if there is no such."""
        found = {s.n: s for s in self.maps}.get(n) if track == "m" else self.pieces[track][n] if track < len(self.pieces) and n < len(self.pieces[track]) else None
        return found if self.ready else None

    def steer(self):
        """Nothing to do: every part is short, and `_take` asks where the player is."""

    def _needed(self):
        """The part that a player needs next: still to fetch, or one that somebody is slow with. None: the usual order."""
        places = [at for aim in self.aims for at in aim.now()]
        if not places:
            return None
        usual, now = sorted(self.times)[len(self.times) // 2] if self.times else 5, time.time()
        late = [p for p in self.active if len(p.tries) == 1 and now - p.began > max(2, 2.5 * usual)
                and any(-p.segment.duration <= p.segment.begin - at <= 10 for at in places)]
        if late and not self.cap.holding():
            return min(late, key=lambda p: p.began)
        far = lambda p: min((d for at in places if (d := p.segment.begin + p.segment.duration - at) > 0), default=None) if p.segment.duration else 0
        best = min(((d, i) for i, p in enumerate(self.queue) if (d := far(p)) is not None), default=None)
        if not best:
            return None
        part = self.queue[best[1]]
        del self.queue[best[1]]
        return part

    def _worker(self, device, number):
        while not self.halt.is_set():
            if device == "pc":
                wait = self.rest_until - time.time()
                if number >= self.limit or wait > 0:
                    self.halt.wait(min(max(wait, 0.2), 1))
                    continue
            elif device not in self.phones:
                return
            part, attempt = self._take(device)
            if not part:
                with self.news:
                    if self.left:
                        self.news.wait(0.2)
                    else:
                        self.news.wait(0.5)             # something may have to be fetched again
                continue
            why = None
            try:
                why = self._pull(part, attempt) if device == "pc" else self._borrow(device, part, attempt)
            except _Refused as e:
                why = e
            except UserError as e:
                why = e
            except mp4.Damaged:
                why = UserError("site_error", code="-")
            except _Stopped:
                pass
            except OSError as e:
                if e.errno == errno.ENOSPC:
                    self._fatal(UserError("disk_full_now"))
                why = UserError("file_error", detail=e.strerror or str(e))
            except (http.client.HTTPException, ValueError, AttributeError):     # closed by somebody else
                why = UserError("no_connection")
            self._give_back(part, attempt)
            if why and not self.halt.is_set() and not part.done:
                self._trouble(device, part, why)

    def _give_back(self, part, attempt):
        with self.news:
            part.tries.pop(attempt, None)
            if not part.tries:
                self.active.discard(part)
                if not part.done and not part.segment.missing:
                    self.queue.appendleft(part)
            self.news.notify_all()

    def _trouble(self, device, part, why):
        if device != "pc":                              # trouble with a helper must never end the download
            self.halt.wait(15 if self.offline else 1)
            return
        s, code = part.segment, why.code if isinstance(why, _Refused) else 0
        why_ = net.explain(core.status_error(code, False) if code else why, s.url, self.halt.is_set)
        if why_.key in net.WAIT:                        # not an error, however long it takes
            self._gone(why_)
            if net.wait(lambda: self.halt.is_set() or not self.left, 3, self._gone) and self.offline:
                self._gone(None)
            return
        now = time.time()
        with self.lock:
            part.fails += 1
            if not self.fail_since or now - self.failed > 2 * 60:           # the computer was asleep in between
                self.fail_since = now
            self.last_fail, self.failed = why_, now
            lasted, fails, late = now - self.fail_since, part.fails, bool(self.tracks and self.base)
        if code in (429, 503, 509) or code == 403 and fails == 1 and late:
            # Too many at once, or too fast: do less for a while.
            with self.lock:
                if now > self.rest_until and now - self.calm > 1:
                    self.limit, self.calm = max(1, self.limit // 2), now
                    self.rest_until = now + max(why.wait, min(2 ** min(fails, 5), 30) if code != 403 else 0.5)
        if code in (401, 403, 404, 410) and fails >= 2:
            self._renew()
        if code in (404, 410) and fails >= (2 if s.optional else 4) and (late or s.optional):
            self._miss(s)
            return
        patience = core.NET_PATIENCE if not code and why_.key in net.LOST else core.SITE_PATIENCE
        if code in (401, 403, 404, 410) and not late and fails >= 4:
            patience = 0                                # not even the first ones work
        if lasted > patience and not (code == 429 and lasted < core.NET_PATIENCE):
            self._fatal(self.last_fail)
        self.halt.wait(min(0.3 * 2 ** fails, 5))

    def _gone(self, why):
        """Says that the network is gone, or that it is back."""
        with self.lock:
            self.last_fail = why
            self.offline = (self.offline or time.time()) if why and why.key in net.WAIT else None
            if self.offline:
                self.fail_since = None

    def _miss(self, s):
        """The site does not have this segment. One or two may be missing; the video then jumps a little."""
        with self.news:
            if s.missing:
                return
            s.missing = True
            if not s.optional:
                self.missing += 1
            for p in s.parts:
                if not p.done:
                    self.left -= 1
                    if p in self.queue:
                        self.queue.remove(p)
            self.tracks[s.track].duration -= 0 if s.known else s.duration
            self.fail_since = self.last_fail = None
            self.news.notify_all()
        if self.missing > self.limit_missing or s in self.maps:
            self._fatal(UserError("not_found"))

    def _fatal(self, error):
        with self.lock:
            self.error = self.error or error
        self.stop()

    def _renew(self):
        """Addresses often work only for some minutes: read the list again."""
        with self.renew_lock:
            if time.time() - self.renewed < 20 or self.halt.is_set():
                return
            self.renewed = time.time()
            try:
                new = self.remote.source.load(self.remote.choice, self.remote.language)
            except UserError:
                return
            old, fresh = self.plan.segments(), new.segments()
            if [o[:2] for o in old] != [f[:2] for f in fresh]:
                return
            with self.lock:
                for (_, _, a), (_, _, b) in zip(old, fresh):
                    a.url, a.key = b.url, b.key
                    if a.map and b.map:
                        a.map.url, a.map.key = b.map.url, b.map.key

    # ---- fetching

    def _address(self, s, inherit=False):
        """Some sites expect the ticket of the list at every segment too."""
        query = urllib.parse.urlsplit(self.remote.source.url)
        if (inherit or self.inherit) and query.query and not urllib.parse.urlsplit(s.url).query \
                and urllib.parse.urlsplit(s.url).netloc == query.netloc:
            return s.url + "?" + query.query
        return s.url

    def _pull(self, part, attempt):
        s, first = part.segment, part.owner == attempt
        path = os.path.join(self.work, part.name)
        new = f"{path}.{'new' if first else attempt}"
        have = part.old if first else 0
        if part.size and have >= part.size:
            have = 0
        lo = part.lo + have
        span = f"{lo}-{'' if part.hi is None else part.hi}" if lo or part.hi is not None else None
        key = self._key(s) if s.key else None
        c, r, _ = self.web.open(self._address(s), span)
        good = arrived = False
        try:
            if r.status not in (200, 206):
                part.old = 0
                good = self.web._drain(r)
                if r.status in (401, 403) and urllib.parse.urlsplit(self.remote.source.url).query:
                    self.inherit = True                 # try again with the ticket of the list
                wait = r.headers.get("Retry-After") or ""
                raise _Refused(r.status, min(int(wait), 120) if wait.isdigit() else 0)
            skip = 0
            if r.status == 200 and span:                # the site ignores the range: read over what comes before
                skip, have = part.lo, 0
            elif span and not (r.headers.get("Content-Range") or "").startswith(f"bytes {lo}-"):
                part.old = 0
                return UserError("changed")
            length = r.length
            if length == 0:
                raise _Refused(404)
            packed = "gzip" in (r.headers.get("Content-Encoding") or "").lower()
            if "text/html" in (r.headers.get("Content-Type") or "").lower() and not packed and r.peek(64).lstrip()[:1] == b"<":
                return UserError("web_page")        # some sites call their parts that, but this is one: nothing of it gets into the file
            if part.whole and not span and length and length > PART * 1.5 and not s.key and not packed \
                    and r.headers.get("Accept-Ranges", "").lower() == "bytes" and self._share(part, length):
                path = os.path.join(self.work, part.name)
                new = path + ".new"
            want = part.hi + 1 if r.status == 200 and part.hi is not None else length
            if part.whole and want is not None and not s.key and not packed:
                with self.lock:
                    part.size = have + want - skip
                    if s.parts == [part]:
                        self._known(s, part.size)
            buffer, got = memoryview(bytearray(BLOCK)), 0
            with open(new, "r+b" if have else "wb", buffering=0) as f:
                f.truncate(have)
                f.seek(have)
                while want is None or got < want:
                    room = self.cap.room(BLOCK)
                    n = r.readinto(buffer[:room if want is None else min(room, want - got)])
                    if not n:
                        break
                    if part.done or s.missing or self.halt.is_set():
                        return None
                    got, data = got + n, buffer[:n]
                    if skip:
                        cut = min(skip, n)
                        skip, data = skip - cut, data[cut:]
                    self._write(f, data)
                    self._count("pc", part, attempt, f.tell(), len(data))
                    self.cap.take(n, self.halt)
                size = f.tell()
            good = got == length and not r.will_close
            if want is not None and got < want or not size:
                part.old = size if first else 0
                return UserError("no_connection")
            arrived = True
        except (OSError, http.client.HTTPException, ValueError, AttributeError) as e:
            if isinstance(e, OSError) and (e.errno == errno.ENOSPC or e.filename):
                raise
            if first and os.path.exists(new):
                part.old = os.path.getsize(new)
            return UserError("no_connection")
        finally:
            self.web.done(c, good)
            if not arrived and not first and os.path.exists(new):
                core._remove(new)
        self._arrived("pc", part, new, path, key, packed)

    def _share(self, part, size):
        """A long segment: let many connections work on it. Turns this part into the first piece."""
        s = part.segment
        with self.news:
            if len(part.tries) > 1 or s.parts != [part]:
                return False
            self._cut(s, size)
            self._known(s, size)
            first = s.parts[0]
            part.name, part.hi, part.whole, part.size = first.name, first.hi, False, first.size
            s.parts[0] = part
            self.left += len(s.parts) - 1
            self.queue.extendleft(reversed(s.parts[1:]))
            self.news.notify_all()
            return True

    @staticmethod
    def _write(f, data):
        if f.write(data) != len(data):
            raise OSError(errno.ENOSPC, "short write")

    def _count(self, device, part, attempt, reached, count):
        with self.lock:
            self.bytes[device] = self.bytes.get(device, 0) + count
            if attempt in part.tries:
                part.tries[attempt] = reached

    def _arrived(self, device, part, new, path, key=None, packed=False):
        """The part is on disk: open it if it is encrypted, and give it its final name."""
        s = part.segment
        size = raw = os.path.getsize(new)
        if key or packed:
            with open(new, "rb") as f:
                data = f.read()
            if packed:
                try:
                    data = gzip.decompress(data)
                except (OSError, EOFError, zlib.error):
                    part.old = 0
                    raise mp4.Damaged()
            if key:
                part.old = 0
                data = _aes_cbc(data, key, s.key[1])
            with open(new, "wb") as f:
                f.write(data)
            size = len(data)
        with self.news:
            if part.done or self.halt.is_set() and self.stage != "downloading":
                return
            _move(new, path)
            part.done, part.size, part.old = True, size, 0
            self.base += size
            self.left -= 1
            self.useful[device] = self.useful.get(device, 0) + size
            self.by[device] = self.by.get(device, 0) + size
            if all(p.size for p in s.parts):
                self._known(s, sum(p.size for p in s.parts))
            self.times.append(time.time() - part.began)
            if device == "pc" or not self.offline:      # others may have a network of their own
                self.fail_since = self.last_fail = self.offline = None
            if self.limit < (self.fixed or WORKERS) and time.time() - self.calm > 5:    # the site is content again
                self.limit, self.calm = self.limit + 1, time.time()
            self.news.notify_all()

    def _key(self, s):
        """The key for a segment, as the site hands it out to every visitor."""
        url = s.key[0]
        with self.key_lock:
            if url not in self.keys:
                if url.startswith("data:"):
                    head, _, body = url.partition(",")
                    try:
                        key = base64.b64decode(body) if head.endswith("base64") else urllib.parse.unquote_to_bytes(body)
                    except (binascii.Error, ValueError):
                        key = b""
                else:
                    if self.inherit:
                        url_ = self._address(_Segment(url))
                    else:
                        url_ = url
                    c, r, _ = self.web.open(url_)
                    good = False
                    try:
                        if r.status != 200:
                            raise _Refused(r.status)
                        key = r.read(4096)
                        good = not r.will_close and not r.length
                    finally:
                        self.web.done(c, good)
                if key.lstrip()[:1] == b"<" and (why := net.explain(UserError("web_page"), url, self.halt.is_set)).key in net.WAIT:
                    raise why                           # the login page of the network
                if len(key) != 16:                      # only the site's own player knows what to do with this
                    self._fatal(UserError("protected"))
                    raise _Stopped()
                self.keys[url] = key
            return self.keys[url]

    # ---- other devices

    def _watch(self, threads):
        """Calls other devices when the computer alone would need long, as core.Download does."""
        find = getattr(core, "find_devices", None)
        if not find:
            return
        advisor, crew, looked, asked, checked, open_ = self.advisor, {}, 0.0, 0.0, False, True
        while not self.halt.is_set() and self.stage == "downloading":
            self.halt.wait(0.3)
            now, plan = time.time(), "help" if self.mode == "always" else "alone"
            if self.mode == "auto" and now - asked >= 1:
                asked, s = now, self.snapshot()
                advisor.helping = advisor.helping or core.together
                self.advice = advisor.rest() if self.cap.holding() or self.offline else \
                    advisor.update(now, s["bytes"], s["total"] - s["done"], self.settled)
            if self.mode == "auto":
                plan = self.advice
            if plan == "help" and not checked:
                checked, open_ = True, self._open_to_all()
            if plan != "help" or not open_:
                self._only([], "needs_login" if not open_ else "standby", False)
                if plan == "soon" and now - looked > 4:
                    looked = now
                    core.call_helpers()
                continue
            if now - looked < 4 and self.looking:
                continue
            looked = now
            good, note = find(want=True)
            sample = self.plan.segments()[0][2].url
            usable = [d for d in good if self.turned_away.get(d, 0) < 12 and core._fits(d, sample, self.remote)]
            self._only(usable, note if usable or not good else "no_ranges", True)
            if usable:                              # from now on they stay
                advisor.helping = core.together = True
            for d in usable:
                if d not in crew:
                    core.wake(d)
                    core.tell(d, "PinDown" if getattr(self, "nameless", False) else os.path.basename(self.remote.path))
                crew[d] = [t for t in crew.get(d, []) if t.is_alive()]
                while len(crew[d]) < HELPER_WORKERS and not self.halt.is_set():
                    crew[d].append(self._spawn(d))

    def _only(self, stay, note, looking):
        with self.lock:
            self.phones, self.phone_note, self.looking = list(stay), note, looking
            gone = [p for p in self.procs.values() if p.device not in stay]
        for p in gone:
            core._kill(p)

    def _open_to_all(self):
        """Do the segments also work without the user's cookies? Cookies are never given to a phone."""
        s = self.plan.segments()[0][2]
        if not self.web.visitor.secret(s.url):
            return True
        try:
            c, r, _ = self.web.open(self._address(s), f"{s.lo}-{s.lo}", cookies=False)
            self.web.done(c, False)
            return r.status == 206
        except (UserError, _Stopped):
            return False

    def _borrow(self, device, part, attempt):
        """Another device fetches this part. It gets exact ranges only, so ask for the size first if needed."""
        s = part.segment
        size = part.hi - part.lo + 1 if part.hi is not None else None
        if not size:
            c, r, _ = self.web.open(self._address(s), "0-0")
            m = re.match(r"bytes 0-0/(\d+)$", r.headers.get("Content-Range") or "")
            self.web.done(c, self.web._drain(r) if r.status == 206 else False)
            if not m:
                self.turned_away[device] = self.turned_away.get(device, 0) + 4
                raise UserError("no_ranges")
            size = int(m[1])
        key = self._key(s) if s.key else None
        path = os.path.join(self.work, part.name)
        new = f"{path}.{re.sub(r'[^A-Za-z0-9]', '_', device)}"
        remote = core.RemoteFile(s.url, "", size, visitor=self.remote.visitor)
        p = core.open_range(device, remote, self._address(s), part.lo, part.lo + size - 1)
        p.device = device
        with self.lock:
            self.procs[attempt] = p
        good = False
        try:
            code, headers = core._read_head(p.stdout)
            if code != 206 or not headers.get("content-range", "").startswith(f"bytes {part.lo}-{part.lo + size - 1}/"):
                self.turned_away[device] = self.turned_away.get(device, 0) + 1
                raise UserError("no_connection")
            got = 0
            with open(new, "wb", buffering=0) as f:
                while got < size:
                    data = p.stdout.read1(min(size - got, self.cap.room(BLOCK)))
                    if not data:
                        raise UserError("no_connection")
                    if part.done or s.missing or self.halt.is_set():
                        return None
                    self._write(f, data)
                    got += len(data)
                    self._count(device, part, attempt, got, len(data))
                    self.cap.take(len(data), self.halt)
            good = True
        finally:
            core._kill(p)
            p.stdout.close()
            p.wait()
            with self.lock:
                self.procs.pop(attempt, None)
            if not good and os.path.exists(new):
                core._remove(new)
        self._arrived(device, part, new, path, key)


def _move(old, new, patience=2):
    """Rename a file. A virus scanner may be looking at it for a moment."""
    end = time.time() + patience
    while True:
        try:
            return os.replace(old, new)
        except PermissionError:
            if time.time() > end:
                raise
            time.sleep(0.05)


def _clear(work, keep=(), folder=True):
    """Remove what we put into the work folder, and only that."""
    ours = re.compile(r"(\d+-\d{5}|m\d+|s-[0-9a-f]{12}-\d{5}|s-new)(\.\w+(-\d+)?)*$|\d+-L[0-9a-f]+$|((state|live)\.json(\.new)?|video|lock)$")
    for attempt in range(20):
        try:
            for f in list(os.scandir(work)):
                if ours.match(f.name) and f.name not in keep and f.is_file():
                    core._remove(f.path)
            if folder and not os.listdir(work):
                os.rmdir(work)
            return
        except FileNotFoundError:
            return
        except OSError:                                 # still being looked at
            time.sleep(0.1)


def discard(files, folder):
    """Delete what an unfinished download left on disk. Finished files are never touched."""
    for f in files:
        _clear(_Entry(f, folder).work)


# ---------------------------------------------------------------- broadcasts

class _Taken:
    """A segment of a broadcast that is on the disk."""

    def __init__(self, folder, name, duration, map=None):
        self.path, self.duration, self.map = os.path.join(folder, name), duration, map

    def open(self):
        return mp4.Source([self.path], 0) if os.path.exists(self.path) else None

    def init(self):
        if self.map and self.map.data is None:
            with open(self.map.path, "rb") as f:
                self.map.data = f.read()
        return self.map.data if self.map else None

    data = None


class LiveDownload(StreamDownload):
    """Records a broadcast (HLS) until it ends or `finish` is called, then puts the pieces together. `stop` only interrupts: the next
    one with the same folder goes on, and what was sent meanwhile is missing. `over`: there is nothing more to come."""

    ROOM = 1024 * 1024 * 1024           # bytes that stay free on the disk
    SILENCE = 90                        # seconds without anything new: the broadcast is over

    def __init__(self, files, folder, mode="off", over=False):
        super().__init__(files, folder, "off")
        self.enough, self.log, self.over = threading.Event(), {"tracks": [], "maps": [], "began": time.time()}, over
        self.advice = "phone_none"

    def finish(self):
        self.enough.set()

    def snapshot(self):
        s = super().snapshot()
        return {**s, "total": s["done"] if self.stage in ("checking", "finished") else 0, "recorded": max((sum(r["d"] for r in t) for t in self.log["tracks"]), default=0)}

    def _run(self):
        core._keep_awake(True)
        guard, entry = None, self.entries[0]
        try:
            os.makedirs(os.path.dirname(entry.target), exist_ok=True)
            self._free_name(entry)
            self.work = entry.work
            os.makedirs(self.work, exist_ok=True)
            guard = core._lock(os.path.join(self.work, "lock"))
            try:
                with open(os.path.join(self.work, "live.json"), encoding="utf-8") as f:
                    self.log = json.load(f)
                self.base = sum(os.path.getsize(p) for r in (r for t in self.log["tracks"] for r in t) if os.path.exists(p := os.path.join(self.work, r["f"])))
            except (OSError, ValueError, KeyError):
                pass
            if not self.over:
                self._record()
            if self.halt.is_set() and not self.enough.is_set():
                raise _Stopped()
            self._finish(entry, self._together())
        except _Stopped:
            self.stage = "error" if self.error else "paused"
        except UserError as e:
            self.error, self.stage = self.error or e, "error"
        except OSError as e:
            self.error, self.stage = UserError("file_error", detail=e.strerror or str(e)), "error"
        except Exception as e:
            self.error, self.stage = UserError("unexpected", detail=f"{type(e).__name__}: {e}"), "error"
        finally:
            self.stop()
            if guard:
                guard.close()
            if self.stage == "finished":
                _clear(self.work)
            core._keep_awake(False)

    def _write_log(self):
        path = os.path.join(self.work, "live.json")
        with open(path + ".new", "w", encoding="utf-8") as f:
            json.dump(self.log, f)
        _move(path + ".new", path)

    def _record(self):
        remote = self.remote
        self.web = _Web(remote.web.visitor)
        remote.web.close()
        remote.web = remote.source.web = self.web
        if self.halt.is_set():
            self.web.close()
        source, plan = remote.source, remote.plan
        tracks = [kinds for kinds, _ in plan.periods[0]]
        while len(self.log["tracks"]) < len(tracks):
            self.log["tracks"].append([])
        self.log["kinds"] = [list(k) for k in tracks]
        last, fresh = [None] * len(tracks), time.time()         # numbers of the segments that were taken last
        maps = {}
        while not self.halt.is_set() and not self.enough.is_set():
            before, new = time.time(), 0
            for i in range(len(tracks)):
                rows = [(p, s) for p, period in enumerate(plan.periods) for k, segments in period if k == tracks[i] for s in segments]
                at = next((p for p, s in rows if s.number == last[i]), None)
                if last[i] is not None and rows and rows[-1][1].number < last[i] - 3:      # the site has begun to count again
                    last[i] = None
                for p, s in rows:
                    if last[i] is not None and s.number <= last[i]:
                        continue
                    if self.halt.is_set():
                        raise _Stopped()
                    cut = bool(self.log["tracks"][i]) and (last[i] is None or p != at or s.number != last[i] + 1)      # another clock, or a gap
                    row = self._keep(s, i, cut, maps)
                    if row:
                        self.log["tracks"][i].append(row)
                        new += 1
                    else:
                        at = -1                                 # what follows does not join it
                    last[i], at = s.number, p if row else -1
            if new:
                fresh = time.time()
                self._write_log()
            if not source.live or time.time() - fresh > self.SILENCE:
                return
            if shutil.disk_usage(self.work).free < self.ROOM + self.base:       # joining needs as much again
                return
            pause = max(1.0, min(max((s.duration for _, segments in plan.periods[-1] for s in segments), default=4) / 2, 6))
            end = before + pause
            while time.time() < end and not self.halt.is_set() and not self.enough.is_set():
                time.sleep(0.1)
            if self.halt.is_set() or self.enough.is_set():
                break
            try:
                plan = source.load(remote.choice, remote.language)
                self.last_fail = None
            except UserError as e:
                self.last_fail = e
                if e.key == "protected":
                    raise

    def _keep(self, s, track, cut, maps):
        """Fetch one segment. Returns its line in the log, or None."""
        name = f"{track}-L{time.time_ns():x}"
        data = self._bytes(s)
        if data is None:
            self.missing += 1
            return None
        map_ = None
        if s.map:
            key = s.map.url, s.map.lo, s.map.hi
            if key not in maps:
                head = self._bytes(s.map)
                if head is None:
                    self.missing += 1
                    return None
                maps[key] = f"m{len(self.log['maps'])}"
                self.log["maps"].append(maps[key])
                with open(os.path.join(self.work, maps[key]), "wb") as f:
                    f.write(head)
            map_ = maps[key]
        with open(os.path.join(self.work, name), "wb") as f:
            f.write(data)
        with self.lock:
            self.base += len(data)
            self.bytes["pc"] += len(data)
            self.useful["pc"] = self.by["pc"] = self.bytes["pc"]
        return {"f": name, "d": s.duration, "cut": cut, "m": map_}

    def _bytes(self, s):
        for attempt in range(4):
            if self.halt.is_set():
                raise _Stopped()
            try:
                c, r, _ = self.web.open(self._address(s), f"{s.lo}-{s.hi}" if s.hi is not None else None)
                if r.status == 200 or r.status == 206:
                    data = r.read()
                    self.web.done(c, not r.will_close)
                    self.cap.take(len(data), self.halt)
                    return _aes_cbc(data, self._key(s), s.key[1]) if s.key else data
                gone = r.status in (404, 410)
                self.web.done(c, False)
                if gone:
                    return None
            except (UserError, OSError, http.client.HTTPException, mp4.Damaged) as e:
                self.last_fail = e if isinstance(e, UserError) else self.last_fail
            self.halt.wait(0.5 * 2 ** attempt)
        return None

    def _together(self):
        self.stage = "checking"
        maps = {m: _Taken(self.work, m, 0) for m in self.log["maps"]}
        tracks = [[(r["cut"], _Taken(self.work, r["f"], r["d"], maps.get(r["m"]))) for r in t] for t in self.log["tracks"]]
        if not any(tracks):
            raise UserError("live_empty")
        kinds = [tuple(k) for k in self.log["kinds"]]
        for _ in range(20):
            if len(tracks) == 1:                    # every new clock is a part of its own
                periods = []
                for cut, s in tracks[0]:
                    if cut or not periods:
                        periods.append([(kinds[0], [])])
                    periods[-1][0][1].append(s)
            else:
                periods = [[(k, [s for _, s in t]) for k, t in zip(kinds, tracks)]]
            try:
                mp4.join(os.path.join(self.work, "video"), periods, lambda seconds: None, len(tracks) > 1)
                return "mp4"
            except mp4.Damaged as e:                # without this one
                if e.segment is None:
                    raise UserError("stream_unsupported")
                tracks = [[(c, s) for c, s in t if s is not e.segment] for t in tracks]
                self.missing += 1
            except mp4.Protected:
                raise UserError("protected")
            except mp4.Unsupported:
                raise UserError("stream_unsupported")
        raise UserError("stream_unsupported")
