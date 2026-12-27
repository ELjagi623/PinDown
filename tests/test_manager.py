"""Checks the list of downloads against the misbehaving server of test_core.py.  Run: python tests/test_manager.py"""
import base64
import http.client
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
import zipfile
from unittest import mock

import test_core as T
from app import after, bridge, core, manager

SLOW = 0.02


class ManagerTests(unittest.TestCase):
    def setUp(self):
        T.Site.delay, T.Site.cut, T.Site.expired, T.Site.wrong, T.Site.slow, T.Site.line = 0, 0.0, set(), False, 0, 0
        core.helpers[:] = []
        core.find_phones, core.wake = lambda: ([], "phone_none"), lambda s, asleep=False: None
        core.tell, core.together = lambda device, title: None, False
        core.range_command = T._real_range
        self.dir = tempfile.mkdtemp()
        core.HOME = os.path.join(self.dir, "home")
        self.settings = {"folder": self.dir, "sort": "on", "at_once": "3"}
        self.ended = []
        self.m = self.open()

    def tearDown(self):
        self.m.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def open(self):
        return manager.Manager(self.settings, self.ended.append)

    def add(self, path="/file.bin", **k):
        link = T.BASE + path
        self.m.look_up(link)
        return self.m.add(link, **k)["id"]

    def until(self, id, *status, wait=60):
        end = time.time() + wait
        while time.time() < end:
            t = self.m._task(id)
            if t and t["status"] in status:
                return t
            time.sleep(0.05)
        self.fail(f"{t and t['status']} {t and t['error']}, expected {status}")

    def moving(self, id):
        end = time.time() + 10
        while time.time() < end and not 0 < self.m._task(id)["done"] < len(T.DATA):
            time.sleep(0.05)
        self.assertTrue(0 < self.m._task(id)["done"] < len(T.DATA))

    def same_data(self, path):
        with open(path, "rb") as f:
            self.assertEqual(f.read(), T.DATA)

    def test_download_is_sorted_and_remembered(self):
        t = self.until(self.add(name="a/b:c.pdf", category="documents"), "finished")
        self.assertEqual(t["paths"], [os.path.join(self.dir, "Documents", "b_c.pdf")])
        self.same_data(t["paths"][0])
        self.assertEqual((t["pc"], t["phone"], t["done"]), (len(T.DATA), 0, len(T.DATA)))
        time.sleep(0.6)
        self.assertEqual([e["title"] for e in self.ended], ["b_c.pdf"])
        self.m.close()
        self.m = self.open()
        self.assertEqual([(x["title"], x["status"]) for x in self.m.tasks], [("b_c.pdf", "finished")])

    def test_a_download_waits_for_its_time(self):
        id = self.add(start=time.time() + 3600)
        time.sleep(1)
        t = self.m._task(id)
        self.assertEqual((t["status"], self.m.moving(), self.m.busy()), ("waiting", False, True))
        self.m.close()
        self.m = self.open()                        # the time is remembered
        time.sleep(1)
        self.assertEqual(self.m._task(id)["status"], "waiting")
        self.m.resume()                             # "resume all" is not meant for it
        self.assertTrue(manager.later(self.m._task(id)))
        self.m.pause(id)
        self.assertEqual(self.m._task(id)["status"], "paused")
        self.m.resume()                             # nor does it make it start now after "pause all"
        self.assertTrue(manager.later(self.m._task(id)))
        self.m.pause(id)
        self.m.resume(id)
        self.same_data(self.until(id, "finished")["paths"][0])
        soon = self.add(name="soon.bin", start=time.time() + 8)
        now = self.add(name="now.bin", start=time.time() + 3600)
        self.m.resume(now)
        self.until(now, "finished", wait=7.5)
        self.until(soon, "finished")

    def test_pause_resume_and_remove(self):
        T.Site.slow = SLOW
        id = self.add()
        self.moving(id)
        self.m.pause(id)
        done = self.until(id, "paused")["done"]
        self.assertGreater(done, 0)
        T.Site.slow = 0
        self.m.resume(id)
        t = self.until(id, "finished")
        self.same_data(t["paths"][0])
        self.assertLessEqual(t["pc"], len(T.DATA) + 1)
        self.m.remove(id)
        time.sleep(0.5)
        self.assertTrue(os.path.exists(t["paths"][0]), "removing from the list must keep the file")
        T.Site.slow = SLOW
        id = self.add(name="gone.bin")
        self.moving(id)
        self.m.remove(id)
        left, end = True, time.time() + 15          # its connections end first; a busy computer needs a few seconds
        while left and time.time() < end:
            time.sleep(0.1)
            left = [n for n in os.listdir(self.dir) if n.startswith("gone")]
        self.assertEqual(left, [])

    def test_closing_and_opening_carries_on(self):
        T.Site.slow = SLOW
        id = self.add()
        self.moving(id)
        self.m.close()
        self.assertTrue(os.path.exists(os.path.join(self.dir, "file.bin.part")))
        T.Site.slow = 0
        self.m = self.open()
        self.assertGreater(self.m._task(id)["done"], 0)
        t = self.until(id, "finished")
        self.same_data(t["paths"][0])
        self.assertLess(self.m._task(id)["pc"], len(T.DATA) * 1.05)

    def test_queue_and_names(self):
        self.settings["at_once"] = "1"
        T.Site.slow = SLOW
        first = self.add()
        again = self.add()
        self.assertEqual(first, again, "the same link is not added twice")
        second = self.add("/file.bin?other")
        self.until(first, "running")
        self.assertEqual(self.m._task(second)["status"], "waiting")
        self.assertEqual(self.m._task(second)["title"], "file (2).bin")
        T.Site.slow = 0
        self.m.pause(first)
        self.until(first, "paused")
        self.same_data(self.until(second, "finished")["paths"][0])
        self.m.resume()
        self.same_data(self.until(first, "finished")["paths"][0])

    def order(self):
        """As it is shown: the next one first."""
        return [t["title"] for t in reversed(self.m.tasks) if t["status"] != "finished"]

    def test_the_order_can_be_changed(self):
        self.settings["at_once"] = "0"
        a, b, c, d = (self.add(f"/file.bin?{n}", name=n) for n in "abcd")
        self.assertEqual(self.order(), ["a", "b", "c", "d"])
        for ids, other, after, result in ((d, b, False, "adbc"), (a, b, True, "dbac"), ([c, d], a, True, "badc"), ([d, a], None, False, "adbc"),
                                          (a, a, True, "adbc"), (a, "gone", True, "adbc")):
            self.m.move(ids, other, after)
            self.assertEqual("".join(self.order()), result)
        self.m.pause(b)
        self.m.first([b])
        self.assertEqual((self.order(), self.m._task(b)["status"]), (["b", "a", "d", "c"], "waiting"))
        self.m.close()
        self.m = self.open()
        self.assertEqual(self.order(), ["b", "a", "d", "c"])
        T.Site.slow = SLOW
        self.settings["at_once"] = "1"
        self.until(b, "running")
        self.assertEqual({self.m._task(i)["status"] for i in (a, c, d)}, {"waiting"})

    def test_several_are_paused_and_resumed(self):
        self.settings["at_once"] = "0"
        a, b, c = (self.add(f"/file.bin?{n}", name=n) for n in "abc")
        states = lambda: [self.m._task(i)["status"] for i in (a, b, c)]
        self.m.pause([a, c])
        self.assertEqual(states(), ["paused", "waiting", "paused"])
        self.m.pause([])
        self.assertEqual(states(), ["paused", "waiting", "paused"])
        self.m.resume([c])
        self.assertEqual(states(), ["paused", "waiting", "waiting"])

    def test_the_limit_of_one_download(self):
        slow, fast = self.add("/file.bin?slow", name="slow"), self.add("/file.bin?fast", name="fast")
        self.m.pause()
        self.until(slow, "paused")
        self.until(fast, "paused")
        self.m.limit(slow, "0.5")
        self.m.resume()
        began = time.time()
        while time.time() - began < 3:
            time.sleep(0.05)
        self.assertLess(self.m._task(slow)["done"], 3.2e6)
        self.until(fast, "finished", wait=20)
        self.assertNotEqual(self.m._task(slow)["status"], "finished")
        self.assertEqual((self.m.own_limit(slow), self.m.own_limit(fast), core.limit.rate), (500_000, 0, 0))
        self.m.limit(slow, "0")                         # while it runs
        self.same_data(self.until(slow, "finished", wait=20)["paths"][0])

    def test_a_torrent_keeps_to_the_smaller_limit(self):
        id = self.add(start=time.time() + 3600)
        self.addCleanup(core.limit.set, 0)
        for all, own, share in ((0, "0", 0), (0, "2", 2_000_000), (1, "2", 1_000_000), (5, "2", 2_000_000), (5, "0", 5_000_000)):
            self.m.set_limit(all)
            self.m.limit(id, own)
            self.assertEqual(self.m.fair_share(id), share)

    # ---- what other devices are worth

    def worth(self, *parts, before=None, others=({}, {})):
        """Each part: seconds, MB/s of the computer, MB/s of the others, and whether a limit holds. Returns the seconds saved."""
        w, now, done, got = manager.Worth(before), 1000.0, 0, {"pc": 0, "x": 0}
        for seconds, pc, more, *held in parts:
            for _ in range(int(seconds / 0.4)):
                now += 0.4
                got = {"pc": got["pc"] + pc * 4e5, "x": got["x"] + more * 4e5}
                w.update(now, {"bytes": got, "done": got["pc"] + got["x"], "stage": "downloading"}, now > 1002, bool(held), others[more > 0])
        w.update(now + 0.4, {"bytes": got, "done": got["pc"] + got["x"], "stage": "checking"}, True, False, others[1])
        return w.saved

    def test_the_time_that_devices_save(self):
        self.assertAlmostEqual(self.worth((10, 5, 0), (600, 5, 5)), 600, delta=6)
        self.assertAlmostEqual(self.worth((10, 5, 0), (600, 2.5, 2.5)), 0, delta=6)      # they only share the same network
        self.assertAlmostEqual(self.worth((10, 5, 0), (600, 20, 5)), 150, delta=6)       # the computer became faster by itself
        self.assertLess(self.worth((10, 5, 0), (600, 1, 1)), 0)                          # they are in its way
        self.assertEqual(self.worth((600, 5, 5)), 0)                                     # nobody knows
        self.assertEqual(self.worth((10, 5, 0, True), (600, 5, 5)), 0)                   # a limit was in force while measuring
        self.assertAlmostEqual(self.worth((10, 5, 0), (300, 5, 5), (300, 1, 1, True)), 300, delta=12)
        self.assertAlmostEqual(self.worth((600, 5, 5), before=(5e6, 5e6, set())), 600, delta=6)
        self.assertAlmostEqual(self.worth((10, 5, 0), (600, 5, 5), others=({"b": 5e6}, {"b": 5e6})), 600, delta=6)
        self.assertAlmostEqual(self.worth((10, 5, 0), (600, 5, 5), others=({"b": 5e6}, {})), 0, delta=6)     # the other download has ended
        self.assertEqual([manager.Worth.word(*p) for p in ((29, 60), (-50, 60), (59, 600), (61.7, 600), (720, 900))], [0, 0, 0, 61, 720])

    def test_dead_link_can_be_replaced(self):
        T.Site.slow = SLOW
        id = self.add()
        self.moving(id)
        self.m.pause(id)
        self.until(id, "paused")
        T.Site.expired, T.Site.slow = {"/file.bin"}, 0
        self.m.found.clear()
        self.m.resume(id)
        self.assertEqual(self.until(id, "error")["error"]["key"], "denied")
        self.m.look_up(T.BASE + "/file.bin?new")
        self.m.relink(id, T.BASE + "/file.bin?new")
        t = self.until(id, "finished")
        self.same_data(t["paths"][0])
        self.assertLess(t["pc"], len(T.DATA) * 1.05, "earlier progress must be kept")

    def test_categories(self):
        for name, kind in {"a.PDF": "documents", "setup.exe": "programs", "x.tar.gz": "compressed", "m.gguf": "models",
                           "v.mkv": "video", "s.flac": "music", "noext": "other", "a.bin": "other"}.items():
            self.assertEqual(manager.category_of([core.RemoteFile("", name, 1)], ""), kind, name)
        self.assertEqual(manager.category_of([core.RemoteFile("", "a.txt", 1)], "org_repo"), "models")
        self.assertEqual(self.m.folder_for("documents"), os.path.join(self.dir, "Documents"))
        self.settings["sort"] = "off"
        self.assertEqual(self.m.folder_for("documents"), self.dir)

    def test_every_word_on_the_pages_exists(self):
        app = os.path.join(T.ROOT, "app")
        
        def read(*p):
            with open(os.path.join(app, *p), encoding="utf-8") as f:
                return f.read()
        code = "".join(read("ui", f) for f in ("index.html", "app.js", "card.js", "common.js")) + read("manager.py") + read("window.py")
        used = set(re.findall(r'data-(?:text|hint|label)="(\w+)"|\bt\("(\w+)"|(?:first|second): "(\w+)"|UserError\("(\w+)"', code))
        used = {k for group in used for k in group if k} | set(manager.kinds.FOLDERS)
        texts = json.loads(read("strings.json"))
        self.assertEqual(texts["en"].keys(), texts["zh"].keys())
        self.assertLessEqual(used, texts["en"].keys())

    def test_only_the_extension_is_answered(self):
        asked = []
        server = bridge.start(lambda action, data: asked.append((action, data)) or {"take": True}, ports=(0,))
        port = server.server_port
        good = {"Origin": f"chrome-extension://{bridge.EXTENSION}", "Content-Type": "application/json"}
        def post(headers, body=b'{"url": "u"}', host=None, method="POST"):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request(method, "/download", body, {**headers, "Host": host or f"127.0.0.1:{port}"})
            r = c.getresponse()
            return r.status, r.read(), r.headers.get("Access-Control-Allow-Origin")
        try:
            self.assertEqual(post({}), (403, b"", None))
            self.assertEqual(post({"Origin": "https://evil.com"}), (403, b"", None))
            self.assertEqual(post({"Origin": "https://evil.com"}, method="OPTIONS"), (403, b"", None))
            self.assertEqual(post(good, host=f"evil.com:{port}")[0], 403)
            self.assertEqual(post(good, b"[]")[0], 400)
            self.assertEqual(asked, [])
            self.assertEqual(post(good)[:2], (200, b'{"take": true}'))
            self.assertEqual(asked, [("download", {"url": "u", "browser": "chrome"})])
        finally:
            server.shutdown()
            server.server_close()
        with open(os.path.join(T.ROOT, "extension", "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(bridge.extension_id(base64.b64decode(json.load(f)["key"])), bridge.EXTENSION)

    def test_xunlei_links_and_torrents(self):
        wrapped = "thunder://" + base64.b64encode(f"AA{T.BASE}/file.bin?t=1ZZ".encode()).decode()
        self.assertEqual(core.look_up(wrapped)[1][0].path, "file.bin")
        for link, keys in (("magnet:?xt=urn:btih:abc", ("torrent", "bad_link")), ("ed2k://|file|a|1|b|/", ("not_web",)),
                           ("thunder://!!!", ("bad_link",))):
            with self.assertRaises(core.UserError) as c:
                core.look_up(link)
            self.assertIn(c.exception.key, keys)
        self.m.look_up(wrapped)
        t = self.m.add(wrapped)
        self.assertEqual((t["link"], self.m.same(wrapped) or t), (f"{T.BASE}/file.bin?t=1", t), "remembered as what is inside")
        self.until(t["id"], "finished")
        self.assertEqual(self.m.listed(wrapped), "finished")

    # ---- devices

    def test_what_each_device_brought_is_remembered(self):
        core.find_phones, core.range_command = lambda: (["fake"], "phone_ready"), lambda d, *a: T._real_range("pc", *a)
        self.settings["helpers"] = "always"
        T.Site.slow = SLOW
        id = self.add()
        end = time.time() + 20
        while set((self.m.state()["live"].get(id) or {}).get("devices") or ()) != {"pc", "fake"} and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(set(self.m.state()["live"][id]["devices"]), {"pc", "fake"})
        self.assertEqual(self.m.helpers()[0], {"fake"})
        self.m.close()
        self.m = self.open()
        t = self.until(id, "finished")
        self.assertEqual(sum(d["bytes"] for d in t["devices"].values()), len(T.DATA))
        self.assertEqual(t["pc"] + t["phone"], len(T.DATA))
        self.assertEqual((t["devices"]["pc"]["color"], t["devices"]["fake"]["kind"]), (0, "usb"))

    def test_lists_of_earlier_versions_are_read(self):
        old = {"id": "1", "link": "x", "title": "a.bin", "names": ["a.bin"], "renamed": None, "folder": self.dir, "category": "other",
               "status": "finished", "size": 5, "done": 5, "added": 1, "ended": 2, "took": 1, "pc": 3, "phone": 2, "error": None, "paths": []}
        self.m.close()
        with open(self.m.path, "w", encoding="utf-8") as f:
            json.dump([old], f)
        self.m = self.open()
        self.assertEqual((self.m.tasks[0]["title"], self.m.tasks[0]["devices"]), ("a.bin", {}))

    # ---- video in many parts

    def test_streams_use_their_own_download(self):
        seen = []

        class Stream:
            def __init__(self, files, folder, mode):
                self.files, self.stage, self.error, self.checked = files, "downloading", None, 0
                self.entries = [types.SimpleNamespace(target=os.path.join(folder, files[0].path))]
                self.thread = threading.Thread(target=self.run)

            def run(self):
                with open(self.entries[0].target, "wb") as f:
                    f.write(b"video")
                self.stage = "finished"

            def start(self):
                os.makedirs(os.path.dirname(self.entries[0].target), exist_ok=True)
                self.thread.start()

            def stop(self):
                pass

            def snapshot(self):
                return {"stage": self.stage, "error": None, "total": 5, "done": 5, "bytes": {"pc": 5}, "useful": {"pc": 5},
                        "phones": [], "note": "standby", "checked": 0, "last_fail": None}

        def look_up(url, visitor=None, name=None):
            seen.append((url, name))
            f = core.RemoteFile(url, name or "film.mp4", 5)
            f.stream = True
            return "", [f]
        fake = types.SimpleNamespace(_name=lambda url, name: name.rsplit(".", 1)[0], is_stream=lambda u: ".m3u8" in u, look_up=look_up, StreamDownload=Stream, discard=lambda *a: seen.append("discard"))
        with mock.patch.object(manager, "_streams", lambda: fake):
            link = T.BASE + "/list.m3u8?x=1"
            self.m.look_up(link, name="My film.mp4", media=True)
            t = self.until(self.m.add(link, media=True)["id"], "finished")
            self.assertEqual((t["category"], t["paths"]), ("video", [os.path.join(self.dir, "Video", "My film.mp4")]))
            self.m.look_up(T.BASE + "/page", media=True)                    # a page that turns out to hold a stream
            self.assertEqual([s[0] for s in seen], [link, T.BASE + "/page"])
            self.m.look_up(T.BASE + "/file.bin", media=True)                # an ordinary file stays one
            self.assertEqual(len(seen), 2)
        with mock.patch.object(manager, "_streams", lambda: None):
            with self.assertRaises(core.UserError):
                self.m.look_up(T.BASE + "/page", media=True)

    def test_a_real_stream_with_the_chosen_quality(self):
        import test_stream as S
        case = S.StreamTest("test_qualities")
        case.setUp()
        self.addCleanup(case.tearDown)
        case.master()
        before = S.Site.special
        S.Site.special = lambda site, path, query: (200, S.Site.files["m.m3u8"], {"Content_Type": "application/vnd.apple.mpegurl"}) \
            if path == "watch" else before and before(site, path, query)
        core.range_command = T._real_range
        for page, name in (("m.m3u8", "AC/DC: live.ts"), ("watch", None)):      # the second is only known by its type
            link = S.BASE + page
            _, files = self.m.look_up(link, name=name)
            self.assertTrue(files[0].stream)
            self.assertEqual([q["key"] for q in files[0].qualities], ["1080p", "360p", "audio"])
            last = "360p"
            for height, want in ((360, "360p"), (400, "360p"), (800, "1080p"), (0, None)):       # what the extension's button sends
                chosen = self.m.choose_height(link, height)
                self.assertEqual(chosen, link + f"#quality={want}" if want else link)
                self.assertEqual(self.m.found[chosen][1][0].quality, want or "1080p")
            self.assertEqual(files[0].quality, "1080p", "a choice changes nothing for another download of this video")
            chosen = self.m.choose(link, last)
            self.assertIn("quality=", chosen)
            t = self.m.add(chosen)
            self.m.found.clear()                    # as after a restart: the choice is in the link
            t = self.until(t["id"], "finished")
            self.assertEqual((t["category"], t["missing"], os.path.splitext(t["paths"][0])[1]), ("video", 0, ".mp4"))
            self.assertEqual(t["link"], chosen)
            self.assertEqual(t["title"], "AC DC_ live.mp4" if name else "watch.mp4")
            self.assertGreater(os.path.getsize(t["paths"][0]), 1000)
        self.m.look_up(S.BASE + "m.m3u8", name="live.ts")
        sound, whole = (self.m.add(l)["id"] for l in (self.m.choose_height(S.BASE + "m.m3u8", -1), S.BASE + "m.m3u8"))     # at the same time
        whole = self.until(whole, "finished")
        self.assertEqual((whole["category"], whole["missing"], os.path.splitext(whole["title"])[1]), ("video", 0, ".mp4"))
        t = self.until(sound, "finished")       # only the sound
        self.assertEqual((t["category"], t["missing"], t["title"]), ("music", 0, "live.m4a"))

    # ---- archives

    def zip(self, name, entries, **k):
        path = os.path.join(self.dir, name)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, **k) as z:
            for n, data in entries:
                z.writestr(n, data)
        return path

    def inside(self, folder):
        return sorted(os.path.relpath(os.path.join(r, f), folder).replace(os.sep, "/") for r, _, fs in os.walk(folder) for f in fs)

    def test_unpacking(self):
        path = self.zip("a b.zip", [("x/one.txt", "1"), ("two.txt", "2"), ("empty/", "")])
        marked = []
        folder = after.unpack(path, mark=marked.append)
        self.assertEqual((folder, self.inside(folder), len(marked)), (os.path.join(self.dir, "a b"), ["two.txt", "x/one.txt"], 2))
        with open(os.path.join(folder, "two.txt"), "w") as f:
            f.write("mine")
        self.assertEqual(after.unpack(path), os.path.join(self.dir, "a b (2)"), "nothing is overwritten")
        with open(os.path.join(folder, "two.txt")) as f:
            self.assertEqual(f.read(), "mine")
        self.assertTrue(os.path.exists(path))
        folder = after.unpack(self.zip("tool.zip", [("tool/run.exe", "1")]))
        self.assertEqual(self.inside(folder), ["run.exe"])

    def test_archives_cannot_escape(self):
        link = zipfile.ZipInfo("link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        path = self.zip("evil.zip", [("../../out.txt", "1"), ("/abs.txt", "2"), ("C:\\Windows\\x.txt", "3"), ("a/../../b.txt", "4"),
                                     ("con.txt", "5"), ("s:stream", "6"), ("Same.txt", "7"), ("same.txt", "8"), (link, "C:/")])
        before = set(os.listdir(self.dir)) | {"evil"}
        folder = after.unpack(path)
        self.assertEqual(set(os.listdir(self.dir)) - {"home"}, before - {"home"})       # the list is saved there at any time
        found = self.inside(folder)
        self.assertEqual(len(found), 8, found)
        self.assertIn("out.txt", found)
        self.assertNotIn("link", found)

    def test_bad_archives_leave_nothing_behind(self):
        bomb = self.zip("bomb.zip", [(f"{i}.bin", bytes(50_000_000)) for i in range(2)])
        broken = self.zip("broken.zip", [("a.txt", os.urandom(5000))])
        with open(broken, "r+b") as f:
            f.seek(200)
            f.write(b"xxxx")
        locked = self.zip("locked.zip", [("a.txt", "1")])
        with open(locked, "rb") as f:
            data = bytearray(f.read())
        for at in (6, data.index(b"PK\1\2") + 8):
            data[at] |= 1
        with open(locked, "wb") as f:
            f.write(data)
        text = os.path.join(self.dir, "text.zip")
        with open(text, "w") as f:
            f.write("not an archive")
        there = lambda: sorted(n for n in os.listdir(self.dir) if n != "home")      # that is where the list is saved
        before = there()
        with mock.patch.object(after, "SMALL", 1_000_000):
            for path in (bomb, broken, locked, text):
                with self.assertRaises(after.Unusable, msg=path):
                    after.unpack(path)
        with self.assertRaises(after.Unusable):
            after.unpack(self.zip("stop.zip", [("a", "1")]), stopped=lambda: True)
        os.remove(os.path.join(self.dir, "stop.zip"))
        self.assertEqual(there(), before)

    def test_names_from_chinese_zip_programs(self):
        item = zipfile.ZipInfo("x")
        item.filename = item.orig_filename = "说明.txt".encode("gbk").decode("cp437")
        self.assertEqual(after._name(item), "说明.txt")

    def test_downloaded_archives_are_unpacked_if_wanted(self):
        with open(self.zip("src.zip", [("in.txt", "hello")]), "rb") as f:
            data = f.read()
        with mock.patch.object(T, "DATA", data):
            self.until(self.add(name="off.zip"), "finished")
            self.settings["unpack"] = "on"
            t = self.until(self.add("/file.bin?2", name="on.zip"), "finished")
        end = time.time() + 5
        while t["unpacked"] is None and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(self.inside(t["unpacked"]), ["in.txt"])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "Compressed", "off")))
        self.assertFalse(self.m.busy())


@unittest.skipUnless("webview" in sys.modules or __import__("importlib.util").util.find_spec("webview"), "needs pywebview")
class WindowTests(unittest.TestCase):
    """The program without its windows."""

    def setUp(self):
        from app import window
        self.W, self.dir = window, tempfile.mkdtemp()
        T.Site.delay, T.Site.cut, T.Site.expired, T.Site.wrong, T.Site.slow, T.Site.line = 0, 0.0, set(), False, 0, 0
        core.find_phones, core.range_command, core.HOME = lambda: ([], "phone_none"), T._real_range, os.path.join(self.dir, "home")
        for p in (mock.patch.object(window, "SETTINGS", os.path.join(self.dir, "settings.json")),
                  mock.patch.object(window, "_optional", lambda name: None), mock.patch.object(window, "GRACE", 0.2),
                  mock.patch.object(core, "downloads_folder", lambda: self.dir)):
            p.start()
            self.addCleanup(p.stop)
        self.api = window.Api()
        self.api._settings["language"] = "en"           # whatever this computer speaks
        self.acts = []
        self.api._perform = self.acts.append            # never the real one in a test

    def tearDown(self):
        self.api._over.set()
        self.api._list.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def finish(self, path="/file.bin"):
        self.api.look_up(T.BASE + path)
        id = self.api.add(T.BASE + path, None, None, None, None)["id"]
        self.wait(lambda: self.api._list._task(id)["status"] == "finished" and self.api._came_to_end)

    def wait(self, f, seconds=60):              # a busy computer starts curl slowly
        end = time.time() + seconds
        while not f() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(f())

    def test_sleep_when_everything_is_finished(self):
        api = self.api
        self.finish()
        api._finish_up()
        self.assertEqual((api._ending, api._then), (None, "nothing"))
        api.when_done("sleep")
        api._finish_up()
        self.assertIsNone(api._ending, "what was finished before does not count")
        self.finish("/file.bin?2")
        api._finish_up()
        self.assertEqual(api.state(0)["ending"]["what"], "sleep")
        self.assertEqual(self.acts, [], "there is time to cancel")
        time.sleep(0.3)
        api._finish_up()
        self.assertEqual((self.acts, api._then, api._ending), (["sleep"], "nothing", None))
        self.assertNotIn("sleep", str(api._settings))

    def test_sleep_can_be_cancelled_and_waits_for_new_downloads(self):
        api = self.api
        api.when_done("off")
        self.finish()
        api._finish_up()
        api.when_done("nothing")
        time.sleep(0.3)
        api._finish_up()
        api.when_done("off")
        self.finish("/file.bin?2")
        api._finish_up()
        T.Site.slow = SLOW
        api.look_up(T.BASE + "/file.bin?3")
        id = api.add(T.BASE + "/file.bin?3", None, None, None, None)["id"]
        time.sleep(0.3)
        api._finish_up()
        self.assertEqual((self.acts, api._ending, api._then), ([], None, "off"))
        api.pause(id)                                   # stopped by hand is not finished
        self.wait(lambda: not api._list.busy())
        api._finish_up()
        self.assertIsNone(api._ending)

    def test_what_the_extension_can_ask(self):
        api = self.api
        ping = api._from_browser("ping", {})
        self.assertEqual({k: ping[k] for k in ("app", "helpers", "running", "speed")}, {"app": "PinDown", "helpers": "auto", "running": [], "speed": 0})
        self.assertEqual(ping["devices"], [{"name": "Computer", "kind": "pc", "state": "ready"}])
        items = [{"url": T.BASE + f"/file.bin?{i}", "name": f"{i}.pdf"} for i in range(14)]
        answer = api._from_browser("batch", {"items": [*items, {"url": "file:///c:/x"}, {"url": T.BASE + "/missing"}, 5]})
        self.assertEqual(answer, {"taken": 15})
        self.wait(lambda: len(api._list.tasks) == 14 and not api._list.busy())
        self.assertEqual([t["title"] for t in reversed(api._list.tasks)], [f"{i}.pdf" for i in range(14)])
        T.Site.slow = SLOW
        self.assertTrue(api._from_browser("download", {"url": T.BASE + "/file.bin?v", "name": "v.mp4", "media": True})["take"])
        self.wait(lambda: api._from_browser("ping", {})["running"])
        id = api._from_browser("ping", {})["running"][0]["id"]
        api._from_browser("pause", {"id": id})
        self.wait(lambda: api._list._task(id)["status"] == "paused")
        api._from_browser("resume", {"id": id})
        self.wait(lambda: api._list._task(id)["status"] in ("running", "finished"))

    def test_the_radio_stays_off(self):
        """Neither the start nor the sheets may use Bluetooth or a private network, unless the user has switched it on.
        The code also serves the ordinary network; it is read only while the page for Android is shown."""
        class App:
            on, names, read, switched = False, {}, 0, []
            want = look = open = lambda *a: ([], "phone_none")

            def switch(self, on):
                self.on = on
                App.switched.append(on)

            def nearby(self):                               # makes the real one look for phones in the network
                App.read += 1
                return {"code": "CODE"}

            def nearby_end(self):
                pass
        api = self.api
        api._ways["air"] = App()
        for way in ("", "web", "cable", "android"):
            p = api.pairing(way)
            self.assertEqual((p["air"], "code" in p, App.read), (False, False, 0))
        api.nearby("lan")
        self.assertEqual(App.read, 0)
        self.assertEqual((api.nearby("air")["code"], App.read), ("CODE", 1))
        api.nearby_end()
        self.assertEqual((App.switched, api.pairing()["air"]), ([], False))
        api.set_air(True)
        self.assertEqual((App.switched, api.pairing()["air"]), ([True], True))

    def test_devices_and_settings(self):
        api, core_ids = self.api, ["air:a", "web:b"]
        for i, d in enumerate(core_ids):
            core._meet(d, d[4:].upper(), d[:3])
        api._around = core_ids
        self.assertEqual([(d["name"], d["kind"], d["state"]) for d in api.state(0)["devices"][1:]], [("A", "air", "ready"), ("B", "web", "ready")])
        api.set("helpers", "off")
        self.assertEqual(len(api.state(0)["devices"]), 1)
        api.set("helpers", "nonsense")
        self.assertEqual(api._settings["helpers"], "off")
        self.assertEqual(self.W._load()["helpers"], "off")
        self.assertEqual(self.W._load()["near"], "off", "files are offered to other computers only when the user wants it")
        p = api.pairing()
        self.assertEqual((p["ways"], p["ios"], [k["own"] for k in p["known"]]), ([], None, [False, False]))


if __name__ == "__main__":
    unittest.main()
