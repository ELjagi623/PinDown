"""A file that a paired computer has already is taken from there. Several PinDowns on this computer, as in test_peers.py.
Run: python tests/test_near.py"""
import hashlib
import http.server
import json
import os
import random
import re
import secrets
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

import test_core as T
import test_peers as TP
from app import core, manager, near
from app.wireless import Fetch

until = TP.until
SIZE = 6 * 1024 * 1024 + 321


class Web(http.server.BaseHTTPRequestHandler):
    """Counts what is asked of it. `slow`: seconds for 4 KB on every connection."""
    protocol_version = "HTTP/1.1"
    files, sent, slow, lock = {}, 0, 0, threading.Lock()

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.partition("?")[0]
        data, tag, need = Web.files.get(path, (None, None, None))
        if data is None or need and need not in (self.headers.get("Cookie"), self.headers.get("Authorization")):
            self.send_response(404 if data is None else 403)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        m = re.match(r"bytes=(\d+)-(\d+)$", self.headers.get("Range") or "")
        lo, hi = (int(m[1]), min(int(m[2]), len(data) - 1)) if m else (0, len(data) - 1)
        self.send_response(206 if m else 200)
        if m:
            self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(data)}")
        if tag:
            self.send_header("ETag", tag)
        self.send_header("Content-Length", str(hi - lo + 1))
        self.end_headers()
        for i in range(lo, hi + 1, 4096):
            part = data[i:min(i + 4096, hi + 1)]
            self.wfile.write(part)
            with Web.lock:
                Web.sent += len(part)
            if Web.slow and hi - lo > near.SPOT:
                time.sleep(Web.slow)


server = T.Quiet(("127.0.0.1", 0), Web)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"


class NearTests(unittest.TestCase):
    make, meet, ready = TP.PeersTests.make, TP.PeersTests.meet, TP.PeersTests.ready

    def setUp(self):
        self.dir, self.all, self.lists = tempfile.mkdtemp(), [], []
        core.find_phones, core.range_command = lambda: ([], "phone_none"), T._real_range
        core.tell, core.wake, core.together = lambda device, title: None, lambda s, asleep=False: None, False
        core.helpers[:] = []
        near._open.clear()
        self.data = random.Random(7).randbytes(SIZE)
        self.sha = hashlib.sha256(self.data).hexdigest()
        Web.files, Web.sent, Web.slow = {"/a.bin": (self.data, '"v1-a"', None)}, 0, 0
        self.summed, self.plain = f"{BASE}/a.bin#sha256={self.sha}", f"{BASE}/a.bin"

    def tearDown(self):
        core.helpers[:] = []
        for p in self.all:
            p.close()
        for m in self.lists:
            m.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def list_of(self, name, peers):
        """A PinDown with a list of downloads, whose files `peers` offers."""
        core.HOME = os.path.join(self.dir, name + " home")
        m = manager.Manager({"folder": os.path.join(self.dir, name), "sort": "off", "at_once": "3", "near": "on"})
        m.shelf.serve(peers, lambda: m.settings["near"] == "on")
        self.lists.append(m)
        return m

    def holder(self, name, link=None, asker=None, **k):
        """A paired computer that has downloaded this."""
        p = self.make(name)
        m = self.list_of(name, p)
        if link:
            self.fetch(m, link, **k)
        if asker:
            self.meet(asker, p)
        Web.sent = 0
        return p, m

    def fetch(self, m, link, visitor=None, wait=60):
        m.look_up(link, visitor)
        t = m.add(link)
        until(lambda: t["status"] in ("finished", "error"), wait)
        self.assertEqual((t["status"], t["error"]), ("finished", None))
        return t

    def begin(self, a, link=None, folder="got", slow=0.02, mode="auto", visitor=None):
        core.helpers[:], Web.slow = [a], slow
        d = core.Download(core.look_up(link or self.plain, visitor)[1], os.path.join(self.dir, folder), mode)
        d.start()
        return d

    def right(self, d, data=None):
        d.thread.join(60)
        self.assertEqual((d.stage, d.error), ("finished", None))
        with open(d.entries[0].target, "rb") as f:
            self.assertTrue(f.read() == (data or self.data))
        self.assertFalse(os.path.exists(d.entries[0].state))
        return d.entries[0].by

    def one(self, link=None, **k):
        a = self.make("Desk")
        b, m = self.holder("Laptop", link or self.plain, a, **k)
        self.ready(a, b)
        return a, b, m, "near:" + b.id

    # ---- it comes from there

    def test_a_file_comes_from_the_computer_that_has_it(self):
        for link in (self.summed, self.plain):
            with self.subTest(link):
                a, b, m, n = self.one(link)
                Web.slow = 0.05                             # 8 connections: 0.6 MB/s, about ten seconds
                began = time.time()
                by = self.right(self.begin(a, link, slow=0.05))
                self.assertGreater(by[n], SIZE * 0.6)
                self.assertLess(Web.sent, SIZE * 0.6)
                self.assertLess(time.time() - began, 8)
                self.assertNotIn("lan:" + b.id, by)         # too short for help over the internet
                until(lambda: not b.helping())
                self.tearDown()
                self.setUp()

    def test_what_the_user_sees_and_what_is_counted(self):
        a, b, m, n = self.one(self.summed)
        mine = self.list_of("Desk", a)
        mine.settings["allowance"] = "1000/5"
        core.helpers[:], Web.slow = [a], 0.05
        mine.look_up(self.summed)
        t, seen = mine.add(self.summed), []

        def over():
            live = mine.state()["live"].get(t["id"])
            if live and live["near"]:
                seen.append((live["near"], set(live["devices"]), mine.helpers()[0]))
            return t["status"] == "finished"
        until(over)
        self.assertEqual(seen[-1], (["Laptop"], {"pc", "lan:" + b.id}, {"lan:" + b.id}))
        d = t["devices"]["lan:" + b.id]
        self.assertEqual((d["name"], d["kind"], d["bytes"], t["phone"]), ("Laptop", TP.P.KIND, d["near"], d["near"]))
        self.assertGreater(d["bytes"], SIZE * 0.5)
        self.assertEqual(mine.totals.view()["all"]["other"], d["bytes"])
        self.assertLessEqual(mine.used[1], SIZE - d["bytes"] + 500_000)      # the local network does not use up the allowance
        self.assertGreater(mine.used[1], 0)
        self.assertTrue(mine.shelf.items[t["id"]])          # from now on this computer has it as well

    def test_several_holders_and_one_that_downloads_itself(self):
        a, b, m, n = self.one(self.summed)
        c, m2 = self.holder("Office", self.summed, a)
        self.fetch(m2, self.summed)                         # it has the file twice
        Web.files["/b.bin"] = (self.data[::-1], '"b"', None)
        Web.slow = 0.05
        m2.look_up(BASE + "/b.bin")
        other = m2.add(BASE + "/b.bin")
        until(lambda: other["status"] == "running")
        self.ready(a, b, c)
        real = near.BLOCK
        with mock.patch.object(near, "BLOCK", 16384):
            os_read = b.brought, c.brought
            by = self.right(self.begin(a, self.summed, slow=0.05))
        self.assertEqual((real, len(os_read)), (near.BLOCK, 2))
        self.assertGreater(by.get(n, 0) + by.get("near:" + c.id, 0), SIZE * 0.5)

    def test_a_model_of_several_files(self):
        """Only some of them are there; the rest comes from the internet, and nobody fetches what lies on its disk."""
        a, b, m, n = self.one(self.summed)
        Web.files["/b.bin"] = (self.data[::-1], '"b"', None)
        core.helpers[:], Web.slow = [a], 0.02
        files = [core.look_up(self.summed)[1][0], core.look_up(BASE + "/b.bin")[1][0]]
        d = core.Download(files, os.path.join(self.dir, "got"), "always")
        d.start()
        by = self.right(d)
        self.assertGreater(by[n], 0)
        self.assertLess(by.get("lan:" + b.id, 0), SIZE * 0.2)
        with open(d.entries[1].target, "rb") as f:
            self.assertTrue(f.read() == self.data[::-1])
        self.assertGreater(d.entries[1].by.get("lan:" + b.id, 0), 0)
        self.assertNotIn(n, d.entries[1].by)

    # ---- it must be the same file

    def test_another_file_is_noticed_before_anything_is_taken(self):
        a, b, m, n = self.one()
        wrong = bytes(x ^ 1 for x in self.data[:2000]) + self.data[2000:]
        Web.files["/a.bin"] = (wrong, '"v1-a"', None)       # a site that gives every version the same mark
        d = self.begin(a, slow=0.005)
        self.assertNotIn(n, self.right(d, wrong))
        self.assertTrue(d.near.other)

    def test_a_false_match_that_is_noticed_at_the_end(self):
        """What was taken is thrown away, and the file fetched as usual. Once without a checksum and once with one."""
        for link in (self.plain, self.summed):
            with self.subTest(link):
                a, b, m, n = self.one(link)
                t = m.tasks[0]
                with open(t["paths"][0], "r+b") as f:       # changed, and the date put back
                    f.seek(300_000)
                    f.write(bytes(SIZE - 600_000))
                size, when = os.stat(t["paths"][0])[6], m.shelf.items[t["id"]][t["names"][0]][2]
                os.utime(t["paths"][0], ns=(when, when))
                self.assertEqual(size, SIZE)
                real = near.Finder._from_site
                blind = lambda f, e, spots: [(lo, self.data[lo:lo + 9]) for lo, _ in spots if lo < 200_000] if not e.near else real(f, e, spots)
                with mock.patch.object(near.Finder, "_from_site", blind):
                    d = self.begin(a, link, slow=0.02)
                    self.assertNotIn(n, self.right(d))
                e = d.entries[0]
                self.assertTrue(e.far)
                self.assertGreater(d.bytes[n], 0)
                self.assertEqual(sum(e.by.values()), SIZE)
                self.tearDown()
                self.setUp()

    def test_with_a_value_from_the_user(self):
        """A mismatch may come from the holder, so the site's own file decides. A file that does not match is never offered."""
        a, b, m, n = self.one(self.plain)
        t = m.tasks[0]
        for value, match in ((self.sha, True), ("0" * 64, False)):
            core.helpers[:], Web.slow = [a], 0.05
            d = core.Download(core.look_up(self.plain)[1], os.path.join(self.dir, value[:4]), "auto")
            d.checksum = "sha256:" + value
            d.start()
            self.assertEqual(n in self.right(d), match)
            self.assertGreater(d.bytes[n], 0)
            self.assertEqual(d.match, match)
        self.assertTrue(m.shelf._known(t))
        t["check"] = "mismatch"
        self.assertEqual(m.shelf._known(t), {})
        self.assertNotIn(n, self.right(self.begin(a, slow=0.002)))

    def test_a_file_that_was_changed_or_deleted(self):
        a, b, m, n = self.one(self.plain)
        path = m.tasks[0]["paths"][0]
        os.utime(path, (1e9, 1e9))
        self.assertNotIn(n, self.right(self.begin(a, slow=0.002)))
        self.fetch(m, self.plain)
        os.remove(m.tasks[0]["paths"][0])
        self.assertNotIn(n, self.right(self.begin(a, folder="again", slow=0.002)))

    def test_with_a_checksum_a_changed_file_is_read_once_more(self):
        a, b, m, n = self.one(self.summed)
        t = m.tasks[0]
        os.utime(t["paths"][0], (1e9, 1e9))
        with mock.patch.object(near, "SOON", 0.5):
            self.assertIn(n, self.right(self.begin(a, self.summed, slow=0.05)))
            self.assertEqual(m.shelf.items[t["id"]]["a.bin"][2], int(1e18))       # remembered
            with open(t["paths"][0], "r+b") as f:
                f.write(b"other")
            self.assertNotIn(n, self.right(self.begin(a, self.summed, folder="again", slow=0.005)))
        self.assertEqual(len(m.shelf.wrong), 1)

    def test_a_list_from_before(self):
        """The downloads of 1.6: the list has their checksums, and the files are read before they are offered."""
        a, b, m, n = self.one(self.summed)
        m.shelf.items.clear()
        with mock.patch.object(near, "SOON", 0.5):
            self.assertIn(n, self.right(self.begin(a, self.summed, slow=0.05)))

    def test_moved_and_remembered(self):
        a, b, m, n = self.one(self.plain)
        m.place(m.tasks[0]["id"], os.path.join(self.dir, "elsewhere"), "other name.bin")
        m.close()
        self.lists.remove(m)
        core.HOME = os.path.join(self.dir, "Laptop home")
        m = manager.Manager(m.settings)
        self.lists.append(m)
        m.shelf.serve(b, lambda: True)
        self.assertIn(n, self.right(self.begin(a, slow=0.05)))

    # ---- interruptions

    def test_pause_and_resume(self):
        a, b, m, n = self.one(self.plain)
        real = near.Shelf._file
        slowly = lambda s, peer, id: time.sleep(0.4) or real(s, peer, id)
        with mock.patch.object(near.Shelf, "_file", slowly):
            d = self.begin(a, slow=0.1)
            until(lambda: d.entries[0].by.get(n, 0) > 300_000)
            d.stop()
            d.thread.join(20)
        self.assertEqual(d.stage, "paused")
        with open(d.entries[0].state, encoding="utf-8") as f:
            state = json.load(f)
        self.assertGreaterEqual(sum(hi - lo for lo, hi in state["near"]), state["by"][n])
        had = state["by"][n]
        d = self.begin(a, slow=0.05)
        self.assertGreater(self.right(d)[n], had)

    def test_the_end_is_checked_also_when_the_holder_is_gone(self):
        a, b, m, n = self.one(self.plain)
        real = near.Shelf._file
        with mock.patch.object(near.Shelf, "_file", lambda s, peer, id: time.sleep(0.4) or real(s, peer, id)):
            d = self.begin(a, slow=0.1)
            until(lambda: d.entries[0].by.get(n, 0) > 300_000)
            d.stop()
            d.thread.join(20)
        b.close()
        with mock.patch.object(near.Finder, "_from_site", autospec=True, side_effect=near.Finder._from_site) as asked:
            self.right(self.begin(a, slow=0))
        self.assertTrue(asked.called)

    def test_a_holder_that_vanishes_and_comes_back(self):
        a, b, m, n = self.one(self.summed)
        real, gone = near.Shelf._file, []
        def slowly(s, peer, id):
            time.sleep(0.3)
            return None if gone else real(s, peer, id)
        with mock.patch.object(near.Shelf, "_file", slowly), mock.patch.object(near, "SOON", 0.5), mock.patch.object(near, "BLOCK", 8192):
            d = self.begin(a, self.summed, slow=0.2)        # 160 KB/s: it has to come back for this to end
            until(lambda: d.bytes.get(n))
            gone.append(1)                                  # deleted, or not allowed any more
            for c in list(b.contacts):
                c.line.close()
            until(lambda: not d.near.holders)
            had = d.bytes[n]
            gone.clear()
            until(lambda: d.bytes[n] > had, 30)
        self.right(d)

    def test_deleted_in_the_middle(self):
        a, b, m, n = self.one(self.summed)
        path, real = m.tasks[0]["paths"][0], TP.P.Line.send
        def slowly(line, kind, data=b""):
            if kind == b"F" and len(data) > 1000:
                time.sleep(0.1)
            return real(line, kind, data)
        with mock.patch.object(TP.P.Line, "send", slowly):
            d = self.begin(a, self.summed, slow=0.02)
            until(lambda: d.bytes.get(n))
            os.remove(path)                                 # nothing keeps the user from doing that
            until(lambda: not d.near.holders or not d.thread.is_alive())
        self.right(d)

    def test_only_this_computer(self):
        a, b, m, n = self.one(self.summed)
        self.assertNotIn(n, self.right(self.begin(a, self.summed, mode="off", slow=0.002)))
        real = near.Shelf._file
        with mock.patch.object(near.Shelf, "_file", lambda s, peer, id: time.sleep(0.3) or real(s, peer, id)):
            d = self.begin(a, self.summed, folder="again", slow=0.03)
            until(lambda: d.bytes.get(n))
            d.mode = "off"                                  # changed while it runs
            until(lambda: n not in d.phones)
            self.assertFalse(d.near.holders)
        self.right(d)

    def test_switched_off(self):
        a, b, m, n = self.one(self.summed)
        m.settings["near"] = "off"
        self.assertNotIn(n, self.right(self.begin(a, self.summed, slow=0.002)))

    def test_a_user_who_does_not_share_the_internet_still_offers_files(self):
        a, b, m, n = self.one(self.summed)
        b.share, b.cost = False, lambda here: "metered"     # no internet is needed for it
        b.costs.clear()
        for c in list(b.contacts):
            b._ping(c)
        until(lambda: a.look() == ([], "peer_off"))
        self.assertIn(n, self.right(self.begin(a, self.summed, slow=0.05)))

    def test_an_older_version_is_not_asked(self):
        hello = TP.P.Peers._hello
        with mock.patch.object(TP.P.Peers, "_hello", lambda s, line: {k: v for k, v in hello(s, line).items() if k != "near"}):
            a, b, m, n = self.one(self.summed)
        with mock.patch.object(near.Finder, "_question") as asked:
            self.assertNotIn(n, self.right(self.begin(a, self.summed, slow=0.002)))
        self.assertFalse(asked.called)

    # ---- who learns what

    def question(self, a, b, names, **more):
        nonce = secrets.token_bytes(16)
        words = [near._word(a.keys[b.id].key, nonce, x) for x in names]
        said = near.Finder._question(a, b.id, {"do": "have", "nonce": nonce.hex(), "want": words, **more})
        return [said["has"].get(w) for w in words]

    def take(self, a, b, id, lo=0, hi=9):
        return Fetch(a.part(b.id, {"do": "take", "id": id, "lo": lo, "hi": hi})).stdout.read()

    def test_what_a_holder_refuses(self):
        a, b, m, n = self.one(self.summed)
        c = self.make("Office")
        self.meet(c, b)
        self.ready(c, b)
        name = f"sha256 {self.sha} {SIZE}"
        id, = self.question(a, b, [name])
        self.assertEqual(self.take(a, b, id), f"HTTP/1.1 206 -\r\nContent-Range: bytes 0-9/{SIZE}\r\n\r\n".encode() + self.data[:10])
        self.assertEqual(self.take(a, b, id, SIZE - 1, SIZE - 1)[-1:], self.data[-1:])
        path = m.tasks[0]["paths"][0]
        for bad in ((id, 0, SIZE), (id, -1, 5), (id, 5, 4), (id, "0", 5), (id, 0, True), (id, 0, 1.5), (id, None, None), (path, 0, 9), ("", 0, 9),
                    (None, 0, 9), ([id], 0, 9), ({}, 0, 9), (m.tasks[0]["id"], 0, 9), ("../a.bin", 0, 9), (id[:-1], 0, 9)):
            self.assertTrue(self.take(a, b, *bad).startswith(b"HTTP/1.1 410 "), bad)
        self.assertTrue(self.take(c, b, id).startswith(b"HTTP/1.1 410 "))        # good only for the one that has asked
        self.assertNotEqual(self.question(c, b, [name]), [id])
        self.assertEqual(self.question(a, b, ["sha256 " + "0" * 64 + f" {SIZE}", f"sha256 {self.sha} 5", path, self.plain]), [None] * 4)
        for junk in ({"want": "x"}, {"want": [1, None, []]}, {"nonce": 5}, {"nonce": "zz"}, {"want": ["0" * 32] * 20_000}):
            self.assertEqual(self.question(a, b, [name], **junk), [None], str(junk)[:50])
        m.settings["near"] = "off"
        self.assertTrue(self.take(a, b, id).startswith(b"HTTP/1.1 410 "))
        m.settings["near"] = "on"
        m.remove(m.tasks[0]["id"])                          # off the list
        self.assertTrue(self.take(a, b, id).startswith(b"HTTP/1.1 410 "))

    def test_a_question_says_nothing(self):
        """Neither the address nor the checksum, and never the same twice."""
        a, b, m, n = self.one()
        heard, real = [], b.more["have"]
        b.more["have"] = lambda line, peer, request: heard.append(request) or real(line, peer, request)
        Web.files["/b.bin"] = (self.data[::-1], '"b"', None)
        link = f"{BASE}/b.bin#sha256={hashlib.sha256(self.data[::-1]).hexdigest()}"
        for i in range(2):
            self.right(self.begin(a, link, folder=str(i), slow=0.002), self.data[::-1])
        self.assertEqual({k for h in heard for k in h} - {"n"}, {"do", "nonce", "want"})      # n: the number of the connection
        words = [w for h in heard for w in h["want"]]
        self.assertGreaterEqual(len(words), 4)
        self.assertEqual(len(words), len(set(words)))
        self.assertTrue(all(re.fullmatch("[0-9a-f]{32}", w) for w in words))

    def test_nobody_else_can_read_it(self):
        a, b, m, n = self.one(self.summed)
        seen, real = [], TP.P.Line.send
        def send(line, kind, data=b""):
            seen.append((kind, len(data)))
            return real(line, kind, data)
        with mock.patch.object(TP.P.Line, "send", send):
            self.right(self.begin(a, self.summed, slow=0.05))
        self.assertEqual({k for k, size in seen if size}, {b"F"})

    def test_private_and_signed_in_downloads(self):
        a, b, m, n = self.one()
        cookie = {"name": "sid", "value": "1", "domain": "127.0.0.1", "path": "/"}
        inside = lambda: core.Visitor([cookie])
        hidden = core.Visitor()
        hidden.private = True
        Web.files["/in.bin"] = (self.data, '"in"', "sid=1")
        with mock.patch.object(near.Finder, "_question") as asked:              # never asked for
            for i, (link, v) in enumerate(((BASE + "/in.bin", inside()), (self.plain, inside()), (self.plain, hidden),
                                           (self.plain.replace("//", "//me:secret@"), None))):
                self.right(self.begin(a, link, folder=str(i), slow=0.002, visitor=v))
            d = core.Download(core.look_up(self.plain)[1], os.path.join(self.dir, "x"), "auto")
            d.nameless = True                               # any download from a private window
            d.start()
            self.right(d)
        self.assertFalse(asked.called)
        m.remove(m.tasks[0]["id"])                          # never offered
        for link, v in ((BASE + "/in.bin", inside()), (self.plain + "?1", inside()), (self.plain + "?2", hidden)):
            t = self.fetch(m, link, v)
            self.assertNotIn(t["id"], m.shelf.items)
            self.assertEqual(m.shelf._known(t), {})
        t = self.fetch(m, self.plain + "?3")
        self.assertIn(t["id"], m.shelf.items)

    def test_what_a_file_is_known_by(self):
        f = lambda **k: core.RemoteFile("https://x.com/a.bin", "a.bin", 9, **k)
        self.assertEqual(near.names_of(f(etag='W/"1"')) + near.names_of(f()) + near.names_of(f(etag="1")) + near.names_of(f(etag='""')), [])
        one = f(etag='"1"')
        self.assertEqual(len(near.names_of(one, "A" * 64)), 2)
        for k, v in (("etag", '"2"'), ("size", 8), ("modified", 5.0), ("page_url", "https://x.com/b.bin")):
            two = f(etag='"1"')
            setattr(two, k, v)
            self.assertNotEqual(near.names_of(one), near.names_of(two), k)

    def test_the_users_token(self):
        """Hugging Face: with a token, a file may be one that others cannot have."""
        f = core.RemoteFile("https://huggingface.co/a/b/resolve/main/x.gguf", "x.gguf", 9, sha256="0" * 64)
        asked = []

        class Opener:
            def open(self, request, timeout=0):
                asked.append(dict(request.header_items()))
                raise near.urllib.error.HTTPError(request.full_url, self.code, "", {}, None)
        with mock.patch.object(core, "_opener", Opener()), mock.patch.object(core, "hf_token", lambda: None):
            self.assertTrue(near.for_all(f))
            self.assertFalse(asked)
            with mock.patch.object(core, "hf_token", lambda: "hf_secret"):
                for code, all in ((401, False), (302, True), (404, False)):
                    Opener.code = code
                    near._open.clear()
                    self.assertEqual((near.for_all(f), near.for_all(f)), (all, all))
        self.assertEqual(len(asked), 3)
        self.assertNotIn("secret", str(asked))

    def test_spans(self):
        rnd = random.Random(3)
        for _ in range(300):
            s, truth = near.Spans(), set()
            for _ in range(rnd.randrange(1, 12)):
                lo = rnd.randrange(60)
                hi = lo + rnd.randrange(1, 12)
                s.add(lo, hi)
                truth |= set(range(lo, hi))
            self.assertEqual({x for lo, hi in s.all for x in range(lo, hi)}, truth)
            self.assertTrue(all(a[1] < b[0] for a, b in zip(s.all, s.all[1:])))
            lo = rnd.randrange(70)
            some = set(range(lo, lo + rnd.randrange(1, 9)))
            self.assertEqual((s.hits(lo, max(some) + 1), s.holds(lo, max(some) + 1)), (bool(some & truth), some <= truth))
            for lo, hi in near._spots(s.all, rnd.choice((3, 8))):
                self.assertTrue(lo <= hi and s.holds(lo, hi + 1))


if __name__ == "__main__":
    unittest.main()
