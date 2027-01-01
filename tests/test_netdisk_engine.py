"""Checks how the engine, the list and the window's Api use a netdisk, with a netdisk of our own on a local server.

Run: python tests/test_netdisk_engine.py
"""
import json
import hashlib
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest

import test_core as T
from app import core, manager, netdisk
from app.netdisk import accounts, base, engine
from app.netdisk import window as pan

FILES = {"f1": random.Random(2).randbytes(3 * 1024 * 1024 + 7), "f2": b"first" * 1000, "f3": b"second" * 90000,
         "f4": random.Random(3).randbytes(700_001)}
AGENT, COOKIE = "NetUA/1", "sess=cookie-of-the-account"


class Storage(T.Site):
    """/open/<id> wants the netdisk's User-Agent, /own/<id> the account's cookie as well."""
    seen, dead, delay, slow, busy, most, gate = [], set(), 0, 0, 0, 0, threading.Lock()
    limit, refused = 0, 0               # more connections at once than this are turned away

    def do_GET(self):
        path = self.path.split("?")[0].split("/")[1:]
        cookie, agent = self.headers.get("Cookie"), self.headers.get("User-Agent")
        lo, hi = map(int, re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "bytes=0-0").groups(default="0"))
        probe = lo == 0 and hi == 0
        Storage.seen.append((path[0], cookie, agent, probe))
        if len(path) != 2 or agent != AGENT or path[0] == "own" and cookie != COOKIE or self.path in Storage.dead and not probe:
            return self.reply(403)
        data = FILES[path[1]]
        body = data[lo:hi + 1]
        time.sleep(0 if probe else Storage.delay)
        if not probe and Storage.limit and Storage.busy >= Storage.limit:
            Storage.refused += 1
            return self.reply(503)
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {lo}-{lo + len(body) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if probe:
            return self.wfile.write(body)
        with Storage.gate:
            Storage.busy += 1
            Storage.most = max(Storage.most, Storage.busy)
        try:
            for i in range(0, len(body), 16384):
                self.wfile.write(body[i:i + 16384])
                time.sleep(Storage.slow)
        finally:
            with Storage.gate:
                Storage.busy -= 1


server = T.Quiet(("127.0.0.1", 0), Storage)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"


class Fake(base.Provider):
    key, name_zh, name_en = "pan123", "测试网盘", "Test"        # stands in for the netdisk of this key
    login_url, share_needs_login = "https://fake.example/login", False

    def __init__(self):
        self.asked, self.open, self.refuse, self.listed = [], False, None, []
        self.many, self.hash = 3, None

    def recognize(self, url):
        found = re.fullmatch(r"https://fake\.example/s/(\w+)(?:\?pwd=(\w+))?", url)
        return base.Share(self.key, url, found[1], found[2] or "") if found else None

    def account(self, session):
        return "somebody"

    def list(self, session, share, folder=None):
        self.listed.append(folder)
        if folder is None:
            return [base.Item("f1", "movie.bin", len(FILES["f1"])), base.Item("d1", "Folder", 0, True, {"p": 1})]
        if folder.id == "d1":
            assert folder.extra == {"p": 1}
            return [base.Item("f2", "a.bin", len(FILES["f2"])), base.Item("f3", "a.bin", len(FILES["f3"])),
                    base.Item("d2", "sub", 0, True)]
        return [base.Item("f4", "b.bin", len(FILES["f4"]))]

    def link(self, session, share, item):
        self.asked.append(item.id)
        if self.refuse or not session.cred:
            raise core.UserError(self.refuse or "pan_login")
        way = "open" if self.open else "own"
        return base.Link(f"{BASE}/{way}/{item.id}?n={len(self.asked)}", {"User-Agent": AGENT, "Referer": BASE + "/"},
                         [{"name": "sess", "value": "cookie-of-the-account", "domain": "127.0.0.1", "path": "/"}],
                         open=self.open, connections=self.many, size=item.size, hash=self.hash)


def item(id, folder=False, extra=None):
    return base.Item(id, {"f1": "movie.bin", "f4": "b.bin", "d1": "Folder"}[id], len(FILES.get(id, b"")), folder, extra)


class EngineTests(unittest.TestCase):
    def setUp(self):
        Storage.seen, Storage.dead, Storage.delay, Storage.slow, Storage.busy, Storage.most = [], set(), 0, 0, 0, 0
        Storage.limit = Storage.refused = 0
        core.helpers[:] = []
        self.dir = tempfile.mkdtemp()
        core.HOME = os.path.join(self.dir, "home")
        self.fake = Fake()
        netdisk._found = {**{k: p for k, p in netdisk.providers().items() if k != "pan123"}, "pan123": self.fake}
        accounts.put("pan123", {"token": "secret-token"}, "somebody")
        engine.forget("pan123")
        self.phones, self.helped = [], []
        core.find_phones = lambda: (list(self.phones), "test" if self.phones else "phone_none")
        core.wake, core.tell, core.together = lambda s, asleep=False: None, lambda device, title: None, False

        def ranges(device, url, lo, hi, headers=None):
            if device != "pc":
                self.helped.append((url, headers))
            return T._real_range("pc", url, lo, hi, headers)
        core.range_command = ranges
        self.managers = []

    def tearDown(self):
        for m in self.managers:
            m.close()
        accounts.forget("pan123")
        core.range_command = T._real_range
        shutil.rmtree(self.dir, ignore_errors=True)

    def link(self, id="f1", **k):
        return netdisk.write("pan123", None, item(id, **k))

    def run_download(self, files, mode="always"):
        d = core.Download(files, os.path.join(self.dir, "out"), mode)
        d.start()
        d.thread.join(60)
        self.assertEqual((d.stage, d.error and (d.error.key, d.error.values)), ("finished", None))
        return d

    def got(self, *path):
        with open(os.path.join(self.dir, "out", *path), "rb") as f:
            return f.read()

    def manager(self):
        self.managers.append(manager.Manager({"folder": os.path.join(self.dir, "out"), "sort": "on", "at_once": "3"}, lambda t: None))
        return self.managers[-1]

    def until(self, m, id, status, wait=60):
        end = time.time() + wait
        while time.time() < end:
            t = m._task(id)
            if t["status"] == status:
                return t
            time.sleep(0.05)
        self.fail(f"{t['status']} {t['error']}, expected {status}")

    def test_credential_round_trip(self):
        session = accounts.session("pan123")
        self.assertIs(session, accounts.session("pan123"))
        self.assertEqual(session.cred, {"token": "secret-token"})
        self.assertTrue(accounts.signed("pan123"))
        self.assertEqual(accounts.account("pan123"), "somebody")
        path = os.path.join(core.HOME, "netdisk", "pan123.dat")
        with open(path, "rb") as f:
            kept = f.read()
        if core.WINDOWS:
            self.assertNotIn(b"secret-token", kept)
        else:
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        session.cred["token"] = "renewed"
        session.save()
        accounts._sessions.clear()
        self.assertEqual(accounts.session("pan123").cred, {"token": "renewed"})
        old = accounts.session("pan123")
        accounts.forget("pan123")
        old.save()                          # what is renewed after signing out is not kept
        self.assertFalse(os.path.exists(path))
        self.assertEqual(accounts.session("pan123").cred, {})

    def test_private_file_stays_on_the_computer(self):
        self.phones, Storage.delay = ["fake"], 0.05
        link = self.link()
        sub, files = core.look_up(link)
        self.assertEqual((sub, files[0].path, files[0].size, self.fake.asked), ("", "movie.bin", len(FILES["f1"]), []))
        self.assertTrue(files[0].private)
        self.run_download(files)
        self.assertEqual(self.got("movie.bin"), FILES["f1"])
        self.assertEqual(self.helped, [])
        self.assertEqual(self.fake.asked, ["f1"])           # once for the whole file
        self.assertTrue(all(cookie == COOKIE for _, cookie, _, _ in Storage.seen))
        self.assertFalse(core._fits("fake", files[0].link(), files[0]))
        with self.assertRaises(core.UserError):
            core.open_range("fake", files[0], files[0].link(), 0, 9)

    def test_open_file_is_shared_without_the_cookie(self):
        self.fake.open, self.phones, Storage.slow = True, ["fake"], 0.05
        sub, files = core.look_up(self.link())
        self.run_download(files)
        self.assertEqual(self.got("movie.bin"), FILES["f1"])
        self.assertTrue(self.helped)
        for url, headers in self.helped:
            self.assertIn("/open/", url)
            self.assertEqual((headers["User-Agent"], set(headers)), (AGENT, {"User-Agent", "Referer"}))
        self.assertEqual(self.fake.asked, ["f1"])
        self.assertTrue(any(c == COOKIE for _, c, _, _ in Storage.seen))        # the computer sends it all the same
        self.assertEqual({agent for _, _, agent, _ in Storage.seen}, {AGENT})
        self.assertFalse(core._fits("web:x", files[0].link(), files[0]))        # a browser can't send that name

    def test_connections_are_a_cap(self):
        Storage.slow = 0.01
        sub, files = core.look_up(self.link())
        self.assertEqual(self.run_download(files, "off").most, 3)
        self.assertEqual(Storage.most, 3)

    def test_a_netdisk_that_turns_connections_away_gets_fewer(self):
        Storage.slow, Storage.limit, self.fake.many = 0.02, 3, 8
        sub, files = core.look_up(self.link())
        d = self.run_download(files, "off")
        self.assertEqual(self.got("movie.bin"), FILES["f1"])
        self.assertTrue(Storage.refused)
        self.assertLess(d.strategy.cap, 8)
        self.assertLessEqual(Storage.most, 3)

    def test_content_is_checked_against_the_netdisks_hash(self):
        self.fake.hash = "md5", hashlib.md5(FILES["f1"]).hexdigest().upper()
        sub, files = core.look_up(self.link())
        self.assertEqual(self.run_download(files, "off").checked, 1)
        self.assertEqual(os.listdir(os.path.join(self.dir, "out")), ["movie.bin"])

    def test_a_wrong_hash_is_told_and_the_file_is_kept(self):
        self.fake.hash = "sha1", hashlib.sha1(b"something else").hexdigest()
        for kept in ("movie (unverified).bin", "movie (unverified 2).bin"):
            sub, files = core.look_up(self.link())
            d = core.Download(files, os.path.join(self.dir, "out"), "off")
            d.start()
            d.thread.join(60)
            self.assertEqual((d.stage, d.error.key, d.error.values), ("error", "pan_bad_checksum", {"name": "movie.bin", "kept": kept}))
            self.assertEqual(self.got(kept), FILES["f1"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir, "out"))), ["movie (unverified 2).bin", "movie (unverified).bin"])

    def test_only_what_looks_like_the_hash_of_the_content_is_taken(self):
        self.assertEqual(engine._hash("sha1", "AB" * 20), ("sha1", "ab" * 20))
        for kind, value in (("sha1", "AB" * 16), ("md5", "zz" * 16), ("md5", None), ("crc64", "1" * 16)):
            self.assertIsNone(engine._hash(kind, value))
        self.assertEqual(set(engine.HASHES), {"aliyun", "tianyi"})
        aliyun = netdisk.providers()["aliyun"]
        file = engine.NetFile("netdisk://aliyun/x", "x", aliyun, None, base.Item("1", "x", 5, extra={"sha1": "C" * 40}), [False])
        self.assertEqual((file.pan_hash, file.connections), (("sha1", "c" * 40), 64))
        self.assertEqual([netdisk.providers()[k].connections for k in ("quark", "uc", "yidong", "pan115", "tianyi", "pikpak", "xunlei")],
                         [512, 256, 64, 32, 32, 32, 8])

    def test_ended_address_is_asked_for_anew(self):
        again, engine.AGAIN = engine.AGAIN, 0
        try:
            Storage.dead = {"/own/f1?n=1"}
            sub, files = core.look_up(self.link())
            self.run_download(files)
        finally:
            engine.AGAIN = again
        self.assertEqual(self.got("movie.bin"), FILES["f1"])
        self.assertEqual(self.fake.asked, ["f1", "f1"])

    def test_folder(self):
        sub, files = core.look_up(self.link("d1", folder=True, extra={"p": 1}))
        self.assertEqual(sub, "Folder")
        self.assertEqual([f.path for f in files], ["a.bin", "a (2).bin", os.path.join("sub", "b.bin")])
        self.assertEqual(self.fake.asked, [])               # listing asks for no address
        for f in files:
            f.path = os.path.join(sub, f.path)
        self.run_download(files)
        self.assertEqual(self.got("Folder", "a.bin"), FILES["f2"])
        self.assertEqual(self.got("Folder", "a (2).bin"), FILES["f3"])
        self.assertEqual(self.got("Folder", "sub", "b.bin"), FILES["f4"])
        self.assertEqual(sorted(self.fake.asked), ["f2", "f3", "f4"])

    def test_resumes_after_a_restart(self):
        Storage.delay, Storage.slow = 0.3, 0.05         # slowly, so that it is surely stopped half way
        m, link = self.manager(), self.link()
        m.look_up(link)
        self.assertEqual(self.fake.asked, [])
        id = m.add(link)["id"]
        end = time.time() + 30
        while not 0 < m._task(id)["done"] < len(FILES["f1"]) and time.time() < end:
            time.sleep(0.05)
        m.close()
        with open(os.path.join(core.HOME, "downloads.json"), encoding="utf-8") as f:
            saved = f.read()
        self.assertNotIn("secret-token", saved)
        self.assertNotIn("cookie-of-the-account", saved)
        self.assertNotIn(BASE, saved)
        Storage.delay = Storage.slow = 0
        m = self.manager()
        t = self.until(m, id, "finished")
        self.assertEqual(t["title"], "movie.bin")
        with open(os.path.join(t["folder"], "movie.bin"), "rb") as f:
            self.assertEqual(f.read(), FILES["f1"])

    def test_renamed_folder_and_kind(self):
        m, link = self.manager(), self.link("d1", folder=True, extra={"p": 1})
        m.look_up(link)
        t = self.until(m, m.add(link)["id"], "finished")
        self.assertEqual(t["title"], "Folder")
        self.assertNotEqual(t["category"], "models")
        link = self.link("f4")
        m.look_up(link)
        t = self.until(m, m.add(link, name="other.bin")["id"], "finished")
        with open(os.path.join(t["folder"], "other.bin"), "rb") as f:
            self.assertEqual(f.read(), FILES["f4"])

    def api(self):
        class Api(pan.Pan):
            def __init__(api):
                api._begin_pan()
                api._settings, api._offer, api._own, api._list = {"language": "zh"}, None, "", self.manager()
                api._corner = api._main = None

            def add_all(api, links, folder):
                for link in links:
                    api._list.look_up(link)
                return {"id": [api._list.add(link, folder=folder)["id"] for link in links][0]}
        return Api()

    def test_api(self):
        api = self.api()
        mine = next(p for p in api.pan_list() if p["key"] == "pan123")
        self.assertEqual(mine, {"key": "pan123", "name": "测试网盘", "signed": True, "account": "somebody"})
        text = "看看 https://fake.example/s/abc 提取码: 1a2b 吧"
        self.assertEqual(api.pan_open(text), {"key": "pan123", "name": "测试网盘", "share": True,
                                              "url": "https://fake.example/s/abc", "code": "1a2b"})
        self.assertEqual(api._pan_of("https://fake.example/s/abc"), {"key": "pan123", "url": "https://fake.example/s/abc", "code": "1a2b"})
        for other in ("", "hello", "https://example.com/file.zip", "magnet:?xt=urn:btih:" + "0" * 40, None, "http://[", self.link()):
            self.assertEqual(api.pan_open(other), {"error": {"key": "bad_link", "values": {}}}, other)
            self.assertIsNone(api._pan_of(other))
        accounts.forget("pan123")                          # signed out: a share can be seen, not downloaded
        top = api.pan_files("pan123", "https://fake.example/s/abc", "1a2b", None)["items"]
        self.assertEqual([(x["name"], x["folder"]) for x in top], [("movie.bin", False), ("Folder", True)])
        inside = api.pan_files("pan123", "https://fake.example/s/abc", "1a2b", top[1]["ref"])["items"]
        self.assertEqual([x["name"] for x in inside], ["a.bin", "a.bin", "sub"])
        self.assertEqual(api.pan_files("pan123", "", "", None), {"error": {"key": "pan_login", "values": {}}})
        self.assertEqual(api.pan_download("pan123", "https://fake.example/s/abc", "1a2b", [top[0]["ref"]]),
                         {"error": {"key": "pan_login", "values": {}}})
        self.assertEqual(api.pan_login_state(), {"key": "", "done": False})
        self.assertEqual(api.pan_logout("pan123"), {})

    def test_not_signed_in_is_an_error_and_signing_in_goes_on(self):
        api = self.api()
        accounts.forget("pan123")
        m, link = api._list, self.link()
        m.look_up(link)
        id = m.add(link)["id"]
        t = self.until(m, id, "error", wait=20)
        self.assertEqual(t["error"]["key"], "pan_login")
        self.assertEqual(self.fake.asked, ["f1"])           # not again and again
        closed = []
        login = type("Login", (), {"key": "pan123", "provider": self.fake, "stay": False, "done": False,
                                   "close": lambda login: closed.append(1)})()
        api._pan_signed_in(login, {"token": "new"})
        self.assertEqual((login.done, closed, accounts.account("pan123")), (True, [1], "somebody"))
        self.until(m, id, "finished")
        self.assertEqual(api.pan_logout("pan123"), {})
        self.assertFalse(accounts.signed("pan123"))

    def test_what_only_the_user_can_mend_is_not_tried_again(self):
        self.fake.refuse = "pan_space"
        m, link = self.manager(), self.link()
        m.look_up(link)
        t = self.until(m, m.add(link)["id"], "error", wait=20)
        self.assertEqual(t["error"]["key"], "pan_space")
        self.assertEqual(self.fake.asked, ["f1"])

    def test_pause_does_not_wait_for_the_netdisk(self):
        release, slow = threading.Event(), self.fake.link
        self.fake.link = lambda *a: release.wait(20) and slow(*a)
        sub, files = core.look_up(self.link())
        d = core.Download(files, os.path.join(self.dir, "out"), "off")
        d.start()
        time.sleep(0.5)
        began = time.time()
        d.stop()
        d.thread.join(15)
        release.set()
        self.assertEqual(d.stage, "paused")
        self.assertLess(time.time() - began, 5)


if __name__ == "__main__":
    unittest.main()
