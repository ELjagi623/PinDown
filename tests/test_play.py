"""Checks playing during the download: with a reader of our own, and with ffmpeg if that is installed. No player is opened.
Run: python tests/test_play.py"""
import hashlib
import http.client
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock

import test_core as T
import test_manager as M
import test_stream as S
import test_torrent as B
from app import core, manager, play, stream, torrent

FFMPEG = shutil.which("ffmpeg")


def film(size=5 * 1024 * 1024, late=True, seconds=40, seed=3):
    """An MP4 file as far as its boxes are concerned, with the index at the end or in front."""
    box = lambda name, body: struct.pack(">I4s", 8 + len(body), name) + body
    mvhd = box(b"mvhd", struct.pack(">IIIII", 0, 0, 0, 1000, seconds * 1000) + bytes(80))
    moov = box(b"moov", mvhd + box(b"trak", random.Random(seed).randbytes(90_000)))
    head = box(b"ftyp", b"isom" + bytes(12))
    mdat = box(b"mdat", random.Random(seed + 1).randbytes(size - len(moov) - len(head) - 8))
    return head + mdat + moov if late else head + moov + mdat


class Reader:
    """What a player does: asks for a part of the file and reads as it likes."""

    def __init__(self, address, lo=0, hi="", **headers):
        u = urllib.parse.urlsplit(address)
        self.c = http.client.HTTPConnection(u.netloc, timeout=60)
        self.c.request("GET", u.path, headers={"Range": f"bytes={lo}-{hi}", **headers})
        self.r = self.c.getresponse()
        self.read = self.r.read

    def close(self):
        self.r.close()
        self.c.close()


class PlayTests(M.ManagerTests):
    def setUp(self):
        super().setUp()
        self.opened, self.told, self.data = [], [], T.DATA
        for what, name, value in ((core, "SOON", 128 * 1024), (play, "LEAST", 256 * 1024)):       # the files here are small
            p = mock.patch.object(what, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.m.player.open = lambda address, name: self.opened.append(address)
        self.m.player.tell = lambda key, values: self.told.append(key)

    def tearDown(self):
        T.DATA = self.data
        super().tearDown()

    def begin(self, name="film.mkv", line=2_000_000, data=None):
        T.DATA, T.Site.line = data or T.DATA, line
        id = self.add(name=name)
        self.wait(lambda: self.live(id).get("plays"), "it cannot be played")
        return id

    def live(self, id):
        return self.m.state()["live"].get(id) or {}

    def wait(self, what, why="it did not happen", seconds=30):
        end = time.time() + seconds
        while not what():
            if time.time() > end:
                self.fail(why)
            time.sleep(0.02)

    def play(self, id):
        self.m.player.play(id)
        self.wait(lambda: self.opened, "no player was opened")
        return self.opened[-1]

    # ---- ordinary files

    def test_all_of_it_arrives_while_it_downloads(self):
        id = self.begin()
        self.assertEqual(self.live(id)["plays"], [(0, "film.mkv")])
        r = Reader(self.play(id))
        self.assertEqual((r.r.status, r.r.getheader("Content-Range"), r.r.getheader("Content-Type")),
                         (206, f"bytes 0-{len(T.DATA) - 1}/{len(T.DATA)}", "video/x-matroska"))
        self.assertLess(self.m._task(id)["done"], len(T.DATA))
        self.assertTrue(r.read() == T.DATA)
        self.same_data(self.until(id, "finished")["paths"][0])

    def test_a_jump_is_served_at_once(self):
        id = self.begin(line=3_000_000, data=random.Random(7).randbytes(24 * 1024 * 1024))
        address, size = self.play(id), len(T.DATA)
        first = Reader(address)
        first.read(100_000)
        first.close()
        at, began = size * 3 // 5, time.time()
        r = Reader(address, at)
        self.assertTrue(r.read(400_000) == T.DATA[at:at + 400_000])
        self.assertLess(time.time() - began, 4)
        self.assertLess(self.m.jobs[id].job.snapshot()["done"], size * 0.75, "it waited until nearly everything was there")
        r.close()
        T.Site.line = 0
        self.same_data(self.until(id, "finished")["paths"][0])

    def test_the_file_grows_where_the_player_reads(self):
        """With a phone that helps as well."""
        core.find_phones, core.range_command = lambda: (["fake"], "phone_ready"), lambda d, *a: T._real_range("pc", *a)
        self.settings["helpers"] = "always"
        id = self.begin(line=1_200_000, data=random.Random(7).randbytes(24 * 1024 * 1024))
        r, job = Reader(self.play(id)), self.m.jobs[id].job
        r.read(1000)
        self.wait(lambda: job.snapshot()["done"] > len(T.DATA) * 0.6)
        with job.lock:
            there, done = 0, job.snapshot()["done"]
            while (more := job.there(0, there)) > 0:
                there += more
        self.assertGreater(there, done * 0.3, "it has gaps")            # in the usual order that is less than a tenth
        self.assertTrue(r.read() == T.DATA[1000:])
        self.until(id, "finished")
        self.assertGreater(self.m._task(id)["phone"], 0)

    def test_without_the_command_nothing_is_different(self):
        with mock.patch.object(core.Download, "_ahead", side_effect=AssertionError), mock.patch.object(core.Download, "steer", side_effect=AssertionError):
            id = self.begin(line=0)
            self.same_data(self.until(id, "finished")["paths"][0])
        self.assertEqual((self.m.player.server, self.m.player.sessions), (None, []))

    def test_pause_and_resume_under_the_player(self):
        id = self.begin(line=1_000_000)
        r = Reader(self.play(id))
        got = r.read(300_000)
        self.m.pause(id)
        self.until(id, "paused")
        more = []
        t = threading.Thread(target=lambda: more.append(r.read()))
        t.start()
        time.sleep(1)
        self.assertFalse(more, "it went on during the pause")
        self.m.resume(id)
        t.join(40)
        self.assertTrue(got + more[0] == T.DATA)
        self.until(id, "finished")

    def test_the_file_is_finished_moved_and_deleted_while_it_is_read(self):
        """On Windows a file that somebody has open could otherwise not get its name."""
        id = self.begin(line=0)
        r = Reader(self.play(id))
        got = r.read(100_000)
        t = self.until(id, "finished")
        self.assertIsNone(t["error"])
        self.m.place(id, os.path.join(self.dir, "elsewhere"))
        got += r.read(3_000_000)
        self.assertTrue(got == T.DATA[:3_100_000])
        self.same_data(self.m._task(id)["paths"][0])
        other = Reader(self.opened[-1], 4_000_000, 4_000_099)        # the address goes on working
        self.assertEqual(other.read(), T.DATA[4_000_000:4_000_100])
        os.remove(self.m._task(id)["paths"][0])
        with self.assertRaises((http.client.HTTPException, OSError)):
            Reader(self.opened[-1], 4_000_000, 4_500_000).read()

    def test_removed_while_it_is_read(self):
        id = self.begin(line=300_000)
        r = Reader(self.play(id))
        r.read(50_000)
        self.m.remove(id)
        with self.assertRaises((http.client.HTTPException, OSError)):
            r.read()
        self.wait(lambda: not self.m.player.sessions and not self.m.player.server, "the server is still there")
        self.wait(lambda: not [n for n in os.listdir(self.dir) if n.startswith("Video") and os.listdir(os.path.join(self.dir, n))], "pieces are left")

    def test_the_index_at_the_end_comes_first(self):
        data = film()
        id = self.begin("film.mp4", 800_000, data)
        self.play(id)
        job = self.m.jobs[id].job
        self.assertGreaterEqual(job.there(0, len(data) - 80_000), 80_000, "the player would have to wait for the index")
        self.assertGreaterEqual(job.there(0, 0), play.LEAST)
        self.assertLess(job.snapshot()["done"], len(data) * 0.8)
        self.assertEqual(self.told, [])

    def test_a_download_that_is_slower_than_the_film(self):
        id = self.begin("film.mp4", 400_000, film(late=False, seconds=4))
        self.play(id)
        self.assertEqual(self.told, ["play_slow"])

    def test_a_site_that_only_sends_whole_files(self):
        T.DATA = film(late=False)
        self.m.look_up(T.BASE + "/norange")
        with mock.patch.object(core.Limiter, "room", lambda self, most: 65536), mock.patch.object(core.Limiter, "take", lambda *a: time.sleep(0.03)):
            id = self.m.add(T.BASE + "/norange", name="film.mp4")["id"]
            self.wait(lambda: self.live(id).get("plays"))
            r = Reader(self.play(id))
            self.assertLess(self.m._task(id)["done"], len(T.DATA))
            self.assertTrue(r.read() == T.DATA)
        self.until(id, "finished")

    def test_waiting_can_be_ended(self):
        id = self.begin(line=60_000)
        self.m.player.play(id)
        self.wait(lambda: self.live(id).get("play") == "preparing")
        self.m.player.stop(id)
        self.assertEqual(self.live(id)["play"], "")
        time.sleep(0.5)
        self.assertEqual((self.opened, self.m.player.sessions), ([], []))

    def test_only_what_can_be_played(self):
        T.Site.line = 1_000_000
        id = self.add(name="setup.zip")
        self.moving(id)
        self.assertEqual(self.live(id)["plays"], [])
        with self.assertRaises(core.UserError):
            self.m.player.play(id)

    def test_a_player_that_asks_for_nothing(self):
        with mock.patch.object(play, "UNOPENED", 1):
            id = self.begin(line=1_000_000)
            self.play(id)
            self.wait(lambda: self.told == ["play_unopened"], self.told, 5)

    # ---- who may ask

    def test_nobody_else_gets_anything(self):
        id = self.begin(line=0)
        address = self.play(id)
        u = urllib.parse.urlsplit(address)
        self.assertEqual(u.hostname, "127.0.0.1")
        self.assertEqual(self.m.player.server.server_address[0], "127.0.0.1")

        def ask(path=u.path, method="GET", **headers):
            c = http.client.HTTPConnection(u.netloc, timeout=10)
            c.putrequest(method, path, skip_host="Host" in headers)
            for k, v in headers.items():
                c.putheader(k.replace("_", "-"), v)
            c.endheaders()
            r = c.getresponse()
            body = r.read()
            c.close()
            self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
            return r.status, len(body)
        word = u.path.split("/")[1]
        self.assertGreater(len(word), 30)
        for bad in ({"Host": f"evil.example:{u.port}"}, {"Host": f"localhost:{u.port}"}, {"Origin": "https://evil.example"}, {"Origin": "null"},
                    {"Sec_Fetch_Site": "cross-site"}, {"Sec_Fetch_Site": "same-site"}):
            self.assertEqual(ask(**bad), (403, 0), bad)
        for path in ("/", "/film.mkv", f"/{word}", f"/{word}/", f"/{word}/other.mkv", f"/{word}/..%2f..%2fhome%2fdownloads.json", f"/{word}/../film.mkv", f"/{word[:-1]}/film.mkv", f"/{word}x/film.mkv"):
            self.assertEqual(ask(path), (404, 0), path)
        self.assertEqual(ask(method="POST")[0], 501)
        self.assertEqual(ask(method="HEAD"), (200, 0))
        self.assertEqual(ask(Range="bytes=-10"), (206, 10))
        self.assertEqual(ask(Range=f"bytes={len(T.DATA)}-"), (416, 0))
        self.assertEqual(ask(Sec_Fetch_Site="none", Range="bytes=5-9"), (206, 5))

    def test_what_is_played(self):
        self.assertTrue(all(play.can(n, 5_000_000) for n in ("a.MKV", "x/b.mp3", "c.ts")))
        self.assertFalse(any((play.can("index.ts", 9000), play.can("a.mkv", 0), play.can("mkv", 9000), play.can("a.mkv.zip", 5_000_000))))

    # ---- the program

    def test_which_program(self):
        some = lambda *names: lambda n: n if n in names else ""
        pick = lambda ending, usual, *there: play.program(ending, lambda e: usual, some(*there))
        self.assertEqual(pick("mkv", r"C:\x\PotPlayerMini64.exe", "vlc.exe"), r"C:\x\PotPlayerMini64.exe")
        self.assertEqual(pick("mp4", "", "vlc.exe", "wmplayer.exe"), "vlc.exe", "the apps of Windows only take files")
        self.assertEqual(pick("mp4", "", "wmplayer.exe"), "wmplayer.exe")
        self.assertEqual(pick("mp4", r"C:\x\msedge.exe", "wmplayer.exe"), r"C:\x\msedge.exe")
        self.assertEqual(pick("mkv", r"C:\x\chrome.exe", "wmplayer.exe"), "wmplayer.exe", "a browser would only download it")
        self.assertEqual(pick("mkv", ""), "")
        if core.WINDOWS:
            for ending in ("mp4", "mkv", "mp3", "nothing"):
                self.assertTrue(play._usual(ending) == "" or os.path.isfile(play._usual(ending)))

    def test_texts(self):
        with open(os.path.join(T.ROOT, "app", "strings.json"), encoding="utf-8") as f:
            texts = json.load(f)
        with open(play.__file__, encoding="utf-8") as f:
            used = set(core.re.findall(r'"(play_\w+)"', f.read()))
        self.assertGreater(len(used), 4)
        for language in texts.values():
            self.assertEqual((used | {"play", "play_stop", "play_preparing"}) - language.keys(), set())

    # ---- videos from pages

    def video(self, path, delay=0.0, last=0.0):
        """`last`: seconds more for the second half of the parts."""
        late = lambda site, path, query: time.sleep(last) if core.re.search(r"(?<!\d)0*[4-9]\.(ts|m4s)$", path) else None
        S.Site.files, S.Site.special, S.Site.ranges, S.Site.delay, S.Site.seen, S.Site.lock = dict(S.SAMPLE), late, True, delay, [], threading.Lock()
        self.m.look_up(S.BASE + path, name="A film")
        id = self.m.add(S.BASE + path)["id"]
        self.wait(lambda: self.live(id).get("plays"), "it cannot be played")
        return id

    def follow(self, address):
        """Everything a player would load: {track: bytes}"""
        base, out = address.rpartition("/")[0], {}
        text = Reader(address).read().decode()
        lists = {"0": text} if "#EXTINF" in text else {n[0]: Reader(f"{base}/{n}").read().decode() for n in ("0.m3u8", "1.m3u8")}
        for track, words in lists.items():
            self.assertIn("#EXT-X-ENDLIST", words)
            names = core.re.findall(r'URI="([^"]+)"', words) + [x for x in words.splitlines() if x and x[0] != "#"]
            out[track] = b"".join(Reader(f"{base}/{n}").read() for n in names)
        return out

    def test_a_video_in_parts(self):
        for path, sample in (("ts/i.m3u8", "ts/"), ("fmp4/i.m3u8", "fmp4/"), ("dash/m.mpd", "dash/")):
            with self.subTest(path):
                self.opened.clear()
                id = self.video(path, 0.3, 4)
                address = self.play(id)
                self.assertTrue(address.endswith("/A%20film.m3u8"))
                self.assertEqual(self.m._task(id)["status"], "running", "the test is too slow")
                got = self.follow(address)
                self.assertEqual(sum(map(len, got.values())), sum(len(v) for k, v in S.SAMPLE.items() if k.startswith(sample) and not k.endswith(("m3u8", "mpd"))))
                t = self.until(id, "finished")
                self.assertTrue(os.path.isfile(t["paths"][0]))
                again = self.follow(address)                # finished, and still played from its parts
                self.assertTrue(again == got)
                held = t["paths"][0] + ".playing"
                self.assertTrue(os.path.isdir(held))
                self.m.remove(id)
                self.wait(lambda: not os.path.exists(held), "the parts are left")
                self.wait(lambda: not os.path.exists(self.m.player.notes))
                os.remove(t["paths"][0])

    def test_a_jump_in_a_video_in_parts(self):
        with mock.patch.object(core, "connections", lambda url: 1), mock.patch.object(play, "AHEAD", 2):
            id = self.video("ts/i.m3u8", 0.6)
            address = self.play(id)
            job = self.m.jobs[id].job
            last = len(job.pieces[0]) - 1
            Reader(f"{address.rpartition('/')[0]}/0-{last}.ts").read()
            self.assertGreater(job.left, 0, "the parts in between came first")
            self.until(id, "finished")

    def test_parts_are_cleared_after_a_crash(self):
        held = os.path.join(self.dir, "x.mp4.playing")
        os.makedirs(held)
        open(os.path.join(held, "0-00001"), "wb").close()
        self.m.player.notes = os.path.join(core.HOME, "play.json")
        os.makedirs(core.HOME, exist_ok=True)
        with open(self.m.player.notes, "w", encoding="utf-8") as f:
            json.dump([held, self.dir], f)
        play.Player(self.m)
        self.assertEqual((os.path.exists(held), os.path.isdir(self.dir), os.path.exists(self.m.player.notes)), (False, True, False))

    # ---- a real reader

    @unittest.skipUnless(FFMPEG, "ffmpeg is not installed")
    def test_ffmpeg_reads_it(self):
        path = os.path.join(self.dir, "made.mp4")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=12", "-f", "lavfi", "-i", "sine=duration=12", "-c:v", "libx264", "-preset", "ultrafast",
                        "-b:v", "3M", "-minrate", "3M", "-maxrate", "3M", "-bufsize", "1M", "-c:a", "aac", "-shortest", path], check=True, stdin=subprocess.DEVNULL)
        with open(path, "rb") as f:
            data = f.read()
        self.assertGreater(data.index(b"moov"), len(data) // 2, "its index is meant to lie at the end")
        run = lambda *a: subprocess.run([FFMPEG, "-hide_banner", *a, "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        id = self.begin("film.mp4", 330_000, data)
        address = self.play(id)
        jump = run("-v", "error", "-ss", "9", "-i", address, "-t", "1")
        self.assertEqual((jump.returncode, jump.stderr), (0, ""))
        self.assertEqual(self.m._task(id)["status"], "running", "the test is too slow")
        whole = run("-i", address)
        self.assertEqual(whole.returncode, 0, whole.stderr)
        self.assertIn("frame=  300", whole.stderr)
        self.until(id, "finished")

    @unittest.skipUnless(FFMPEG, "ffmpeg is not installed")
    def test_ffmpeg_follows_the_parts(self):
        for path, frames in (("ts/i.m3u8", 300), ("fmp4/i.m3u8", 300), ("dash/m.mpd", 300)):
            with self.subTest(path):
                self.opened.clear()
                id = self.video(path, 0.3, 2)
                r = subprocess.run([FFMPEG, "-hide_banner", "-i", self.play(id), "-map", "0:v", "-map", "0:a", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
                self.assertEqual(r.returncode, 0, r.stderr[-1500:])
                self.assertIn(f"frame=  {frames}", r.stderr)
                self.m.remove(id)


@unittest.skipUnless(B.lt, "libtorrent is not installed")
class TorrentPlayTests(B.TorrentTests):
    def begin(self, files, speed, name="Some_Thing", **k):
        """A torrent that is being downloaded: (its number, the bytes of the files)"""
        data = self.make(name, files, **k)
        _, self.sharer = self.share(data, speed=speed)
        self.manage()
        self.opened, self.told = [], []
        self.m.player.open, self.m.player.tell = lambda address, name: self.opened.append(address), lambda key, values: self.told.append(key)
        link = self.put(data)
        self.m.look_up(link)
        id = self.m.add(link)["id"]
        self.wait(lambda: (self.m.state()["live"].get(id) or {}).get("plays"))
        whole = {}
        for n in files:
            with open(os.path.join(self.dir, "source", name, n), "rb") as f:
                whole[n] = f.read()
        return id, whole

    def play(self, id, name):
        plays = dict((n, i) for i, n in self.m.state()["live"][id]["plays"])
        self.m.player.play(id, plays[name])
        self.wait(lambda: self.opened, 40, "no player was opened")
        return self.opened[-1]

    def test_a_film_in_a_torrent(self):
        """Two files next to each other: only the one that is played is given out, in order, and it goes first."""
        files = {"a.txt": 3_000_000, "film.mkv": 20_000_000, "z.mp3": 5_000_000}
        with mock.patch.multiple(play, LEAST=256 * 1024), mock.patch.object(torrent, "SOON_LEAST", 2_000_000), mock.patch.object(torrent, "SOON", 1):
            id, whole = self.begin(files, 4_000_000)
            self.assertEqual({n for _, n in self.m.state()["live"][id]["plays"]}, {"film.mkv", "z.mp3"})
            address = self.play(id, "film.mkv")
            r = Reader(address)
            self.assertEqual(r.r.getheader("Content-Length"), "20000000")
            self.assertTrue(r.read(300_001) == whole["film.mkv"][:300_001])
            r.close()
            at, began = 15_000_003, time.time()
            r = Reader(address, at)                     # a jump
            self.assertTrue(r.read(1_000_000) == whole["film.mkv"][at:at + 1_000_000])
            self.assertLess(time.time() - began, 4)
            self.assertLess(self.m.jobs[id].job.done, 24_000_000, "it waited until nearly everything was there")
            self.sharer.set_upload_limit(0)
            self.assertTrue(r.read() == whole["film.mkv"][at + 1_000_000:])
        t = self.until(id, "finished")
        for p in t["paths"]:
            self.same(p, os.path.basename(p))
        again = Reader(address)
        self.assertTrue(again.read() == whole["film.mkv"], "finished, and played on")

    def test_pause_under_the_player(self):
        with mock.patch.multiple(play, LEAST=256 * 1024):
            id, whole = self.begin({"film.mkv": 12_000_000, "b.txt": 10}, 800_000)
            address = self.play(id, "film.mkv")
            self.assertLess(self.m.jobs[id].job.done, 5_000_000, "the first pieces waited among the others")
            r = Reader(address)
            got = r.read(400_000)
            self.m.pause(id)
            self.until(id, "paused")
            more = []
            t = threading.Thread(target=lambda: more.append(r.read()))
            t.start()
            time.sleep(1.5)
            self.assertFalse(more, "it went on during the pause")
            self.sharer.set_upload_limit(0)
            self.m.resume(id)
            t.join(60)
        self.assertTrue(got + more[0] == whole["film.mkv"])
        self.until(id, "finished")

    def test_without_the_command_no_torrent_is_different(self):
        with mock.patch.object(torrent.TorrentDownload, "steer", side_effect=AssertionError):
            id, _ = self.begin({"film.mkv": 3_000_000, "b.txt": 10}, 0)
            self.until(id, "finished")


for _name in [n for n in dir(B.TorrentTests) if n.startswith("test_")]:
    if _name not in vars(TorrentPlayTests):
        setattr(TorrentPlayTests, _name, None)
for _name in [n for n in dir(M.ManagerTests) if n.startswith("test_")]:       # those run in their own file
    if _name not in vars(PlayTests):
        setattr(PlayTests, _name, None)


if __name__ == "__main__":
    unittest.main()
