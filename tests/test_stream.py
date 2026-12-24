"""Checks video downloads (HLS and DASH) against a small local site. No internet or phone needed.

tests/stream_sample.zip holds a few seconds of moving test pictures and beeps in all the ways websites deliver video.
If ffmpeg is installed, the results are decoded as well.
Run: python tests/test_stream.py
"""
import ctypes
import http.server
import os
import re
import shutil
import struct
import subprocess
import socketserver
import sys
import tempfile
import threading
import time
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from app import core, mp4, stream  # noqa: E402

with zipfile.ZipFile(os.path.join(ROOT, "tests", "stream_sample.zip")) as z:
    SAMPLE = {n: z.read(n) for n in z.namelist()}
KEY, IV = bytes(range(16)), bytes(range(16, 32))
FFMPEG = shutil.which("ffmpeg")
core.SITE_PATIENCE = 6


def encrypt(data):
    """AES-128-CBC by the system, the opposite of stream._aes_cbc."""
    data += bytes([16 - len(data) % 16]) * (16 - len(data) % 16)
    if not core.WINDOWS:
        out, size = ctypes.create_string_buffer(len(data)), ctypes.c_size_t
        assert not ctypes.CDLL("/usr/lib/libSystem.dylib").CCCrypt(0, 0, 0, KEY, size(16), IV, data, size(len(data)), out, size(len(data)), ctypes.byref(size()))
        return out.raw
    lib, a, k, got = ctypes.WinDLL("bcrypt"), ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_ulong()
    mode, out = "ChainingModeCBC\0".encode("utf-16-le"), ctypes.create_string_buffer(len(data))
    lib.BCryptOpenAlgorithmProvider(ctypes.byref(a), ctypes.c_wchar_p("AES"), None, 0)
    lib.BCryptSetProperty(a, ctypes.c_wchar_p("ChainingMode"), mode, len(mode), 0)
    lib.BCryptGenerateSymmetricKey(a, ctypes.byref(k), None, 0, KEY, 16, 0)
    lib.BCryptEncrypt(k, data, len(data), None, ctypes.create_string_buffer(IV, 16), 16, out, len(data), ctypes.byref(got), 0)
    return out.raw


def later(data, ticks):
    """The same MPEG-TS with all times moved."""
    out = bytearray(data)
    for at in range(0, len(out), 188):
        start = at + 4 + (1 + out[at + 4] if out[at + 3] & 0x20 else 0)
        if out[at + 1] & 0x40 and out[start:start + 3] == b"\0\0\1":
            for i in range(start + 9, start + 9 + 5 * (out[start + 7] >> 6).bit_count(), 5):
                b = out[i:i + 5]
                t = (b[0] >> 1 & 7) << 30 | b[1] << 22 | b[2] >> 1 << 15 | b[3] << 7 | b[4] >> 1
                t = (t + ticks) % (1 << 33)
                out[i:i + 5] = bytes([b[0] & 0xF1 | t >> 30 << 1, t >> 22 & 255, t >> 14 & 254 | 1, t >> 7 & 255, t << 1 & 254 | 1])
    return bytes(out)


def playlist(parts, head="", foot="#EXT-X-ENDLIST\n"):
    return ("#EXTM3U\n#EXT-X-TARGETDURATION:2\n" + head + "".join(
        p if p.startswith("#") else f"#EXTINF:2.0,\n{p}\n" for p in parts) + foot).encode()


class Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", **h):
        self.send_response(code)
        for k, v in h.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path, _, query = self.path[1:].partition("?")
        with Site.lock:
            Site.seen.append((path, query, dict(self.headers)))
        time.sleep(Site.delay)
        special = Site.special and Site.special(self, path, query)
        if special:
            return None if special is True else self.reply(*special[:1], *special[1:2], **(special[2] if special[2:] else {}))
        body = Site.files.get(path)
        if body is None:
            return self.reply(404)
        m = re.match(r"bytes=(\d+)-(\d*)$", self.headers.get("Range") or "")
        if not m or not Site.ranges:
            return self.reply(200, body, **({"Accept_Ranges": "bytes"} if Site.ranges else {}))
        lo, hi = int(m[1]), min(int(m[2] or len(body)), len(body) - 1)
        self.reply(206, body[lo:hi + 1], Content_Range=f"bytes {lo}-{hi}/{len(body)}")


class Quiet(http.server.ThreadingHTTPServer):

    def server_bind(self):                      # the usual one asks the network for this computer's name, which takes long on a Mac
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
    daemon_threads, request_queue_size = True, 64

    def handle_error(self, *a):
        pass


server = Quiet(("127.0.0.1", 0), Site)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}/"


def read_mp4(path):
    """Follow the tables of an mp4 the way a player does and check that they lead to whole pictures."""
    with open(path, "rb") as f:
        d = f.read()
    top = [(n, a, b) for n, a, b in mp4.boxes(d)]
    names = [n for n, _, _ in top]
    out = {"front": names.index(b"moov") < names.index(b"mdat"), "tracks": {}}
    moov, mdat = (next((a, b) for n, a, b in top if n == k) for k in (b"moov", b"mdat"))
    for name, a, b in mp4.boxes(d, *moov):
        if name != b"trak":
            continue
        at = lambda p: (mp4.find(d, p, a, b) or (None,))[0]
        rows = lambda p, form, skip=8: list(struct.iter_unpack(form, d[(i := at("mdia/minf/stbl/" + p)) + skip:i + skip + struct.calcsize(form)
                                            * int.from_bytes(d[i + skip - 4:i + skip], "big")])) if at("mdia/minf/stbl/" + p) else []
        kind = d[at("mdia/hdlr") + 8:at("mdia/hdlr") + 12].decode()
        scale = int.from_bytes(d[at("mdia/mdhd") + 20:at("mdia/mdhd") + 24], "big")
        sizes = [s for s, in rows("stsz", ">I", 12)]
        times, t = [], 0
        for count, step in rows("stts", ">II"):
            for _ in range(count):
                times.append(t)
                t += step
        offsets = [o for count, o in rows("ctts", ">Ii") for _ in range(count)] or [0] * len(sizes)
        edits, i = [], at("edts/elst")
        for k in range(int.from_bytes(d[i + 4:i + 8], "big")):
            edits.append(struct.unpack_from(">qq", d, i + 8 + 20 * k))
        start = next(m for _, m in edits if m >= 0) - sum(l for l, m in edits if m < 0) * scale // 1000
        chunks, places = rows("stsc", ">III"), [p for p, in rows("stco", ">I")]
        data, n, order = [], 0, []
        for c, place in enumerate(places, 1):
            count = next(k for first, k, _ in reversed(chunks) if first <= c)
            order.append((place, times[n] / scale))
            for size in sizes[n:n + count]:
                assert mdat[0] <= place and place + size <= mdat[1]
                data.append(d[place:place + size])
                place, n = place + size, n + 1
        assert n == len(sizes) == len(times) == len(offsets), "tables do not agree"
        entry = at("mdia/minf/stbl/stsd") + 8
        codec = d[entry + 4:entry + 8].decode()
        if codec in ("avc1", "hvc1"):
            for s in data:
                i = 0
                while i < len(s):
                    i += 4 + int.from_bytes(s[i:i + 4], "big")
                assert i == len(s), "broken picture"
        shown = sorted((t + o - start) / scale for t, o in zip(times, offsets))
        out["tracks"][kind] = {"codec": codec, "count": n, "shown": shown, "end": shown[-1] + (t - times[-1]) / scale,
                               "size": struct.unpack_from(">HH", d, entry + 32), "data": data, "order": order,
                               "keys": [k for k, in rows("stss", ">I")]}
    return out


def decoded(path):
    """What ffmpeg says about a file, or nothing if it is not installed."""
    if FFMPEG:
        said = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-f", "null", "-"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL).stderr
        return "".join(l for l in said.splitlines(True) if not l.startswith("[null @"))     # only about its own output
    return ""


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pindown-stream-")
        Site.files, Site.special, Site.ranges, Site.delay, Site.seen = dict(SAMPLE), None, True, 0, []
        Site.lock = threading.Lock()
        self.part = stream.PART

    def tearDown(self):
        stream.PART = self.part
        Site.special = None
        shutil.rmtree(self.dir, ignore_errors=True)

    def fetch(self, path, visitor=None, before=None, name="A film", **k):
        _, files = stream.look_up(BASE + path, visitor, name)
        if before:
            before(files[0])
        job = stream.StreamDownload(files, self.dir, **k)
        job.start()
        shares = []
        while job.thread.is_alive():
            s = job.snapshot()
            shares.append(s["done"] / s["total"] if s["total"] else 0)
            job.thread.join(0.02)
        self.assertEqual(shares, sorted(shares), "the bar went back")
        self.job = job
        return job

    def film(self, path, video, seconds, codec="avc1", sound="mp4a", **k):
        """Download and check that the result is complete and in step."""
        job = self.fetch(path, **k)
        self.assertIsNone(job.error, job.error and (job.error.key, job.error.values))
        self.assertEqual(job.stage, "finished")
        target = job.entries[0].target
        self.assertFalse([f for f in os.listdir(self.dir) if not f.endswith(".mp4")], "something was left over")
        s = job.snapshot()
        self.assertEqual(s["done"], s["total"])
        got = read_mp4(target)
        v, a = got["tracks"]["vide"], got["tracks"]["soun"]
        self.assertTrue(got["front"])
        self.assertEqual((v["codec"], a["codec"], v["count"]), (codec, sound, video))
        self.assertLess(abs(v["shown"][0]), 0.001)
        self.assertLess(abs(a["shown"][0]), 0.06)
        self.assertLess(abs(v["end"] - seconds), 0.05)
        self.assertLess(abs(a["end"] - seconds), 0.1)
        # Both tracks lie next to each other in the file, so that it plays from slow disks too.
        for t in (v, a):
            self.assertLess(max((y[1] - x[1] for x, y in zip(t["order"], t["order"][1:])), default=0), 1.5)
        self.assertEqual(decoded(target), "")
        return got

    # ---- ways to deliver

    def test_mpeg_ts(self):
        got = self.film("ts/i.m3u8", 300, 12)
        self.assertEqual(got["tracks"]["vide"]["keys"], list(range(1, 300, 25)))
        self.assertEqual(got["tracks"]["vide"]["size"], (160, 90))
        self.assertEqual(os.path.basename(self.job.entries[0].target), "A film.mp4")

    def test_h265(self):
        self.film("hevc/i.m3u8", 150, 6, codec="hvc1")

    def test_mp3(self):
        self.film("mp3/i.m3u8", 150, 6)

    def test_fragments(self):
        self.film("fmp4/i.m3u8", 300, 12)

    def test_dash(self):
        self.film("dash/m.mpd", 300, 12)
        self.assertEqual(self.job.remote.quality, "90p")

    def test_dash_numbers(self):
        """Without a timeline; the list promises one segment too many."""
        text = SAMPLE["dash/m.mpd"].decode()
        text = re.sub(r"<SegmentTimeline>.*?</SegmentTimeline>", "", text, flags=re.S)
        text = re.sub(r'timescale="\d+" ', 'timescale="1000" duration="2000" ', text).replace("PT12.0S", "PT12.1S")
        Site.files["dash/n.mpd"] = text.encode()
        self.film("dash/n.mpd", 300, 12)

    def dash_files(self):
        for i in "01":
            Site.files[f"dash/{i}.mp4"] = SAMPLE[f"dash/init-stream{i}.m4s"] + b"".join(
                SAMPLE[n] for n in sorted(SAMPLE) if n.startswith(f"dash/chunk-stream{i}"))
        return re.sub(r"<SegmentTemplate.*?</SegmentTemplate>", "%s", SAMPLE["dash/m.mpd"].decode(), flags=re.S)

    def test_dash_whole_files(self):
        """One long file per track is fetched in pieces by many connections."""
        text = self.dash_files()
        Site.files["dash/b.mpd"] = (text % ("<BaseURL>0.mp4</BaseURL>", "<BaseURL>1.mp4</BaseURL><SegmentBase/>")).encode()
        stream.PART = 5000
        self.film("dash/b.mpd", 300, 12)
        self.assertGreater(sum(p == "dash/0.mp4" for p, _, _ in Site.seen), 5)

    def test_dash_periods(self):
        text = SAMPLE["dash/m.mpd"].decode()
        period = re.search(r"<Period.*?</Period>", text, re.S)[0]
        one = period.replace("<Period ", '<Period duration="PT12S" ')
        Site.files["dash/two.mpd"] = text.replace(period, one + one).encode()
        self.film("dash/two.mpd", 600, 24)

    def test_byte_ranges(self):
        parts, all_ = [], b""
        for i in range(6):
            d = SAMPLE[f"ts/s{i}.ts"]
            parts += [f"#EXT-X-BYTERANGE:{len(d)}" + (f"@{len(all_)}" if i in (0, 3) else "") + "\n", "all.ts"]
            all_ += d
        Site.files.update({"r/i.m3u8": playlist(parts), "r/all.ts": all_})
        self.film("r/i.m3u8", 300, 12)
        self.assertEqual(self.job.remote.exact, len(all_))
        Site.ranges = False                             # a site that always sends everything
        self.film("r/i.m3u8", 300, 12, name="B")

    @unittest.skipUnless(core.WINDOWS or sys.platform == "darwin", "uses the cipher of the system")
    def test_open_encryption(self):
        Site.files.update({f"e/{i}.ts": encrypt(SAMPLE[f"ts/s{i}.ts"]) for i in range(6)})
        Site.files["e/k"] = KEY
        head = f'#EXT-X-KEY:METHOD=AES-128,URI="k",IV=0x{IV.hex()}\n'
        Site.files["e/i.m3u8"] = playlist([f"{i}.ts" for i in range(6)], head)
        self.film("e/i.m3u8", 300, 12)
        self.assertEqual(sum(p == "e/k" for p, _, _ in Site.seen), 1)
        Site.files["e/k"] = b"<html>only for our player"
        self.assertEqual(self.fetch("e/i.m3u8", name="B").error.key, "protected")
        Site.files["e/k"] = bytes(16)                   # not the real key
        self.assertEqual(self.fetch("e/i.m3u8", name="C").error.key, "protected")

    # ---- choices

    def master(self):
        Site.files["m.m3u8"] = b'''#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="English",DEFAULT=YES,URI="ts/i.m3u8?en"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Deutsch",URI="ts/i.m3u8?de"
#EXT-X-STREAM-INF:BANDWIDTH=300000,RESOLUTION=640x360,CODECS="avc1.64001e,mp4a.40.2",AUDIO="a"
ts/i.m3u8?360
#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x800,CODECS="hvc1.1.6.L93.B0,mp4a.40.2",AUDIO="a"
hevc/i.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1920x800,CODECS="avc1.64001e,mp4a.40.2",AUDIO="a"
ts/i.m3u8?1080
#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=10,URI="x"
'''

    def test_qualities(self):
        self.master()
        _, (f,) = stream.look_up(BASE + "m.m3u8", name="x")
        self.assertEqual([q["label"] for q in f.qualities], ["1080p", "360p", "audio"])
        self.assertEqual((f.quality, f.languages, f.size), ("1080p", ["English", "Deutsch"], 1_500_000))
        self.assertEqual(f.choice.video, "h264")        # plays everywhere, so better than H.265 of the same size
        f.choose("360p", "Deutsch")
        self.assertEqual({q for p, q, _ in Site.seen if p == "ts/i.m3u8"}, {"1080", "en", "360", "de"})
        _, (g,) = stream.look_up(f.link_for("360p", "Deutsch"))
        self.assertEqual((g.quality, g.language), ("360p", "Deutsch"))
        self.film("m.m3u8", 300, 12)                    # picture and sound come from different lists

    def test_names(self):
        for url, name, want in (("ts/i.m3u8", "AC/DC: live?", "AC DC_ live_.mp4"), ("ts/i.m3u8", None, "video.mp4"),
                                ("ts/i.m3u8", "x" * 400, "x" * 120 + ".mp4"), ("ts/i.m3u8", "Talk.m3u8", "Talk.mp4")):
            self.assertEqual(stream.look_up(BASE + url, name=name)[1][0].path, want)
        self.assertTrue(stream.is_stream("https://x.com/a/b.m3u8?t=1") and stream.is_stream("", "application/dash+xml"))
        self.assertFalse(stream.is_stream("https://x.com/a.mp4?u=b.m3u8", "video/mp4"))

    # ---- adverts and jumps

    def test_advert_first(self):
        """The advert has another size and other sound; the film decides about the file."""
        Site.files["i.m3u8"] = playlist(["ad/s0.ts", "ad/s1.ts", "#EXT-X-DISCONTINUITY\n"] + [f"ts/s{i}.ts" for i in range(6)])
        got = self.film("i.m3u8", 380, 16)
        self.assertEqual(got["tracks"]["vide"]["size"], (160, 90))

    def test_same_setup_after_a_break(self):
        Site.files["i.m3u8"] = playlist([f"ts/s{i}.ts" for i in range(3)] + ["#EXT-X-DISCONTINUITY\n"] +
                                        [f"ts/s{i}.ts" for i in range(3)])
        self.film("i.m3u8", 300, 12)

    def test_break_without_a_word(self):
        Site.files["i.m3u8"] = playlist([f"ts/s{i}.ts" for i in (3, 4, 5, 0, 1, 2)])
        self.film("i.m3u8", 300, 12)

    def test_clock_starts_again(self):
        for i in range(6):
            Site.files[f"w/{i}.ts"] = later(SAMPLE[f"ts/s{i}.ts"], (1 << 33) - 5 * 90000)
        Site.files["w/i.m3u8"] = playlist([f"{i}.ts" for i in range(6)])
        self.film("w/i.m3u8", 300, 12)

    def test_something_in_front(self):
        """Some sites hide the video behind the beginning of a picture file."""
        Site.files["p/0.png"] = b"\x89PNG\r\n\x1a\n" + bytes(150) + SAMPLE["ts/s0.ts"]
        Site.files["p/i.m3u8"] = playlist(["0.png"] + [f"../ts/s{i}.ts" for i in range(1, 6)])
        self.film("p/i.m3u8", 300, 12)

    # ---- refusals

    def refused(self, body, name="x.m3u8"):
        Site.files[name] = body if isinstance(body, bytes) else body.encode()
        with self.assertRaises(core.UserError) as e:
            stream.look_up(BASE + name)
        return e.exception.key

    def test_live(self):
        self.assertEqual(self.refused(SAMPLE["dash/m.mpd"].replace(b'"static"', b'"dynamic"'), "x.mpd"), "live_stream")

    def test_protected(self):
        for method in ('SAMPLE-AES,URI="skd://1",KEYFORMAT="com.apple.streamingkeydelivery"',
                       'SAMPLE-AES-CTR,URI="data:,x",KEYFORMAT="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"',
                       'AES-128,URI="k",KEYFORMAT="com.microsoft.playready"', 'SAMPLE-AES,URI="k"'):
            self.assertEqual(self.refused(playlist(["ts/s0.ts"], f"#EXT-X-KEY:METHOD={method}\n")), "protected")
        mark = b'<ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"/><Representation '
        self.assertEqual(self.refused(SAMPLE["dash/m.mpd"].replace(b"<Representation ", mark), "x.mpd"), "protected")
        # The list says nothing, but the setup of the pictures does.
        Site.files["fmp4/init.mp4"] = SAMPLE["fmp4/init.mp4"].replace(b"avc1\0\0\0\0\0\0\0\1", b"encv\0\0\0\0\0\0\0\1")
        self.assertEqual(self.fetch("fmp4/i.m3u8").error.key, "protected")

    def test_no_video_list(self):
        self.assertEqual(self.refused("<html><body>hello"), "web_page")
        self.assertEqual(self.refused("#EXTM3U\nsong.mp3\n"), "stream_unsupported")
        for bad in ("", "hello", "file:///c:/x"):
            with self.assertRaises(core.UserError):
                stream.look_up(bad)
        with self.assertRaises(core.UserError) as e:
            stream.look_up(BASE + "missing.m3u8")
        self.assertEqual(e.exception.key, "not_found")

    def test_unknown_sound_is_kept_as_ts(self):
        for i in range(6):                              # AC-3 according to the table of the tracks
            Site.files[f"u/{i}.ts"] = SAMPLE[f"ts/s{i}.ts"].replace(b"\x0f\xe1\x01", b"\x81\xe1\x01")
        Site.files["u/i.m3u8"] = playlist([f"{i}.ts" for i in range(6)])
        job = self.fetch("u/i.m3u8")
        self.assertIsNone(job.error)
        self.assertEqual(os.listdir(self.dir), ["A film.ts"])
        with open(job.entries[0].target, "rb") as f:
            self.assertEqual(f.read(), b"".join(Site.files[f"u/{i}.ts"] for i in range(6)))

    # ---- trouble

    def test_shaky_site(self):
        tries = {}

        def special(site, path, query):
            if site.headers.get("Range") == "bytes=0-0":
                return None
            n = tries[path] = tries.get(path, 0) + 1
            if path == "ts/s1.ts" and n == 1:           # cut in the middle
                site.send_response(200)
                site.send_header("Content-Length", str(len(SAMPLE[path])))
                site.end_headers()
                site.wfile.write(SAMPLE[path][:9000])
                site.connection.close()
                site.close_connection = True
                return True
            if path == "ts/s2.ts" and n == 1:
                return 503, b"", {"Retry_After": "1"}
            if path == "ts/s3.ts" and n == 1:
                return 200, b"<html>try again"
            if path == "ts/s4.ts" and n < 3:
                return 429, b""
        Site.special = special
        self.film("ts/i.m3u8", 300, 12)
        cut = [h.get("Range") for p, _, h in Site.seen if p == "ts/s1.ts"]
        self.assertIn("bytes=9000-", cut)               # went on where it stopped

    def test_connection_that_hangs(self):
        """One connection never answers: another one fetches the segment instead."""
        hung = []

        def special(site, path, query):
            if path == "ts/s2.ts" and not hung and site.headers.get("Range") != "bytes=0-0":
                hung.append(1)
                time.sleep(9)
                return 404, b""
        Site.special, began = special, time.time()
        self.film("ts/i.m3u8", 300, 12)
        self.assertLess(time.time() - began, 7)

    def test_one_segment_is_missing(self):
        del Site.files["ts/s3.ts"]
        job = self.fetch("ts/i.m3u8")
        self.assertIsNone(job.error)
        self.assertEqual((job.stage, job.missing), ("finished", 1))
        got = read_mp4(job.entries[0].target)["tracks"]
        self.assertEqual(got["vide"]["count"], 250)
        self.assertLess(abs(got["vide"]["end"] - got["soun"]["end"]), 0.1)

    def test_all_segments_are_missing(self):
        for i in range(6):
            del Site.files[f"ts/s{i}.ts"]
        began = time.time()
        self.assertEqual(self.fetch("ts/i.m3u8").error.key, "not_found")
        self.assertLess(time.time() - began, 10)

    def test_tickets_run_out(self):
        """Addresses with a ticket that works for a few requests only; a new list has new ones."""
        used = {}

        def special(site, path, query):
            if path == "t/i.m3u8":
                return 200, playlist([f"{i}.ts?t={time.time_ns()}" for i in range(6)])
            if path.startswith("t/"):
                used[query] = used.get(query, 0) + 1
                fresh = [q for q in used if q == query and int(q[2:]) >= Site.oldest]
                return (200, SAMPLE[f"ts/s{path[2]}.ts"]) if fresh else (403, b"")
        Site.oldest, Site.special = 0, special
        _, files = stream.look_up(BASE + "t/i.m3u8", name="A film")
        Site.oldest = time.time_ns()
        job = stream.StreamDownload(files, self.dir)
        job.start()
        job.thread.join(20)
        self.assertEqual((job.stage, job.error), ("finished", None))

    def test_ticket_of_the_list(self):
        """Segments without a ticket, on a site that wants the one of the list everywhere."""
        Site.special = lambda site, path, query: None if "tok=1" in query else (403, b"")
        self.film("ts/i.m3u8?tok=1", 300, 12)

    def test_cookies(self):
        """Cookies go only where the browser would send them, and never to the disk."""
        def special(site, path, query):
            if path.endswith(".m3u8"):
                return 200, SAMPLE[path], {"Set_Cookie": "pass=77; Path=/ts; HttpOnly"}
            if "pass=77" not in (site.headers.get("Cookie") or ""):
                return 403, b""
        Site.special, Site.delay = special, 0.1
        visitor = core.Visitor([{"name": "sid", "value": "secret1", "domain": "127.0.0.1", "hostOnly": True},
                                {"name": "other", "value": "secret2", "domain": "example.com"}], "https://page.example/watch", "Mozilla/5.0 X")
        found = []

        def look():
            while not found or found[-1] is not None:
                for d, _, fs in os.walk(self.dir):
                    for f in fs:
                        try:
                            with open(os.path.join(d, f), "rb") as h:
                                found.append(b"secret" in h.read() or b"pass=77" in h.read())
                        except OSError:
                            pass
                time.sleep(0.01)
        t = threading.Thread(target=look, daemon=True)
        t.start()
        self.film("ts/i.m3u8", 300, 12, visitor=visitor)
        found.append(None)
        t.join(5)
        self.assertTrue(found and not any(found))
        h = Site.seen[-1][2]
        self.assertEqual(h["User-Agent"], "Mozilla/5.0 X")
        self.assertIn("sid=secret1", h["Cookie"])
        self.assertNotIn("secret2", h["Cookie"])
        self.assertNotIn("watch", h.get("Referer", ""))
        self.assertEqual(visitor.cookies[0][0], "sid")
        self.assertEqual(len(visitor.cookies), 2)       # the caller's own list is left alone

    def test_pause_and_go_on(self):
        workers, stream.WORKERS, Site.delay = stream.WORKERS, 1, 0.15
        try:
            _, files = stream.look_up(BASE + "ts/i.m3u8", name="A film")
            job = stream.StreamDownload(files, self.dir)
            job.start()
            while sum(p.endswith(".ts") for p, _, _ in Site.seen) < 5:
                time.sleep(0.01)
            began = time.time()
            job.stop()
            job.thread.join(10)
            self.assertLess(time.time() - began, 2)
            self.assertEqual((job.stage, job.error), ("paused", None))
            work = os.path.join(self.dir, "A film.mp4.parts")
            kept = [f for f in os.listdir(work) if re.fullmatch(r"0-\d{5}", f)]
            self.assertGreaterEqual(len(kept), 1)
            Site.seen.clear()
            self.film("ts/i.m3u8", 300, 12)             # another visit of the list, as after a restart
            again = [p for p, _, h in Site.seen if p.endswith(".ts") and h.get("Range") != "bytes=0-0"]
            self.assertLessEqual(len(again), 6 - len(kept))
        finally:
            stream.WORKERS = workers

    def test_same_list_again(self):
        """Pause and resume without a restart: the list is not read again."""
        self.master()
        Site.delay, workers, stream.WORKERS = 0.2, stream.WORKERS, 2
        self.addCleanup(setattr, stream, "WORKERS", workers)
        _, files = stream.look_up(BASE + "m.m3u8", name="A film")
        for _ in range(2):
            job = stream.StreamDownload(files, self.dir)
            job.start()
            time.sleep(0.3)
            job.stop()
            job.thread.join(10)
        self.assertEqual((job.stage, job.error), ("paused", None))
        files[0].choose("360p")
        files[0].choose("1080p")
        job = stream.StreamDownload(files, self.dir)
        job.start()
        job.thread.join(20)
        self.assertEqual((job.stage, job.error), ("finished", None))
        s = job.snapshot()
        self.assertEqual(s["done"], s["total"])
        self.assertEqual(read_mp4(job.entries[0].target)["tracks"]["vide"]["count"], 300)

    def test_quality_is_remembered(self):
        self.master()
        Site.delay = 0.1
        _, files = stream.look_up(BASE + "m.m3u8", name="A film")
        files[0].choose("360p")
        job = stream.StreamDownload(files, self.dir)
        job.start()
        time.sleep(0.05)
        job.stop()
        job.thread.join(10)
        self.film("m.m3u8", 300, 12)
        self.assertEqual(self.job.remote.quality, "360p")

    def test_discard(self):
        Site.delay = 0.2
        _, files = stream.look_up(BASE + "ts/i.m3u8", name="A film")
        job = stream.StreamDownload(files, self.dir)
        job.start()
        while not os.path.exists(os.path.join(self.dir, "A film.mp4.parts", "state.json")):
            time.sleep(0.01)
        with self.assertRaises(core.UserError):         # two PinDowns never write the same file
            other = stream.StreamDownload(files, self.dir)
            other.start()
            other.thread.join(5)
            raise other.error
        job.stop()
        job.thread.join(10)
        stream.discard([core.RemoteFile("", "A film.mp4", 0)], self.dir)
        self.assertEqual(os.listdir(self.dir), [])

    def test_existing_file_stays(self):
        open(os.path.join(self.dir, "A film.mp4"), "w").close()
        self.fetch("ts/i.m3u8")
        self.assertEqual(sorted(os.listdir(self.dir)), ["A film (1).mp4", "A film.mp4"])

    # ---- other devices

    def test_helper(self):
        """A second device takes segments too, without the user's cookies. Here it is a local curl."""
        def open_range(device, remote, link, lo, hi):
            extra = remote.visitor.headers(link, cookies=False)
            return subprocess.Popen([core.CURL, "-s", "-N", "-i", "-A", "phone", "-e", extra.get("Referer", ""), "-r", f"{lo}-{hi}", link],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=core.NO_WINDOW)
        fakes = {"find_devices": lambda want=False: (["air:1"], "phone_ready"), "_fits": lambda *a: True,
                 "wake": lambda s, asleep=False: None, "tell": lambda d, title: None, "together": False, "open_range": open_range,
                 "Advisor": type("A", (), {"update": lambda *a: "help", "helping": False})}
        old = {k: getattr(core, k, None) for k in fakes}
        workers, stream.WORKERS, Site.delay = stream.WORKERS, 1, 0.3
        # Every segment twenty times, so that there is enough to do.
        Site.files["i.m3u8"] = playlist([f"ts/s{i % 6}.ts" for i in range(42)])
        try:
            for k, v in fakes.items():
                setattr(core, k, v)
            visitor = core.Visitor([{"name": "sid", "value": "s", "domain": "127.0.0.1"}])
            self.film("i.m3u8", 2100, 84, visitor=visitor)
            s = self.job.snapshot()
            self.assertGreater(s["useful"].get("air:1", 0), 0)
            self.assertEqual(sum(s["useful"].values()), s["done"])
            self.assertFalse([h for _, _, h in Site.seen if h["User-Agent"] == "phone" and "Cookie" in h])
        finally:
            stream.WORKERS = workers
            for k, v in old.items():
                setattr(core, k, v) if v is not None else delattr(core, k)


if __name__ == "__main__":
    unittest.main()
