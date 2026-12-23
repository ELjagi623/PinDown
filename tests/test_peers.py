"""Several PinDowns on this computer that pair, find each other and download together.
Run: python tests/test_peers.py"""
import hashlib
import json
import os
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_core as T
from app import core, peers as P, roads

P.LOCAL_OK = True
HOME = {"127.0.0.1": "127.0.0.1"}
_first = 20000 + os.getpid() // (4 if core.WINDOWS else 1) % 2000 * 12       # tests that run at the same time must not meet each other
PORTS = range(_first, _first + 12)


def until(what, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        r = what()
        if r:
            return r
        time.sleep(0.03)
    raise AssertionError("waited in vain")


class PeersTests(unittest.TestCase):
    def setUp(self):
        self.dir, self.all = tempfile.mkdtemp(), []
        T.Site.delay, T.Site.cut, T.Site.expired, T.Site.wrong, T.Site.slow, T.Site.line = 0, 0.0, set(), False, 0, 0
        core.find_phones, core.range_command = lambda: ([], "phone_none"), T._real_range
        core.helpers[:], core.together = [], False
        P._hosts.clear()

    def tearDown(self):
        core.helpers[:] = []
        for p in self.all:
            p.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, name, **k):
        p = P.Peers(os.path.join(self.dir, name + ".json"), places=HOME, ports=PORTS, **k)
        p.name, p.cost = name, lambda here: ""
        self.all.append(p)
        return p

    def meet(self, a, b, yes=(True, True)):
        """Both sheets are open; the user of a picks b, and both compare the digits."""
        b.nearby()
        found = until(lambda: next((f for f in (b.nearby() and a.nearby())["found"] if f["name"] == b.name), None))
        self.assertTrue(a.ask(found["address"]))
        until(lambda: a.pairing["state"] == "code" and b.pairing and b.pairing["state"] == "code")
        self.assertRegex(a.pairing["code"], r"^\d{6}$")
        self.assertEqual(a.pairing["code"], b.pairing["code"])
        self.assertEqual((a.pairing["name"], b.pairing["name"]), (b.name, a.name))
        a.answer(yes[0])
        b.answer(yes[1])
        until(lambda: {a.pairing["state"], b.pairing["state"]} <= {"done", "failed"})

    def ready(self, a, *others):
        until(lambda: len(a.look()[0]) == len(others))
        self.assertEqual({a.info(d)["name"] for d in a.look()[0]}, {o.name for o in others})

    def download(self, a, folder="got"):
        core.helpers[:] = [a]
        T.Site.slow = 0.015                                 # slow enough that the others can join in
        d = core.Download(core.look_up(T.BASE + "/file.bin")[1], os.path.join(self.dir, folder), "always")
        d.start()
        d.thread.join(60)
        self.assertEqual((d.stage, d.error), ("finished", None))
        with open(d.entries[0].target, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), T.SHA)
        return d

    def test_the_curve(self):
        """The examples of RFC 7748."""
        h = bytes.fromhex
        self.assertEqual(P._x25519(h("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4"),
                                   h("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c")).hex(),
                         "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552")
        k = u = b"\x09" + bytes(31)
        for i in range(1000):
            k, u = P._x25519(k, u), k
            if not i:
                self.assertEqual(k.hex(), "422c8e7a6227d7bca1350b3e2bb7279f7897b87bb6854b783c60e80311ae3079")
        self.assertEqual(k.hex(), "684cf59ba83309552800ef566f2f4d3c1c3887c49360e3875f2eb94d99532c51")
        a, b = secrets.token_bytes(32), secrets.token_bytes(32)
        self.assertEqual(P._x25519(a, P._x25519(b)), P._x25519(b, P._x25519(a)))

    def test_three_computers_download_together(self):
        a, b, c = self.make("Desk"), self.make("Laptop"), self.make("Office")
        self.meet(a, b)
        self.meet(c, a)                                     # it does not matter who has asked
        self.ready(a, b, c)
        self.ready(b, a)
        self.ready(c, a)
        d = self.download(a)
        for o in (b, c):
            self.assertGreater(d.bytes.get("lan:" + o.id, 0), 0, o.name)
        self.assertEqual(sum(d.useful.values()), len(T.DATA))
        until(lambda: not b.helping() and not c.helping())
        d = self.download(b, "other way")                   # everybody can begin a download
        self.assertGreater(d.bytes.get("lan:" + a.id, 0), 0)

    def test_only_one_side_can_be_reached(self):
        """A firewall on one computer: the other way round still works, for both directions of help."""
        a, b = self.make("Open"), self.make("Closed")
        self.meet(a, b)
        self.ready(a, b)
        real = P._connect
        P._connect = lambda address, seconds=4: (_ for _ in ()).throw(OSError("blocked")) if address.endswith(f":{b.port}") else real(address, seconds)
        try:
            old = a.contacts + b.contacts
            for c in old:
                c.line.close()

            def turned():
                for c in list(a.contacts):
                    if c.line.dialed:                           # one that was on its way when the firewall came
                        c.line.close()
                return all((c := x.contact(y.id)) and c not in old and c.line.dialed == (x is b) for x, y in ((a, b), (b, a)))
            try:
                until(turned)
            except AssertionError:
                now = time.time()
                print("STATE", [(n, c in old, c.line.dialed, c.dialer == a.run, c.line.sock.fileno()) for n, x in (("a", a), ("b", b)) for c in x.contacts],
                      a.run < b.run, a.dialing, b.dialing, a.lost, b.lost, {n: x.next.get(y.id, 0) - now for n, x, y in (("a", a, b), ("b", b, a))},
                      a.peers[b.id]["at"], b.peers[a.id]["at"], a.port, b.port, flush=True)
                raise
            self.ready(a, b)
            self.ready(b, a)
            self.assertGreater(self.download(a).bytes.get("lan:" + b.id, 0), 0)
            self.assertGreater(self.download(b, "back").bytes.get("lan:" + a.id, 0), 0)
            for x, y in ((a, b), (b, a)):                       # the connections for torrents take the same way
                self.echo(x.road("lan:" + y.id))
        finally:
            P._connect = real

    def echo(self, road, size=3_000_000):
        """What goes there comes back, in both directions at the same time."""
        with mock.patch.object(roads, "LOCAL_OK", True), socket.create_server(("127.0.0.1", 0)) as server:
            def serve():
                s = server.accept()[0]
                while data := s.recv(65536):
                    s.sendall(data)
                s.close()
            threading.Thread(target=serve, daemon=True).start()
            s, data, got = road(*server.getsockname()), secrets.token_bytes(size), b""
            s.settimeout(20)
            threading.Thread(target=lambda: (s.sendall(data), s.shutdown(socket.SHUT_WR)), daemon=True).start()
            while more := s.recv(1 << 20):
                got += more
            s.close()
            self.assertTrue(got == data)

    def test_connections_for_torrents(self):
        a, b = self.make("Desk"), self.make("Laptop")
        self.meet(a, b)
        self.ready(a, b)
        road = a.road("lan:" + b.id)
        self.echo(road)
        until(lambda: not b.helping() and not any(b.ways.values()))
        self.assertGreaterEqual(b.brought[a.id], 3_000_000)
        with socket.create_server(("127.0.0.1", 0)) as there:       # nobody may look into the home network of another
            for where in (there.getsockname(), ("192.168.1.1", 80), ("10.0.0.1", 5000), ("localhost", 5000), ("::1", 5000), ("224.0.0.1", 5000),
                          ("1.1.1.1", 25), ("1.1.1.1", "80"), (None, 80), ("100.64.0.1", 5000), ("1.1.1.1", 0)):
                self.assertRaises(OSError, road, *where)
        with mock.patch.object(roads, "LOCAL_OK", True):
            with socket.create_server(("127.0.0.1", 0)) as s:
                closed = s.getsockname()
            self.assertRaises(OSError, road, *closed)
            for off in ("share", "cost", "gone"):
                with self.subTest(off), socket.create_server(("127.0.0.1", 0)) as server:
                    near = road(*server.getsockname())
                    far, _ = server.accept()
                    far.sendall(b"hello")
                    self.assertEqual(near.recv(9), b"hello")
                    self.assertEqual(until(b.helping)[0]["name"], "Desk")
                    if off == "share":
                        b.share = False
                    elif off == "cost":
                        b.cost = lambda here: "metered"
                        b.costs = {h: (w, 0) for h, (w, _) in b.costs.items()}
                    else:
                        b.close()
                        for c in list(a.contacts):
                            c.line.close()
                    end, over = time.time() + 12, False
                    near.settimeout(1)
                    while time.time() < end and not over and off != "gone":
                        try:
                            far.sendall(b"more")
                            over = not near.recv(99)
                        except OSError:
                            over = True
                        time.sleep(0.1)
                    self.assertTrue(over or off == "gone", "it goes on")
                    if off == "gone":
                        until(lambda: not a.road("lan:" + b.id))
                    self.assertRaises(OSError, road, *server.getsockname())
                    b.share, b.cost = True, lambda here: ""
                    b.costs.clear()
                    far.close(), near.close()

    def test_an_older_pindown_does_not_know_about_torrents(self):
        real = P.Peers._hello
        a, b = self.make("Desk"), self.make("Laptop")
        b._hello = lambda line: {k: v for k, v in real(b, line).items() if k != "roads"}
        self.meet(a, b)
        self.ready(a, b)
        self.assertIsNone(a.road("lan:" + b.id))
        self.assertIsNotNone(b.road("lan:" + a.id))

    def test_they_find_each_other_again(self):
        a, b = self.make("Desk"), self.make("Laptop")
        self.meet(a, b)
        self.ready(a, b)
        b.close()
        until(lambda: a.look() == ([], "peer_away"))
        blocker = socket.create_server(("127.0.0.1", b.port))        # it gets another address
        try:
            again = self.make("Laptop")
            again.start()
            a.next.clear()
            again.peers[a.id]["at"] = []                            # and only a call to everybody finds it
            again.next.clear()
            self.ready(a, again)
            self.assertNotEqual(again.port, b.port)
        finally:
            blocker.close()
        time.sleep(1)                                       # both have called at the same time: one line is enough
        until(lambda: len(a.contacts) == len(again.contacts) == 1)

    def test_a_closed_line_is_noticed_at_once(self):
        for how in (P._hang_up, socket.socket.close):           # on a Mac nothing wakes the thread that reads
            here, there = socket.socketpair()
            here.settimeout(10)
            ended = []

            def read():
                try:
                    P._exactly(here, 5)
                except (OSError, ValueError):
                    ended.append(time.time())
            t = threading.Thread(target=read)
            t.start()
            time.sleep(0.3)
            began = time.time()
            how(here) if how is P._hang_up or sys.platform == "darwin" else P._hang_up(here)
            t.join(12)
            there.close()
            self.assertLess(ended[0] - began, 2)

    def test_no_on_either_side(self):
        for yes in ((False, True), (True, False)):
            a, b = self.make("A" + str(yes[0])), self.make("B" + str(yes[0]))
            self.meet(a, b, yes)
            self.assertEqual((a.pairing["state"], b.pairing["state"], a.peers, b.peers), ("failed", "failed", {}, {}))

    def test_strangers(self):
        a, b = self.make("Desk"), self.make("Laptop")
        b.nearby()
        until(lambda: b.port)
        b.nearby_end()
        self.assertTrue(a.ask(f"127.0.0.1:{b.port}"))       # its sheet is closed
        until(lambda: a.pairing["state"] == "failed")
        self.assertEqual((a.pairing["note"], b.pairing), ("peer_closed", None))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:     # nor does it say its name
            s.settimeout(0.5)
            s.sendto(b"PD!2" + bytes(8), ("127.0.0.1", b.port or PORTS[0]))
            self.assertRaises(OSError, s.recvfrom, 100)
        self.meet(a, b)
        self.ready(a, b)
        with self.assertRaises(P.Forgotten):                # a key it has never seen
            P._dial(f"127.0.0.1:{b.port}", P.Key(secrets.token_bytes(32)))
        wrong = P.Key(secrets.token_bytes(32))
        wrong.id = b.keys[a.id].id                          # knows the name of the pair, but not the key
        self.assertRaises(OSError, P._dial, f"127.0.0.1:{b.port}", wrong)
        for junk in (b"GET / HTTP/1.1\r\n\r\n", b"PND2", secrets.token_bytes(5000)):
            with socket.create_connection(("127.0.0.1", b.port)) as s:
                s.sendall(junk)
        self.ready(a, b)

    def test_somebody_in_between_shows_other_digits(self):
        a, b = self.make("Desk"), self.make("Laptop")
        evil = self.make("Laptop")
        b.nearby(), evil.nearby()
        until(lambda: b.port and evil.port)
        a.ask(f"127.0.0.1:{evil.port}")
        until(lambda: a.pairing["state"] == "code" and evil.pairing["state"] == "code")
        there = evil.pairing["code"]
        evil.pairing = None
        evil.ask(f"127.0.0.1:{b.port}")
        until(lambda: b.pairing and b.pairing["state"] == "code")
        self.assertNotEqual(b.pairing["code"], there)
        # And the digits cannot be chosen: the first key is promised before the second one is shown.
        with socket.create_connection(("127.0.0.1", evil.port)) as s:
            evil.pairing = None
            s.sendall(b"PNDP" + bytes(32))
            P._exactly(s, 48)
            s.sendall(P._x25519(secrets.token_bytes(32)) + bytes(16))
            until(lambda: evil.pairing["state"] == "failed")

    def test_changed_data_is_noticed(self):
        one, two = socket.socketpair()
        with one, two:
            hello, nonce, key = secrets.token_bytes(28), secrets.token_bytes(16), secrets.token_bytes(32)
            a, b = P.Line(one, key, hello, nonce, True), P.Line(two, key, hello, nonce, False)
            a.say({"do": "x"})
            a.send(b"D", b"data")
            self.assertEqual((b.hear(), bytes(b.read()[1])), ({"do": "x"}, b"data"))
            b.send(b"D", b"back")
            self.assertEqual(bytes(a.read()[1]), b"back")
            a.sock = Spoil(one)
            a.send(b"D", b"more data")
            self.assertRaises(OSError, b.read)

    def test_what_a_helper_refuses(self):
        a, b = self.make("Desk"), self.make("Laptop")
        self.meet(a, b)
        self.ready(a, b)
        device = "lan:" + b.id
        read = lambda url, lo=0, hi=99: a.open(device, url, lo, hi).stdout.read()
        self.assertIn(b" 206 ", read(T.BASE + "/file.bin"))
        for url in ("file:///c:/windows/win.ini", "ftp://127.0.0.1/x", "http://", T.BASE + "/a b", "-o/tmp/x"):
            self.assertEqual(read(url), b"", url)
        self.assertEqual(read(T.BASE + "/file.bin", 5, 1), b"")
        P.LOCAL_OK = False
        P._hosts.clear()
        try:
            for url in (T.BASE + "/file.bin", "http://192.168.1.1/", "http://[::1]/", "http://localhost/", "http://169.254.169.254/"):
                self.assertEqual((read(url), a.fits(device, url, None)), (b"", False), url)
        finally:
            P.LOCAL_OK = True
            P._hosts.clear()
        b.share = False
        for c in list(b.contacts):
            b._ping(c)
        until(lambda: a.look() == ([], "peer_off"))
        self.assertEqual(read(T.BASE + "/file.bin"), b"")
        b.share, b.cost = True, lambda here: "metered"      # never over a line that costs
        b.costs.clear()
        for c in list(b.contacts):
            b._ping(c)
        until(lambda: a.look() == ([], "phone_metered"))
        self.assertEqual(read(T.BASE + "/file.bin"), b"")

    def test_switching_off_stops_what_runs(self):
        a, b = self.make("Desk"), self.make("Laptop")
        self.meet(a, b)
        self.ready(a, b)
        T.Site.slow = 0.02
        w = a.open("lan:" + b.id, T.BASE + "/file.bin", 0, len(T.DATA) - 1)
        self.assertTrue(w.stdout.read1(1000))
        self.assertEqual(until(b.helping)[0]["name"], "Desk")
        b.share = False
        began = time.time()
        while w.stdout.read1(65536):
            self.assertLess(time.time() - began, 5)
        until(lambda: not b.helping())

    def test_forgetting(self):
        a, b, c = self.make("Desk"), self.make("Laptop"), self.make("Office")
        self.meet(a, b)
        self.meet(a, c)
        self.ready(a, b, c)
        a.forget("lan:" + b.id)
        until(lambda: not b.peers)                          # it was there and has heard it
        self.ready(a, c)
        c.close()
        until(lambda: not a.contacts)
        a.forget("lan:" + c.id)
        a.nearby()
        c = self.make("Office")                             # it was away and learns it now
        c.start()
        until(lambda: a.nearby() and c.look() == ([], "peer_again"))
        self.assertEqual(P.Peers(a.path).peers, {})

    def test_the_command_line_only_asks(self):
        a, b = self.make("Desk"), self.make("Laptop")
        self.meet(a, b)
        self.ready(a, b)
        guest = P.Peers(a.path, guest=True, places=HOME, ports=PORTS)
        self.all.append(guest)
        guest.want()
        self.ready(guest, b)
        self.assertGreater(self.download(guest).bytes.get("lan:" + b.id, 0), 0)
        self.ready(a, b)                                    # the program itself stays connected
        self.ready(b, a)
        self.assertIsNone(guest.server)

    def test_an_iphone_scans_the_code(self):
        """What the app does, see ios/Sources/PinDownKit."""
        a = self.make("Desk")
        a.nearby()
        until(lambda: a.port)
        self.assertTrue(a.nearby() and a.code().startswith("<svg"))
        key, id = P.invitation(a.invite), "00112233aabbccdd"
        line = P._dial(f"127.0.0.1:{a.port}", key)
        line.say({"do": "hello", "id": id, "name": "My iPhone", "kind": "iphone", "run": "r", "helps": True})
        self.assertEqual(line.hear()["name"], "Desk")
        self.assertEqual((a.peers[id]["name"], a.peers[id]["kind"]), ("My iPhone", "iphone"))
        with self.assertRaises(P.Forgotten):                # good for one device only
            P._dial(f"127.0.0.1:{a.port}", key)
        mine = P.Key(P._mac(key.key, b"pair"))
        line = P._dial(f"127.0.0.1:{a.port}", mine)
        line.say({"do": "hello", "id": id, "name": "My iPhone", "kind": "iphone", "run": "r", "helps": True, "no": ""})
        line.hear()
        until(lambda: a.look()[0] == ["lan:" + id])
        got = []
        threading.Thread(target=lambda: got.append(a.open("lan:" + id, T.BASE + "/file.bin", 0, 9).stdout.read()), daemon=True).start()
        while (ask := line.hear())["do"] != "fetch":
            pass
        data = P._dial(f"127.0.0.1:{a.port}", mine)
        data.say({"do": "data", "n": ask["n"]})
        data.send(b"D", b"HTTP/1.1 206 -\r\n\r\n0123456789")
        data.send(b"E")
        until(lambda: got)
        self.assertEqual(got[0], b"HTTP/1.1 206 -\r\n\r\n0123456789")

    def test_vectors_for_the_app(self):
        """The Swift tests check the same numbers (ios/Tests/vectors.json)."""
        with open(os.path.join(T.ROOT, "ios", "Tests", "PinDownKitTests", "vectors.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), vectors())


class Spoil:
    def __init__(self, sock):
        self.sock = sock

    def sendall(self, data):
        self.sock.sendall(data[:7] + bytes([data[7] ^ 1]) + data[8:])


class Tape:
    def __init__(self):
        self.data = b""

    def sendall(self, data):
        self.data += data


def vectors():
    """Everything two devices compute, for fixed input."""
    secret = "AbCdEf0123456789-_xyzXYZ"
    key = P.invitation(secret)
    own = P.Key(P._mac(key.key, b"pair"))
    hello, nonce = b"PND2" + own.id + bytes(range(16)), bytes(range(16, 32))
    up, down = Tape(), Tape()
    a, b = P.Line(up, own.key, hello, nonce, True), P.Line(down, own.key, hello, nonce, False)
    a.say({"do": "ping", "no": ""})
    a.send(b"D", b"0123456789")
    a.send(b"E")
    b.say({"do": "fetch", "n": 7, "url": "https://example.com/ä?x=1", "lo": 0, "hi": 9})
    question = b"PD?2" + own.id + b"abcd" + bytes(range(16))
    return {"secret": secret, "invite_key": key.key.hex(), "invite_id": key.id.hex(), "key": own.key.hex(), "id": own.id.hex(),
            "hello": hello.hex(), "nonce": nonce.hex(), "here": P._mac(P._mac(own.key, hello, nonce), b"here")[:16].hex(),
            "up": up.data.hex(), "down": down.data.hex(), "question": question.hex(), "question_check": P._mac(own.key, question)[:16].hex(),
            "answer": P._mac(own.key, b"here", question + P._mac(own.key, question)[:16])[:16].hex()}


if __name__ == "__main__":
    if "--vectors" in sys.argv:
        print(json.dumps(vectors(), indent=1))
    else:
        unittest.main()
