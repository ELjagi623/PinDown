"""Playing a video or a sound file while it is being downloaded.

A small web server on 127.0.0.1 hands the file to the player of the system: what is there at once, the rest as soon as it has come. Where
the player reads is told to the download (`Aim`), which then fetches from there on, with all devices. A video from a page (HLS, DASH)
is handed out as a list of its parts.

Only programs of this computer that were given the address reach it: it holds a long random word, and whatever a web page asks for is
refused. Nothing but the one file is given out."""
import ctypes
import hmac
import http.server
import json
import os
import re
import secrets
import select
import shutil
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

from . import core

TYPES = {"mp4": "video/mp4", "m4v": "video/mp4", "mkv": "video/x-matroska", "webm": "video/webm", "mov": "video/quicktime", "avi": "video/x-msvideo",
         "wmv": "video/x-ms-wmv", "flv": "video/x-flv", "ts": "video/mp2t", "m2ts": "video/mp2t", "mpg": "video/mpeg", "mpeg": "video/mpeg", "3gp": "video/3gpp",
         "mp3": "audio/mpeg", "flac": "audio/flac", "wav": "audio/wav", "m4a": "audio/mp4", "aac": "audio/aac", "ogg": "audio/ogg", "opus": "audio/ogg",
         "wma": "audio/x-ms-wma", "ape": "audio/x-ape"}
BLOCK = 256 * 1024
AHEAD = 10                      # seconds of the film that are there before the player is opened
LEAST, MOST = 1024 * 1024, 48 * 1024 * 1024      # ... and never less or more than so many bytes
LINGER = 120                    # seconds after the last request during which a player counts as still there
KEEP = 3600                     # ... and until the parts of a finished video are deleted
UNOPENED = 25                   # seconds until a player that asked for nothing has not understood the address
LONGEST = 60                    # seconds: a video with longer parts is no list that a player could follow


def kind(name):
    return TYPES.get(name.rsplit(".", 1)[-1].lower(), "") if "." in name else ""


def can(name, size):
    """Is this something to play? A small .ts file is a program text."""
    return bool(kind(name)) and size > (1024 * 1024 if name.lower().endswith(".ts") else 0)


class Aim:
    """Where in one file of a download the players read. The download asks `now` for it before it chooses what to fetch next."""

    def __init__(self, file):
        self.file, self.lock = file, threading.Lock()
        self.places = {}                        # who reads -> [place, when it moved last, does it wait?]
        self.last, self.used = 0, 0.0

    def at(self, who, place, waits=False):
        with self.lock:
            self.places[who] = [place, time.time(), waits]
            self.last, self.used = place, time.time()

    def leave(self, who):
        with self.lock:
            self.places.pop(who, None)

    def now(self):
        """The places that are read, or [] when nobody plays it any more: then the download goes on in its usual order."""
        with self.lock:
            now = time.time()
            busy = [p for p, when, waits in self.places.values() if waits or now - when < 10]
            # A film that was paused keeps its connection. Some players open a new one for every few megabytes.
            return list(dict.fromkeys(busy)) or ([self.last] if self.places or now - self.used < LINGER else [])


class Gone(Exception):
    """The download was removed, nobody wants to play it any more, or the player has hung up."""


# ---------------------------------------------------------------- what is played

class Session:
    """One file that is played. It outlives the parts of a download between two pauses, and its end."""

    def __init__(self, player, id, file, name):
        self.player, self.id, self.file, self.name = player, id, file, name
        self.word, self.aim, self.job = secrets.token_urlsafe(24), Aim(file), None
        self.over, self.state, self.asked, self.held = threading.Event(), "preparing", 0.0, None
        self.look()

    # ---- the download behind it

    def look(self):
        """The download as it is now: its job, or None while there is none. Raises Gone."""
        m = self.player.manager
        with m.lock:
            t, run = m._task(self.id), m.jobs.get(self.id)
            if self.over.is_set() or not t:
                raise Gone
            job = run.job if run else None
        if job and job is not self.job and hasattr(job, "aims"):
            if len(getattr(job, "entries", ())) > self.file:
                self.job = job
                job.aims.append(self.aim)
                if hasattr(job, "hold"):
                    job.hold = self.player.hold
        return self.job

    def path(self):
        """The finished file, or None."""
        m = self.player.manager
        with m.lock:
            t = m._task(self.id)
            if t and t["status"] == "finished" and self.file < len(t["paths"]):
                return t["paths"][self.file]
        e = self.job and self.job.entries[self.file]
        return e.target if e and e.finished and self.job.stage == "finished" else None

    @property
    def size(self):
        return self.job.entries[self.file].remote.size if self.job else 0

    def take(self, who, at, most, hung_up=lambda: False):
        """The next bytes from `at` on, at least one. Waits until they have come. Raises Gone."""
        looked, waits, lost = 0.0, False, None
        while True:
            now = time.time()
            if now - looked > 0.25:
                looked = now
                job = self.look()
                self.aim.at(who, at, waits)
                if waits and job:
                    job.steer()
            path = self.path()
            try:
                if path:
                    data = core.peep(path, at, min(most, self.size - at))
                else:
                    there = self.job.there(self.file, at) if self.job else 0
                    data = self.job.read(self.file, at, min(most, there)) if there > 0 else b""
            except OSError:                     # it gets its final name at this moment, or somebody has moved or deleted it
                data, lost = b"", lost or now
                if path and now - lost > 5:
                    raise Gone
            if data:
                self.aim.at(who, at + len(data))
                return data
            waits = True
            if hung_up() or self.over.wait(0.05):
                raise Gone

    # ---- until the player can be opened

    def prepare(self):
        """Waits until a player would find what it looks for first, and some seconds to play."""
        who, size = "ourselves", self.size
        try:
            head = self._part(who, 0, min(65536, size))
            begin, length, late = self._index(who, head) if head[4:8] in (b"ftyp", b"moov", b"free", b"wide", b"mdat", b"skip") else (0, 0, False)
            if not begin and size > 4 * LEAST and self.job.entries[self.file].remote.ranges:
                self._part(who, size - LEAST, LEAST)        # the lists of an .mkv or .avi file lie there
            rate = size / length if length else 0
            need = min(max(rate * AHEAD if rate else size // 100, LEAST), MOST, size - begin)
            if rate and (speed := self.player.speed(self.id)) and speed < rate:
                self.player.say("play_slow")
                need = min(max(3 * need, LEAST), MOST, size - begin)
            at = begin
            while at < begin + need:
                at += len(self.take(who, at, BLOCK))
            self.aim.at(who, begin)             # from here on the film counts, not what we have looked at
        finally:
            self.aim.leave(who)

    def _part(self, who, at, count):
        out = b""
        while len(out) < count:
            out += self.take(who, at + len(out), count - len(out))
        return out

    def _index(self, who, head):
        """Of an MP4 file: (where the pictures begin, seconds or 0, is the list of them at the end?). Fetches that list."""
        at, size, begin, late = 0, self.size, 0, False
        for _ in range(64):
            if at + 8 > size:
                break
            box = head[at:at + 16] if at + 16 <= len(head) else self._part(who, at, min(16, size - at))
            count, name = struct.unpack(">I4s", box[:8])
            count = struct.unpack(">Q", box[8:16])[0] if count == 1 and len(box) == 16 else count or size - at
            if name == b"moov":
                moov, seconds = self._part(who, at, min(count, size - at, 64 * 1024 * 1024)), 0
                m = moov.find(b"mvhd")
                if m > 0:
                    v = moov[m + 4:m + 40]
                    scale, length = struct.unpack(">IQ", v[20:32]) if v[:1] == b"\1" else struct.unpack(">II", v[12:20])
                    seconds = length / scale if scale and length < 1 << 40 else 0
                return begin or at + count, seconds, late
            if name == b"mdat":
                begin, late = at, True
                if not self.job.entries[self.file].remote.ranges:
                    self.player.say("play_late")            # this site only sends the file from its beginning to its end
            if count < 8:
                break
            at += count
        return begin, 0, late

    def address(self):
        return f"{self.word}/{urllib.parse.quote(self.name)}"

    def answer(self, handler, name):
        """A request of the player."""
        if name != self.name or not self.size:
            return handler.no(404)
        span = handler.span(self.size)
        if not span:
            return handler.no(416, {"Content-Range": f"bytes */{self.size}"})
        lo, hi = span
        handler.head(206 if handler.headers.get("Range") else 200, kind(self.name), hi - lo + 1,
                     {"Accept-Ranges": "bytes", **({"Content-Range": f"bytes {lo}-{hi}/{self.size}"} if handler.headers.get("Range") else {})})
        if handler.command == "HEAD":
            return
        who = object()
        try:
            while lo <= hi:
                data = self.take(who, lo, min(BLOCK, hi - lo + 1), handler.hung_up)
                handler.wfile.write(data)
                lo += len(data)
                self.asked = time.time()
        finally:
            self.aim.leave(who)

    def close(self):
        self.over.set()


class StreamSession(Session):
    """A video that consists of many parts. The player gets a list of them, as the site would give it, and then the parts."""

    def __init__(self, *a):
        super().__init__(*a)
        self.name = os.path.splitext(self.name)[0] + ".m3u8"
        self.ends = {}                          # track -> how its parts are called at the end

    def ready(self):
        """Waits until the list of the parts is known, also after a pause."""
        while not ((job := self.look()) and job.ready):
            if self.over.wait(0.1):
                raise Gone
        return job

    @property
    def size(self):
        return 0

    def part(self, who, track, n):
        """One part, complete; None if the site does not have it. `track` "m": the setup of others."""
        waits, looked = False, 0.0
        while True:
            now = time.time()
            if now - looked > 0.25:
                looked, job = now, self.look()
                segment = job and job.piece(track, n)
                if job and job.ready and not segment:
                    return None
                if segment:
                    self.aim.at(who, segment.begin, waits)
            if segment:
                if segment.missing:
                    return None
                if all(p.done for p in segment.parts):
                    try:
                        return b"".join(core.peep(os.path.join(job.work, p.name), 0, p.size) for p in segment.parts)
                    except OSError:
                        pass
            waits = True
            if self.over.wait(0.05):
                raise Gone

    def prepare(self):
        who = "ourselves"
        try:
            job = self.ready()
            for track in range(job.plan.count):
                first, seconds = self.part(who, track, 0) or b"", 0
                map_ = job.piece(track, 0).map
                if map_:
                    self.part(who, "m", map_.n)
                self.ends[track] = "m4s" if map_ or first[4:8] in (b"ftyp", b"styp", b"moof", b"sidx") else "ts" if first[:1] == b"G" else "aac"
            for n in range(max(len(t) for t in job.pieces)):
                here = [t[n] for t in job.pieces if n < len(t)]
                for s in here:
                    self.part(who, s.track, n)
                seconds += here[0].duration
                if seconds >= AHEAD:
                    break
            self.aim.at(who, 0)
        finally:
            self.aim.leave(who)

    def _list(self, track):
        job, out, map_, last = self.job, [], None, None
        pieces = job.pieces[track]
        out += ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{int(max(s.duration for s in pieces)) + 1}", "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
        for s in pieces:
            if s.period != last and last is not None:
                out.append("#EXT-X-DISCONTINUITY")
            if s.map is not map_ and s.map:
                out.append(f'#EXT-X-MAP:URI="m-{s.map.n}.mp4"')
            map_, last = s.map, s.period
            out += [f"#EXTINF:{s.duration:.5f},", f"{track}-{s.n}.{self.ends[track]}"]
        return "\n".join([*out, "#EXT-X-ENDLIST", ""])

    def answer(self, handler, name):
        if name == self.name or re.fullmatch(r"\d\.m3u8", name):
            count = self.ready().plan.count
            if name != self.name or count == 1:
                track = 0 if name == self.name else int(name[0])
                if track >= count:
                    return handler.no(404)
                text = self._list(track)
            else:
                rate = int(self.job.total * 8 / max(self.job.remote.duration, 1)) or 1_000_000
                text = "\n".join(["#EXTM3U", "#EXT-X-VERSION:7", '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="a",DEFAULT=YES,AUTOSELECT=YES,URI="1.m3u8"',
                                  f'#EXT-X-STREAM-INF:BANDWIDTH={rate},AUDIO="a"', "0.m3u8", ""])
            return handler.whole("application/vnd.apple.mpegurl", text.encode())
        m = re.fullmatch(r"(\d|m)-(\d{1,6})\.(ts|m4s|aac|mp4)", name)
        if not m or not self.job:
            return handler.no(404)
        self.asked = time.time()
        who = object()
        try:
            data = self.part(who, m[1] if m[1] == "m" else int(m[1]), int(m[2]))
        finally:
            self.aim.leave(who)
        self.asked = time.time()
        return handler.whole({"ts": "video/mp2t", "aac": "audio/aac"}.get(m[3], "video/mp4"), data) if data is not None else handler.no(404)

    def close(self):
        super().close()
        if self.held:
            from . import stream
            stream._clear(self.held)
            self.player.note()


# ---------------------------------------------------------------- the server

class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version, server_version, sys_version = "HTTP/1.1", "PinDown", ""

    def log_message(self, *a):
        pass

    def no(self, code, more=None):
        self.head(code, "", 0, more)

    def head(self, code, type_, length, more=None):
        self.send_response(code)
        for k, v in {**({"Content-Type": type_} if type_ else {}), "Content-Length": str(length), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Cross-Origin-Resource-Policy": "same-origin", "Referrer-Policy": "no-referrer", **(more or {})}.items():
            self.send_header(k, v)
        self.end_headers()

    def whole(self, type_, data):
        lo, hi = self.span(len(data)) or (0, len(data) - 1)
        part = self.headers.get("Range") and data
        self.head(206 if part else 200, type_, hi - lo + 1, {"Accept-Ranges": "bytes", **({"Content-Range": f"bytes {lo}-{hi}/{len(data)}"} if part else {})})
        if self.command != "HEAD":
            self.wfile.write(data[lo:hi + 1])

    def span(self, size):
        """(first, last) byte that is asked for, or None if there is no such thing."""
        m = re.fullmatch(r"\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*(,.*)?", self.headers.get("Range") or "bytes=0-")
        if not m or not (m[1] or m[2]):
            return 0, size - 1
        lo, hi = (int(m[1]), min(int(m[2] or size - 1), size - 1)) if m[1] else (max(size - int(m[2]), 0), size - 1)
        return (lo, hi) if lo <= hi else None

    def hung_up(self):
        """Has the player closed this connection while we wait?"""
        try:
            return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True

    def do_GET(self):
        h = self.headers
        # The Host check stops pages that let their own name point to this computer. Browsers say of every request who makes it.
        if h.get("Host") != f"127.0.0.1:{self.server.server_port}" or h.get("Origin") or h.get("Sec-Fetch-Site", "none") not in ("none", "same-origin"):
            return self.no(403)
        word, _, name = urllib.parse.urlsplit(self.path).path.lstrip("/").partition("/")
        session = next((s for s in list(self.server.player.sessions) if hmac.compare_digest(s.word.encode(), word.encode())), None)
        if not session:
            return self.no(404)
        session.asked = time.time()
        try:
            session.answer(self, urllib.parse.unquote(name))
        except (Gone, OSError):                 # what was promised cannot be sent any more
            self.close_connection = True

    do_HEAD = do_GET


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads, allow_reuse_address, request_queue_size = True, False, 64

    def server_bind(self):                      # the usual one asks the network for this computer's name, which takes long on a Mac
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, *a):
        pass


# ---------------------------------------------------------------- all together

class Player:
    """What is played at the moment. `say(key, values)` tells the user something; `open_(address, name)` starts the program."""

    def __init__(self, manager, open_=None, say=None):
        self.manager, self.open, self.tell = manager, open_ or start, say or (lambda key, values: None)
        self.sessions, self.server, self.lock = [], None, threading.Lock()
        self.notes = os.path.join(core.HOME, "play.json")
        self._tidy()

    def say(self, key, **values):
        self.tell(key, values)

    def speed(self, id):
        run = self.manager.jobs.get(id)
        return sum(run.speed[:2]) if run else 0

    def play(self, id, file=0):
        """Open this file of a running download in a player, as soon as enough of it is there."""
        with self.lock:
            session = next((s for s in self.sessions if (s.id, s.file) == (id, file)), None)
            if session and session.state == "preparing":
                return
            if not session:
                run = self.manager.jobs.get(id)
                name = next((n for f, n in run.playable() if f == file), None) if run else None
                if not name:
                    raise core.UserError("play_gone")
                session = (StreamSession if hasattr(run.job, "plan_ready") else Session)(self, id, file, os.path.basename(name))
                self.sessions.append(session)
            if not self.server:
                self.server = _Server(("127.0.0.1", 0), _Handler)
                self.server.player = self
                threading.Thread(target=self.server.serve_forever, daemon=True).start()
                threading.Thread(target=self._watch, args=(self.server,), daemon=True).start()
            session.state = "preparing"
        threading.Thread(target=self._begin, args=(session,), daemon=True).start()

    def _begin(self, session):
        try:
            session.prepare()
            session.state, session.asked, began = "open", 0.0, time.time()
            self.open(f"http://127.0.0.1:{self.server.server_port}/{session.address()}", session.name)
        except Gone:
            return self.end(session)
        except core.UserError as e:
            self.say(e.key, **e.values)
            return self.end(session)
        except Exception as e:                  # an unusual file: a player may know better, but we do not
            self.say("unexpected", detail=type(e).__name__)
            return self.end(session)
        while not session.asked and not session.over.wait(0.2):
            if time.time() - began > UNOPENED:
                return self.say("play_unopened")

    def end(self, session):
        with self.lock:
            if session in self.sessions:
                self.sessions.remove(session)
        session.close()

    def stop(self, id):
        """The user does not want to wait for the player any more."""
        for s in [s for s in self.sessions if s.id == id and s.state == "preparing"]:
            self.end(s)

    def state(self, id):
        return "preparing" if any(s.id == id and s.state == "preparing" for s in self.sessions) else ""

    def _watch(self, server):
        """Keeps the devices near the player, before it has to wait. Ends what belongs to a download that is gone, and what was
        finished long ago. Without any, the server goes as well."""
        while True:
            time.sleep(1)
            m = self.manager
            for s in list(self.sessions):
                if s.job and not s.over.is_set():
                    s.job.steer()
            with m.lock:
                there = {t["id"]: t["status"] for t in m.tasks} | {id: "removed" for id in m.removed}
            for s in list(self.sessions):
                if s.id not in there or there[s.id] == "finished" and s.state == "open" and time.time() - max(s.asked, s.aim.used) > KEEP:
                    self.end(s)
            with self.lock:
                if not self.sessions or m.over.is_set():
                    self.server = None if self.server is server else self.server
                    break
        server.shutdown()
        server.server_close()

    def close(self):
        for s in list(self.sessions):
            self.end(s)

    # ---- the parts of finished videos that somebody still watches

    def hold(self, job):
        """A video is complete while it is played from its parts. Returns the folder they are kept in, or None: they may go."""
        mine = [s for s in self.sessions if s.job is job and not s.over.is_set()]
        if not mine:
            return None
        place = job.entries[0].target + ".playing"
        for _ in range(40):                     # one of them may be read at this moment
            try:
                os.rename(job.work, place)
                break
            except OSError:
                time.sleep(0.05)
        else:
            return None
        job.work = place
        for s in mine:
            s.held = place
        self.note()
        return place

    def note(self):
        """Remember what is kept, in case that PinDown does not come to its end."""
        try:
            held = sorted({s.held for s in self.sessions if s.held})
            if held:
                os.makedirs(core.HOME, exist_ok=True)
                with open(self.notes, "w", encoding="utf-8") as f:
                    json.dump(held, f)
            else:
                core._remove(self.notes)
        except OSError:
            pass

    def _tidy(self):
        try:
            with open(self.notes, encoding="utf-8") as f:
                left = [p for p in json.load(f) if isinstance(p, str) and p.endswith(".playing")]
            from . import stream
            for p in left:
                stream._clear(p)
            core._remove(self.notes)
        except (OSError, ValueError, TypeError, ImportError):
            pass


# ---------------------------------------------------------------- the program

_KNOWN = ("vlc.exe", "PotPlayerMini64.exe", "PotPlayerMini.exe", "mpv.exe", "mpc-hc64.exe", "mpc-hc.exe", "mpc-be64.exe", "mpc-be.exe")
_BROWSERS = re.compile(r"(chrome|msedge|firefox|quark|brave|opera|vivaldi|iexplore|360\w*|qqbrowser|sogouexplorer|chromium|launcher)\.exe$", re.I)
_IN_BROWSERS = ("mp4", "m4v", "webm", "mp3", "m4a", "ogg", "opus", "wav", "flac", "aac")
_NO_PLAYER = re.compile(r"(openwith|rundll32|explorer|dllhost|applicationframehost|launchwinapp)\.exe$", re.I)


def _usual(ending):
    """The program that opens files of this type, or "". The players that come with Windows as apps have none."""
    out, room = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    found = "" if ctypes.windll.shlwapi.AssocQueryStringW(0, 2, "." + ending, None, out, ctypes.byref(room)) else out.value
    return found if found and os.path.isfile(found) and not _NO_PLAYER.search(found) and "\\windowsapps\\" not in found.lower() else ""


def _installed(name):
    import winreg
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, "Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + name) as k:
                path = os.path.expandvars(winreg.QueryValueEx(k, None)[0]).strip('"')
                if os.path.isfile(path):
                    return path
        except OSError:
            pass
    return shutil.which(name) or ""


def program(ending, usual=None, installed=None):
    """What plays an address. The usual program of the user comes first, if it can: the apps of Windows only take files, and a browser
    plays few types."""
    usual, installed = (usual or _usual)(ending), installed or _installed
    if usual and not _BROWSERS.search(usual):
        return usual
    if known := next(filter(None, map(installed, _KNOWN)), ""):
        return known
    return usual if usual and ending in _IN_BROWSERS else installed("wmplayer.exe")


def start(address, name):
    """Open the address in the player of this computer. Raises UserError."""
    ending = name.rsplit(".", 1)[-1].lower()
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI_", "_MEIPASS"))}       # it lives longer than PinDown
    if core.WINDOWS:
        found = program("mp4" if ending == "m3u8" else ending)
        order = [found, address] if found else None
    elif sys.platform == "darwin":
        app = next((a for a in ("IINA", "VLC", "mpv") if os.path.isdir(f"/Applications/{a}.app")), None)
        order = ["open", "-a", app, address] if app else ["open", address] if ending in (*_IN_BROWSERS, "mov", "m3u8") else None     # Safari plays those
    else:
        order = next(([p, address] for p in ("mpv", "vlc") if shutil.which(p)), ["xdg-open", address])
    if not order:
        raise core.UserError("play_none")
    try:
        subprocess.Popen(order, env=clean, close_fds=True)
    except OSError:
        raise core.UserError("play_none")
