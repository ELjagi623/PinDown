"""Checks what is done with public trackers, and above all when they are not asked. Nothing leaves this computer.
Run: python tests/test_trackers.py"""
import http.server
import json
import os
import re
import threading
import time
import types
import unittest
import urllib.parse
from unittest import mock

import test_core as T
import test_torrent as B
from app import core, extra, torrent, trackers

lt = B.lt


class Tracker(http.server.BaseHTTPRequestHandler):
    """Writes down who asks: [(path, event, port), ...]"""
    asked, peers = [], []

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        Tracker.asked.append((u.path + "?" + u.query.split("&")[0], q.get("event", [""])[0], q["port"][0]))
        body = lt.bencode({b"interval": 1800, b"peers": [{b"ip": b"127.0.0.1", b"port": p, b"peer id": b"x" * 20} for p in Tracker.peers]})
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ListTests(unittest.TestCase):
    def setUp(self):
        self.asked, self.pages = [], {}
        home = T.tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        for what, name, value in ((core, "HOME", home.name), (core, "follow", self.follow), (trackers, "on", True), (trackers, "update", True), (trackers, "own", "")):
            p = mock.patch.object(what, name, value)
            p.start()
            self.addCleanup(p.stop)

    def follow(self, url):
        self.asked.append(url)
        if url not in self.pages:
            raise OSError("no network")
        body = self.pages[url].encode()
        r = mock.MagicMock(status=200)
        r.read = lambda n=-1: body[:n]
        return url, r

    def test_what_is_a_tracker(self):
        good = ["udp://a.example.org:80/announce", "http://1.2.3.4/announce", "https://b.example.org:443/announce"]
        self.assertEqual(trackers.clean("\n\n".join(good + good[:1]) + "\r\n javascript:x file:///c:/a http:// udp://u:p@x.org/ udp://x.org:99999/ wss://x.org\n"), good)
        near = ["http://127.0.0.1/announce", "http://192.168.1.1/announce", "http://[::1]/a", "http://router/a", "udp://nas.local:80/a", "http://x.org/a?passkey=1"]
        self.assertEqual(trackers.clean("\n".join(near)), near, "the user may do that")
        self.assertEqual(trackers.clean("\n".join(near + good), True), good)
        self.assertEqual(trackers.clean("\n".join(trackers.USUAL), True), trackers.USUAL)

    def test_who_knows_the_members(self):
        for a in ("https://t.example/announce.php?passkey=0123", "http://t.example/a1b2c3d4e5f60718293a4b5c6d7e8f90/announce", "https://t.example/announce?authkey=1&torrent_pass=2",
                  "http://t.example/tracker.php/a1b2c3d4e5f60718293a4b5c6d7e8f90/announce", "https://t.example/announce?pid=3", "https://t.example/announce.php?id=1&secure=zz"):
            self.assertTrue(trackers.personal(["udp://x.org/announce", a]), a)
        for a in trackers.USUAL + ["http://tracker.archlinux.org:6969/announce", "http://bt1.archive.org:6969/announce", "udp://secure.example.org:80/announce", "https://torrent.ubuntu.com/announce"]:
            self.assertFalse(trackers.personal([a]), a)

    def test_the_list_is_fetched_seldom(self):
        self.pages[trackers.SOURCES[1]] = "udp://new.example.org:1/announce\n\nhttp://192.168.0.1/announce\n"
        self.assertEqual(trackers.listed(), trackers.USUAL)
        trackers.refresh()
        self.assertEqual((trackers.listed(), self.asked), (["udp://new.example.org:1/announce"], trackers.SOURCES[:2]))
        trackers.refresh()
        self.assertEqual(len(self.asked), 2)
        old = time.time() - trackers.EVERY - 5
        os.utime(trackers._file(), (old, old))
        self.pages.clear()
        trackers.refresh()
        self.assertEqual((trackers.listed(), len(self.asked)), (["udp://new.example.org:1/announce"], 5), "the old one is better than none")
        trackers.refresh()
        self.assertEqual(len(self.asked), 5, "not again at once")

    def test_without_any_answer(self):
        trackers.refresh()
        trackers.refresh()
        self.assertEqual((len(self.asked), trackers.listed()), (3, trackers.USUAL))

    def test_when_nothing_is_fetched(self):
        with mock.patch.object(trackers, "update", False):
            self.assertEqual(trackers.now(), trackers.USUAL)
        with mock.patch.object(trackers, "own", "udp://mine.example.org:1/a"):
            self.assertEqual(trackers.now(), ["udp://mine.example.org:1/a"])
        with mock.patch.object(trackers, "on", False):
            self.assertEqual(trackers.now(), [])
        time.sleep(0.2)
        self.assertEqual(self.asked, [])
        trackers.now()
        end = time.time() + 5
        while len(self.asked) < 3 and time.time() < end:
            time.sleep(0.02)
        self.assertEqual(self.asked, trackers.SOURCES)

    def test_settings(self):
        api = types.SimpleNamespace(_settings={**extra.NEW})
        api.set = lambda k, v: (api._settings.update({k: v}), extra.Extra._changed(api, k))
        show = lambda *a: extra.Extra.trackers(api, *a)
        api.set("trackers", "on")
        self.assertEqual(show(), {"list": trackers.USUAL, "own": False})
        self.assertEqual(show("\n".join(trackers.USUAL)), {"list": trackers.USUAL, "own": False}, "nothing was changed")
        self.assertEqual(show("udp://mine.example.org:1/a nonsense"), {"list": ["udp://mine.example.org:1/a"], "own": True})
        self.assertEqual(show("  "), {"list": trackers.USUAL, "own": False})
        api.set("trackers", "off")
        self.assertEqual(trackers.now(), [])

    def test_texts(self):
        with open(os.path.join(T.ROOT, "app", "strings.json"), encoding="utf-8") as f:
            texts = json.load(f)
        used = set()
        for name in ("index.html", "more.js"):
            with open(os.path.join(T.ROOT, "app", "ui", name), encoding="utf-8") as f:
                used |= set(re.findall(r'"(trackers\w*)"', f.read()))
        for language in texts.values():
            self.assertEqual(used - language.keys(), set())


@unittest.skipUnless(lt, "libtorrent is not installed")
class PrivateTests(B.TorrentTests):
    def setUp(self):
        super().setUp()
        Tracker.asked, Tracker.peers = [], []
        self.server = T.Quiet(("127.0.0.1", 0), Tracker)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.public = [f"{self.base}/announce?public{i}" for i in range(3)]
        for name, value in (("on", True), ("update", False), ("own", "\n".join(self.public))):
            p = mock.patch.object(trackers, name, value)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        super().tearDown()
        self.server.shutdown()
        self.server.server_close()

    def asked(self, path):
        return [event for p, event, _ in Tracker.asked if p.startswith(path)]

    def made(self, private, own="/announce?own", **k):
        data = lt.bdecode(self.make(tracker=False, **k))
        if private:
            data[b"info"][b"private"] = 1
        if own:
            data[b"announce"] = (self.base + own).encode()
        return lt.bencode(data)

    def secret(self):
        """From here on every torrent is a private one. The sharers here do not tell what is in one that really is."""
        p = mock.patch.object(torrent, "_private", lambda info: True)
        p.start()
        self.addCleanup(p.stop)

    def link(self, data, *own):
        return self.magnet(data, False) + "".join("&tr=" + urllib.parse.quote(self.base + o, safe="") for o in own)

    def test_a_magnet_link_that_names_nobody(self):
        """Only the public trackers know somebody. They are asked all, though the first ones have answered."""
        data = self.made(False, None)
        self.share(data)
        Tracker.peers = B.Web.peers[:]
        self.end(self.begin(self.link(data)))
        for i in range(3):
            self.assertIn("started", self.asked(f"/announce?public{i}"))
        with mock.patch.object(trackers, "on", False), self.assertRaises(core.UserError):
            torrent.close()
            torrent._forget(torrent._hash(lt.load_torrent_buffer(data)))
            Tracker.asked.clear()
            torrent.look_up(self.link(data), patience=2)
        self.assertEqual(Tracker.asked, [])

    def test_a_private_torrent_file(self):
        data = self.made(True)
        self.share(data)
        Tracker.peers = B.Web.peers[:]
        self.end(self.begin(self.put(data)))
        torrent.close()
        self.assertIn("started", self.asked("/announce?own"))
        self.assertEqual(self.asked("/announce?public"), [])

    def test_a_magnet_link_with_a_key(self):
        """Its tracker knows its members: nobody else is told from the first moment on, not even while we do not know what it is."""
        key = "/announce?passkey=a1b2c3d4e5f60718293a4b5c6d7e8f90"
        data = self.made(False, key)
        self.secret()
        self.share(data)
        Tracker.peers = B.Web.peers[:]
        with mock.patch.object(torrent, "HOLD", 0):
            self.end(self.begin(self.link(data, key)))
        torrent.close()
        self.assertIn("started", self.asked(key))
        self.assertEqual(self.asked("/announce?public"), [])

    def test_its_own_tracker_is_asked_first(self):
        data = self.made(False)
        self.secret()
        self.share(data)
        Tracker.peers = B.Web.peers[:]
        self.end(self.begin(self.link(data, "/announce?own")))
        torrent.close()
        self.assertEqual(self.asked("/announce?public"), [], "it told in time that it is private")

    def test_it_turns_out_to_be_private(self):
        data = self.made(False)
        self.secret()
        self.share(data)
        with mock.patch.object(torrent, "HOLD", 0.3):
            found = []
            t = threading.Thread(target=lambda: found.append(torrent.look_up(self.link(data, "/announce?own"))))
            t.start()
            self.wait(lambda: all("started" in self.asked(f"/announce?public{i}") for i in range(3)), 20)
            user = next(iter(torrent._sessions[0].users.values()))
            user.handle.connect_peer(("127.0.0.1", B.Web.peers[0]))         # somebody we got to know through them
            t.join(30)
        source = found[0][1][0].source
        self.wait(lambda: all(self.asked(f"/announce?public{i}")[-1] == "stopped" for i in range(3)), 10, "they still think that we are there")
        params = source.params()
        self.assertEqual((params.trackers, params.peers), ([self.base + "/announce?own"], []))
        before = len(Tracker.asked)
        looked_from = {port for _, _, port in Tracker.asked}
        Tracker.peers = B.Web.peers[:]
        self.end(self.begin(self.link(data, "/announce?own")))
        torrent.close()
        later = Tracker.asked[before:]
        self.assertTrue(later and all(p == "/announce?own" or event == "stopped" for p, event, _ in later), later)      # signing off may come twice
        self.assertFalse({port for _, event, port in later if event == "started"} & looked_from, "it can be told that this is the same one")

    def test_they_are_not_noted_with_the_download(self):
        """Taken off the list, or switched off: they must not come back from the notes."""
        data = self.made(False, files={"a.bin": 6_000_000})
        self.share(data, speed=1_000_000)
        Tracker.peers = B.Web.peers[:]
        link = self.put(data)
        job = self.begin(link)
        self.wait(lambda: job.done > 500_000)
        self.assertIn("started", self.asked("/announce?public0"))
        job.stop()
        job.thread.join(20)
        with open(os.path.join(job.work, "resume"), "rb") as f:
            self.assertEqual(lt.read_resume_data(f.read()).trackers, [self.base + "/announce?own"])
        torrent.close()
        Tracker.asked.clear()
        self.sharers[0][1].set_upload_limit(0)
        with mock.patch.object(trackers, "on", False):
            self.end(self.begin(link))
        self.assertEqual(self.asked("/announce?public"), [])
        self.assertIn("started", self.asked("/announce?own"))


for _name in [n for n in dir(B.TorrentTests) if n.startswith("test_")]:       # those run in their own file
    if _name not in vars(PrivateTests):
        setattr(PrivateTests, _name, None)


if __name__ == "__main__":
    unittest.main()
