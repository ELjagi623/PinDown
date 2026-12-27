"""Puts the segments of a web video together into one ordinary .mp4 file.

Reads MPEG-TS, fragmented MP4 and bare AAC or MP3 segments. The pictures and the sound are copied as they are,
only the wrapping changes, so nothing gets worse and it is quick. Works through the segments one after the other,
so memory stays small however long the video is.
"""
import os
import re
import struct
from array import array

TICKS = 90000                     # the clock of MPEG-TS
WRAP = 1 << 33                    # where that clock starts again from zero
JUMP = 10                         # seconds; a larger hole in the times is a new clock, not a pause
CHUNK = 1.0                       # seconds of one track before the other one follows


class Unsupported(Exception):
    """A kind of picture or sound that has no place in an mp4 file, or that is not known here."""


class Damaged(Exception):
    """A segment that is not what it should be."""

    def __init__(self, segment=None):
        super().__init__("damaged")
        self.segment = segment


class Protected(Exception):
    """The site delivers this video encrypted for its own player only."""


class _Again(Exception):
    """The video started with something else, such as an advert: begin again with this as the main content."""

    def __init__(self, config):
        self.config = config


class _SkipPeriod(Exception):
    pass


class Source:
    """One segment on disk. Large ones are stored as several files, read here as if they were one."""

    def __init__(self, paths, origin=0):
        self.paths, self.origin = paths, origin         # origin: where the segment starts in the site's file
        self.ends, total = [], 0
        for p in paths:
            total += os.path.getsize(p)
            self.ends.append(total)
        self.size, self.file, self.now = total, None, None

    def read(self, at, count):
        out = []
        for i, end in enumerate(self.ends):
            if at < end and count > 0:
                if self.now != i:
                    self.close()
                    self.file, self.now = open(self.paths[i], "rb"), i
                self.file.seek(at - (self.ends[i - 1] if i else 0))
                data = self.file.read(min(count, end - at))
                if not data:
                    break
                out.append(data)
                at, count = at + len(data), count - len(data)
        return out[0] if len(out) == 1 else b"".join(out)

    def close(self):
        if self.file:
            self.file.close()
        self.file = self.now = None


class Config:
    """What a player must know before the first picture or sound of a track."""

    def __init__(self, kind, codec, scale, entry, sets=(), nal=0, size=(0, 0), matrix=None, sound=None):
        self.kind, self.codec, self.scale, self.entry = kind, codec, scale, entry
        self.sets, self.nal = list(sets), nal           # parameter sets, and bytes per length field
        self.size, self.matrix = size, matrix
        self.sound = sound                              # AAC: (type, rate, channels)

    def fits(self, other):
        """Can both be in one track?"""
        if self.entry == other.entry:
            return True
        if self.kind == "video":
            return self.codec == other.codec and self.nal == other.nal and (bool(self.sets) or self.codec in ("vp09", "av01"))
        return bool(self.sound) and self.sound == other.sound


# ---------------------------------------------------------------- boxes

def box(name, *parts):
    size = 8 + sum(map(len, parts))
    return b"".join((struct.pack(">I4s", size, name), *parts))


def full(name, version, flags, *parts):
    return box(name, struct.pack(">I", version << 24 | flags), *parts)


def boxes(data, at=0, end=None):
    """(name, start of the content, end) of every box in these bytes."""
    end = len(data) if end is None else end
    while at + 8 <= end:
        size, name = struct.unpack_from(">I4s", data, at)
        head = 8
        if size == 1 and at + 16 <= end:
            size, head = struct.unpack_from(">Q", data, at + 8)[0], 16
        elif size == 0:
            size = end - at
        if size < head or at + size > end:
            raise Damaged()
        yield name, at + head, at + size
        at += size


def find(data, path, at=0, end=None):
    """The place of a box inside boxes, such as "mdia/minf/stbl", or None."""
    first, _, rest = path.partition("/")
    for name, a, b in boxes(data, at, end):
        if name == first.encode():
            return find(data, rest, a, b) if rest else (a, b)
    return None


# ---------------------------------------------------------------- pictures and sound

class _Bits:
    def __init__(self, data):
        self.value, self.left = int.from_bytes(data, "big"), len(data) * 8

    def u(self, count):
        self.left -= count
        if self.left < 0:
            raise Damaged()
        return self.value >> self.left & (1 << count) - 1

    def ue(self):
        zeros = 0
        while not self.u(1):
            zeros += 1
            if zeros > 32:
                raise Damaged()
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self):
        n = self.ue()
        return (n + 1) // 2 if n & 1 else -(n // 2)


def _plain(nal):
    return nal.replace(b"\0\0\3", b"\0\0")


_SHAPES = {1: (1, 1), 2: (12, 11), 3: (10, 11), 4: (16, 11), 5: (40, 33), 6: (24, 11), 7: (20, 11), 8: (32, 11),
           9: (80, 33), 10: (18, 11), 11: (15, 11), 12: (64, 33), 13: (160, 99), 14: (4, 3), 15: (3, 2), 16: (2, 1)}


def read_sps(nal):
    """Size and the few other facts needed from an H.264 sequence parameter set."""
    b = _Bits(_plain(nal)[1:])
    profile = b.u(8)
    b.u(16)
    b.ue()
    chroma, depth, separate = 1, (0, 0), 0
    high = profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135)
    if high:
        chroma = b.ue()
        if chroma == 3:
            separate = b.u(1)
        depth = (b.ue(), b.ue())
        b.u(1)
        if b.u(1):
            for i in range(12 if chroma == 3 else 8):
                if b.u(1):
                    last = after = 8
                    for _ in range(16 if i < 6 else 64):
                        if after:
                            after = (last + b.se() + 256) % 256
                        last = after or last
    number_bits = b.ue() + 4
    order = b.ue()
    if order == 0:
        b.ue()
    elif order == 1:
        b.u(1), b.se(), b.se()
        for _ in range(b.ue()):
            b.se()
    b.ue(), b.u(1)
    width, height = (b.ue() + 1) * 16, b.ue() + 1
    frames_only = b.u(1)
    height *= 16 * (2 - frames_only)
    if not frames_only:
        b.u(1)
    b.u(1)
    if b.u(1):
        x, y = (2 if chroma in (1, 2) else 1), (2 if chroma == 1 else 1) * (2 - frames_only)
        cut = [b.ue() for _ in range(4)]
        width, height = width - x * (cut[0] + cut[1]), height - y * (cut[2] + cut[3])
    shape = (1, 1)
    if b.u(1) and b.u(1):
        n = b.u(8)
        shape = (b.u(16), b.u(16)) if n == 255 else _SHAPES.get(n, (1, 1))
    return {"width": width, "height": height, "shape": shape if all(shape) else (1, 1), "high": high, "chroma": chroma,
            "depth": depth, "frames_only": frames_only, "number_bits": number_bits, "separate": separate}


def read_sps265(nal):
    data = _plain(nal)[2:]
    b = _Bits(data)
    b.u(4)
    layers = b.u(3)
    nested = b.u(1)
    general = data[1:13]
    b.u(96)
    flags = [(b.u(1), b.u(1)) for _ in range(layers)]
    if layers:
        b.u(2 * (8 - layers))
    for profile, level in flags:
        b.u(88 * profile + 8 * level)
    b.ue()
    chroma = b.ue()
    if chroma == 3:
        b.u(1)
    width, height = b.ue(), b.ue()
    if b.u(1):
        x, y = (2 if chroma in (1, 2) else 1), (2 if chroma == 1 else 1)
        cut = [b.ue() for _ in range(4)]
        width, height = width - x * (cut[0] + cut[1]), height - y * (cut[2] + cut[3])
    return {"width": width, "height": height, "shape": (1, 1), "general": general, "chroma": chroma,
            "depth": (b.ue(), b.ue()), "layers": layers + 1, "nested": nested}


def _picture_entry(name, info, setup):
    entry = struct.pack(">6xH16xHHIIIH32xHh", 1, info["width"], info["height"], 0x480000, 0x480000, 0, 1, 24, -1)
    shape = box(b"pasp", struct.pack(">II", *info["shape"])) if info["shape"] != (1, 1) else b""
    return box(name, entry, setup, shape)


def _shown(info):
    a, b = info["shape"]
    return round(info["width"] * a / b), info["height"]


def h264_config(sets):
    sps, pps = [n for n in sets if n[0] & 31 == 7], [n for n in sets if n[0] & 31 == 8]
    info = read_sps(sps[0])
    lengths = lambda nals: b"".join(struct.pack(">H", len(n)) + n for n in nals)
    setup = b"\1" + sps[0][1:4] + bytes([0xFF, 0xE0 | len(sps)]) + lengths(sps) + bytes([len(pps)]) + lengths(pps)
    if info["high"]:
        setup += bytes([0xFC | info["chroma"], 0xF8 | info["depth"][0], 0xF8 | info["depth"][1], 0])
    config = Config("video", "h264", TICKS, _picture_entry(b"avc1", info, box(b"avcC", setup)), sps + pps, 4, _shown(info))
    config.info = info
    return config


def h265_config(sets):
    kinds = {k: [n for n in sets if n[0] >> 1 & 63 == k] for k in (32, 33, 34)}
    info = read_sps265(kinds[33][0])
    setup = b"\1" + info["general"] + bytes([0xF0, 0, 0xFC, 0xFC | info["chroma"], 0xF8 | info["depth"][0],
                                             0xF8 | info["depth"][1], 0, 0, info["layers"] << 3 | info["nested"] << 2 | 3, 3])
    for k, nals in kinds.items():
        setup += struct.pack(">BH", 0x80 | k, len(nals)) + b"".join(struct.pack(">H", len(n)) + n for n in nals)
    return Config("video", "h265", TICKS, _picture_entry(b"hvc1", info, box(b"hvcC", setup)),
                  [n for nals in kinds.values() for n in nals], 4, _shown(info))


def _sound_entry(kind, rate, channels, setup=b""):
    def part(tag, body):
        return bytes([tag, 0x80, 0x80, 0x80, len(body)]) + body
    inner = part(4, struct.pack(">BB3xII", kind, 0x15, 0, 0) + (part(5, setup) if setup else b""))
    esds = full(b"esds", 0, 0, part(3, b"\0\0\0" + inner + part(6, b"\2")))
    return box(b"mp4a", struct.pack(">6xH8xHHIHH", 1, channels, 16, 0, rate, 0), esds)


_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)
_MP3 = {3: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),       # kbit/s, MPEG 1 layer 3
        2: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}

# One frame of silence for each number of channels.
_SILENCE = {n: bytes.fromhex(s) for n, s in {
    1: "00c800802380", 2: "210049900219002380", 3: "00c8008020840126400864008e",
    4: "00c800802084012640086400802c80080238", 5: "00c800802084012640086400823004990021900238",
    6: "00c8008020840126400864008230049900219002" "00b2002008e0"}.items()}


class _Sound:
    """Cuts a stream of AAC (ADTS) or MP3 into frames. Frames may begin in one packet and end in the next."""

    def __init__(self, codec):
        self.codec, self.rest, self.at, self.config, self.id = codec, b"", None, None, None

    def feed(self, when, data):
        """`when`: the time of the first frame that begins in this data, or None. Yields (config, sample)."""
        fresh, data, i = len(self.rest), self.rest + data, 0
        head = self._aac if self.codec == "aac" else self._mp3
        while i + 9 <= len(data):
            found = head(data, i)
            if not found:                               # not at a frame: look for the next one
                i = data.find(b"\xff", i + 1)
                if i < 0:
                    i = len(data)
                continue
            skip, size, count, rate, id = found
            if i + size > len(data):
                break
            if id != self.id:
                self.id, self.config = id, self._setup(id)
            if when is not None and i >= fresh:
                self.at, when = when, None
            elif self.at is None:
                self.at = 0
            yield self.config, (round(self.at * rate / TICKS), 0, count, True, size - skip, data[i + skip:i + size], 0)
            self.at += count * TICKS / rate
            i += size
        self.rest = data[i:]

    @staticmethod
    def _aac(d, i):
        if d[i] != 0xFF or d[i + 1] & 0xF6 != 0xF0:
            return None
        size, skip = (d[i + 3] & 3) << 11 | d[i + 4] << 3 | d[i + 5] >> 5, 7 if d[i + 1] & 1 else 9
        rate, channels = d[i + 2] >> 2 & 15, (d[i + 2] & 1) << 2 | d[i + 3] >> 6
        if size <= skip or rate >= len(_RATES):
            return None
        if d[i + 6] & 3 or not channels:                # several blocks in one frame, or an unusual speaker layout
            raise Unsupported("aac")
        return skip, size, 1024, _RATES[rate], ((d[i + 2] >> 6) + 1, rate, channels)

    @staticmethod
    def _mp3(d, i):
        version, layer = d[i + 1] >> 3 & 3, d[i + 1] >> 1 & 3
        bits, rate = d[i + 2] >> 4, d[i + 2] >> 2 & 3
        if d[i] != 0xFF or d[i + 1] & 0xE0 != 0xE0 or version == 1 or layer != 1 or bits in (0, 15) or rate == 3:
            return None
        hz = (44100, 48000, 32000)[rate] >> {3: 0, 2: 1, 0: 2}[version]
        count = 1152 if version == 3 else 576
        size = count // 8 * _MP3[3 if version == 3 else 2][bits] * 1000 // hz + (d[i + 2] >> 1 & 1)
        return 0, size, count, hz, (version, hz, 1 if d[i + 3] >> 6 == 3 else 2)

    def _setup(self, id):
        kind, rate, channels = id
        if self.codec == "aac":
            setup = struct.pack(">H", kind << 11 | rate << 7 | channels << 3)
            hz = _RATES[rate]
            return Config("audio", "aac", hz, _sound_entry(0x40, hz, min(channels, 8), setup), sound=(kind, hz, channels))
        return Config("audio", "mp3", rate, _sound_entry(0x6B if kind == 3 else 0x69, rate, channels))


# ---------------------------------------------------------------- reading segments
#
# Every reader hands on (config, samples). A sample is (decoding time, showing time minus that, length, key picture?,
# bytes, data, place in the data). Times count in 1/config.scale seconds. The data is bytes, or a Source to copy from later.

class Clock:
    """Undoes the wrap of the 33 bit clock. All tracks that belong together share one."""
    first = last = None

    def __call__(self, t):
        if self.last is not None:
            t += (self.last - t + WRAP // 2) // WRAP * WRAP
        self.first = t if self.first is None else self.first
        self.last = t
        return t


_ODD_HIGH = bytes(255 if a & 0xC0 else 0 for a in range(256))         # broken, or a new packet starts
_ODD_MARKS = bytes(255 if c & 0x30 != 0x10 else 0 for c in range(256))  # more in front than the usual four bytes
_RUN = re.compile(rb"(.)\1*", re.S)


class TsReader:
    """MPEG-TS with H.264 or H.265 pictures and AAC or MP3 sound."""

    KINDS = {0x1B: "h264", 0x24: "h265", 0x0F: "aac", 0x03: "mp3", 0x04: "mp3"}
    # Codecs that belong to a video but cannot be handled here. Everything else (subtitles, marks) is left out.
    OTHER = {0x01, 0x02, 0x10, 0x11, 0x1C, 0x20, 0x21, 0x33, 0x42, 0x80, 0x81, 0x82, 0x85, 0x86, 0x87, 0x8A, 0xD1, 0xEA}
    LOCKED = {0xDB, 0xCF, 0xC1, 0xC2}

    def __init__(self, want, clock, keep):
        self.want, self.clock = want, clock
        self.keep = keep                                # keep parameter sets inside the pictures?
        self.maps, self.pids = set(), {}                # pid -> [codec, parts of the packet that is still coming]
        self.rest, self.video, self.sound = b"", None, None
        self.config, self.current = None, []
        self.held, self.step, self.last = None, 3003, None
        self.out = []

    def init(self, data):
        self.rest = b""
        self.read_bytes(data)

    def read(self, source):
        at, any_ = 0, False
        while data := source.read(at, 188 * 40000):
            at += len(data)
            any_ = self.read_bytes(data) or any_
            yield from self.take()
        if not any_:
            raise Damaged()

    def take(self):
        """Neighbouring samples with the same config go together."""
        out, self.out = self.out, []
        start = 0
        for i in range(1, len(out) + 1):
            if i == len(out) or out[i][0] is not out[start][0]:
                yield out[start][0], [s for _, s in out[start:i]]
                start = i

    def end(self):
        for pid in list(self.pids):
            self._packet(pid)
        if self.video:
            self._pictures(self.video.pop(), *self.video)
            self.video = None
        if self.held:
            self._give()
        yield from self.take()

    def read_bytes(self, data):
        data = self.rest + data if self.rest else data
        n = len(data) // 188
        if data[:n * 188:188].count(0x47) != n:
            data = self._aligned(data)
            n = len(data) // 188
        self.rest = data[n * 188:]
        view, pids, maps = memoryview(data), self.pids, self.maps
        high, low, marks = data[1:n * 188:188], data[2:n * 188:188], data[3:n * 188:188]
        # Most packets are plain pieces in the middle of a picture. Find runs of them, so that a long video takes
        # seconds and not minutes: one byte per packet, 255 for a packet that needs a closer look.
        odd = int.from_bytes(high.translate(_ODD_HIGH), "big") | int.from_bytes(marks.translate(_ODD_MARKS), "big")
        for run in _RUN.finditer((odd | int.from_bytes(low, "big")).to_bytes(n, "big")):
            i, j = run.span()
            if run[0][0] != 255 and high.count(high[i], i, j) == j - i:
                entry = pids.get((high[i] & 31) << 8 | low[i])
                if entry and entry[1]:
                    entry[1] += [view[at:at + 184] for at in range(i * 188 + 4, j * 188, 188)]
                continue
            for i in range(i, j):
                a, c, at = high[i], marks[i], i * 188
                pid = (a & 31) << 8 | low[i]
                entry = pids.get(pid)
                if a & 0x80 or not c & 0x10 or entry is None and pid and pid not in maps:
                    continue                            # broken, without content, or not for us
                start, at = at + 4, at + 188
                if c & 0x20:
                    start += 1 + data[start]
                if start >= at:
                    continue
                if entry is None:
                    if a & 0x40:
                        self._table(pid, data[start:at])
                    continue
                if a & 0x40 and entry[1]:
                    self._packet(pid)
                if a & 0x40 or entry[1]:
                    entry[1].append(view[start:at])
        for entry in pids.values():                     # do not hold on to the whole block
            if entry[1]:
                entry[1] = [b"".join(entry[1])]
        return n > 0

    @staticmethod
    def _aligned(data):
        """Some sites put something in front of the video, or a packet was cut. Keep only whole packets."""
        good, i = [], 0
        while i + 188 <= len(data):
            if data[i] == 0x47 and (i + 188 == len(data) or data[i + 188] == 0x47):
                j = i
                while j + 188 <= len(data) and data[j] == 0x47:
                    j += 188
                good.append(data[i:j])
                i = j
            else:
                i = data.find(b"\x47", i + 1)
                if i < 0:
                    break
        if not good:
            raise Damaged()
        return b"".join(good)

    def _table(self, pid, data):
        data = data[1 + data[0]:]
        if len(data) < 12:
            return
        size = min(3 + ((data[1] & 15) << 8 | data[2]), len(data) + 4) - 4
        if data[0] == 0 and pid == 0:
            for i in range(8, size - 3, 4):
                if data[i] or data[i + 1]:              # number 0 is not a program
                    self.maps.add((data[i + 2] & 31) << 8 | data[i + 3])
                    break
        elif data[0] == 2:
            i, found, other, locked = 12 + ((data[10] & 15) << 8 | data[11]), {}, False, False
            while i + 5 <= size:
                kind, stream = data[i], (data[i + 1] & 31) << 8 | data[i + 2]
                extra = (data[i + 3] & 15) << 8 | data[i + 4]
                tags = data[i + 5:i + 5 + extra]
                codec = self.KINDS.get(kind)
                if codec:
                    found.setdefault("video" if codec[0] == "h" else "audio", (stream, codec))
                locked = locked or kind in self.LOCKED
                other = other or kind in self.OTHER or kind == 6 and tags[:1] in (b"\x6a", b"\x7a", b"\x7b", b"\x7f")
                i += 5 + extra
            if locked:
                raise Protected()
            if other and ("audio" in self.want and "audio" not in found or "video" in self.want and "video" not in found):
                raise Unsupported("ts")
            now = {s: c for k, (s, c) in found.items() if k in self.want}
            for pid in [p for p in self.pids if p not in now]:
                self._packet(pid)
                del self.pids[pid]
            for stream, codec in now.items():
                if stream not in self.pids:
                    self.pids[stream] = [codec, []]

    def _packet(self, pid):
        """A complete packet of one track: take its times off and hand it on."""
        codec, parts = self.pids[pid]
        data, self.pids[pid][1] = b"".join(parts), []
        if len(data) < 9 or data[:3] != b"\0\0\1":
            return
        flags, start = data[7] >> 6, 9 + data[8]
        stamp = lambda i: (data[i] & 14) << 29 | data[i + 1] << 22 | (data[i + 2] & 254) << 14 | data[i + 3] << 7 | data[i + 4] >> 1
        shown = decoded = None
        if flags & 2 and start >= 14:
            shown = self.clock(stamp(9))
            decoded = self.clock(stamp(14)) if flags & 1 and start >= 19 else shown
        size = data[4] << 8 | data[5]
        body = data[start:6 + size] if size and codec[0] != "h" else data[start:]
        if codec[0] != "h":
            self.sound = self.sound or _Sound(codec)
            self.out.extend(self.sound.feed(shown, body))
            return
        # What comes before the first start code still belongs to the picture before.
        first = body.find(b"\0\0\1")
        if self.video and (shown is None or first):
            self.video[2] += body if shown is None else body[:max(first, 0)]
        if shown is not None:
            if self.video:
                self._pictures(self.video.pop(), *self.video)
            self.video = [shown, decoded, bytes(body[max(first, 0):]), codec]

    def _pictures(self, codec, shown, decoded, data):
        """Usually one picture; sometimes several in one packet."""
        old = codec == "h264"
        aud, filler = (9, 12) if old else (35, 38)
        groups, seen = [[]], False
        for nal in data.split(b"\0\0\1"):
            nal = nal.rstrip(b"\0")
            if len(nal) < 2:
                continue
            kind = nal[0] & 31 if old else nal[0] >> 1 & 63
            slice_ = kind in (1, 5) or kind == 2 if old else kind < 32
            starts = slice_ and len(nal) > 2 and nal[1 if old else 2] & 0x80
            if seen and (kind == aud or starts):
                groups.append([])
                seen = False
            seen = seen or slice_
            if kind != aud and kind != filler:
                groups[-1].append((kind, nal))
        if self.last is not None and 0 < decoded - self.last < TICKS:
            self.step = max(1, (decoded - self.last) // max(self.count, 1))
        self.last, self.count = decoded, len(groups)
        for i, nals in enumerate(groups):
            if nals:
                self._picture(old, shown + i * self.step, decoded + i * self.step, nals)

    count = 1

    def _picture(self, old, shown, decoded, nals):
        kinds = (7, 8) if old else (32, 33, 34)
        sets = [n for k, n in nals if k in kinds]
        if sets:
            fresh = any(k == (7 if old else 33) for k, _ in nals)
            self.current = list(dict.fromkeys(sets if fresh else self.current + sets))
            if not self.config or any(n not in self.config.sets for n in self.current):
                if all(any((n[0] & 31 if old else n[0] >> 1 & 63) == k for n in self.current) for k in kinds):
                    self.keep = self.keep or bool(self.config)
                    self.config = (h264_config if old else h265_config)(self.current)
        if not self.config:
            return                                      # nothing can be shown before these have arrived
        slices = [(k, n) for k, n in nals if (k in (1, 2, 5) if old else k < 32)]
        if old:
            key = any(k == 5 for k, _ in slices) or bool(sets) and bool(slices) and self._intra(slices)
        else:
            key = any(16 <= k <= 21 for k, _ in slices)
        if self.keep:
            keep = [n for _, n in nals]
            if key and not sets:
                keep = self.current + keep
        else:
            keep = [n for k, n in nals if k not in kinds]
        if not keep:
            return
        data = b"".join([part for n in keep for part in (len(n).to_bytes(4, "big"), n)])
        field = self._field(slices[0][1]) if old and slices and not self.config.info["frames_only"] else None
        if self.held:
            if field and self.held[4] and field[0] == self.held[4][0] and field[1] != self.held[4][1]:
                self.held[2] += data                    # the second half of an interlaced picture
                self.held[4] = None
                return
            self._give()
        self.held = [shown, decoded, data, key, field, self.config]

    def _give(self):
        shown, decoded, data, key, _, config = self.held
        self.held = None
        self.out.append((config, (decoded, shown - decoded, 0, key, len(data), data, 0)))

    @staticmethod
    def _intra(slices):
        for _, n in slices:
            b = _Bits(_plain(n[1:12]))
            b.ue()
            if b.ue() % 5 not in (2, 4):
                return False
        return True

    def _field(self, nal):
        """(picture number, bottom?) if this is only every other line of a picture."""
        info, b = self.config.info, _Bits(_plain(nal[1:24]))
        b.ue(), b.ue(), b.ue()
        if info["separate"]:
            b.u(2)
        number = b.u(info["number_bits"])
        return (number, b.u(1)) if b.u(1) else None


class SoundReader:
    """Bare AAC or MP3 with the time in an ID3 mark in front."""

    def __init__(self, want, clock, keep):
        self.clock, self.sound, self.any = clock, None, False

    def init(self, data):
        pass

    def read(self, source):
        data, when = source.read(0, source.size), None
        while data[:3] == b"ID3" and len(data) > 10:
            size = 10 + (data[6] << 21 | data[7] << 14 | data[8] << 7 | data[9])
            mark = data.find(b"com.apple.streaming.transportStreamTimestamp\0", 0, size)
            if mark >= 0:
                when = self.clock(int.from_bytes(data[mark + 45:mark + 53], "big") % WRAP)
            data = data[size:]
        if not self.sound:
            i = max(data.find(b"\xff"), 0)
            self.sound = _Sound("aac" if data[i + 1:i + 2] and data[i + 1] & 0xF6 == 0xF0 else "mp3")
            if when is None:
                when = self.clock.first or 0
        self.sound.rest = b""
        found, config = [], None
        for config, sample in self.sound.feed(when, data):
            found.append(sample)
        if not found:
            raise Damaged()
        yield config, found

    def end(self):
        return ()


class Mp4Reader:
    """Fragmented MP4: a head with the setup of the tracks, then pieces with their own lists of samples."""

    def __init__(self, want, clock, keep):
        self.want, self.keep, self.tracks = want, keep, {}

    def init(self, data):
        place = find(data, "moov")
        if not place:
            raise Damaged()
        self._moov(data[place[0]:place[1]])

    def _moov(self, d):
        self.tracks, defaults = {}, {}
        for name, a, b in boxes(d):
            if name == b"mvex":
                for n, i, _ in boxes(d, a, b):
                    if n == b"trex":
                        track, _, length, size, flags = struct.unpack_from(">5I", d, i + 4)
                        defaults[track] = (length, size, flags)
        kinds = set()
        for name, a, b in boxes(d):
            if name != b"trak":
                continue
            handler, i, setup = (find(d, p, a, b) for p in ("mdia/hdlr", "mdia/mdhd", "mdia/minf/stbl/stsd"))
            head = find(d, "tkhd", a, b)
            if not (handler and i and setup and head):
                raise Damaged()
            kind = {b"vide": "video", b"soun": "audio"}.get(d[handler[0] + 8:handler[0] + 12])
            if kind not in self.want or kind in kinds:
                continue
            kinds.add(kind)
            scale = struct.unpack_from(">I", d, i[0] + (20 if d[i[0]] else 12))[0]
            wide = 12 if d[head[0]] else 0              # version 1 has longer times
            number = struct.unpack_from(">I", d, head[0] + (20 if wide else 12))[0]
            matrix, size = d[head[0] + 40 + wide:head[0] + 76 + wide], struct.unpack_from(">II", d, head[0] + 76 + wide)
            size1 = struct.unpack_from(">I", d, setup[0] + 8)[0]
            entry = d[setup[0] + 8:setup[0] + 8 + size1]
            config = self._config(kind, scale, entry, (size[0] >> 16, size[1] >> 16), matrix)
            self.tracks[number] = [config, defaults.get(number, (0, 0, 0)), self._shift(d, a, b), None]
        if not self.tracks:
            raise Unsupported("mp4")

    @staticmethod
    def _shift(d, a, b):
        """Where in the track the video really starts."""
        place = find(d, "edts/elst", a, b)
        if place:
            a, long = place[0], d[place[0]]
            form = ">Qq" if long else ">Ii"
            for i in range(struct.unpack_from(">I", d, a + 4)[0]):
                start = struct.unpack_from(form, d, a + 8 + i * (20 if long else 12))[1]
                if start >= 0:
                    return start
        return 0

    @staticmethod
    def _config(kind, scale, entry, size, matrix):
        name = entry[4:8]
        if name in (b"encv", b"enca", b"drms", b"drmi"):
            raise Protected()
        codec, sets, nal, sound = name.decode("latin-1"), [], 0, None
        inner = 86 if kind == "video" else 36
        if name in (b"avc1", b"avc3"):
            codec, place = "h264", find(entry, "avcC", inner)
            if place:
                c = entry[place[0]:place[1]]
                nal, i = (c[4] & 3) + 1, 6
                for count, last in ((c[5] & 31, False), (None, True)):
                    if last:
                        count, i = c[i], i + 1
                    for _ in range(count):
                        n = c[i] << 8 | c[i + 1]
                        sets.append(c[i + 2:i + 2 + n])
                        i += 2 + n
                if sets:                                # the same thing, but known to every player
                    entry = entry[:4] + b"avc1" + entry[8:]
        elif name in (b"hvc1", b"hev1"):
            codec, place = "h265", find(entry, "hvcC", inner)
            if place:
                c = entry[place[0]:place[1]]
                nal, i = (c[21] & 3) + 1, 23
                for _ in range(c[22]):
                    count, i = c[i + 1] << 8 | c[i + 2], i + 3
                    for _ in range(count):
                        n = c[i] << 8 | c[i + 1]
                        sets.append(c[i + 2:i + 2 + n])
                        i += 2 + n
                if sets:
                    entry = entry[:4] + b"hvc1" + entry[8:]
        elif name == b"mp4a":
            place = find(entry, "esds", inner)
            m = place and re.search(rb"\x40[\x14-\x17].{11}\x05(?:\x80\x80\x80)?.(..)", entry[place[0]:place[1]], re.S)
            if m:
                bits = int.from_bytes(m[1], "big")
                rate = bits >> 7 & 15
                if rate < len(_RATES):
                    codec, sound = "aac", (bits >> 11, _RATES[rate], bits >> 3 & 15)
        if not all(size) and kind == "video":
            size = struct.unpack_from(">HH", entry, 32)
        return Config(kind, codec, scale, entry, sets, nal, size, matrix, sound)

    def read(self, source):
        at, ends = 0, {}
        while at + 8 <= source.size:
            head = source.read(at, 16)
            size, name = struct.unpack_from(">I4s", head)
            if size == 1 and len(head) == 16:
                size = struct.unpack_from(">Q", head, 8)[0]
            elif size == 0:
                size = source.size - at
            if size < 8 or not name.strip().isalnum():
                raise Damaged()
            if name in (b"moov", b"moof"):
                if at + size > source.size or size > 1 << 28:
                    raise Damaged()
                body = source.read(at + 8, size - 8)
                if name == b"moov":
                    self._moov(body)
                else:
                    if not self.tracks:
                        raise Damaged()
                    yield from self._moof(body, at, source, ends)
            at += size

    def _moof(self, d, place, source, ends):
        after = place
        for name, a, b in boxes(d):
            if name != b"traf":
                continue
            lists, start, track, base = [], None, None, None
            for name, i, end in boxes(d, a, b):
                if name == b"tfhd":
                    flags, number = struct.unpack_from(">II", d, i)
                    flags &= 0xFFFFFF
                    i += 8
                    track = self.tracks.get(number)
                    length, size, bits = track[1] if track else (0, 0, 0)
                    # Offsets count from the start of the site's file, of this piece, or go on after the last track.
                    base = place if flags & 0x20000 or after == place else after
                    if flags & 1:
                        base, i = struct.unpack_from(">Q", d, i)[0] - source.origin, i + 8
                    i += 4 if flags & 2 else 0
                    if flags & 8:
                        length, i = struct.unpack_from(">I", d, i)[0], i + 4
                    if flags & 0x10:
                        size, i = struct.unpack_from(">I", d, i)[0], i + 4
                    if flags & 0x20:
                        bits = struct.unpack_from(">I", d, i)[0]
                elif name == b"tfdt":
                    start = struct.unpack_from(">Q" if d[i] else ">I", d, i + 4)[0]
                elif name == b"trun":
                    lists.append(i)
            if not lists or base is None:
                continue
            samples, data = [], base
            if track:
                time = start if start is not None else track[3] or 0
                time -= track[2]
            for i in lists:
                word, count = struct.unpack_from(">II", d, i)
                version, flags = word >> 24, word & 0xFFFFFF
                i += 8
                if flags & 1:
                    data, i = base + struct.unpack_from(">i", d, i)[0], i + 4
                first = None
                if flags & 4:
                    first, i = struct.unpack_from(">I", d, i)[0], i + 4
                fields = [f for f in (0x100, 0x200, 0x400, 0x800) if flags & f]
                form = ">" + "".join("i" if f == 0x800 and version else "I" for f in fields)
                rows = struct.iter_unpack(form, d[i:i + 4 * len(fields) * count]) if fields else ((),) * count
                has = [f in fields for f in (0x100, 0x200, 0x400, 0x800)]
                for row in rows:
                    row = iter(row)
                    n = next(row) if has[0] else length
                    s = next(row) if has[1] else size
                    f = next(row) if has[2] else bits
                    c = next(row) if has[3] else 0
                    if first is not None:
                        f, first = first, None
                    if track:
                        samples.append((time, c, n, not f & 0x10000, s, source, data))
                        time += n
                    data += s
            after = data
            if not track:
                continue
            track[3] = time + track[2]
            if data > source.size:
                raise Damaged()
            config = track[0]
            if self.keep and config.sets:               # so that every key picture brings its own setup
                sets = b"".join(len(n).to_bytes(config.nal, "big") + n for n in config.sets)
                samples = [(t, c, n, k, len(sets) + s, sets + src.read(p, s), 0) if k else (t, c, n, k, s, src, p)
                           for t, c, n, k, s, src, p in samples]
            if samples:
                yield config, samples

    def end(self):
        return ()


def reader_for(data):
    """Which kind of segment is this? Goes by the content, since names and types are often wrong."""
    if data[4:8] in (b"ftyp", b"styp", b"moof", b"moov", b"sidx", b"emsg", b"prft", b"free", b"skip", b"mdat"):
        return Mp4Reader
    if data[:3] == b"ID3" or data[:1] == b"\xff" and len(data) > 1 and data[1] & 0xE0 == 0xE0:
        return SoundReader
    if data[:4] == b"\x1aE\xdf\xa3" or data[:2] == b"\x0b\x77":
        raise Unsupported("webm" if data[0] == 0x1A else "ac3")
    for i in range(min(len(data), 8192) - 376):
        if data[i] == data[i + 188] == data[i + 376] == 0x47:
            return TsReader
    if data[:1] == b"\x47" and len(data) in (188, 376):
        return TsReader
    raise Damaged()


# ---------------------------------------------------------------- writing the file

class _Runs:
    """A long list of numbers in which neighbours are often the same: (how many, value) pairs."""

    def __init__(self, kind):
        self.count, self.value = array("I"), array(kind)

    def add(self, value, times=1):
        if self.value and self.value[-1] == value:
            self.count[-1] += times
        else:
            self.count.append(times)
            self.value.append(value)

    def pack(self):
        both = array("I" if self.value.typecode == "I" else "i", bytes(8 * len(self.count)))
        both[::2], both[1::2] = array(both.typecode, self.count.tobytes()), self.value
        both.byteswap()
        return struct.pack(">I", len(self.count)) + both.tobytes()


class _Track:
    def __init__(self, config, number):
        self.config, self.number, self.scale = config, number, config.scale
        self.sizes, self.keys, self.all_keys = array("I"), array("I"), True
        self.lengths, self.offsets = _Runs("I"), _Runs("i")
        self.places, self.per_chunk = array("Q"), _Runs("I")
        self.queue, self.sent = [], 0                   # samples that are ready to be written
        self.first = self.last = None                   # decoding time of the first and the newest sample
        self.step = max(1, self.scale // 30)            # length of the newest sample
        self.end = 0                                    # when its last picture or sound is over
        self.shift, self.fresh = 0, True                # from the segment's clock to that of the file

    def push(self, when, offset, key, size, data, place):
        if self.last is not None:
            when = max(when, self.last + 1)
            self.lengths.add(when - self.last)
        else:
            self.first = when
        self.last = when
        self.offsets.add(offset)
        self.sizes.append(size)
        if key:
            self.keys.append(len(self.sizes))
        else:
            self.all_keys = False
        self.queue.append((when, size, data, place))

    def table_size(self):
        return 4 * len(self.sizes) + 8 * len(self.lengths.count) + 8 * len(self.offsets.count) + 4 * len(self.keys)


class Writer:
    """Writes samples into the file and, at the end, the list of where everything is. That list goes in front,
    where players and websites want it: room for it is left free after a look at the first seconds."""

    def __init__(self, path, duration, main=None, sure=None):
        self.file = open(path, "wb")
        self.duration, self.main, self.sure = duration, main or {}, set() if sure is None else sure
        self.tracks, self.base, self.room, self.at = {}, 0.0, None, 0
        self.sources = []
        self.marks, self.now = [], 0.0                  # see join(); where in the list the samples stand that come now
        self.seen = {}                                  # setups and how many seconds there are of each

    # ---- times

    def next_period(self, first):
        """Everything that follows has a new clock. `first`: its earliest time for each kind, in seconds."""
        video, start = self.tracks.get("video"), 0.0
        if self.tracks:
            start = max(t.end / t.scale for t in self.tracks.values())
            if video and start - video.end / video.scale < 1:   # sound often lasts a little longer: cut that
                start = video.end / video.scale
        begin = min(first.values(), default=0.0)
        if "video" in first and first["video"] - begin <= 0.5:
            begin = first["video"]                      # begin with the first picture
        self.base = start - begin
        for t in self.tracks.values():
            t.fresh = True

    def _place(self, track, config, time):
        """The time of a sample in the file. Follows the clock of the segments when it jumps."""
        time = time if config.scale == track.scale else round(time * track.scale / config.scale)
        before = None if track.fresh else track.shift
        if track.fresh:
            track.shift = round(self.base * track.scale)
        elif track.last is not None:
            ahead = (time + track.shift - track.last - track.step) / track.scale
            if ahead > JUMP or ahead < -1:
                other = round(self.base * track.scale)  # maybe the other track found the jump first
                if abs(time + other - track.last - track.step) / track.scale > 1:
                    self.base = (track.last + track.step - time) / track.scale
                    other = round(self.base * track.scale)
                track.shift = other
        if track.shift != before and track.config.kind == "video":
            self.marks.append((self.now, time / track.scale, track.shift / track.scale, (time + track.shift) / track.scale))
        return time + track.shift

    def add(self, config, samples, longest=False):
        """`longest`: does this period last longer than all before it together?"""
        kind = config.kind
        seen = self.seen.setdefault((kind, config.entry), [config, 0])
        seen[1] += max(samples[-1][0] - samples[0][0], 1) / config.scale
        track, main = self.tracks.get(kind), self.main.get(kind)
        now = track.config if track else main or config
        if config is not now and (not now.fits(config) or kind == "video" and config.sets != now.sets):
            if not main and longest:
                raise _Again(config)
            if not now.fits(config):
                if kind == "video":
                    raise _SkipPeriod()
                return                                  # other sound, probably an advert: silence instead
        if not track:
            track = self.tracks[kind] = _Track(now, len(self.tracks) + 1)
        (self._pictures if kind == "video" else self._sounds)(track, config, samples)

    def _pictures(self, track, config, samples):
        same = config.scale == track.scale
        for time, offset, length, key, size, data, place in samples:
            when = self._place(track, config, time)
            offset = offset if same else round(offset * track.scale / config.scale)
            if track.fresh:
                if track.first is None and when + offset > 0:
                    when = -offset                      # there is sound before the first picture
                track.fresh = False
            before = track.last
            track.push(when, offset, key, size, data, place)
            if track.last != when:                      # was moved to keep the order: still show it at its time
                track.offsets.count[-1] -= 1
                if not track.offsets.count[-1]:
                    track.offsets.count.pop(), track.offsets.value.pop()
                track.offsets.add(when + offset - track.last)
            if length:
                track.step = length if same else round(length * track.scale / config.scale)
            elif before is not None and 1 < track.last - before < track.scale:
                track.step = track.last - before
            track.end = max(track.end, when + offset + track.step)

    def _sounds(self, track, config, samples):
        silence = config.sound and _SILENCE.get(config.sound[2])
        video = self.tracks.get("video")
        for time, _, length, key, size, data, place in samples:
            when = self._place(track, config, time)
            length = length if config.scale == track.scale else round(length * track.scale / config.scale)
            track.step = length = length or track.step
            if track.first is None:
                if when + length <= 0:
                    continue
                if when > 0 and silence:                # fill up from the start
                    track.end = when - -(-when // length) * length
                else:
                    track.end = when
            ahead = when - track.end
            if ahead <= (-length if track.fresh else -2 * length) and track.first is not None:
                continue                                # said already
            if ahead >= (length if track.fresh or track.first is None else 2 * length):
                if silence:
                    for _ in range(round(ahead / length)):
                        track.push(track.end, 0, True, len(silence), silence, 0)
                        track.end += length
                else:
                    track.end = when
            track.fresh = False
            track.push(track.end, 0, True, size, data, place)
            track.end += length

    def check_main(self):
        """Is what was left out more than what was used? Then the wrong setup was taken for the main one."""
        for kind, track in self.tracks.items():
            setups = [(n, c) for (k, _), (c, n) in self.seen.items() if k == kind]
            used = sum(n for n, c in setups if track.config.fits(c))
            most, config = max(setups, key=lambda s: s[0])
            if most > used and kind not in self.sure:
                self.sure.add(kind)
                raise _Again(config)

    # ---- bytes

    def flush(self, final=False):
        """Write what is ready, a second of one track, then a second of the other."""
        tracks = list(self.tracks.values())
        waiting = [t for t in tracks if t.queue]
        if not waiting:
            return
        if self.room is None:
            # Wait for some seconds first: then the room for the list can be estimated well.
            if not final and sum(q[1] for t in waiting for q in t.queue) < 32 << 20 \
                    and all((t.last - t.first) / t.scale < 15 for t in waiting):
                return
            self._begin(tracks)
        next_ = {t.number: 0 for t in tracks}
        while waiting := [t for t in tracks if next_[t.number] < len(t.queue)]:
            t = min(waiting, key=lambda t: t.queue[next_[t.number]][0] / t.scale)
            if not final and len(waiting) < len(tracks):    # wait for the other track, but not for ever
                late = (t.queue[-1][0] - t.queue[next_[t.number]][0]) / t.scale
                if late < 20:
                    break
            i = j = next_[t.number]
            until = t.queue[i][0] + CHUNK * t.scale
            while j < len(t.queue) and t.queue[j][0] < until:
                j += 1
            t.places.append(self.at)
            t.per_chunk.add(j - i)
            self._copy(t.queue[i:j])
            next_[t.number] = j
        for t in tracks:
            del t.queue[:next_[t.number]]

    def tidy(self, all_=False):
        """Close the segments that are written."""
        needed = {id(q[2]) for t in self.tracks.values() for q in t.queue} if not all_ else ()
        for s in self.sources:
            if id(s) not in needed:
                s.close()
        self.sources = [s for s in self.sources if id(s) in needed]

    def _copy(self, samples):
        parts, i = [], 0
        while i < len(samples):
            _, size, data, place = samples[i]
            i += 1
            if not isinstance(data, Source):
                parts.append(data)
                self.at += size
                continue
            while i < len(samples) and samples[i][2] is data and samples[i][3] == place + size:
                size += samples[i][1]                   # neighbours are copied in one go
                i += 1
            while size:
                block = data.read(place, min(size, 4 << 20))
                if not block:
                    raise Damaged()
                parts.append(block)
                self.at, place, size = self.at + len(block), place + len(block), size - len(block)
        self.file.write(b"".join(parts))

    HEAD = box(b"ftyp", b"isom", struct.pack(">I", 512), b"isomiso2avc1mp41")

    def _begin(self, tracks):
        room = 4096
        for t in tracks:
            seen = max((t.last - t.first) / t.scale, 0.5)
            rate = t.table_size() / seen + 16
            room += int(rate * max(self.duration, seen) * 1.25) + len(t.config.entry) + 1024
        self.room = room
        self.file.write(self.HEAD + struct.pack(">I4s", room, b"free") + bytes(room - 8))
        self.data = len(self.HEAD) + room
        self.file.write(struct.pack(">I4sQ", 1, b"mdat", 16))
        self.at = self.data + 16

    def finish(self):
        self.flush(True)
        if self.room is None:
            raise Damaged()
        f = self.file
        moov = self._moov()
        f.seek(self.data + 8)
        f.write(struct.pack(">Q", self.at - self.data))
        spare = self.room - len(moov)
        if spare == 0 or spare >= 8:
            f.seek(len(self.HEAD))
            f.write(moov + (struct.pack(">I4s", spare, b"free") if spare else b""))
        else:
            f.seek(self.at)
            f.write(moov)
        f.close()

    def close(self):
        self.tidy(True)
        self.file.close()

    def _moov(self):
        tracks = [self.tracks[k] for k in ("video", "audio") if k in self.tracks]
        traks, longest = [], 0
        far = self.at >= 1 << 32
        unit = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
        for number, t in enumerate(tracks, 1):
            c, video = t.config, t.config.kind == "video"
            t.lengths.add(max(t.step, 1))
            media = t.last + max(t.step, 1) - t.first
            shown = max(1, round(t.end * 1000 / t.scale))
            longest = max(longest, shown)
            edits = []                                  # makes the first picture and the first sound start together
            if t.first > 0:
                wait = round(t.first * 1000 / t.scale)
                edits.append(struct.pack(">qqI", wait, -1, 0x10000))
                shown -= wait
            edits.append(struct.pack(">qqI", shown, max(-t.first, 0), 0x10000))
            sizes, keys = array("I", t.sizes), array("I", t.keys)
            sizes.byteswap(), keys.byteswap()
            places = array("Q" if far else "I", t.places)
            places.byteswap()
            chunks, n = [], 1
            for count, value in zip(t.per_chunk.count, t.per_chunk.value):
                chunks.append(struct.pack(">III", n, value, 1))
                n += count
            offsets = any(t.offsets.value)
            table = box(b"stbl", full(b"stsd", 0, 0, struct.pack(">I", 1), c.entry),
                        full(b"stts", 0, 0, t.lengths.pack()),
                        full(b"ctts", 1 if min(t.offsets.value) < 0 else 0, 0, t.offsets.pack()) if offsets else b"",
                        b"" if t.all_keys else full(b"stss", 0, 0, struct.pack(">I", len(keys)), keys.tobytes()),
                        full(b"stsc", 0, 0, struct.pack(">I", len(chunks)), *chunks),
                        full(b"stsz", 0, 0, struct.pack(">II", 0, len(sizes)), sizes.tobytes()),
                        full(b"co64" if far else b"stco", 0, 0, struct.pack(">I", len(places)), places.tobytes()))
            kind = full(b"vmhd", 0, 1, bytes(8)) if video else full(b"smhd", 0, 0, bytes(4))
            place = box(b"dinf", full(b"dref", 0, 0, struct.pack(">I", 1), full(b"url ", 0, 1)))
            size = struct.pack(">II", *(min(v, 65535) << 16 for v in c.size)) if video else bytes(8)
            total = (shown + round(max(t.first, 0) * 1000 / t.scale))
            traks.append(box(
                b"trak",
                full(b"tkhd", 1, 3, struct.pack(">QQIIQ8xHHHH", 0, 0, number, 0, total, 0, 0, 0 if video else 256, 0),
                     c.matrix or unit, size),
                box(b"edts", full(b"elst", 1, 0, struct.pack(">I", len(edits)), *edits)),
                box(b"mdia", full(b"mdhd", 1, 0, struct.pack(">QQIQHH", 0, 0, t.scale, media, 0x55C4, 0)),
                    full(b"hdlr", 0, 0, bytes(4), b"vide" if video else b"soun", bytes(12),
                         b"VideoHandler\0" if video else b"SoundHandler\0"),
                    box(b"minf", kind, place, table))))
        head = full(b"mvhd", 1, 0, struct.pack(">QQIQIH10x", 0, 0, 1000, longest, 0x10000, 256), unit, bytes(24),
                    struct.pack(">I", len(tracks) + 1))
        return box(b"moov", head, *traks)


def join(path, periods, step=lambda seconds: None, mixed=False, marks=None):
    """Write the mp4. `periods` is a list of parts of the video, each with its own clock; a period is a list of tracks
    (kinds, segments); a segment has .duration, .init() -> bytes or None and .open() -> Source, or None if it is missing,
    and may have .shift, seconds to take off its times. `mixed`: the setup may change inside a period.
    Calls step(seconds done) after every segment. `marks`: a list that gets the places where the clock of the pictures begins or jumps,
    see subs.py. Returns {"video": Config, "audio": Config}."""
    main, sure = {}, set()
    for _ in range(5):
        try:
            return _join(path, periods, step, mixed, main, sure, [] if marks is None else marks)
        except _Again as e:
            main[e.config.kind] = e.config
    raise Unsupported("mixed")


def _join(path, periods, step, mixed, main, sure, marks):
    lengths = [max((sum(s.duration for s in segments) for _, segments in p), default=0) for p in periods]
    total, elapsed = sum(lengths), 0.0
    # Several setups in one file: then every key picture carries its own.
    inits = {id(s.map) for p in periods for want, segments in p if "video" in want for s in segments
             if getattr(s, "map", None)}
    keep = mixed or len(periods) > 1 or len(inits) > 1 or "video" in main
    out = Writer(path, total, main, sure)
    marks.clear()
    out.marks = marks
    try:
        for period, length in zip(periods, lengths):
            try:
                _period(out, period, keep, step, elapsed, length > elapsed)
            except _SkipPeriod:
                marks.append((elapsed, None, 0, elapsed))
            elapsed += length
        out.check_main()
        out.finish()
    finally:
        out.close()
    return {k: t.config for k, t in out.tracks.items()}


def _period(out, inputs, keep, step, elapsed, longest):
    clock = Clock()
    states = [{"want": want, "segments": segments, "n": 0, "time": 0.0, "reader": None, "init": None, "seen": False}
              for want, segments in inputs if segments]
    held, open_ = [], True                              # until the first segment of every track is there

    def give(batches, shift=0.0):
        waiting, out.now = 0, elapsed + s["time"]
        for config, samples in batches:
            if shift:
                back = round(shift * config.scale)
                samples = [(s[0] - back, *s[1:]) for s in samples]
            if open_:
                held.append((config, samples, out.now))
                waiting += sum(s[4] for s in samples if isinstance(s[5], bytes))
                if len(states) == 1 and waiting > 32 << 20:     # one endless segment
                    begin()
            else:
                out.add(config, samples, longest)
                out.flush()

    def begin():
        nonlocal open_
        first = {}
        for config, samples, _ in held:
            if config.kind not in first:
                # B pictures: the first one shown need not be the first in the file.
                first[config.kind] = min(s[0] + s[1] for s in samples[:20]) / config.scale
        out.next_period(first)
        open_ = False
        for config, samples, out.now in sorted(held, key=lambda h: h[0].kind != "video"):
            out.add(config, samples, longest)
        held.clear()

    while states:
        s = min(states, key=lambda s: s["time"])
        segment = s["segments"][s["n"]]
        source = segment.open()
        try:
            if source:
                out.sources.append(source)
                init = segment.init()
                if not s["reader"] or init is not s["init"]:
                    kind = reader_for(init or source.read(0, 65536))
                    if type(s["reader"]) is not kind:
                        if s["reader"]:
                            give(s["reader"].end())
                        s["reader"] = kind(s["want"], clock, keep)
                    s["init"] = init
                    if init:
                        s["reader"].init(init)
                give(s["reader"].read(source), getattr(segment, "shift", 0.0))
        except (Damaged, struct.error, IndexError) as e:
            raise Damaged(segment) from e
        s["seen"] = True
        s["time"] += segment.duration
        s["n"] += 1
        if s["n"] == len(s["segments"]):
            if s["reader"]:
                give(s["reader"].end())
            states.remove(s)
        if open_ and held and all(t["seen"] for t in states):
            begin()
        if not open_:
            out.flush()
            out.tidy()
        step(elapsed + min((t["time"] for t in states), default=s["time"]))
