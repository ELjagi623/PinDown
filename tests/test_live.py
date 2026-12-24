"""Checks the recording of broadcasts, and videos whose sound lies in a file of its own.  Run: python tests/test_live.py"""
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
import urllib.parse

import test_stream as S
from app import core, manager, stream

PACE = 0.7                                  # seconds until the broadcast has one more segment


class Station:
    """A broadcast with the six segments of the sample, of which only the last three are listed."""

    def __init__(self, folder="ts", end=True, window=3, encrypted=False, gone=False):
        self.began, self.folder, self.end, self.window, self.encrypted, self.gone = time.time(), folder, end, window, encrypted, gone
        self.count = 6

    def __call__(self, site, path, query):
        if path == "key":
            return 200, S.KEY
        if path == "live/list.m3u8":
            if self.gone:
                return 404, b""
            n = min(int((time.time() - self.began) / PACE) + 1, self.count)
            first = max(0, n - self.window)
            head = f"#EXT-X-MEDIA-SEQUENCE:{first}\n" + ('#EXT-X-KEY:METHOD=AES-128,URI="/key",IV=0x' + S.IV.hex() + "\n" if self.encrypted else "")
            if self.folder == "fmp4":
                head += '#EXT-X-MAP:URI="/fmp4/init.mp4"\n'
            ext = "m4s" if self.folder == "fmp4" else "ts"
            over = self.end and n == self.count
            return 200, S.playlist([f"/{self.folder}/s{k}.{ext}" for k in range(first, n)], head, "#EXT-X-ENDLIST\n" if over else "")
        if self.encrypted and re.fullmatch(r"ts/s\d\.ts", path):
            return 200, S.encrypt(S.SAMPLE[path])


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="pindown-live-")
        S.Site.files, S.Site.special, S.Site.ranges, S.Site.delay, S.Site.seen = dict(S.SAMPLE), None, True, 0, []
        S.Site.lock = threading.Lock()

    def tearDown(self):
        S.Site.special = None
        shutil.rmtree(self.dir, ignore_errors=True)

    def job(self, **k):
        _, files = stream.look_up(S.BASE + "live/list.m3u8", None, "Lecture")
        self.assertTrue(files[0].live)
        self.assertEqual(files[0].size, 0)
        job = stream.LiveDownload(files, self.dir, **k)
        job.start()
        return job

    def video(self, job, seconds):
        job.thread.join(40)
        self.assertEqual((job.stage, job.error and (job.error.key, job.error.values)), ("finished", None))
        path = job.entries[0].target
        self.assertEqual(os.listdir(self.dir), [os.path.basename(path)])
        v, a = (S.read_mp4(path)["tracks"][k] for k in ("vide", "soun"))
        self.assertAlmostEqual(v["end"], seconds, delta=0.3)
        self.assertAlmostEqual(a["end"], seconds, delta=0.3)
        self.assertEqual(S.decoded(path), "")

    def test_until_it_ends(self):
        for folder, encrypted in (("ts", False), ("fmp4", False), ("ts", True)):
            with self.subTest(folder=folder, encrypted=encrypted):
                S.Site.special = Station(folder, encrypted=encrypted)
                job = self.job()
                time.sleep(1)
                s = job.snapshot()
                self.assertEqual((s["stage"], s["total"]), ("downloading", 0))
                self.assertGreater(s["recorded"], 1)
                self.video(job, 12)
                os.remove(job.entries[0].target)

    def test_until_the_user_has_enough(self):
        S.Site.special = Station(end=False)
        job = self.job()
        while job.snapshot()["recorded"] < 6:
            time.sleep(0.05)
        job.finish()
        job.thread.join(20)
        seconds = job.snapshot()["recorded"]
        self.assertLess(seconds, 11)
        self.video(job, seconds)

    def test_an_interruption(self):
        """PinDown was closed meanwhile; one part of the broadcast is missing."""
        S.Site.special = Station(end=False, window=2)
        first = self.job()
        time.sleep(0.4)
        first.stop()
        first.thread.join(10)
        self.assertEqual(first.stage, "paused")
        time.sleep(PACE * 3)
        S.Site.special.end = True
        second = self.job()
        self.video(second, second.snapshot()["recorded"] and sum(r["d"] for r in second.log["tracks"][0]) if not second.thread.join(20) else 0)
        self.assertLess(second.snapshot()["recorded"], 12)

    def test_in_the_list(self):
        settings = {"folder": self.dir, "sort": "off", "at_once": "3", "helpers": "off", "limit": "0"}
        core.HOME = os.path.join(self.dir, "home")
        m = manager.Manager(settings)
        S.Site.special = Station(end=False)
        link = S.BASE + "live/list.m3u8"
        m.look_up(link)
        id = m.add(link, name="Talk.mp4")["id"]

        def until(f):
            end = time.time() + 30
            while not f() and time.time() < end:
                time.sleep(0.05)
            self.assertTrue(f(), m._task(id))
        until(lambda: (m.state()["live"].get(id) or {}).get("recorded") or 0 > 3)
        m.close()                                       # the program ends in the middle, and the broadcast too
        S.Site.special.gone = True
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".mp4")], [])
        m = manager.Manager(settings)
        try:
            until(lambda: m._task(id)["status"] in ("finished", "error"))
            self.assertEqual((m._task(id)["status"], m._task(id)["error"]), ("finished", None), m._task(id))
            self.assertTrue(os.path.isfile(os.path.join(self.dir, "Talk.mp4")))
            S.Site.special = Station(end=False)
            m.found.clear()
            m.look_up(link)
            two = m.add(link, name="Two.mp4")["id"]
            until(lambda: (m.state()["live"].get(two) or {}).get("recorded"))
            m.pause(two)                                # "pause" ends the recording
            until(lambda: m._task(two)["status"] == "finished")
        finally:
            m.close()

    def test_picture_and_sound_apart(self):
        for i, name in ((0, "picture"), (1, "sound")):
            S.Site.files[f"two/{name}.m4s"] = b"".join(S.SAMPLE[n] for n in sorted(S.SAMPLE) if re.fullmatch(rf"dash/(init-stream{i}|chunk-stream{i}-\d+)\.m4s", n)
                                                       and "init" in n) + b"".join(S.SAMPLE[n] for n in sorted(S.SAMPLE) if f"chunk-stream{i}" in n)
        link = S.BASE + "two/picture.m4s?a=1&b=2#sound=" + urllib.parse.quote(S.BASE + "two/sound.m4s?c=3", safe="") + "&length=12"
        self.assertTrue(stream.is_stream(link))
        _, files = stream.look_up(link, None, "A talk")
        self.assertEqual(files[0].size, len(S.Site.files["two/picture.m4s"]) + len(S.Site.files["two/sound.m4s"]))
        job = stream.StreamDownload(files, self.dir)
        job.start()
        self.video(job, 12)
        self.assertEqual({q for p, q, _ in S.Site.seen if p == "two/sound.m4s"}, {"c=3"})
        for bad in ("#sound=ftp%3A%2F%2Fx", "#sound=" + S.BASE):
            self.assertFalse(stream.is_stream(S.BASE + "x" + bad))

    def test_only_the_sound(self):
        S.Site.files["hls/a.m3u8"] = S.playlist([f"/dash/chunk-stream1-0000{n}.m4s" for n in range(1, 8)], '#EXT-X-MAP:URI="/dash/init-stream1.m4s"\n')
        S.Site.files["hls/v.m3u8"] = S.playlist([f"/dash/chunk-stream0-0000{n}.m4s" for n in range(1, 7)], '#EXT-X-MAP:URI="/dash/init-stream0.m4s"\n')
        S.Site.files["hls/m.m3u8"] = (b'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="en",DEFAULT=YES,URI="a.m3u8"\n'
                                      b'#EXT-X-STREAM-INF:BANDWIDTH=90000,RESOLUTION=320x180,CODECS="avc1.64000c,mp4a.40.2",AUDIO="a"\nv.m3u8\n')
        for path in ("hls/m.m3u8", "dash/m.mpd"):
            _, files = stream.look_up(S.BASE + path, None, "Talk")
            self.assertEqual((files[0].qualities[-1]["key"], files[0].path), ("audio", "Talk.mp4"))
            files[0].choose("audio")
            link = files[0].link_for("audio")
            self.assertEqual(files[0].path, "Talk.m4a")
            again = stream.look_up(link, None, "Talk")[1]
            self.assertEqual((again[0].path, again[0].quality), ("Talk.m4a", "audio"))
            job = stream.StreamDownload(again, self.dir)
            job.start()
            job.thread.join(20)
            self.assertEqual((job.stage, job.error), ("finished", None))
            self.assertEqual(list(S.read_mp4(job.entries[0].target)["tracks"]), ["soun"])
            self.assertEqual(S.decoded(job.entries[0].target), "")
            os.remove(job.entries[0].target)


if __name__ == "__main__":
    unittest.main()
