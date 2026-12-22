"""Talks to a pretended phone: right and wrong keys, changed data, dropped connections, recorded messages, links, forgetting.
Run: python tests/test_wireless.py"""
import hashlib
import json
import os
import secrets
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import core, wireless as W

folders = []
DATA = hashlib.shake_128(b"PinDown").digest(3_000_000)


class Phone:
    """What HelpService.java and Link.java do, with some mischief."""

    def __init__(self, code, id="phone1", port=0):
        self.key = hashlib.sha256(b"PinDown pair " + code.encode()).digest()
        self.id, self.links, self.no, self.asked, self.heard, self.mischief = id, [], "", [], [], None
        self.unpaired = False
        self.server = socket.create_server(("127.0.0.1", port))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def close(self):
        self.server.close()

    def serve(self):
        while True:
            try:
                s = self.server.accept()[0]
            except OSError:
                return
            threading.Thread(target=self.talk, args=(s,), daemon=True).start()

    def talk(self, s):
        with s, s.makefile("rb") as f:
            hello = f.read(24)
            self.heard.append(hello)
            if hello[:4] != b"PND1" or hello[4:8] != W._mac(self.key, b"id")[:4]:
                return
            mine = secrets.token_bytes(16)
            s.sendall(mine)
            now = W._mac(self.key, hello, mine)
            keys = {k: W._mac(now, k) for k in (b"request", b"request check", b"reply", b"reply check")}
            read = sent = 0

            def send(kind, data, spoil=False):
                nonlocal sent
                head = kind + struct.pack(">I", len(data))
                check = W._mac(keys[b"reply check"], struct.pack(">Q", sent), head, data)[:16]
                if spoil:
                    data = data[:-1] + bytes([data[-1] ^ 1])
                s.sendall(head + data + check)
                sent += 1

            def reply(o):
                send(b"J", W._cipher(keys[b"reply"], sent, json.dumps(o).encode()))

            while True:
                head = f.read(5)
                if len(head) < 5:
                    return
                data, check = f.read(struct.unpack(">I", head[1:])[0]), f.read(16)
                self.heard.append(head + data + check)
                if check != W._mac(keys[b"request check"], struct.pack(">Q", read), head, data)[:16]:
                    self.asked.append("refused")
                    return
                q = json.loads(W._cipher(keys[b"request"], read, data))
                read += 1
                self.asked.append(q)
                if q["do"] == "hello":
                    reply({"id": self.id, "name": "Pretended", "no": self.no, "links": len(self.links)})
                elif q["do"] == "links":
                    reply({"id": self.id, "name": "Pretended", "links": self.links})
                elif q["do"] == "took":
                    self.links = [x for x in self.links if x["n"] not in q["n"]]
                    reply({})
                elif q["do"] == "bye":
                    self.unpaired = True
                    reply({})
                elif q["do"] == "fetch":
                    lo, hi = q["lo"], q["hi"]
                    reply({"code": 206, "headers": {"content-range": f"bytes {lo}-{hi}/{len(DATA)}", "etag": '"a"'}})
                    for i in range(lo, hi + 1, 65536):
                        if self.mischief == "drop" and i > lo:
                            return
                        send(b"D", DATA[i:min(i + 65536, hi + 1)], self.mischief == "change" and i > lo)
                    send(b"E", b"")
                    return


def pair():
    """A computer and a phone that know each other, without any radio."""
    folder = tempfile.mkdtemp()
    folders.append(folder)
    w = W.Wireless(os.path.join(folder, "phone.json"))
    w.air, w.on = False, True
    p = Phone(w.keys.code)
    W.PORT = p.port
    w._meet(w.next, "127.0.0.1", "")
    return w, p


def read(w, lo=1000, hi=1_500_000):
    f = w.open("air:phone1", "http://127.0.0.1/file", lo, hi, {"User-Agent": "x", "Cookie": "secret=1"})
    code, headers = core._read_head(f.stdout)
    data = f.stdout.read()
    f.kill()
    return code, headers, data


class WirelessTests(unittest.TestCase):
    def tearDown(self):
        while folders:
            shutil.rmtree(folders.pop(), ignore_errors=True)

    def test_good(self):
        w, p = pair()
        assert w.look() == (["air:phone1"], "phone_ready"), w.look()
        assert w.info("air:phone1") == {"name": "Pretended", "kind": "air", "phone_id": "phone1"}
        code, headers, data = read(w)
        assert code == 206 and headers["content-range"] == f"bytes 1000-1500000/{len(DATA)}" and data == DATA[1000:1_500_001]
        assert "Cookie" not in p.asked[-1]["headers"], "cookies stay on the computer"
        assert not any(b"127.0.0.1/file" in h for h in p.heard), "the link can be read on the way"

    def test_wrong_key(self):
        w, p = pair()
        w.phones["phone1"]["code"] = W._new_code()
        assert read(w)[::2] == (0, b"")
        p.asked.clear()
        # A stranger who knows the public id but not the code.
        k = W.Keys(W._new_code())
        k.id = W._mac(p.key, b"id")[:4]
        s = socket.create_connection(("127.0.0.1", p.port))
        try:
            W.Line(k, s).ask({"do": "fetch", "url": "http://127.0.0.1/x", "lo": 0, "hi": 9})
            raise AssertionError("a stranger was served")
        except OSError:
            pass
        assert p.asked == ["refused"], p.asked

    def test_changed_and_dropped(self):
        w, p = pair()
        for p.mischief in ("change", "drop"):
            data = read(w)[2]
            assert data == DATA[1000:1000 + 65536], (p.mischief, len(data))      # only what was checked, then the end

    def test_recorded(self):
        w, p = pair()
        read(w)
        before, words = len(p.asked), p.heard[-2:]
        s = socket.create_connection(("127.0.0.1", p.port))
        s.sendall(words[0])
        s.recv(16)
        s.sendall(words[1])
        assert s.recv(100) == b"" and p.asked[before:] == ["refused"], "a recorded request worked again"

    def test_links(self):
        w, p = pair()
        got = []
        w.callback = lambda url, name: got.append((url, name))
        p.links = [{"n": 1, "url": "https://example.com/a.zip"}, {"n": 2, "url": "https://example.com/b.zip"}]
        w._meet(w.names and W.Keys(w.phones["phone1"]["code"]), "127.0.0.1", "")
        assert got == [("https://example.com/a.zip", "Pretended"), ("https://example.com/b.zip", "Pretended")] and p.links == [], got
        p.links = [{"n": 2, "url": "https://example.com/b.zip"}]        # the phone did not hear that it arrived
        w._meet(W.Keys(w.phones["phone1"]["code"]), "127.0.0.1", "")
        assert len(got) == 2 and p.links == []

    def test_two_phones_and_forgetting(self):
        w, p = pair()
        first = w.phones["phone1"]["code"]
        p2 = Phone(w.keys.code, "phone2")
        W.PORT = p2.port
        w._meet(w.next, "127.0.0.1", "")
        assert w.names == {"phone1": "Pretended", "phone2": "Pretended"} and len(w.look()[0]) == 2
        assert w.phones["phone2"]["code"] != first and w.next.code not in (first, w.phones["phone2"]["code"])
        # The same code on a third phone is not accepted.
        p3 = Phone(first, "phone3")
        W.PORT = p3.port
        w._meet(W.Keys(first), "127.0.0.1", "")
        assert "phone3" not in w.names
        W.PORT, secret = p.port, w.secret
        w.forget("air:phone1")
        end = time.time() + 5
        while not p.unpaired and time.time() < end:
            time.sleep(.02)
        assert p.unpaired and list(w.names) == ["phone2"] and w.look()[0] == ["air:phone2"] and w.secret != secret
        again = W.Wireless(w.path)
        assert again.names == w.names and again.next.code == w.next.code

    def test_refusing(self):
        w, p = pair()
        k = W.Keys(w.phones["phone1"]["code"])
        for p.no, note in (("low", "phone_low"), ("metered", "phone_metered"), ("none", "phone_no_wifi"), ("off", "phone_off"), ("", "phone_ready")):
            w._meet(k, "127.0.0.1", "")
            assert w.look()[1] == note and bool(w.look()[0]) == (not p.no), w.look()

    def test_finding(self):
        """The question on the network, the answer, and that `want` and `look` never wait."""
        w, p = pair()
        ear = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ear.bind(("127.0.0.1", p.port))

        def answer():
            while True:
                q, who = ear.recvfrom(64)
                if W._mac(p.key, q[:24])[:16] == q[24:]:
                    ear.sendto(W._mac(p.key, b"here", q[:24])[:16], who)
        threading.Thread(target=answer, daemon=True).start()
        W._Ear._places, places = lambda self, air: {"127.0.0.1": "127.0.0.1"}, W._Ear._places
        try:
            w.here = {}
            t = time.time()
            w.want()
            w.look()
            assert time.time() - t < .05
            while not w.look()[0] and time.time() - t < 8:
                time.sleep(.05)
            assert w.look()[0] == ["air:phone1"], w.look()
            p.close()                                       # the phone is gone
            t = time.time()
            while w.look()[0] and time.time() - t < 25:
                w.want()
                time.sleep(.2)
            assert not w.look()[0]
        finally:
            W._Ear._places = places
            t = time.time()
            w.close()
            assert time.time() - t < 3 and not w.running

    def test_quiet_unless_wanted(self):
        """Without a cable nothing happens before the user allows it, and it ends at once when it brings nothing."""
        w, p = pair()
        assert not W.Wireless(os.path.join(tempfile.gettempdir(), "not there", "phone.json")).on, "off by default"
        w.switch(False)
        w.here = {}
        w.want()
        assert not w.running and w.look() == ([], "phone_cable"), w.look()
        w.switch(True)
        w.want()
        assert w.running
        w.first, w.got = time.time() - W.PROOF - 1, 1000        # almost nothing arrived
        end = time.time() + 4
        while w.running and time.time() < end:
            time.sleep(.05)
        assert not w.running and w.look()[1] == "phone_no_gain", w.look()
        w.want()
        assert not w.running, "called again at once"

    def test_cable(self):
        """The app over adb: found, used although wireless is off, gone when unplugged."""
        w, p = pair()
        w.switch(False)
        w.here, asked = {}, []
        real, core.plugged = core.adb, {"SERIAL": "phone_no_curl"}

        def adb(*a, timeout=0):
            asked.append(a)
            return 'result=0, data="id:phone1"' if "am broadcast" in a[-1] else str(p.port) if a[2:4] == ("forward", "tcp:0") else ""
        core.adb = adb
        try:
            w._cables()
            end = time.time() + 4
            while not w.look()[0] and time.time() < end:
                time.sleep(.02)
            assert w.look()[0] == ["air:phone1"] and w.info("air:phone1")["kind"] == "usb", w.look()
            assert read(w)[2] == DATA[1000:1_500_001]
            core.plugged = {}
            w._cables()
            assert w.look() == ([], "phone_cable") and asked[-1][2:4] == ("forward", "--remove")
        finally:
            core.adb = real
            core.plugged = {}


if __name__ == "__main__":
    unittest.main()
