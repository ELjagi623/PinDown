"""Subtitles of videos that come as a list of parts: reads WebVTT and TTML, plain or inside MP4, and writes SRT files next to the video,
where players look for them. All of it comes from strangers: sizes and counts are limited, and nothing here may stop the video itself."""
import base64
import binascii
import bisect
import hashlib
import html
import http.client
import os
import re
import struct
import threading
import time
import types
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from collections import deque

from . import after, core, mp4, stream
from .core import UserError

ALL = "*"                               # the choice of every language
WORKERS = 4
PATIENCE = 30                           # seconds without anything new, once the video is complete
MOST_OFFERS, MOST_PARTS, MOST_MARKS = 100, 20_000, 1000
LARGEST, LARGEST_XML = 32 << 20, 5 << 20        # bytes of one part; of one TTML document
MOST_TEXT, MOST_CUES, LONGEST = 128 << 20, 100_000, 4000        # bytes and lines of one language; letters of one line
WRAP = mp4.WRAP / mp4.TICKS             # seconds until the clock of MPEG-TS starts again


# ---------------------------------------------------------------- what a video offers

def _suffix(language, name):
    """What stands for a language in the name of a file, made of harmless letters only."""
    language = str(language or "").strip().replace("_", "-")
    if len(language) <= 24 and re.fullmatch(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*", language):
        return language
    return re.sub(r"[\W_]+", "-", str(name or "")[:100]).strip("-")[:24].strip("-") or "und"


def offers(items):
    """`items`: (language, name, forced, where it lies). The same one at several places, such as for every quality, is offered once.
    Returns [{"key", "label", "forced", "at"}]; the key also ends the name of the file."""
    found, keys = {}, set()
    for language, name, forced, at in items:
        same = str(language or ""), str(name or ""), bool(forced)
        if same not in found:
            if len(found) == MOST_OFFERS:
                continue
            first = _suffix(language, name)
            key, n = first + (".forced" if forced else ""), 1
            while key.casefold() in keys:
                n += 1
                key = f"{first}.{n}" + (".forced" if forced else "")
            keys.add(key.casefold())
            found[same] = {"key": key, "label": re.sub(r"\s+", " ", str(name or "")).strip()[:60], "forced": bool(forced), "at": []}
        found[same]["at"].append(at)
    return list(found.values())


def chosen(remote):
    """The keys of what the user wants of this video."""
    if not remote.subtitle or remote.live or remote.choice.only_sound or remote.choice.alone:
        return []
    return [o["key"] for o in remote.source.subtitles] if remote.subtitle == ALL else [remote.subtitle]


def wanted(link):
    """The choice that the link of a video remembers, or None."""
    return stream.facts_of(link)[1].get("subtitles")


def of_dash(set_, representation, locked):
    """(language, name, forced) of a set of a DASH list if it has subtitles that can be read, else None."""
    get = lambda name: (representation.get(name) or set_.get(name) or "").lower()
    mime, codecs = get("mimeType").split(";")[0].strip(), get("codecs")
    good = mime in ("text/vtt", "application/ttml+xml", "application/x-subrip") or mime == "application/mp4" and codecs[:4] in ("wvtt", "stpp")
    if locked or not good or "im1i" in codecs or "im2i" in codecs:         # these are pictures
        return None
    tag = lambda e: e.tag.rpartition("}")[2]
    roles = [(e.get("value") or "").lower().replace("_", "-") for e in set_ if tag(e) == "Role"]
    label = next((e.text for e in set_ if tag(e) == "Label" and e.text), "")
    return set_.get("lang") or "", label, "forced-subtitle" in roles


# ---------------------------------------------------------------- reading

def _time(text):
    """"01:02:03.456" in seconds."""
    whole, _, rest = text.replace(",", ".").partition(".")
    out = 0
    for part in whole.split(":"):
        out = out * 60 + int(part)
    return out + (float("0." + rest) if rest else 0)


_STAMP = r"((?:\d{1,6}:)?\d{1,2}:\d{1,2}(?:[.,]\d{1,9})?)"
_CUE = re.compile(r"\s*" + _STAMP + r"\s*-->\s*" + _STAMP)
_CONTROLS = re.compile(r"[\x00-\x09\x0b-\x1f\x7f\ufeff\ufffe\uffff\ud800-\udfff]")


def _words(pieces):
    """The text of an SRT line from [(text, is it italic?)]: no empty lines, which would end it there."""
    lines = [[]]
    for text, italic in pieces:
        for i, part in enumerate(_CONTROLS.sub(" ", text.replace("\r", "")).replace("-->", "->").split("\n")):
            if i:
                lines.append([])
            if part:
                lines[-1].append((part, italic))
    out = []
    for line in lines:
        made, now = "", False
        for part, italic in line:
            if italic != now and part.strip():
                made, now = made + ("<i>" if italic else "</i>"), italic
            made += part
        made = re.sub(r"[ \u3000]+</i>$", "</i>", re.sub(r" {2,}", " ", made + ("</i>" if now else "")).strip())
        if made and re.sub(r"</?i>", "", made).strip():
            out.append(made)
    return "\n".join(out)[:LONGEST]


def _plain(text):
    """What a WebVTT or SRT cue says. Voices, colours, karaoke times and readings above the letters fall away."""
    pieces, italic, above = [], 0, False
    for i, part in enumerate(re.split(r"<([^<>]*)>", text[:LONGEST * 4])):
        if not i % 2:
            if not above:
                pieces.append((html.unescape(part), italic > 0))
            continue
        name = re.match(r"/?[a-zA-Z]*", part)[0].lower()
        if name in ("i", "/i"):
            italic = max(italic + (1 if name == "i" else -1), 0)
        elif name in ("rt", "/rt", "/ruby"):
            above = name == "rt"
    return _words(pieces)


def _decode(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def read_vtt(text):
    """(seconds that its clock is ahead of the times in it, or None if it does not say; [(begin, end, text)])."""
    head = text[:text.find("-->")][:4000] if "-->" in text else text[:4000]
    if not head.lstrip().startswith("WEBVTT") and "-->" not in text and text.strip():
        raise mp4.Damaged()
    ahead, cues, now = None, [], None
    m = re.search(r"^X-TIMESTAMP-MAP=(.*)$", head, re.M)
    if m:
        local, ticks = re.search(r"LOCAL:\s*" + _STAMP, m[1]), re.search(r"MPEGTS:\s*(\d{1,20})", m[1])
        if ticks:
            ahead = int(ticks[1]) % mp4.WRAP / mp4.TICKS - (_time(local[1]) if local else 0)
    for line in text.splitlines():
        if "-->" in line and (m := _CUE.match(line)):
            now = _time(m[1]), _time(m[2]), []
            cues.append(now)
            if len(cues) > MOST_CUES:
                raise mp4.Damaged()
        elif not line.strip():
            now = None
        elif now and len(now[2]) < 50:
            now[2].append(line)
    return ahead, [(a, b, _plain("\n".join(lines))) for a, b, lines in cues]


_XML = "{http://www.w3.org/XML/1998/namespace}"


def read_ttml(text):
    """[(begin, end or None, text)] of a TTML document."""
    # Without its own definitions of names a document can neither grow in memory nor ask for other files.
    if len(text) > LARGEST_XML or "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise mp4.Damaged()
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError) as e:
        raise mp4.Damaged() from e
    local = lambda name: name.rpartition("}")[2] if isinstance(name, str) else ""
    facts = lambda e: {local(k) if not k.startswith(_XML) else "xml:" + k[len(_XML):]: v for k, v in e.attrib.items()}
    whole = facts(root)
    if local(root.tag) != "tt":
        raise mp4.Damaged()

    def number(value, other):
        try:
            return max(float(value), 0) or other
        except (TypeError, ValueError):
            return other
    frames = number(whole.get("frameRate"), 30.0)
    up, _, down = (whole.get("frameRateMultiplier") or "").replace(":", " ").partition(" ")
    ticks = number(whole.get("tickRate"), frames * number(whole.get("subFrameRate"), 1.0) if "frameRate" in whole else 1.0)
    frames *= number(up, 1.0) / number(down, 1.0)

    def when(value):
        value = (value or "").strip()
        if m := re.fullmatch(r"(\d{1,6}):(\d{1,2}):(\d{1,2})(?:(\.\d{1,12})|:(\d{1,6})(?:\.\d{1,6})?)?", value):
            return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) + float(m[4] or 0) + int(m[5] or 0) / frames
        if m := re.fullmatch(r"(\d{1,15}(?:\.\d{1,12})?)(h|ms|m|s|f|t)", value):
            return float(m[1]) * {"h": 3600, "m": 60, "s": 1, "ms": 0.001, "f": 1 / frames, "t": 1 / ticks}[m[2]]
        return None

    styles = {f["xml:id"]: f for e in root.iter() if local(e.tag) == "style" and "xml:id" in (f := facts(e))}

    def leans(f, before):
        for style in (f, *(styles[s] for s in reversed((f.get("style") or "").split()[:20]) if s in styles)):
            if "fontStyle" in style:
                return style["fontStyle"] in ("italic", "oblique")
        return before
    out = []

    def walk(e, begin, end, italic, keep, pieces, depth):
        """`pieces`: what the paragraph says so far, [(begin, end, text, italic)]; None outside of one."""
        if depth > 50:
            raise mp4.Damaged()
        f, kind = facts(e), local(e.tag)
        if f.get("ruby") in ("text", "textContainer", "delimiter"):         # how to read it, written above
            return
        a, b, d = when(f.get("begin")), when(f.get("end")), when(f.get("dur"))
        first = begin + (a or 0)
        last = begin + b if b is not None else first + d if d is not None else None
        last = end if last is None else last if end is None else min(last, end)
        italic, keep = leans(f, italic), f.get("xml:space", "preserve" if keep else "") == "preserve"
        said = lambda text: text if keep else re.sub(r"\s+", " ", text)
        mine = [] if kind == "p" else pieces
        if mine is not None and e.text:
            mine.append((first, last, said(e.text), italic))
        for c in e:
            name = local(c.tag)
            if name == "br" and mine is not None:
                mine.append((first, last, "\n", italic))
            elif name in ("body", "div", "p", "span"):
                walk(c, first, last, italic, keep, mine, depth + 1)
            if mine is not None and c.tail:
                mine.append((first, last, said(c.tail), italic))
        if kind == "p":
            times = {}                      # parts of a paragraph may have times of their own
            for a, b, text, slanted in mine:
                times.setdefault((a, b), []).append((text, slanted))
            out.extend((a, b, words) for (a, b), said_ in times.items() if (words := _words(said_)))
            if len(out) > MOST_CUES:
                raise mp4.Damaged()
    for body in root:
        if local(body.tag) == "body":
            walk(body, 0.0, None, False, whole.get("xml:space") == "preserve", None, 0)
    return out


class _Boxes(mp4.Mp4Reader):
    """The samples of a subtitle track in fragmented MP4."""

    def __init__(self):
        super().__init__(("text",), None, False)

    def _moov(self, d):
        self.tracks, defaults = {}, {}
        for name, a, b in mp4.boxes(d):
            if name == b"mvex":
                for n, i, _ in mp4.boxes(d, a, b):
                    if n == b"trex":
                        track, _, length, size, flags = struct.unpack_from(">5I", d, i + 4)
                        defaults[track] = (length, size, flags)
        for name, a, b in mp4.boxes(d):
            if name != b"trak":
                continue
            i, setup, head = (mp4.find(d, p, a, b) for p in ("mdia/mdhd", "mdia/minf/stbl/stsd", "tkhd"))
            if not (i and setup and head) or d[setup[0] + 12:setup[0] + 16] not in (b"wvtt", b"stpp"):
                continue
            scale = struct.unpack_from(">I", d, i[0] + (20 if d[i[0]] else 12))[0]
            number = struct.unpack_from(">I", d, head[0] + (20 if d[head[0]] else 12))[0]
            if not scale:
                raise mp4.Damaged()
            config = types.SimpleNamespace(kind="text", codec=d[setup[0] + 12:setup[0] + 16], scale=scale, sets=())
            self.tracks[number] = [config, defaults.get(number, (0, 0, 0)), self._shift(d, a, b), None]
            return
        raise mp4.Damaged()

    def _moof(self, d, place, source, ends):
        for name, a, b in mp4.boxes(d):         # a number in the list costs nothing, the samples it promises do
            for n, i, _ in mp4.boxes(d, a, b) if name == b"traf" else ():
                if n == b"trun" and struct.unpack_from(">I", d, i + 4)[0] > MOST_CUES:
                    raise mp4.Damaged()
        return super()._moof(d, place, source, ends)


def _read_mp4(source):
    out, size = [], 0
    for config, samples in _Boxes().read(source):
        for begin, _, length, _, count, _, place in samples:
            size += count
            if size > LARGEST or len(out) > MOST_CUES:
                raise mp4.Damaged()
            data, a, b = source.read(place, count), begin / config.scale, (begin + length) / config.scale
            if config.codec == b"wvtt":
                for name, i, end in mp4.boxes(data):
                    payload = mp4.find(data, "payl", i, end) if name == b"vttc" else None
                    if payload:
                        out.append((a, b, _plain(_decode(data[payload[0]:payload[1]]))))
            elif data.strip():
                cues = [(x, b if y is None else y, text) for x, y, text in read_ttml(_decode(data))]
                # Its times count like those of the track. Some sites let them begin at zero in every part instead.
                if cues and a > 0 and max(y for _, y, _ in cues) <= min(a, b - a + 1):
                    cues = [(x + a, y + a, text) for x, y, text in cues]
                out += cues
    return out


def read(path):
    """One part as the site has it: (how far its clock is ahead, or None; [(begin, end, text)]). Raises mp4.Damaged."""
    source = mp4.Source([path])
    try:
        head = source.read(0, 16)
        if head[4:8] in (b"ftyp", b"styp", b"moof", b"moov", b"sidx", b"emsg", b"prft", b"free", b"skip"):
            return None, _read_mp4(source)
        text = _decode(source.read(0, LARGEST))
        if text.lstrip()[:1] != "<":
            return read_vtt(text)
        cues = sorted(read_ttml(text), key=lambda c: c[0])
        nexts = [c[0] for c in cues[1:]] + [float("inf")]
        return None, [(a, min(a + 10, max(n, a + 1)) if b is None else b, text) for (a, b, text), n in zip(cues, nexts)]
    except (struct.error, IndexError, ValueError, OverflowError, RecursionError) as e:
        raise mp4.Damaged() from e
    finally:
        source.close()


# ---------------------------------------------------------------- times
#
# mp4.join() notes where the clock of the pictures begins or jumps: (seconds in the list, time of the site, what is added to it, time in
# the file). A time of None: what comes there in the list was left out of the file.

def ts_marks(plan):
    """The same for MPEG-TS that was kept as it is: every new clock goes on where the last one ended."""
    out, at = [], 0.0
    for period in plan.periods:
        segments = period[0][1]
        source = segments[0].open()
        try:
            first = _first_picture(source.read(0, 1 << 20)) if source else None
        finally:
            if source:
                source.close()
        out.append((at, first, 0 if first is None else at - first, at))
        at += sum(s.duration for s in segments)
    return out


def _first_picture(data):
    start = next((i for i in range(min(len(data), 8192) - 376) if data[i] == data[i + 188] == data[i + 376] == 0x47), len(data))
    for at in range(start, len(data) - 187, 188):
        p = data[at:at + 188]
        i = 4 + (1 + p[4] if p[3] & 0x20 else 0)
        if p[1] & 0x40 and i < 174 and p[i:i + 3] == b"\0\0\1" and p[i + 3] & 0xF0 == 0xE0 and p[i + 7] & 0x80:
            b = p[i + 9:i + 14]
            return ((b[0] >> 1 & 7) << 30 | b[1] << 22 | b[2] >> 1 << 15 | b[3] << 7 | b[4] >> 1) / mp4.TICKS
    return None


class _Clock:
    """From the times of the site to those of the file."""

    def __init__(self, marks):
        self.marks = [tuple(m) for m in marks]
        self.places, self.ends, end = [m[0] for m in self.marks], [], float("inf")
        for m in reversed(self.marks):
            self.ends.append(end)
            end = m[3] if m[1] is not None else end
        self.ends.reverse()
        self.real = [i for i, m in enumerate(self.marks) if m[1] is not None]

    def _cut(self, i, begin, end):
        begin, end = max(begin, self.marks[i][3], 0.0), min(end, self.ends[i])
        return (begin, end) if end - begin > 0.01 else None

    def _here(self, at):
        return max(bisect.bisect_right(self.places, at + 0.001) - 1, 0)

    def near(self, begin, end, lo, hi, wraps):
        """`lo`, `hi`: where in the list it was found. Several parts of a video may have the same times: the nearest one is meant."""
        middle, best = (lo + hi) / 2, None
        here = self._here(middle)
        if self.marks[here][1] is None:
            return None                         # an advert that is not in the file
        first, last = max(self._here(lo) - 1, here - 25, 0), min(self._here(hi) + 2, here + 25, len(self.marks))
        for i in range(first, last):
            at, site, shift, _ = self.marks[i]
            if site is None:
                continue
            a = begin + (round((site + middle - at - begin) / WRAP) * WRAP if wraps else 0)
            found, place = self._cut(i, a + shift, a + end - begin + shift), at + a - site
            far = max(lo - place, place - hi, 0)
            if found and (best is None or far < best[0]):
                best = far, found
        return best and best[1]

    def along(self, begin, end):
        """For times that count from the start of the whole video, as the list has it."""
        i = self._here(begin)
        at, site, _, out = self.marks[i]
        return self._cut(i, out + begin - at, out + end - at) if site is not None else None


def fit(chunks, marks, apart=False):
    """The lines of one language with their times in the file, in order and each only once. `chunks`: (lo, hi, how far the clock is ahead or
    None, seconds to take off, cues) for every part; `apart`: every period of the video has parts of its own (DASH)."""
    clock = _Clock(marks)
    if not clock.real:
        return []
    said = any(c[2] is not None for c in chunks)
    many = [(lo, hi, ahead, a - shift + (ahead or 0), b - shift + (ahead or 0), text) for lo, hi, ahead, shift, cues in chunks
            for a, b, text in cues if text and b > a]
    if len(many) > MOST_CUES:
        raise mp4.Damaged()
    whole = not apart and len(chunks) == 1 and len(clock.real) > 1              # one file for a video that has several clocks
    if whole and said:
        at, site = clock.marks[clock.real[0]][:2]
        back = at - site
        turn = round((site - chunks[0][2]) / WRAP) * WRAP
        rows = [(clock.along(a + turn + back, b + turn + back), text) for _, _, _, a, b, text in many]
    else:
        rows = [(None if whole else clock.near(a, b, lo, hi, ahead is not None), text) for lo, hi, ahead, a, b, text in many]
        if not said and 2 * sum(r is not None for r, _ in rows) < len(many):
            # Without a word about the clock its zero is meant. If hardly anything is left then, it is the start of the video.
            other = [(clock.along(a + (lo if apart else 0), b + (lo if apart else 0)), text) for lo, _, _, a, b, text in many]
            rows = other if sum(r is not None for r, _ in other) > sum(r is not None for r, _ in rows) else rows
    out, last = [], {}
    for (a, b), text in sorted(((r, text) for r, text in rows if r), key=lambda r: r[0][0]):
        old = last.get(text)
        if old and a <= old[1] + 0.002:         # parts that follow each other repeat what is shown in both
            old[1] = max(old[1], b)
        else:
            last[text] = [a, b, text]
            out.append(last[text])
    return out


def srt(cues):
    def stamp(t):
        t = round(t * 1000)
        return f"{t // 3_600_000:02d}:{t // 60_000 % 60:02d}:{t // 1000 % 60:02d},{t % 1000:03d}"
    return "".join(f"{n}\n{stamp(a)} --> {stamp(b)}\n{text}\n\n" for n, (a, b, text) in enumerate(cues, 1))


# ---------------------------------------------------------------- fetching them, while the video comes

class _Language:
    def __init__(self, key):
        self.key, self.rows, self.apart = key, [], False        # rows: (lo, hi, segment, name of the file)
        self.failed, self.lost, self.size = False, 0, 0


class _Item:
    """`segment` None: the list of a language."""

    def __init__(self, language, n=None):
        self.language, self.n, self.fails, self.after = language, n, 0, 0.0


class Beside:
    """The subtitles of one StreamDownload. `keep`: {key: path} of those that are there from before. What goes wrong here is only noted
    in `unsaved` ("", "partly", "failed")."""

    def __init__(self, job, keep=None):
        self.job, self.keep = job, {k: p for k, p in (keep or {}).items() if os.path.exists(p)}
        self.keys = [*dict.fromkeys([*chosen(job.remote), *self.keep])]
        self.endings = [f".{k}.srt" for k in self.keys if k not in self.keep]       # of the files that will be written
        self.languages = [_Language(k) for k in self.keys if k not in self.keep]
        self.lock, self.queue, self.left = threading.Lock(), deque(), 0
        self.good, self.unsaved, self.inherit, self.keys_, self.heads = time.time(), "", False, {}, {}

    def start(self):
        with self.lock:
            self.queue.extend(_Item(x) for x in self.languages)
            self.left = len(self.queue)
        for _ in range(min(WORKERS, max(self.left, 1) * 2)):
            t = threading.Thread(target=self._work, daemon=True)
            t.job = self.job                            # it waits for its threads at the end
            t.start()

    def wait(self):
        """Until all are here, or nothing more comes. Raises when the download was stopped."""
        began = time.time()
        while self.left and not self.job.halt.wait(0.1):
            if time.time() - max(self.good, began) > PATIENCE:
                self._give_up()
        if self.job.halt.is_set():
            raise stream._Stopped()

    def _give_up(self, language=None):
        """Do without what is still to come, of one language or of all. `write` notices what is missing."""
        with self.lock:
            rest = deque(i for i in self.queue if language and i.language is not language)
            self.left = max(self.left - len(self.queue) + len(rest), 0) if language else 0
            self.queue = rest

    def _work(self):
        job = self.job
        while self.left and not job.halt.is_set():
            now = time.time()
            with self.lock:
                item = self.queue.popleft() if self.queue else None
                if item and item.after > now:
                    self.queue.append(item)
                    item = None
            if not item or job.rest_until > now:        # the site wants fewer questions: the video goes first
                if item:
                    with self.lock:
                        self.queue.appendleft(item)
                job.halt.wait(0.1)
                continue
            why = None
            try:
                self._list(item.language) if item.n is None else self._part(item.language, item.n)
            except stream._Stopped:
                return
            except Exception as e:                      # whatever a stranger has thought of: the video goes on
                why = e
            with self.lock:
                if not why:
                    self.good, self.left = time.time(), max(self.left - 1, 0)
                    continue
            if not job.halt.is_set():
                self._trouble(item, why)

    def _trouble(self, item, why):
        code = why.code if isinstance(why, stream._Refused) else 0
        key = getattr(why, "key", "")
        lost = isinstance(why, (OSError, http.client.HTTPException)) or key == "no_connection"
        item.fails += 1
        if code in (401, 403, 404, 410) or key in ("denied", "not_found"):
            if urllib.parse.urlsplit(self.job.remote.source.url).query:
                self.inherit = True                     # perhaps it wants the ticket of the list
            if item.fails >= 2 and item.n is not None:
                self._renew(item.language)
        most = 1 if key in ("protected", "stream_unsupported") else 2 if isinstance(why, mp4.Damaged) else 4
        if item.fails < most or lost and (self.job.left or self.job.offline or time.time() - self.good < PATIENCE):
            item.after = time.time() + min(0.3 * 2 ** item.fails, 5)
            with self.lock:
                if self.left:
                    self.queue.append(item)
            return
        x = item.language
        with self.lock:
            self.left = max(self.left - 1, 0)
            x.lost += 1
            x.failed = x.failed or item.n is None
        if x.lost > max(5, len(x.rows) // 10):          # hardly worth asking for the rest
            self._give_up(x)

    # ---- the lists

    def _load(self, x):
        source, plan = self.job.remote.source, self.job.plan or self.job.remote.plan
        periods, apart = source.text_plan(x.key, self.job.remote.choice)
        if sum(map(len, periods)) > MOST_PARTS:
            raise UserError("stream_unsupported")
        starts, at = [], 0.0
        for p in plan.periods:
            length = max(sum(s.duration for s in segments) for _, segments in p)
            starts.append((at, at + length))
            at += length
        same, at, rows = len(periods) == len(starts), 0.0, []
        for i, segments in enumerate(periods):
            at = starts[i][0] if same else at
            for s in segments:
                rows.append((*(starts[i] if apart and same else (at, at + s.duration)), s))
                at += s.duration
        x.apart = apart
        # The addresses may change from one visit to the next, their number and order do not.
        word = hashlib.sha256(f"{x.key}\n{len(rows)}\n{sum(r[2].duration for r in rows):.0f}".encode()).hexdigest()[:12]
        return [(*r, f"s-{word}-{n:05d}") for n, r in enumerate(rows)]

    def _list(self, x):
        rows = self._load(x)
        if not rows:
            raise UserError("stream_unsupported")
        with self.lock:
            x.rows = rows
            if self.left:                               # else it was given up meanwhile
                self.queue.extend(_Item(x, n) for n in range(len(rows)))
                self.left += len(rows)

    def _renew(self, x):
        """Addresses often work only for some minutes."""
        self.job._renew()
        try:
            rows = self._load(x)
        except UserError:
            return
        with self.lock:
            if [r[3] for r in rows] == [r[3] for r in x.rows]:
                x.rows = rows

    # ---- the parts

    def _part(self, x, n):
        *_, s, name = x.rows[n]
        path = os.path.join(self.job.work, name)
        if os.path.exists(path):                        # from before a pause
            return
        head = b""
        if s.map:
            place = s.map.url, s.map.lo, s.map.hi
            if place not in self.heads:
                self.heads[place] = self._fetch(s.map)
            head = self.heads[place]
        data = head + self._fetch(s)
        with self.lock:
            x.size += len(data)
            if x.size > MOST_TEXT:
                raise UserError("stream_unsupported")
        with open(f"{path}.{threading.get_ident()}", "wb") as f:
            f.write(data)
        stream._move(f.name, path)

    def _fetch(self, s):
        job = self.job
        c, r, _ = job.web.open(job._address(s, self.inherit), f"{s.lo}-{'' if s.hi is None else s.hi}" if s.lo or s.hi is not None else None)
        good = False
        try:
            if r.status not in (200, 206):
                good = job.web._drain(r)
                raise stream._Refused(r.status)
            skip = s.lo if r.status == 200 else 0       # the site ignores the range
            want = (s.hi + 1 if skip or r.status == 200 else s.hi - s.lo + 1) if s.hi is not None else None
            length, data = r.length, bytearray()
            if skip > LARGEST:
                raise UserError("stream_unsupported")
            while want is None or len(data) < want:
                part = r.read(min(65536, job.cap.room(65536), want - len(data) if want is not None else 65536))
                if not part:
                    break
                data += part
                if len(data) > LARGEST + skip:
                    raise UserError("stream_unsupported")
                with job.lock:
                    job.bytes["pc"] += len(part)
                job.cap.take(len(part), job.halt)
            if want is not None and len(data) < want or want is None and length is not None and len(data) < length:
                raise UserError("no_connection")
            good = len(data) == length and not r.will_close
            packed = "gzip" in (r.headers.get("Content-Encoding") or "").lower() or data[:2] == b"\x1f\x8b" and not s.key
        finally:
            job.web.done(c, good)
        data = bytes(data[skip:])
        if packed:
            try:
                more = zlib.decompressobj(31)
                data = more.decompress(data, LARGEST)
            except zlib.error as e:
                raise mp4.Damaged() from e
            if more.unconsumed_tail:
                raise UserError("stream_unsupported")
        if s.key:
            data = stream._aes_cbc(data, self._key(s.key[0]), s.key[1])
        if data[:512].lstrip()[:14].lower().startswith((b"<!doctype html", b"<html")):
            raise mp4.Damaged()                         # a page that says that something is wrong
        return data

    def _key(self, url):
        """Apart from the keys of the video: a wrong one here is no reason to end the download."""
        if url not in self.keys_:
            if url.startswith("data:"):
                head, _, body = url.partition(",")
                try:
                    key = base64.b64decode(body) if head.endswith("base64") else urllib.parse.unquote_to_bytes(body)
                except (binascii.Error, ValueError):
                    key = b""
            else:
                key = self._fetch(stream._Segment(url))
            if len(key) != 16:
                raise UserError("protected")
            self.keys_[url] = key
        return self.keys_[url]

    # ---- writing

    def write(self, video, marks, replace=False):
        """The files next to the finished video. Returns [(key, path)], also of those that were kept."""
        out, whole, partly = dict(self.keep), 0, False
        for x in self.languages:
            chunks, lost = [], x.lost
            for lo, hi, s, name in x.rows:
                try:
                    ahead, cues = read(os.path.join(self.job.work, name))
                    chunks.append((lo, hi, ahead, s.shift, cues))
                except FileNotFoundError:
                    lost = lost or 1
                except (OSError, mp4.Damaged):
                    lost += 1
            x.failed = x.failed or not x.rows
            try:
                cues = fit(chunks, marks, x.apart) if chunks else []
                if cues:
                    out[x.key] = self._save(video, x.key, srt(cues), replace)
                    whole += not lost
            except (OSError, mp4.Damaged):
                cues, lost = [], 1
            if not cues and not lost and not x.failed and x.rows and x.key.endswith(".forced") and self.job.remote.subtitle == ALL:
                whole += 1                              # nothing in this video needs one
            partly = partly or bool(cues)
        if whole < len(self.languages):
            self.unsaved = "partly" if partly or whole else "failed"
        return [(k, out[k]) for k in self.keys if k in out]

    def _save(self, video, key, text, replace):
        stem = os.path.splitext(video)[0]
        path, n = f"{stem}.{key}.srt", 1
        while os.path.lexists(path) and not replace:    # came there while the video was downloaded
            n += 1
            path = f"{stem}.{key} ({n}).srt"
        new = os.path.join(self.job.work, "s-new")
        with open(new, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        stream._move(new, path)
        return path


# ---------------------------------------------------------------- afterwards: the video and its subtitles stay together

def along(paths, video):
    """Where the files of a finished download go when its video goes to `video`: all of them under names that are free."""
    old, _ = os.path.splitext(paths[0])
    stem, ext = os.path.splitext(video)
    if core.same_name(video) == core.same_name(paths[0]) and len(paths) == 1:
        return [video]
    mine, n, now = {core.same_name(p) for p in paths}, 1, stem
    while True:
        news = [now + ext]
        for p in paths[1:]:
            rest = p[len(old):] if p.startswith(old + ".") else "." + os.path.basename(p)
            news.append(now + rest)
        if not any(core.same_name(p) not in mine and os.path.lexists(after._long(p)) for p in news):
            return news
        n += 1
        now = f"{stem} ({n})"


def redo(t, there):
    """What a finished download needs to fetch only what is missing beside its video, or, without the video, to keep what is there of the
    subtitles. {} if it has none."""
    keys = (t.get("subs") or {}).get("keys") or []
    if not keys or not t["paths"]:
        return {}
    keep = {k: p for k, p in zip(keys, t["paths"][1:]) if p in there}
    video = t["paths"][0] if t["paths"][0] in there and t["subs"].get("marks") else ""
    return {"keep": keep, "video": video, "marks": t["subs"].get("marks") if video else None}
