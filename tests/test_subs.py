"""Checks the subtitles that are saved beside streaming videos, against the small local site of test_stream.py.
If ffmpeg is installed, it makes one of the samples and reads the results as well.  Run: python tests/test_subs.py"""
import gzip
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import test_stream as S
from app import core, manager, mp4, stream, subs, window

SAMPLE, Site, BASE = S.SAMPLE, S.Site, S.BASE
FIRST = subs._first_picture(SAMPLE["ts/s0.ts"])         # what the clock of the sample says at its first picture
TICKS = round(FIRST * 90000)
HEAD = "WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:%d,LOCAL:00:00:00.000\n\n"


def stamp(t):
    return f"{int(t) // 3600:02d}:{int(t) // 60 % 60:02d}:{t % 60:06.3f}"


def vtt(*cues, ticks=TICKS, head=None):
    return ((HEAD % ticks if head is None else head) + "".join(f"{stamp(a)} --> {stamp(b)} line:90%\n{text}\n\n" for a, b, text in cues)).encode()


def cues_of(path):
    with open(path, "rb") as f:
        text = f.read().decode("utf-8")
    out = []
    for n, block in enumerate(text.strip().split("\n\n") if text.strip() else (), 1):
        number, times, *lines = block.split("\n")
        assert int(number) == n
        a, b = ((int(m[0]) * 3600 + int(m[1]) * 60 + int(m[2]) + int(m[3]) / 1000) for m in re.findall(r"(\d+):(\d\d):(\d\d),(\d{3})", times))
        out.append((round(a, 3), round(b, 3), "\n".join(lines)))
    return out


def master(*media, body="ts/i.m3u8"):
    lines = [f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",{m}' for m in media]
    return ("#EXTM3U\n" + "\n".join(lines) + '\n#EXT-X-STREAM-INF:BANDWIDTH=300000,RESOLUTION=640x360,CODECS="avc1.64001e,mp4a.40.2",'
            f'SUBTITLES="s"\n{body}\n').encode()


ENGLISH, GERMAN = 'NAME="English",LANGUAGE="en",URI="en.m3u8"', 'NAME="Deutsch",LANGUAGE="de",URI="de.m3u8"'
TTML = ('<?xml version="1.0" encoding="UTF-8"?><tt xmlns="http://www.w3.org/ns/ttml" xmlns:tts="http://www.w3.org/ns/ttml#styling" '
        'xmlns:ttp="http://www.w3.org/ns/ttml#parameter" ttp:frameRate="25" ttp:tickRate="10000000" xml:lang="en">'
        '<head><styling><style xml:id="i" tts:fontStyle="italic"/></styling></head><body><div>%s</div></body></tt>')


def text_track(codec, samples, scale=1000, start=0, setup=True):
    """A piece of fragmented MP4 with [(length, bytes)]."""
    entry = mp4.box(codec, bytes(6), b"\0\1", mp4.box(b"vttC", b"WEBVTT") if codec == b"wvtt" else b"http://www.w3.org/ns/ttml\0\0\0")
    moov = mp4.box(b"moov", mp4.box(b"mvex", mp4.full(b"trex", 0, 0, struct.pack(">5I", 1, 1, 0, 0, 0))), mp4.box(
        b"trak", mp4.full(b"tkhd", 0, 3, struct.pack(">III", 0, 0, 1), bytes(68)), mp4.box(
            b"mdia", mp4.full(b"mdhd", 0, 0, struct.pack(">IIII", 0, 0, scale, 0)), mp4.full(b"hdlr", 0, 0, bytes(4), b"text", bytes(13)),
            mp4.box(b"minf", mp4.box(b"stbl", mp4.full(b"stsd", 0, 0, struct.pack(">I", 1), entry))))))
    rows = b"".join(struct.pack(">II", n, len(d)) for n, d in samples)
    make = lambda at: mp4.box(b"moof", mp4.full(b"mfhd", 0, 0, bytes(4)), mp4.box(
        b"traf", mp4.full(b"tfhd", 0, 0x20000, struct.pack(">I", 1)), mp4.full(b"tfdt", 1, 0, struct.pack(">Q", start)),
        mp4.full(b"trun", 0, 0x301, struct.pack(">Ii", len(samples), at), rows)))
    head = mp4.box(b"ftyp", b"iso6", bytes(4)) + moov
    piece = make(len(make(0)) + 8) + mp4.box(b"mdat", *(d for _, d in samples))
    return head + piece if setup else (head, piece)


def cue_box(text):
    return mp4.box(b"vttc", mp4.box(b"sttg", b"line:90%"), mp4.box(b"payl", text.encode()))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pindown-subs-")
        Site.files, Site.special, Site.ranges, Site.delay, Site.seen = dict(SAMPLE), None, True, 0, []
        Site.lock = threading.Lock()
        old = subs.PATIENCE
        subs.PATIENCE = 3
        self.addCleanup(setattr, subs, "PATIENCE", old)

    def tearDown(self):
        Site.special = None
        shutil.rmtree(self.dir, ignore_errors=True)

    def job(self, path="m.m3u8", want="*", name="Film", **k):
        _, files = stream.look_up(BASE + path, k.pop("visitor", None), name)
        files[0].choose(subtitle=want)
        return stream.StreamDownload(files, self.dir, **k)

    def fetch(self, *a, **k):
        job = self.job(*a, **k)
        job.start()
        job.thread.join(40)
        self.assertEqual((job.stage, job.error and (job.error.key, job.error.values)), ("finished", None))
        self.assertFalse([f for f in os.listdir(self.dir) if f.endswith(".parts")], "something was left over")
        return job

    def cues(self, job, n=1):
        return cues_of(job.paths[n])

    def same(self, got, want, off=0.05):
        self.assertEqual([t for *_, t in got], [t for *_, t in want], got)
        for g, w in zip(got, want):
            self.assertLess(max(abs(g[0] - w[0]), abs(g[1] - w[1])), off, (got, want))

    def simple(self, *parts, name="en", **k):
        for i, p in enumerate(parts):
            Site.files[f"{name}{i}.vtt"] = p
        Site.files[f"{name}.m3u8"] = S.playlist([f"{name}{i}.vtt" for i in range(len(parts))], **k)


class HlsTests(Base):
    def six(self, name="en", word="Line"):
        """One cue in each segment, and one that lasts across a border and is in both."""
        all_ = [(2 * i + 0.5, 2 * i + 1.5, f"{word} {i}") for i in range(6)] + [(3.8, 4.4, "Across")]
        self.simple(*(vtt(*(c for c in all_ if c[0] < 2 * i + 2 and c[1] > 2 * i)) for i in range(6)), name=name)
        return sorted(all_)

    def test_segments_and_repeats(self):
        want = self.six()
        self.six("de", "Zeile")
        Site.files["m.m3u8"] = master(ENGLISH, GERMAN)
        _, (f,) = stream.look_up(BASE + "m.m3u8")
        self.assertEqual(f.subtitles, [{"key": "en", "label": "English", "forced": False}, {"key": "de", "label": "Deutsch", "forced": False}])
        job = self.fetch(want="en")
        self.assertEqual(sorted(os.listdir(self.dir)), ["Film.en.srt", "Film.mp4"])
        self.assertEqual((job.paths, job.unsaved), ([os.path.join(self.dir, n) for n in ("Film.mp4", "Film.en.srt")], ""))
        self.same(self.cues(job), want, 0.002)
        self.assertFalse([p for p, *_ in Site.seen if p.startswith("de")])
        job = self.fetch(name="All")
        self.assertEqual([os.path.basename(p) for p in job.paths], ["All.mp4", "All.en.srt", "All.de.srt"])
        Site.seen.clear()
        job = self.fetch(want="", name="None")
        self.assertEqual((job.unsaved, [p for p, *_ in Site.seen if p.startswith(("en", "de"))]), ("", []))
        if S.FFMPEG:
            said = subprocess.run([S.FFMPEG, "-v", "error", "-i", os.path.join(self.dir, "Film.en.srt"), "-f", "srt", "-"], capture_output=True)
            self.assertEqual((said.stdout.count(b"-->"), said.stderr), (len(want), b""))

    def test_clock_with_an_offset_and_its_wrap(self):
        Site.files["m.m3u8"] = master(ENGLISH)
        self.simple(vtt((101, 102, "A"), head="WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:01:40.000,MPEGTS:%d\n\n" % TICKS))
        self.same(self.cues(self.fetch()), [(1, 2, "A")], 0.002)
        for i in range(6):                              # the clock starts again after five seconds
            Site.files[f"w/{i}.ts"] = S.later(SAMPLE[f"ts/s{i}.ts"], (1 << 33) - 5 * 90000 - TICKS)
        Site.files["w/i.m3u8"] = S.playlist([f"{i}.ts" for i in range(6)])
        Site.files["m.m3u8"] = master(ENGLISH, body="w/i.m3u8")
        base = (1 << 33) - 5 * 90000
        self.simple(vtt((1, 2, "before"), ticks=base), *(vtt() for _ in range(3)), vtt((4, 5, "after"), ticks=0), vtt((11, 11.5, "late"), ticks=base))
        self.same(self.cues(self.fetch(name="W")), [(1, 2, "before"), (9, 10, "after"), (11, 11.5, "late")], 0.002)

    def test_shifted_start_without_a_map(self):
        """Without a word the zero of the clock is meant, unless that would lose nearly everything."""
        Site.files["m.m3u8"] = master(ENGLISH)
        self.simple(vtt((FIRST + 1, FIRST + 2, "A"), head="WEBVTT\n\n"))
        self.same(self.cues(self.fetch()), [(1, 2, "A")], 0.002)
        for i in range(6):
            Site.files[f"w/{i}.ts"] = S.later(SAMPLE[f"ts/s{i}.ts"], 90000 * 5000)
        Site.files["w/i.m3u8"] = S.playlist([f"{i}.ts" for i in range(6)])
        Site.files["m.m3u8"] = master(ENGLISH, body="w/i.m3u8")
        self.simple(vtt((1, 2, "A"), (7, 8, "B"), head="WEBVTT\n\n"))
        self.same(self.cues(self.fetch(name="W")), [(1, 2, "A"), (7, 8, "B")], 0.002)

    def test_discontinuity(self):
        """The same clock twice: the place in the list tells which one is meant."""
        parts = [f"ts/s{i}.ts" for i in range(3)]
        Site.files["i.m3u8"] = S.playlist(parts + ["#EXT-X-DISCONTINUITY\n"] + parts)
        Site.files["m.m3u8"] = master(ENGLISH, body="i.m3u8")
        for n in range(2):
            for i in range(3):
                Site.files[f"{n}{i}.vtt"] = vtt((2 * i + 0.5, 2 * i + 1.5, f"{n}.{i}"))
        Site.files["en.m3u8"] = S.playlist(["00.vtt", "01.vtt", "02.vtt", "#EXT-X-DISCONTINUITY\n", "10.vtt", "11.vtt", "12.vtt"])
        want = [(6 * n + 2 * i + 0.5, 6 * n + 2 * i + 1.5, f"{n}.{i}") for n in range(2) for i in range(3)]
        self.same(self.cues(self.fetch()), want)
        Site.files["en.m3u8"] = Site.files["en.m3u8"].replace(b"#EXT-X-DISCONTINUITY\n", b"")       # forgotten there
        self.same(self.cues(self.fetch(name="B")), want)
        self.simple(vtt(*want))                         # a single file for all of it
        self.same(self.cues(self.fetch(name="C")), want)
        self.simple(vtt(*want, head="WEBVTT\n\n"))
        self.same(self.cues(self.fetch(name="D")), want)

    def test_advert_that_is_left_out_and_one_that_stays(self):
        ad = subs._first_picture(SAMPLE["ad/s0.ts"])
        Site.files["i.m3u8"] = S.playlist(["ad/s0.ts", "ad/s1.ts", "#EXT-X-DISCONTINUITY\n"] + [f"ts/s{i}.ts" for i in range(6)])
        Site.files["m.m3u8"] = master(ENGLISH, body="i.m3u8")
        Site.files.update({"ad.vtt": vtt((0.5, 1.5, "Buy"), ticks=round(ad * 90000)), "none.vtt": vtt()})
        for i in range(6):
            Site.files[f"f{i}.vtt"] = vtt((2 * i + 0.5, 2 * i + 1.5, f"{i}"))
        Site.files["en.m3u8"] = S.playlist(["ad.vtt", "none.vtt", "#EXT-X-DISCONTINUITY\n"] + [f"f{i}.vtt" for i in range(6)])
        job = self.fetch()
        film = [(2 * i + 0.5, 2 * i + 1.5, f"{i}") for i in range(6)]
        shift = S.read_mp4(job.paths[0])["tracks"]["vide"]["end"] - 12     # what the file has in front of the film
        self.same(self.cues(job), ([(0.5, 1.5, "Buy")] if shift > 1 else []) + [(a + shift, b + shift, t) for a, b, t in film])
        marks = [(0, None, 0, 0), (4, FIRST, -FIRST, 0)]        # an advert that does not fit into the file
        chunk = lambda lo, a, text: (lo, lo + 2, 0.0, 0, [(a, a + 1, text)])
        self.assertEqual([t for *_, t in subs.fit([chunk(0, FIRST + 0.5, "Buy"), chunk(4, FIRST + 0.5, "Film")], marks)], ["Film"])

    def test_missing_video_segments_do_not_move_the_rest(self):
        want = self.six()
        Site.files["m.m3u8"] = master(ENGLISH)
        del Site.files["ts/s2.ts"]
        self.same([c for c in self.cues(self.fetch()) if c[0] > 6.4], [c for c in want if c[0] > 6.4], 0.002)

    @unittest.skipUnless(core.WINDOWS or sys.platform == "darwin", "uses the cipher of the system")
    def test_encrypted_and_byte_ranges(self):
        want = self.six()
        Site.files["m.m3u8"] = master(ENGLISH)
        Site.files["k"], plain = S.KEY, [Site.files[f"en{i}.vtt"] for i in range(6)]
        for i in range(6):
            Site.files[f"en{i}.vtt"] = S.encrypt(plain[i])
        Site.files["en.m3u8"] = S.playlist([f"en{i}.vtt" for i in range(6)], f'#EXT-X-KEY:METHOD=AES-128,URI="k",IV=0x{S.IV.hex()}\n')
        self.same(self.cues(self.fetch()), want, 0.002)
        Site.files["k"] = b"<html>"                     # the video is not encrypted, and does not care
        job = self.fetch(name="B")
        self.assertEqual((job.unsaved, job.paths), ("failed", [os.path.join(self.dir, "B.mp4")]))
        Site.files["all.vtt"] = b"".join(plain)
        Site.files["en.m3u8"] = S.playlist([x for p in plain for x in (f"#EXT-X-BYTERANGE:{len(p)}\n", "all.vtt")])
        for Site.ranges in (True, False):
            self.same(self.cues(self.fetch(name=f"R{Site.ranges}")), want, 0.002)

    def test_fragments(self):
        """TTML and WebVTT inside MP4, with the clock of the pictures of an fMP4 video."""
        shown = min(s[0] + s[1] for s in next(samples for c, samples in self.pictures()))
        for n, codec in enumerate((b"wvtt", b"stpp")):
            for i in range(6):
                a = 2000 * i
                body = [(500, mp4.box(b"vtte")), (1000, cue_box(f"<i>{i}</i>")), (500, mp4.box(b"vtte"))] if codec == b"wvtt" else \
                    [(2000, (TTML % f'<p begin="{stamp(2 * i + 0.5)}" end="{stamp(2 * i + 1.5)}" style="i">{i}</p>').encode())]
                Site.files["init.mp4"], Site.files[f"t{i}.m4s"] = text_track(codec, body, start=a, setup=False)
            Site.files["m.m3u8"] = master(ENGLISH, body="fmp4/i.m3u8")
            Site.files["en.m3u8"] = S.playlist([f"t{i}.m4s" for i in range(6)], '#EXT-X-MAP:URI="init.mp4"\n')
            self.same(self.cues(self.fetch(name=f"F{n}")), [(2 * i + 0.5 - shown, 2 * i + 1.5 - shown, f"<i>{i}</i>") for i in range(6)], 0.002)

    def pictures(self):
        path = os.path.join(self.dir, "x")
        with open(path, "wb") as f:
            f.write(SAMPLE["fmp4/init.mp4"] + next(SAMPLE[n] for n in sorted(SAMPLE) if n.startswith("fmp4/") and n.endswith("0.m4s")))
        source, r = mp4.Source([path]), mp4.Mp4Reader(("video",), mp4.Clock(), False)
        out = [(c, [(s[0] / c.scale, s[1] / c.scale) for s in samples]) for c, samples in r.read(source)]
        source.close()
        os.remove(path)
        return out

    def test_kept_as_ts(self):
        want = self.six()
        for i in range(6):
            Site.files[f"u/{i}.ts"] = SAMPLE[f"ts/s{i}.ts"].replace(b"\x0f\xe1\x01", b"\x81\xe1\x01")
        Site.files["u/i.m3u8"] = S.playlist([f"{i}.ts" for i in range(6)])
        Site.files["m.m3u8"] = master(ENGLISH, body="u/i.m3u8")
        job = self.fetch()
        self.assertEqual([os.path.basename(p) for p in job.paths], ["Film.ts", "Film.en.srt"])
        self.same(self.cues(job), want, 0.002)

    # ---- trouble

    def test_missing_segments(self):
        want = self.six()
        Site.files["m.m3u8"] = master(ENGLISH, GERMAN)
        del Site.files["en3.vtt"]
        job = self.fetch()                              # and there is no German at all
        self.assertEqual((job.unsaved, [os.path.basename(p) for p in job.paths]), ("partly", ["Film.mp4", "Film.en.srt"]))
        self.same(self.cues(job), [c for c in want if c[2] != "Line 3"], 0.002)
        for i in range(6):
            Site.files.pop(f"en{i}.vtt", None)
        job = self.fetch(name="B")
        self.assertEqual((job.unsaved, job.paths, job.snapshot()["missing"]), ("failed", [os.path.join(self.dir, "B.mp4")], 0))

    def test_a_site_that_never_answers_for_them(self):
        self.six()
        Site.files["m.m3u8"] = master(ENGLISH)
        Site.special = lambda site, path, query: time.sleep(8) if path.startswith("en") and path != "en.m3u8" else None
        began = time.time()
        job = self.fetch()
        self.assertEqual(job.unsaved, "failed")
        self.assertLess(time.time() - began, 10)

    def test_ticket_and_cookies(self):
        want = self.six()
        Site.files["m.m3u8"] = master(ENGLISH)

        def special(site, path, query):
            if "sid=1" not in (site.headers.get("Cookie") or "") or path.endswith((".vtt", ".ts")) and "tok=1" not in query:
                return 403, b""
        Site.special = special
        visitor = core.Visitor([{"name": "sid", "value": "1", "domain": "127.0.0.1", "hostOnly": True}], "https://page.example/", "Mozilla/5.0 X")
        self.same(self.cues(self.fetch("m.m3u8?tok=1", visitor=visitor)), want, 0.002)
        h = next(h for p, _, h in Site.seen if p == "en0.vtt")
        self.assertEqual((h["User-Agent"], h["Origin"]), ("Mozilla/5.0 X", "https://page.example"))

    def test_hostile(self):
        Site.files["m.m3u8"] = master(ENGLISH)
        bomb = '<!DOCTYPE tt [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;">]>' + TTML[38:] % '<p begin="1s" end="2s">&b;</p>'
        zero = gzip.compress(bytes(80 << 20))
        many = text_track(b"wvtt", [(1, b"")]).replace(b"trun\0\0\3\1\0\0\0\1", b"trun\0\0\3\1\xff\xff\xff\xff")
        self.assertIn(b"\xff\xff\xff\xff", many)
        for n, bad in enumerate((bomb.encode(), bomb.encode("utf-16"), zero, many, b"\0" * 500, os.urandom(3000), b"<tt" * 50000, b"<html>no",
                                 text_track(b"stpp", [(10, b"<tt>")]), b"WEBVTT\n\n99:99:99999 --> x\nhm", (TTML % ("<div>" * 3000 + "</div>" * 3000)).encode())):
            self.simple(bad)
            job = self.fetch(name=f"H{n}")
            self.assertEqual((job.unsaved, len(job.paths)), ("failed", 1), n)
        began = time.time()
        self.simple(b"WEBVTT\n\n" + b"00:01.000 --> 00:02.000\n" + b"<" * 200000 + b"\n\n" + b"<i>" * 100000)
        self.fetch(name="Slow")
        self.assertLess(time.time() - began, 8)

    # ---- names

    def test_names(self):
        o = subs.offers([("en", "English", False, 1), ("en", "English", False, 2), ("EN", "English (SDH)", False, 3), ("en", "English", True, 4),
                         ("../../x", "..\\..\\Windows\\x", False, 5), ("", "简体中文", False, 6), ("zh_Hans", "", False, 7), ("", "", False, 8),
                         ("CON:", "a/b\u202e.exe", False, 9)])
        self.assertEqual([x["key"] for x in o], ["en", "EN.2", "en.forced", "Windows-x", "简体中文", "zh-Hans", "und", "a-b-exe"])
        self.assertEqual(o[0]["at"], [1, 2])
        self.assertEqual(len(subs.offers((f"x{i}", "", False, i) for i in range(500))), subs.MOST_OFFERS)

    def test_the_number_is_the_same_and_nothing_is_overwritten(self):
        self.six()
        Site.files["m.m3u8"] = master(ENGLISH)
        mine = os.path.join(self.dir, "Film.en.srt")
        with open(mine, "w") as f:
            f.write("mine")
        self.assertEqual([os.path.basename(p) for p in self.fetch().paths], ["Film (1).mp4", "Film (1).en.srt"])
        with open(mine) as f:
            self.assertEqual(f.read(), "mine")

    def test_not_offered(self):
        self.six()
        Site.files["m.m3u8"] = master(ENGLISH)
        Site.files["ts/i.m3u8"] = Site.files["ts/i.m3u8"].replace(b"#EXT-X-ENDLIST", b"").replace(b"#EXT-X-PLAYLIST-TYPE:VOD", b"")
        _, (f,) = stream.look_up(BASE + "m.m3u8")
        self.assertTrue(f.live)
        self.assertEqual(f.subtitles, [])
        Site.files.update(SAMPLE)
        Site.files["en.m3u8"] = Site.files["en.m3u8"].replace(b"#EXT-X-ENDLIST\n", b"")      # only that of the subtitles forgets its end
        job = self.fetch()
        self.assertFalse(job.remote.live)
        self.assertEqual(len(job.paths), 2)

    def test_link_remembers(self):
        self.six()
        Site.files["m.m3u8"] = master(ENGLISH)
        _, (f,) = stream.look_up(BASE + "m.m3u8")
        _, (g,) = stream.look_up(f.link_for("360p", None, "*"))
        self.assertEqual((g.subtitle, g.quality, g.page_url), ("*", "360p", BASE + "m.m3u8"))


class DashTests(Base):
    def mpd(self, sets, name="s.mpd", periods=1):
        text = SAMPLE["dash/m.mpd"].decode()
        period = re.search(r"<Period.*?</Period>", text, re.S)[0]
        one = period.replace("<Period ", '<Period duration="PT12S" ').replace("</Period>", sets + "</Period>")
        Site.files["dash/" + name] = text.replace(period, one * periods).encode()
        return "dash/" + name

    def test_whole_files(self):
        Site.files["dash/en.vtt"] = vtt((1, 2, "<v Bob>Hello &amp; <b>welcome</b>"), (3, 4, "<i>Two</i>\nlines"), head="WEBVTT\n\n")
        Site.files["dash/de.xml"] = (TTML % '<p begin="00:00:01:05" end="2s">Hallo<br/><span tts:fontStyle="italic">Welt</span></p><p begin="30000000t" dur="1000ms">Zwei</p>').encode()
        path = self.mpd('<AdaptationSet contentType="text" lang="en"><Representation id="e" bandwidth="1" mimeType="text/vtt"><BaseURL>en.vtt</BaseURL></Representation></AdaptationSet>'
                        '<AdaptationSet lang="de" mimeType="application/ttml+xml"><Label>Deutsch</Label><Role schemeIdUri="urn:mpeg:dash:role:2011" value="forced-subtitle"/>'
                        '<Representation id="d" bandwidth="1"><BaseURL>de.xml</BaseURL></Representation></AdaptationSet>'
                        '<AdaptationSet lang="fr" mimeType="application/ttml+xml"><ContentProtection schemeIdUri="x"/><Representation id="f" bandwidth="1"/></AdaptationSet>'
                        '<AdaptationSet contentType="image" mimeType="image/jpeg"><Representation id="t" bandwidth="1"/></AdaptationSet>')
        job = self.fetch(path)
        self.assertEqual([(o["key"], o["label"], o["forced"]) for o in job.remote.subtitles], [("en", "", False), ("de.forced", "Deutsch", True)])
        self.assertEqual([os.path.basename(p) for p in job.paths], ["Film.mp4", "Film.en.srt", "Film.de.forced.srt"])
        self.same(self.cues(job), [(1, 2, "Hello & welcome"), (3, 4, "<i>Two</i>\nlines")], 0.09)
        self.same(self.cues(job, 2), [(1.2, 2, "Hallo\n<i>Welt</i>"), (3, 4, "Zwei")], 0.09)

    def test_segments_in_mp4_and_periods(self):
        """Both kinds; the times of the TTML count from the start of the track, or from that of each part."""
        for i in range(6):
            offset = 100_000                            # taken off again by the list
            start = offset + 2000 * i
            Site.files["dash/v-init"], Site.files[f"dash/v{i + 1}"] = text_track(b"wvtt", [(1000, cue_box("long")), (1000, cue_box("long") + cue_box(str(i)))], start=start, setup=False)
            whole = (TTML % f'<p begin="{100 + 2 * i}s" end="{101 + 2 * i}s">{i}</p>').encode()
            part = (TTML % f'<p begin="0s" end="1s">{i}</p>').encode()
            Site.files["dash/t-init"], Site.files[f"dash/t{i + 1}"] = text_track(b"stpp", [(2000, whole)], start=start, setup=False)
            Site.files["dash/p-init"], Site.files[f"dash/p{i + 1}"] = text_track(b"stpp", [(2000, part)], start=start, setup=False)
        one = lambda c, codec, lang: (f'<AdaptationSet mimeType="application/mp4" codecs="{codec}" lang="{lang}"><Representation id="{lang}" bandwidth="1">'
                                      f'<SegmentTemplate timescale="1000" duration="2000" presentationTimeOffset="100000" initialization="{c}-init" media="{c}$Number$"/></Representation></AdaptationSet>')
        job = self.fetch(self.mpd(one("v", "wvtt", "en") + one("t", "stpp.ttml.im1t", "de") + one("p", "stpp", "fr"), periods=2))
        self.assertEqual((job.unsaved, len(job.paths)), ("", 4))
        got = self.cues(job)
        self.assertEqual([t for *_, t in got].count("long"), 1, "the same words that go on are one cue")
        self.same([c for c in got if c[2] != "long"], [(p + 2 * i + 1, p + 2 * i + 2, str(i)) for p in (0, 12) for i in range(6)], 0.12)
        for n in (2, 3):
            self.same(self.cues(job, n), [(p + 2 * i, p + 2 * i + 1, str(i)) for p in (0, 12) for i in range(6)], 0.12)

    @unittest.skipUnless(S.FFMPEG, "needs ffmpeg")
    def test_sample_of_ffmpeg(self):
        srt, out = os.path.join(self.dir, "a.srt"), os.path.join(self.dir, "a.mp4")
        with open(srt, "w", encoding="utf-8") as f:
            f.write("1\n00:00:01,000 --> 00:00:02,000\nHello <i>there</i>\n\n2\n00:00:03,500 --> 00:00:05,000\n你好\n第二行\n\n")
        r = subprocess.run([S.FFMPEG, "-v", "error", "-i", srt, "-c:s", "ttml", "-movflags", "+cmaf", "-frag_duration", "2000000", out], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out, "rb") as f:
            Site.files["dash/f.mp4"] = f.read()
        os.remove(srt), os.remove(out)
        job = self.fetch(self.mpd('<AdaptationSet mimeType="application/mp4" codecs="stpp" lang="zh"><Representation id="z" bandwidth="1"><BaseURL>f.mp4</BaseURL></Representation></AdaptationSet>'))
        self.assertEqual([re.sub("</?i>", "", t) for *_, t in self.cues(job)], ["Hello there", "你好\n第二行"])
        self.same([(a, b, "") for a, b, _ in self.cues(job)], [(1, 2, ""), (3.5, 5, "")], 0.09)


class ListTests(HlsTests):
    """In the list of downloads: the files stay together."""

    def setUp(self):
        super().setUp()
        core.helpers[:] = []
        core.find_phones, core.wake, core.tell = lambda: ([], "phone_none"), lambda s, asleep=False: None, lambda device, title: None
        core.HOME = os.path.join(self.dir, "home")
        self.m = self.open()
        self.six(), self.six("de", "Zeile")
        Site.files["m.m3u8"] = master(ENGLISH, GERMAN)

    def tearDown(self):
        self.m.close()
        super().tearDown()

    def open(self):
        return manager.Manager({"folder": self.dir, "sort": "off", "at_once": "3"}, lambda t: None)

    def add(self, want="*", **k):
        link = BASE + "m.m3u8"
        self.m.look_up(link)
        return self.m.add(self.m.choose(link, None, None, want), **{"name": "Film.mp4", **k})["id"]

    def until(self, id, *status):
        end = time.time() + 40
        while time.time() < end:
            t = self.m._task(id)
            if t["status"] in status:
                return t
            time.sleep(0.05)
        self.fail(f"{t['status']} {t['error']}")

    def files(self, folder=""):
        return sorted(n for n in os.listdir(os.path.join(self.dir, folder)) if n not in ("home", "Elsewhere"))

    ALL = ["Film.de.srt", "Film.en.srt", "Film.mp4"]

    def api(self):
        a = window.Api.__new__(window.Api)
        a._list = self.m
        return a

    def test_moved_renamed_sent_deleted(self):
        t = self.until(self.add(), "finished")
        self.assertEqual((self.files(), t["title"], len(t["names"]), t["unsaved"], t["subs"]["keys"]), (self.ALL, "Film.mp4", 1, "", ["en", "de"]))
        self.m.close()
        self.m = self.open()                            # all of it is remembered
        t = self.m._task(t["id"])
        self.m.place(t["id"], name="Other.mp4")
        self.assertEqual((self.files(), t["title"]), (["Other.de.srt", "Other.en.srt", "Other.mp4"], "Other.mp4"))
        os.mkdir(os.path.join(self.dir, "Elsewhere"))
        there = os.path.join(self.dir, "Elsewhere", "Other.en.srt")
        open(there, "w").close()
        self.m.place(t["id"], folder=os.path.dirname(there))
        self.assertEqual((self.files(), self.files("Elsewhere")), ([], ["Other (2).de.srt", "Other (2).en.srt", "Other (2).mp4", "Other.en.srt"]))
        self.assertTrue(all(map(os.path.exists, t["paths"])))
        a, sent, opened, binned = self.api(), [], [], []
        a.send_files = lambda device, paths: sent.append(paths)
        a.send_task("x", t["id"])
        with mock.patch.object(window, "_open", opened.append), mock.patch.object(window, "_to_recycle_bin", lambda p: binned.append(p) or True):
            a.open_file(t["id"])
            paths = list(t["paths"])
            a.trash(t["id"])
        self.assertEqual((sent, opened, binned), ([paths], paths[:1], [paths]))

    def test_only_a_subtitle_is_gone(self):
        t = self.until(self.add(), "finished")
        id, (film, en, de) = t["id"], t["paths"]
        before, stat = cues_of(en), os.stat(film).st_mtime_ns
        self.assertEqual([self.api().gone([id], a) for a in ("open", "open_with", "verify")], [None] * 3)
        a = self.api()
        self.assertEqual(a.checksum_info(id)["name"], "Film.mp4")
        with open(film, "rb") as f:
            good = hashlib.sha256(f.read()).hexdigest()
        ask = a.checksum_start(id, good)["ask"]         # the video is meant, not what lies beside it
        end = time.time() + 10
        while "sha256" not in a.checksum_state(ask) and time.time() < end:
            time.sleep(0.05)
        self.assertEqual((a.checksum_state(ask)["match"], t["check"]), (True, "ok"))
        os.remove(en)
        self.assertEqual([self.api().gone([id], a) for a in ("open", "open_with", "verify")], [None] * 3)
        self.assertEqual(self.api().gone([id], "send")["items"][0]["missing"], 1)
        Site.seen.clear()
        self.assertEqual(self.m.fetch_again(id), id)
        t = self.until(id, "finished")
        self.assertEqual((t["paths"], self.files(), t["title"], "redo" in t), ([film, en, de], self.ALL, "Film.mp4", False))
        self.assertEqual((cues_of(en), os.stat(film).st_mtime_ns), (before, stat))
        self.assertGreater(t["size"], 10000)
        self.assertEqual(t["check"], "ok")
        self.assertFalse([p for p, _, h in Site.seen if p.startswith("de") or p.endswith(".ts") and h.get("Range") != "bytes=0-0"])

    def test_a_video_that_is_fetched_anew_takes_its_subtitles_along(self):
        """It did not match the user's checksum: both are replaced, without a number."""
        t = self.until(self.add(), "finished")
        with open(t["paths"][1], "w") as f:
            f.write("old")
        self.m.fetch_again(t["id"], bad=True)
        t = self.until(t["id"], "finished")
        self.assertEqual((self.files(), len(cues_of(t["paths"][1]))), (self.ALL, 7))

    def test_only_the_video_is_gone(self):
        t = self.until(self.add(), "finished")
        id, paths = t["id"], list(t["paths"])
        os.remove(paths[0])
        with mock.patch.object(window, "_open", self.fail):
            self.assertEqual(self.api().open_file(id)["error"]["key"], "file_gone")
        self.assertEqual(self.api().gone([id], "open")["items"][0]["missing"], 1)
        with open(paths[1], "a") as f:
            f.write("mine")                             # what is there is left alone
        self.m.fetch_again(id)
        t = self.until(id, "finished")
        self.assertEqual((t["paths"], self.files()), (paths, self.ALL))
        with open(paths[1]) as f:
            self.assertTrue(f.read().endswith("mine"))
        for p in paths:
            os.remove(p)
        self.m.fetch_again(id)
        self.assertEqual((self.until(id, "finished")["paths"], self.files()), (paths, self.ALL))

    def test_pause_resume_and_remove(self):
        go = threading.Event()

        def special(site, path, query):                 # one part of the video and one of the subtitles do not come yet
            if path in ("ts/s5.ts", "en5.vtt") and not go.is_set():
                time.sleep(0.2)
                return 503, b""
        Site.special = special
        id = self.add()
        work = os.path.join(self.dir, "Film.mp4.parts")
        end = time.time() + 20
        while time.time() < end and not (os.path.isdir(work) and sum(f.startswith("s-") for f in os.listdir(work)) >= 11):
            time.sleep(0.05)
        self.m.pause(id)
        self.until(id, "paused")
        kept = [f for f in os.listdir(work) if re.fullmatch(r"s-[0-9a-f]{12}-\d{5}", f)]
        self.assertGreaterEqual(len(kept), 11)
        go.set()
        Site.seen.clear()
        self.m.resume(id)
        t = self.until(id, "finished")
        self.assertEqual((self.files(), t["unsaved"]), (self.ALL, ""))
        self.assertLessEqual(sum(p.endswith(".vtt") for p, *_ in Site.seen), 1)
        self.m.remove(id)
        self.assertEqual(self.files(), self.ALL)        # finished files stay
        go.clear()
        id = self.add(name="Next.mp4")
        while not os.path.isdir(os.path.join(self.dir, "Next.mp4.parts")):
            time.sleep(0.05)
        self.m.remove(id)
        end = time.time() + 20
        while self.files() != self.ALL and time.time() < end:
            time.sleep(0.1)
        self.assertEqual(self.files(), self.ALL)

    def test_the_note_and_the_choice(self):
        del Site.files["en.m3u8"]
        t = self.until(self.add("en"), "finished")
        self.assertEqual((t["unsaved"], t["error"], self.files()), ("failed", None, ["Film.mp4"]))
        a = self.api()
        self.assertEqual([o["key"] for o in a._qualities(self.m.found[BASE + "m.m3u8"][1][0])["subtitles"]], ["en", "de"])

    def test_a_new_address(self):
        """The wish for subtitles is kept when a link has expired."""
        t = self.until(self.add("de", start=time.time() + 3600), "waiting")
        Site.files["n.m3u8"] = Site.files["m.m3u8"]
        self.m.look_up(BASE + "n.m3u8")
        self.m.relink(t["id"], BASE + "n.m3u8")
        t = self.until(t["id"], "finished", "error")
        self.assertEqual((t["link"], self.files()), (BASE + "n.m3u8#subtitles=de", ["Film.de.srt", "Film.mp4"]))


def load_tests(loader, tests, pattern):
    """The list borrows only the helpers of HlsTests, not its tests."""
    out = unittest.TestSuite()
    for c in (HlsTests, DashTests, ListTests):
        out.addTests(c(n) for n in loader.getTestCaseNames(c) if n in vars(c))
    return out


if __name__ == "__main__":
    unittest.main()
