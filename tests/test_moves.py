"""Files between two PinDowns on this computer, and to and from a pretended phone: cut lines, wrong contents, names that want out,
full disks, cancelling on either side.
Run: python tests/test_moves.py"""
import hashlib
import os
import socket
import sys
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_peers as T
from app import core, moves as M, seal, wireless as W

until = T.until


def data(n, seed=b"file"):
    return hashlib.shake_128(seed).digest(n)


class Proxy:
    """Stands between two devices and cuts the line, or changes a byte."""

    def __init__(self, port):
        self.to, self.cut, self.spoil, self.passed, self.open = port, 0, 0, 0, []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                a = self.server.accept()[0]
            except OSError:
                return
            b = socket.create_connection(("127.0.0.1", self.to))
            for x, y in ((a, b), (b, a)):
                threading.Thread(target=self.carry, args=(x, y), daemon=True).start()

    def carry(self, x, y):
        try:
            while d := x.recv(65536):
                self.passed += len(d)
                if self.cut and self.passed > self.cut:
                    self.cut = 0
                    break
                if self.spoil and self.passed > self.spoil:
                    self.spoil, d = 0, d[:-1] + bytes([d[-1] ^ 1])
                y.sendall(d)
        except OSError:
            pass
        for s in (x, y):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def close(self):
        self.server.close()


@unittest.skipUnless(seal.possible(), "needs the cipher of Windows or macOS")
class ComputerTests(T.PeersTests):
    """Between two computers."""

    def setUp(self):
        super().setUp()
        self.moves, self.came, self.ended = [], [], []

    def tearDown(self):
        for m in self.moves:
            m.close()
        super().tearDown()

    def path(self, *p):
        return os.path.join(self.dir, *p)

    def write(self, name, contents):
        p = self.path(name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(contents)
        return p

    def both(self):
        a, b = self.make("Anna"), self.make("Ben")
        ma = M.Moves({"lan": a}, lambda *x: self.path("in-a"), ended=self.ended.append, path=self.path("ma.json"))
        mb = M.Moves({"lan": b}, lambda *x: self.path("in-b"), came=lambda *x: self.came.append(x), path=self.path("mb.json"))
        self.moves += [ma, mb]
        self.meet(a, b)
        self.ready(a, b)
        self.ready(b, a)
        return a, b, ma, mb

    def got(self, *name):
        with open(self.path("in-b", *name), "rb") as f:
            return f.read()

    def left(self):
        return [n for _, _, names in os.walk(self.path("in-b")) for n in names if n.endswith(".part")]

    def test_a_file_and_a_folder(self):
        a, b, ma, mb = self.both()
        one = self.write("out/Lecture 2.pdf", data(3_000_001))
        ma.send("lan:" + b.id, "Ben", [one])
        until(lambda: self.ended)
        self.assertEqual((self.ended[0]["status"], self.got("Lecture 2.pdf") == data(3_000_001)), ("sent", True))
        self.assertEqual(self.came[0][:2] + self.came[0][3:], ([self.path("in-b", "Lecture 2.pdf")], "Lecture 2.pdf", 3_000_001, "Anna", 1))
        if core.WINDOWS:
            with open(self.path("in-b", "Lecture 2.pdf:Zone.Identifier")) as f:
                self.assertIn("ZoneId=3", f.read())
        # again: a second copy, the first is not touched
        ma.send("lan:" + b.id, "Ben", [one])
        until(lambda: len(self.ended) == 2)
        self.assertEqual(self.got("Lecture 2 (2).pdf"), data(3_000_001))
        for n, size in (("a.bin", 300_000), ("sub/b.bin", 0), ("sub/deep/c.bin", 262_144)):
            self.write("out/Model/" + n, data(size, n.encode()))
        os.makedirs(self.path("in-b", "Model"))
        ma.send("lan:" + b.id, "Ben", [self.path("out", "Model")])
        until(lambda: len(self.ended) == 3)
        self.assertEqual([self.got("Model (2)", *n.split("/")) for n in ("a.bin", "sub/b.bin", "sub/deep/c.bin")],
                         [data(300_000, b"a.bin"), b"", data(262_144, b"sub/deep/c.bin")])
        self.assertEqual((self.came[-1][1], len(self.came[-1][0]), self.came[-1][5]), ("Model (2)", 3, 1))
        self.assertEqual((os.listdir(self.path("in-b", "Model")), self.left()), ([], []))
        # several files at once, and the other way round
        ma.came = lambda *x: self.came.append(x)
        mb.ended = self.ended.append
        mb.send("lan:" + a.id, "Anna", [self.write("out/x.txt", b"x"), self.write("out/y.txt", b"yy")])
        until(lambda: len(self.ended) == 4)
        self.assertEqual([c[5] for c in self.came[-2:]], [0, 2])

    def test_goes_on_after_a_cut(self):
        a, b, ma, mb = self.both()
        big = self.write("out/big.iso", data(1 << 20) * 40)
        p = Proxy(b.port)
        self.addCleanup(p.close)
        p.cut = 15 << 20
        with mock.patch.object(T.P, "_dial", lambda who, key, dial=T.P._dial: dial(f"127.0.0.1:{p.port if who.endswith(':' + str(b.port)) else who.split(':')[1]}", key)), \
                mock.patch.object(T.P._Part, "_start", self.through(a, b, p)):
            ma.send("lan:" + b.id, "Ben", [big])
            until(lambda: self.ended, 30)
        self.assertEqual(self.ended[0]["status"], "sent")
        self.assertEqual(hashlib.sha256(self.got("big.iso")).digest(), hashlib.sha256(data(1 << 20) * 40).digest())
        self.assertLess(p.passed, 45 << 20)                 # not from the beginning
        self.assertEqual(self.left(), [])

    @staticmethod
    def through(a, b, p):
        """Every part goes through the proxy, whoever has dialed the line that stays open."""
        def start(part):
            line = T.P._dial(f"127.0.0.1:{b.port}", a.keys[b.id])
            part.take(line)
            line.say(part.request)
        return start

    def test_a_changed_byte(self):
        a, b, ma, mb = self.both()
        p = Proxy(b.port)
        self.addCleanup(p.close)
        p.spoil = 3 << 20
        with mock.patch.object(T.P, "_dial", lambda who, key, dial=T.P._dial: dial(f"127.0.0.1:{p.port}", key)), \
                mock.patch.object(T.P._Part, "_start", self.through(a, b, p)):
            ma.send("lan:" + b.id, "Ben", [self.write("out/f.bin", data(8 << 20))])
            until(lambda: self.ended, 30)
        self.assertEqual((self.ended[0]["status"], p.spoil), ("sent", 0))
        self.assertEqual(self.got("f.bin"), data(8 << 20))

    def test_the_file_changes_and_the_part_too(self):
        """What is on the disk of the receiver, or the file itself, is not what it was: it starts anew."""
        a, b, ma, mb = self.both()
        f = self.write("out/f.bin", data(2_000_000))
        part = self.write("in-b/f.12.part", data(900_000, b"other"))
        id = "a" * 16
        mb.got[f"lan:{a.id} {id}"] = {"added": time.time(), "when": time.time(), "sizes": {"0": 900_000}, "done": 900_000, "parts": {"0": part},
                                      "files": {}, "tops": {}, "base": self.path("in-b"), "status": "", "speed": 0}
        with mock.patch.object(M.secrets, "token_hex", lambda n: id):
            ma.send("lan:" + b.id, "Ben", [f])
        until(lambda: self.ended)
        self.assertEqual((self.got("f.bin") == data(2_000_000), self.left()), (True, []))
        # changed before it could be sent
        with mock.patch.object(ma, "_start"):
            job = ma.send("lan:" + b.id, "Ben", [f])
        self.write("out/f.bin", b"new")
        ma._start("lan:" + b.id)
        until(lambda: len(self.ended) == 2)
        self.assertEqual((self.ended[1]["status"], self.ended[1]["error"]["key"]), ("failed", "send_changed"))
        ma.again(job)
        until(lambda: len(self.ended) == 3)
        self.assertEqual(self.got("f (2).bin"), b"new")

    def test_refusals(self):
        a, b, ma, mb = self.both()
        f = self.write("out/f.bin", data(3_000_000))
        mb.allowed = lambda: False
        job = ma.send("lan:" + b.id, "Ben", [f])
        until(lambda: len(self.ended) == 1)
        mb.allowed = lambda: True
        with mock.patch.object(M.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=M.ROOM + 2_999_999)):
            ma.again(job)
            until(lambda: len(self.ended) == 2)
        with mock.patch.object(M, "near", lambda s: False):
            ma.again(job)
            until(lambda: len(self.ended) == 3)
        self.assertEqual([e["error"]["key"] for e in self.ended], ["send_off", "send_full", "send_far"])
        self.assertEqual((self.left(), mb.state()[0]["error"]["key"]), ([], "disk_full_now"))
        # the disk is full in the middle: said, and it goes on when there is room
        with mock.patch.object(M.os, "fsync", side_effect=OSError(28, "full")):
            ma.again(job)
            until(lambda: len(self.ended) == 4)
        self.assertEqual((self.ended[3]["error"]["key"], len(self.left())), ("send_full", 1))
        with mock.patch.object(T.P.Line, "pour", side_effect=AssertionError):       # everything is there already
            ma.again(job)
            until(lambda: len(self.ended) == 5)
        self.assertEqual((self.ended[4]["status"], self.got("f.bin") == data(3_000_000), self.left()), ("sent", True, []))

    def test_cancel(self):
        a, b, ma, mb = self.both()
        big = self.write("out/big.iso", bytes(120 << 20))
        slowly = lambda real: lambda line, d: (time.sleep(0.02), real(line, d))[1]
        with mock.patch.object(T.P.Line, "pour", slowly(T.P.Line.pour)):
            job = ma.send("lan:" + b.id, "Ben", [big])
            until(lambda: mb.state() and mb.state()[0]["done"] > 1 << 20)
            s = mb.state()[0]
            self.assertEqual((s["way"], s["title"], s["name"], s["status"], s["size"]), ("in", "big.iso", "Anna", "coming", 120 << 20))
            self.assertEqual((len(self.left()), ma.busy(), mb.busy()), (1, True, True))
            ma.cancel(job)                                  # by the sender
            until(lambda: not self.left() and not mb.busy())
            self.assertEqual((ma.state(), mb.state(), self.ended), ([], [], []))
            job = ma.send("lan:" + b.id, "Ben", [big])
            until(lambda: mb.state() and mb.state()[0]["done"] > 1 << 20)
            mb.cancel(mb.state()[0]["id"])                  # by the receiver
            until(lambda: self.ended)
            self.assertEqual(self.ended[0]["error"], {"key": "send_declined", "values": {"name": "Ben"}})
            until(lambda: not self.left())
            self.assertEqual(mb.state(), [])
        ma.again(job)                                       # wanted all the same
        until(lambda: len(self.ended) == 2)
        self.assertEqual((self.ended[1]["status"], self.came[-1][1]), ("sent", "big.iso"))

    def test_waits_for_the_other_and_survives_a_restart(self):
        a, b, ma, mb = self.both()
        f = self.write("out/f.bin", data(500_000))
        b.close()
        until(lambda: not a.look()[0])
        ma.send("lan:" + b.id, "Ben", [f])
        time.sleep(0.5)
        self.assertEqual((ma.state()[0]["status"], ma.busy()), ("waiting", False))
        ma.close()
        b2 = self.make("Ben")
        mb2 = M.Moves({"lan": b2}, lambda *x: self.path("in-b"), path=self.path("mb.json"))
        ma2 = M.Moves({"lan": a}, lambda *x: self.path("in-a"), ended=self.ended.append, path=self.path("ma.json"))
        self.moves += [ma2, mb2]
        b2.start()
        until(lambda: self.ended, 30)
        self.assertEqual((self.ended[0]["status"], self.got("f.bin") == data(500_000)), ("sent", True))

    def test_bad_offers(self):
        """Another device that is paired, but means harm or is broken."""
        a, b, ma, mb = self.both()
        good = {"do": "put", "id": "b" * 16, "n": 0, "of": 1, "all": 5, "title": "t", "name": "x.txt", "size": 5}
        for bad in ({"id": "../../x"}, {"id": 5}, {"n": 1}, {"n": -1}, {"of": 0}, {"of": 10 ** 9}, {"size": -1}, {"size": 6}, {"size": True}, {"size": 1.5},
                    {"size": 1 << 60, "all": 1 << 60}, {"name": None}, {"name": ["x"]}, {"do": "fetch"}):
            line = a.line(b.id)
            line.say({**good, **bad})
            self.assertRaises(OSError, line.hear)
            line.close()
        inside = os.path.realpath(self.path("in-b"))
        for i, name in enumerate(("../../evil.txt", "C:\\Windows\\evil.txt", "/etc/evil", "a/../../../evil", "CON", "nul.txt", "x:stream", "..", "", "   ", "a\u202etxt.exe",
                                  "\0", "y" * 1500 + ".txt", "/".join("d" * 30), "\\\\server\\share\\evil")):
            line = a.line(b.id)
            line.say({**good, "id": f"{i:016x}", "name": name, "title": name})
            self.assertEqual(line.hear()["at"], 0, name)
            line.say({"from": 0})
            line.pour(b"12345")
            line.say({"sum": hashlib.sha256(b"12345").hexdigest()})
            r = line.hear()
            while r.get("got") or r.get("busy"):
                r = line.hear()
            self.assertTrue(r["done"], name)
            line.close()
        found = [os.path.realpath(os.path.join(at, n)) for at, _, names in os.walk(self.dir) for n in names if n.endswith((".json", ".new")) is False]
        self.assertEqual([f for f in found if not f.startswith(inside)], [])
        self.assertEqual(len(found), 15)
        self.assertFalse([f for f in found if "\u202e" in f])
        # more than it said, less than it said, something else than it said
        for i, (pieces, digest) in enumerate((([b"12345", b"6"], b"12345"), ([b"123"], b"123"), ([b"12345"], b"54321"), ([], b""))):
            line = a.line(b.id)
            line.say({**good, "id": f"{i + 50:016x}", "name": "bad.txt"})
            line.hear()
            line.say({"from": 0})
            for p in pieces:
                line.pour(p)
            line.say({"sum": hashlib.sha256(digest).hexdigest()})
            r = line.hear()
            while r.get("got") or r.get("busy"):
                r = line.hear()
            self.assertEqual(r, {"no": "damaged"})
            line.close()
        time.sleep(0.2)
        self.assertEqual((self.left(), os.path.exists(self.path("in-b", "bad.txt"))), ([], False))

    def test_forgotten_in_the_middle(self):
        a, b, ma, mb = self.both()
        big = self.write("out/big.iso", bytes(60 << 20))
        with mock.patch.object(T.P.Line, "pour", lambda line, d, real=T.P.Line.pour: (time.sleep(0.02), real(line, d))[1]):
            ma.send("lan:" + b.id, "Ben", [big])
            until(lambda: mb.state() and mb.state()[0]["done"] > 1 << 20)
            b.forget("lan:" + a.id)
            mb.forget("lan:" + a.id)
            until(lambda: not mb.busy() and not self.left())
        self.assertFalse(os.path.exists(self.path("in-b", "big.iso")))
        until(lambda: self.ended)
        self.assertEqual(self.ended[0]["status"], "failed")


class PhoneLine(W.Line):
    """The phone's end of a line, as in Link.java."""

    def __init__(self, sock, key):
        hello = bytes(T.P._exactly(sock, 24))
        mine = os.urandom(16)
        sock.sendall(mine)
        now = W._mac(key, hello, mine)
        self.sock, self.reads, self.sent, self.now, self.lock, self.ours, self.theirs = sock, 0, 0, now, threading.Lock(), None, None
        self.reply, self.reply_check, self.request, self.request_check = (W._mac(now, w) for w in (b"request", b"request check", b"reply", b"reply check"))
        self.ours, self.theirs = seal.Stream(W._mac(now, b"reply file")), seal.Stream(W._mac(now, b"request file"))


@unittest.skipUnless(seal.possible(), "needs the cipher of Windows or macOS")
class PhoneTests(unittest.TestCase):
    """A pretended phone that takes files and has some. Files.java itself was tried on a real one."""

    def setUp(self):
        self.dir = T.tempfile.mkdtemp()
        self.phone_has, self.files, self.ended, self.came = [], True, [], []
        self.air = W.Wireless(os.path.join(self.dir, "phone.json"))
        self.key = W.Keys("ABCDEFGHJKLMNPQR")
        self.server = socket.create_server(("127.0.0.1", 0))
        self.air.phones["p1"] = {"name": "Pixel", "code": self.key.code}
        self.air.here["p1"] = {"address": f"127.0.0.1:{self.server.getsockname()[1]}", "seen": time.time(), "asked": time.time() + 999, "until": time.time() + 999, "no": "low"}
        away = types.SimpleNamespace(names={"pc": "PC"}, want=lambda: None, takes=lambda i: None)
        self.phone = M.Moves({"lan": away}, lambda *a: os.path.join(self.dir, "phone"), path=os.path.join(self.dir, "p.json"))
        self.moves = M.Moves({"air": self.air}, lambda *a: os.path.join(self.dir, "pc"), lambda *a: self.came.append(a), self.ended.append, path=os.path.join(self.dir, "m.json"))
        threading.Thread(target=self.serve, daemon=True).start()

    def tearDown(self):
        self.moves.close()
        self.phone.close()
        self.server.close()
        self.air.close()
        T.shutil.rmtree(self.dir, ignore_errors=True)

    def serve(self):
        while True:
            try:
                s = self.server.accept()[0]
            except OSError:
                return
            threading.Thread(target=self.talk, args=(s,), daemon=True).start()

    def talk(self, s):
        try:
            line = PhoneLine(s, self.key.key)
            while True:
                q = line.hear()
                if q["do"] == "put" and self.files:
                    self.phone._try(line, "lan:pc", q)
                elif q["do"] == "files":
                    line.say({"files": [{"id": "c" * 16, "n": [i for i, p in enumerate(self.phone_has) if p]}]})
                elif q["do"] == "give":
                    p, n = self.phone_has[q["n"]], q["n"]
                    st = os.stat(p)
                    self.phone._give(line, {"path": p, "size": st.st_size, "time": st.st_mtime_ns}, {"do": "put", "id": q["id"], "n": n, "of": len(self.phone_has),
                                     "all": sum(os.path.getsize(p) for p in self.phone_has if p), "title": "t", "name": os.path.basename(p), "size": st.st_size}, threading.Event(), lambda got: None)
                    self.phone_has[n] = None
                else:
                    line.say({"id": "p1", "name": "Pixel", "links": 0, "giving": sum(map(bool, self.phone_has)), **({"files": True} if self.files else {})})
        except (OSError, M.No):
            s.close()

    def write(self, name, contents):
        p = os.path.join(self.dir, name)
        with open(p, "wb") as f:
            f.write(contents)
        return p

    def read(self, *p):
        with open(os.path.join(self.dir, *p), "rb") as f:
            return f.read()

    def test_to_the_phone(self):
        """Also when it may not download: this file does not come from the internet."""
        self.moves.send("air:p1", "Pixel", [self.write("a.bin", data(2_000_000))])
        until(lambda: self.ended)
        self.assertEqual((self.ended[0]["status"], self.read("phone", "a.bin") == data(2_000_000)), ("sent", True))

    def test_an_older_app(self):
        self.files = False
        self.moves.send("air:p1", "Pixel", [self.write("a.bin", b"x")])
        until(lambda: self.ended)
        self.assertEqual(self.ended[0]["error"], {"key": "send_old", "values": {"name": "Pixel"}})

    def test_from_the_phone(self):
        self.phone_has = [self.write("p.jpg", data(700_000)), self.write("q.jpg", data(5, b"q"))]
        self.air._greet(self.key, self.air.here["p1"]["address"])       # it looks in, and hears that there is something
        until(lambda: len(self.came) == 2)
        self.assertEqual([c[1:2] + c[3:] for c in self.came], [("p.jpg", 700_000, "Pixel", 0), ("q.jpg", 5, "Pixel", 2)])
        self.assertEqual((self.read("pc", "p.jpg") == data(700_000), self.read("pc", "q.jpg")), (True, data(5, b"q")))


for name in [n for n in dir(T.PeersTests) if n.startswith("test_")]:        # those run in their own file
    if name not in vars(ComputerTests):
        setattr(ComputerTests, name, None)


class NearTests(unittest.TestCase):
    def test_near(self):
        def sock(here, there):
            return types.SimpleNamespace(getsockname=lambda: (here, 1), getpeername=lambda: (there, 2))
        nets = [M.web.Network("172.24.140.5", "172.24.140.5/21"), M.web.Network("130.1.2.3", "130.1.2.3/24")]
        with mock.patch.object(M.web, "networks", lambda *a: nets):
            for here, there, good in (("127.0.0.1", "127.0.0.1", True), ("172.24.140.5", "172.24.141.83", True), ("172.24.140.5", "10.1.1.1", True),
                                      ("172.24.140.5", "8.8.8.8", False), ("130.1.2.3", "130.1.99.1", True), ("130.1.2.3", "130.2.0.1", False),
                                      ("10.8.0.2", "10.8.0.1", False), ("192.168.137.1", "192.168.137.20", True), ("172.24.140.5", "100.64.0.1", False),
                                      ("169.254.1.1", "169.254.7.7", True)):
                self.assertEqual(M.near(sock(here, there)), good, (here, there))

    def test_clean(self):
        for name, clean in (("a.txt", "a.txt"), ("..\\..\\a", "a"), ("", "file"), ("...", "file"), ("a\u202egnp.exe", "agnp.exe"), ("con", "_con")):
            self.assertEqual(M.clean(name), clean)


if __name__ == "__main__":
    unittest.main()
