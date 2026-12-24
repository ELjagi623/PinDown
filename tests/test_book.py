"""Checks what is set for single sites: addresses, passwords, connections, and signing in by Digest.
Run: python tests/test_book.py"""
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import test_core as T
from app import book, core, net

NAME, WORD = "wang", 'pass "w\\:rd'          # for Digest, Windows only takes letters of its own alphabet


class Locked(T.Site):
    """Lets nobody in without a password: /basic, /digest."""
    seen, most, now, gate = [], 0, 0, threading.Lock()

    def do_GET(self):
        kind, said = self.path.split("/")[1], self.headers.get("Authorization") or ""
        Locked.seen.append(said)
        if kind == "basic":
            good, ask = said == "Basic " + base64.b64encode(f"{NAME}:{WORD}".encode()).decode(), 'Basic realm="x"'
        else:
            ask, good = 'Digest realm="study", nonce="abc", qop="auth", algorithm=MD5', False
            if said.startswith("Digest "):
                f = {k: a or b for k, a, b in re.findall(r'(\w+)=(?:"((?:\\.|[^"])*)"|([^,\s]+))', said)}
                md5 = lambda s: hashlib.md5(s.encode()).hexdigest()
                good = f["response"] == md5(":".join([md5(f"{NAME}:study:{WORD}"), "abc", f["nc"], f["cnonce"], "auth", md5("GET:" + self.path)]))
        if not good:
            return self.reply(401, b"no", WWW_Authenticate=ask)
        self.path = "/file.bin"
        with Locked.gate:
            Locked.now += 1
            Locked.most = max(Locked.most, Locked.now)
        try:
            super().do_GET()
        finally:
            with Locked.gate:
                Locked.now -= 1


server = T.Quiet(("127.0.0.1", 0), Locked)
threading.Thread(target=server.serve_forever, daemon=True).start()
PLACE = f"127.0.0.1:{server.server_port}"
BASE = "http://" + PLACE


class BookTests(unittest.TestCase):
    def setUp(self):
        T.Site.delay, T.Site.cut, T.Site.expired, T.Site.wrong, T.Site.slow, T.Site.line = 0, 0.0, set(), False, 0, 0
        core.helpers[:] = []
        core.find_phones, core.wake, core.tell = lambda: ([], "phone_none"), lambda *a, **k: None, lambda *a: None
        core.range_command = T._real_range
        Locked.seen, Locked.most = [], 0
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "sites.json")
        core.sites, core.most = book.Book(self.path), 0

    def tearDown(self):
        core.sites, core.most = book.Book(), 0
        shutil.rmtree(self.dir, ignore_errors=True)

    def fetch(self, path, visitor=None):
        files = core.look_up(BASE + path, visitor)[1]
        d = core.Download(files, self.dir, "off")
        d.start()
        d.thread.join(60)
        self.assertEqual((d.stage, d.error and d.error.key), ("finished", None))
        with open(d.entries[0].target, "rb") as f:
            self.assertEqual(f.read(), T.DATA)
        return d

    def test_which_site_is_meant(self):
        self.assertEqual([book.form(x) for x in ("https://Example.com/", "*.x.org/files/", "http://u:p@h:8080/a?b=1", "[::1]:80", "a b", "*", "")],
                         ["example.com", "*.x.org/files/", "h:8080/a", "[::1]:80", "", "", ""])
        fits = lambda site, url, below=True: book._fits(book.form(site), url, below)
        self.assertTrue(fits("example.com", "https://files.example.com/a") and fits("www.example.com", "https://example.com/a", False))
        self.assertFalse(fits("example.com", "https://files.example.com/a", False) or fits("example.com", "https://badexample.com/") or
                         fits("example.com", "https://example.com.evil.net/"))
        self.assertTrue(fits("*.example.com", "https://a.b.example.com/", False) and fits("example.com/a/", "https://example.com/a/b.zip"))
        self.assertFalse(fits("example.com/a/", "https://example.com/b/a/") or fits("example.com:8080", "https://example.com/"))
        self.assertTrue(fits("example.com:443", "https://example.com/"))

    def test_the_most_exact_entry_counts(self):
        core.sites.put({"site": "example.com", "connections": 4, "agent": "A"})
        core.sites.put({"site": "example.com/slow", "connections": 1})
        self.assertEqual([core.connections("https://example.com" + p) for p in ("/x", "/slow/x")], [4, 1])
        self.assertEqual(core.introduced("https://example.com/slow/x").agent, "A")
        self.assertIsNone(core.introduced("https://other.com/"))
        self.assertEqual(core.sites.put({"site": "not a site"}), "")

    def test_a_password_is_never_written_plainly(self):
        core.sites.put({"site": PLACE, "user": NAME}, WORD)
        with open(self.path, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("pass", text.replace("password", ""))
        self.assertNotIn(base64.b64encode(WORD.encode()).decode(), text)
        self.assertNotIn("secret", json.dumps(core.sites.listed()))
        self.assertEqual(core.sites.login(BASE + "/x"), (NAME, WORD))
        if core.WINDOWS:
            again = book.Book(self.path)
            self.assertEqual(again.login(BASE + "/x"), (NAME, WORD))
            again.put({"site": PLACE, "user": NAME, "connections": "2"})         # the rest changes, the password stays
            self.assertEqual(book.Book(self.path).login(BASE + "/x"), (NAME, WORD))
            again.entries[0]["secret"] = base64.b64encode(b"x" * 200).decode()
            self.assertIsNone(again.login(BASE + "/x"))
        with mock.patch.object(core, "WINDOWS", False):                         # a Mac: only until the end
            core.sites.put({"site": "mac.example", "user": "a"}, "b")
            self.assertEqual(core.sites.login("https://mac.example/"), ("a", "b"))
            self.assertEqual(book.Book(self.path).login("https://mac.example/"), ("a", ""))

    def test_signing_in(self):
        for path in ("/basic", "/digest"):
            with self.assertRaises(core.UserError) as e:
                core.look_up(BASE + path)
            self.assertEqual(e.exception.key, "password_missing")
        core.sites.put({"site": PLACE, "user": NAME}, "wrong")
        for path in ("/basic", "/digest"):
            with self.assertRaises(core.UserError) as e:
                core.look_up(BASE + path)
            self.assertEqual(e.exception.key, "password_wrong")
        core.sites.put({"site": PLACE, "user": NAME}, WORD)
        for path in ("/basic", "/digest"):
            d = self.fetch(path)
            self.assertTrue(d.entries[0].remote.private, "no other device may help")

    def test_a_password_in_the_link_works_for_digest_too(self):
        url = "http://" + core.urllib.parse.quote(NAME) + ":" + core.urllib.parse.quote(WORD, safe="") + "@" + PLACE + "/digest"
        link, _, files = core.locate(url)
        self.assertNotIn(NAME, link)
        self.assertEqual(files[0].size, len(T.DATA))

    def test_the_number_of_connections(self):
        T.Site.slow = 0.001
        core.sites.put({"site": PLACE, "user": NAME, "connections": 2}, WORD)
        d = self.fetch("/basic")
        self.assertTrue(d.settled)
        self.assertLessEqual(Locked.most, 3)                    # one may be ending while the next begins
        core.sites.remove(PLACE)
        core.most = 12
        self.assertEqual(core.connections(BASE), 12)

    def test_sites_without_the_proxy(self):
        try:
            net.use("own", "127.0.0.1:9", "example.com, *.edu.cn;  intern")
            self.assertEqual([net._spared(h) for h in ("example.com", "a.example.com", "badexample.com", "x.edu.cn", "edu.cn", "org")],
                             [True, True, False, True, True, False])
        finally:
            net.use("system")


if __name__ == "__main__":
    unittest.main()
