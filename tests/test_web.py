"""Checks the web helper: QR codes, the protocol, and above all that nothing is fetched without a proof of the same line.

Everything runs on 127.0.0.1. The "phone" here speaks the page's protocol in Python; no browser or internet is needed.
Run: python tests/test_web.py
"""
import hashlib
import http.client
import http.server
import json
import os
import random
import re
import secrets
import socket
import struct
import socketserver
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from app import core, qr, web  # noqa: E402

DATA = random.Random(2).randbytes(6 * 1024 * 1024 + 77)
HERE = "93.184.215.14"


def until(what, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        v = what()
        if v:
            return v
        time.sleep(0.02)
    raise AssertionError("waited in vain")


# ---------------------------------------------------------------- a QR reader that shares nothing with the writer

EXP, LOG = [1], {1: 0}
while len(EXP) < 255:
    v = EXP[-1] * 2
    EXP.append(v ^ 0x11D if v > 255 else v)
    LOG[EXP[-1]] = len(EXP) - 1
# version: (check bytes per block, [data bytes of each block]), copied from the standard's table for level M
SHAPES = {1: (10, [16]), 2: (16, [28]), 3: (26, [44]), 4: (18, [32] * 2), 5: (24, [43] * 2), 6: (16, [27] * 4), 7: (18, [31] * 4),
          8: (22, [38] * 2 + [39] * 2), 9: (22, [36] * 3 + [37] * 2), 10: (26, [43] * 4 + [44])}
CENTRES = {1: [], 2: [18], 3: [22], 4: [26], 5: [30], 6: [34], 7: [22, 38], 8: [24, 42], 9: [26, 46], 10: [28, 50]}


def read_qr(m):
    n = len(m)
    version = (n - 17) // 4
    label = [m[8][x] for x in (0, 1, 2, 3, 4, 5, 7, 8)] + [m[y][8] for y in (7, 5, 4, 3, 2, 1, 0)]
    again = [m[y][8] for y in range(n - 1, n - 8, -1)] + [m[8][x] for x in range(n - 8, n)]
    assert label == again, "the two labels differ"
    bits = int("".join("01"[v] for v in label), 2) ^ 0b101010000010010
    assert bits >> 13 == 0, "not level M"
    mask = bits >> 10 & 7
    rule = [lambda i, j: (i + j) % 2, lambda i, j: i % 2, lambda i, j: j % 3, lambda i, j: (i + j) % 3, lambda i, j: (i // 2 + j // 3) % 2,
            lambda i, j: (i * j) % 2 + (i * j) % 3, lambda i, j: ((i * j) % 2 + (i * j) % 3) % 2, lambda i, j: ((i + j) % 2 + (i * j) % 3) % 2][mask]

    def reserved(i, j):
        if i == 6 or j == 6 or i < 9 and (j < 9 or j > n - 9) or i > n - 9 and j < 9:
            return True
        if version > 6 and (i < 6 and j > n - 12 or j < 6 and i > n - 12):
            return True
        c = CENTRES[version]
        near = lambda k: any(abs(k - v) < 3 for v in c)
        return near(i) and near(j) or i in range(4, 9) and near(j) and j < n - 9 or j in range(4, 9) and near(i) and i < n - 9

    stream, j, up = [], n - 1, True
    while j > 0:
        j -= j == 6
        for i in range(n - 1, -1, -1) if up else range(n):
            for k in (j, j - 1):
                if not reserved(i, k):
                    stream.append(m[i][k] ^ (rule(i, k) == 0))
        j, up = j - 2, not up
    words = [int("".join("01"[v] for v in stream[i:i + 8]), 2) for i in range(0, len(stream) // 8 * 8, 8)]
    checks, sizes = SHAPES[version]
    blocks, at = [[] for _ in sizes], 0
    for r in range(max(sizes)):
        for b, size in zip(blocks, sizes):
            if r < size:
                b.append(words[at])
                at += 1
    data = [v for b in blocks for v in b]
    for _ in range(checks):
        for b in blocks:
            b.append(words[at])
            at += 1
    for b in blocks:                        # as polynomials they must be zero at every root
        for root in range(checks):
            s = 0
            for v in b:
                s = (EXP[(LOG[s] + root) % 255] if s else 0) ^ v
            assert s == 0, "check bytes are wrong"
    text = "".join(format(v, "08b") for v in data)
    assert text[:4] == "0100"
    wide = 16 if version > 9 else 8
    size = int(text[4:4 + wide], 2)
    return bytes(int(text[4 + wide + 8 * i:12 + wide + 8 * i], 2) for i in range(size))


def picture_to_matrix(svg):
    n = int(re.search(r'viewBox="-4 -4 (\d+)', svg)[1]) - 8
    loops = [[tuple(map(float, q)) for q in re.findall(r"Q([\d.]+) ([\d.]+) ", part)] for part in re.search(r' d="([^"]+)"', svg)[1].split("Z")[:-1]]

    def dark(x, y):
        hits = 0
        for loop in loops:
            for (ax, ay), (bx, by) in zip(loop, loop[1:] + loop[:1]):
                hits += ax == bx and ax > x and min(ay, by) < y < max(ay, by)
        return hits % 2 == 1
    return [[dark(x + .5, y + .5) for x in range(n)] for y in range(n)]


class QR(unittest.TestCase):
    def test_every_size_can_be_read(self):
        r = random.Random(4)
        for size in (1, 14, 15, 26, 40, 42, 48, 62, 63, 84, 106, 122, 152, 180, 181, 213):
            data = r.randbytes(size)
            self.assertEqual(read_qr(qr.matrix(data)), data)
        with self.assertRaises(ValueError):
            qr.matrix(b"x" * 214)

    def test_the_picture_shows_the_same(self):
        r = random.Random(5)
        for _ in range(6):
            text = f"http://192.168.{r.randrange(255)}.{r.randrange(255)}:47340/#" + "".join(r.choice(web.LETTERS) for _ in range(26))
            self.assertEqual(read_qr(picture_to_matrix(qr.svg(text))).decode(), text)


# ---------------------------------------------------------------- the file's site and the address service

class Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen = {"pc": HERE, "phone": HERE, "pc6": "", "phone6": ""}
    cors, strict, expose = "*", False, False

    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", **h):
        self.send_response(code)
        for k, v in {**h, "Content_Length": str(len(body)), "Access_Control_Allow_Origin": Site.cors}.items():
            if v:
                self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.reply(204 if Site.strict else 403, Access_Control_Allow_Headers="Range" if Site.strict else "")

    def do_GET(self):
        if self.path.startswith("/ip"):
            a = Site.seen[("pc" if self.headers["User-Agent"] == core.UA else "phone") + ("6" if self.path[3] == "6" else "")]
            return self.reply(200, f"fl=1\nip={a}\nts=2\n".encode()) if a else self.reply(503)
        lo, hi = map(int, re.match(r"bytes=(\d+)-(\d+)$", self.headers["Range"]).groups())
        hi = min(hi, len(DATA) - 1)
        self.reply(206, DATA[lo:hi + 1], Content_Range=f"bytes {lo}-{hi}/{len(DATA)}")


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 64                     # a Mac turns away connections that do not fit in the queue
    daemon_threads = True

    def server_bind(self):                      # the usual one asks the network for this computer's name, which takes long on a Mac
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, *a):
        pass


class Remote:
    private, ranges, size = False, True, len(DATA)


# ---------------------------------------------------------------- a phone, as join-work.js behaves

class Phone:
    def __init__(self, url, name="iPhone", simple=True, code=None, origin=None, host=None):
        self.host = url.split("/")[2]
        self.code, self.name, self.simple = code or url.split("#")[1], name, simple
        self.willing, self.same, self.fetched, self.closed = True, "never", 0, None
        self.cut, self.spoil, self.news, self.stopped = 0, False, [], set()
        address, port = self.host.split(":")
        self.sock = socket.create_connection((address, int(port)), 5)
        self.sock.settimeout(15)
        self.file, self.lock = self.sock.makefile("rb"), threading.Lock()
        self.sock.sendall((f"GET /link HTTP/1.1\r\nHost: {host or self.host}\r\nOrigin: {origin or 'http://' + self.host}\r\nUpgrade: websocket\r\n"
                           "Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            line = self.file.readline()
            if not line:
                break
            head += line
        self.status = int(head.split()[1]) if head else 0
        if self.status != 101:
            return
        assert b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in head          # the example of the WebSocket standard
        key = web._Key(self.code)
        hello = b"PDW1" + key.id + secrets.token_bytes(16)
        self.write(hello)
        answer = self.read()
        if answer is None:
            return
        base = web._mac(key.key, hello, answer[:16])
        assert answer[16:] == web._mac(base, b"here")[:16]
        self.up, self.upc, self.down, self.downc = (web._mac(base, w) for w in (b"up", b"up check", b"down", b"down check"))
        self.sent = self.got = 0
        self.info()
        threading.Thread(target=self.run, daemon=True).start()

    def write(self, data):
        mask, n = secrets.token_bytes(4), len(data)
        head = bytes([130, 128 | n]) if n < 126 else struct.pack(">BBH", 130, 254, n) if n < 65536 else struct.pack(">BBQ", 130, 255, n)
        self.sock.sendall(head + mask + bytes(a ^ b for a, b in zip(data, mask * (n // 4 + 1))))

    def read(self):
        head = self.file.read(2)
        if len(head) < 2:
            return None
        n = head[1]
        if n > 125:
            n = int.from_bytes(self.file.read(2 if n == 126 else 8), "big")
        data = self.file.read(n)
        if head[0] & 15 == 8:
            self.closed = int.from_bytes(data[:2], "big")
            return None
        return data

    def send(self, body):
        with self.lock:
            check = web._mac(self.upc, struct.pack(">Q", self.sent), body)[:16]
            self.sent += 1
            self.write(body + (bytes(16) if self.spoil else check))

    def say(self, **what):
        with self.lock:
            body = b"J" + web._cipher(self.up, self.sent, json.dumps(what).encode())
            self.write(body + web._mac(self.upc, struct.pack(">Q", self.sent), body)[:16])
            self.sent += 1

    def info(self):
        self.say(do="info", name=self.name, agent="Mozilla/5.0 (iPhone)", simple=self.simple, ready=self.willing)

    def ask(self, url):
        c = http.client.HTTPConnection(url.split("/")[2], timeout=5)
        c.request("GET", "/" + url.split("/", 3)[3], headers={"User-Agent": "Mozilla/5.0 (iPhone)"})
        r = c.getresponse()
        text = r.read().decode() if r.status == 200 else ""
        c.close()
        return text

    def prove(self):
        self.say(do="line", at=self.ask4[0], v4=self.ask(self.ask4[0]), v6=self.ask(self.ask6[0]))

    def run(self):
        try:
            while (d := self.read()) is not None:
                assert d[-16:] == web._mac(self.downc, struct.pack(">Q", self.got), d[:-16])[:16]
                m = json.loads(web._cipher(self.down, self.got, d[1:-16]))
                self.got += 1
                self.news.append(m)
                if m["do"] == "own":
                    self.code = m["code"]
                elif m["do"] == "welcome":
                    self.ask4, self.ask6 = m["ask4"], m["ask6"]
                    self.prove()
                elif m["do"] == "line":
                    self.same = m["same"]
                elif m["do"] == "stop":
                    self.stopped.add(m["n"])
                elif m["do"] == "fetch":
                    threading.Thread(target=self.fetch, args=(m,), daemon=True).start()
        except (OSError, ValueError):
            pass

    def fetch(self, m):
        try:
            c = http.client.HTTPConnection(m["url"].split("/")[2], timeout=5)
            c.request("GET", "/file.bin", headers={"Range": f"bytes={m['lo']}-{m['hi']}"})
            r = c.getresponse()
            if not Site.cors:
                return self.say(do="end", n=m["n"], why="refused")
            self.say(do="head", n=m["n"], code=r.status, range=r.getheader("Content-Range") if Site.expose else None, etag=None)
            sent = 0
            while (b := r.read(100_000)) and m["n"] not in self.stopped:
                self.fetched += len(b)
                self.send(b"D" + struct.pack(">I", m["n"]) + b)
                sent += len(b)
                if self.cut and sent > self.cut:
                    break
            self.say(do="end", n=m["n"], why="cut")
        except OSError:
            pass

    def leave(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class Page(unittest.TestCase):
    def setUp(self):
        Site.seen = {"pc": HERE, "phone": HERE, "pc6": "", "phone6": ""}
        Site.cors, Site.strict, Site.expose = "*", False, False
        self.site = Server(("127.0.0.1", 0), Site)
        threading.Thread(target=self.site.serve_forever, args=(0.05,), daemon=True).start()
        base = f"http://127.0.0.1:{self.site.server_port}"
        self.url = base + "/file.bin?signature=1"
        self.line = web._Line()
        self.line.ASK4, self.line.ASK6, self.line.KEEP = (base + "/ip4",), (base + "/ip6",), 0
        self.line.cost = (time.time() + 1e6, False)
        self.folder = tempfile.TemporaryDirectory()
        self.web = self.make()

    def make(self):
        return web.Web(os.path.join(self.folder.name, "web.json"), [web.Network("127.0.0.1", "127.0.0.0/8")], self.line)

    def tearDown(self):
        self.web.close()
        self.site.shutdown()
        self.site.server_close()
        self.folder.cleanup()

    def pull(self, device, lo=0, hi=len(DATA) - 1):
        f = self.web.open(device, self.url, lo, hi)
        code, headers = core._read_head(f.stdout)
        data = f.stdout.read()
        f.wait()
        return code, headers, data

    def get(self, path, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.web.port, timeout=5)
        c.request("GET", path, headers=headers)
        r = c.getresponse()
        return r.status, r.read(), r.headers

    def test_several_devices_bring_the_right_bytes(self):
        url = self.web.join()["url"]
        phones = [Phone(url), Phone(url, "iPad"), Phone(url)]
        ids = until(lambda: len(self.web.look()[0]) == 3 and self.web.look()[0])
        self.assertEqual({self.web.info(i)["name"] for i in ids}, {"iPhone", "iPad", "iPhone 2"})
        self.assertEqual(self.web.joining()["note"], "connected")
        self.assertEqual(len({p.code for p in phones}), 3)              # each has a secret of its own
        out, step, work = {}, 1 << 20, []
        for n, lo in enumerate(range(0, len(DATA), step)):
            hi = min(lo + step, len(DATA)) - 1
            work.append(threading.Thread(target=lambda lo=lo, hi=hi, d=ids[n % 3]: out.update({lo: self.pull(d, lo, hi)})))
        [t.start() for t in work]
        [t.join() for t in work]
        self.assertEqual(hashlib.sha256(b"".join(out[k][2] for k in sorted(out))).digest(), hashlib.sha256(DATA).digest())
        self.assertEqual(out[0][1]["content-range"], f"bytes 0-{step - 1}/{len(DATA)}")     # hidden from the page, found by the computer
        self.assertTrue(all(p.fetched for p in phones))

    def test_nothing_without_the_same_line(self):
        phone = Phone(self.web.join()["url"])
        device = until(lambda: self.web.look()[0])[0]
        for change, answer in (({"phone": "9.9.9.9"}, False), ({"phone": ""}, None), ({"pc": ""}, None), ({"phone": "10.0.0.7", "pc": "10.0.0.7"}, None),
                               ({"phone6": "2606:4700:2::1"}, False), ({"pc6": "2606:4700:2::1"}, False),
                               ({"phone6": "2606:4700:2::1", "pc6": "2606:4700:3::1"}, False), ({"phone": "<html>"}, None)):
            Site.seen = {"pc": HERE, "phone": HERE, "pc6": "", "phone6": "", **change}
            self.line.known.clear()
            phone.same, phone.fetched = "waiting", 0
            phone.prove()
            until(lambda: phone.same != "waiting")
            self.assertIs(phone.same, answer, change)
            self.assertEqual(self.web.look(), ([], "web_line"))
            self.assertEqual(self.pull(device)[0], 0)
            self.assertEqual(phone.fetched, 0)
        Site.seen = {"pc": HERE, "phone": HERE, "pc6": "2606:4700:2:1::1", "phone6": "2606:4700:2:1::2"}
        self.line.known.clear()
        phone.prove()
        until(lambda: self.web.look()[0])
        list(self.web.links.values())[0].proven -= web.PROOF           # a proof gets old
        self.assertEqual(self.web.look()[0], [])
        phone.prove()
        until(lambda: self.web.look()[0])
        self.line.cost = (time.time() + 1e6, True)                      # the computer itself is on mobile data
        phone.prove()
        until(lambda: not self.web.look()[0])

    def test_running_transfers_stop_when_the_line_changes(self):
        phone = Phone(self.web.join()["url"])
        device = until(lambda: self.web.look()[0])[0]
        f = self.web.open(device, self.url, 0, len(DATA) - 1)
        self.assertEqual(core._read_head(f.stdout)[0], 206)
        Site.seen["phone"] = "9.9.9.9"
        phone.prove()
        until(lambda: f.poll() is not None)
        until(lambda: phone.stopped)
        self.assertLess(len(f.stdout.read()), len(DATA))
        f.wait()

    def test_unwilling_devices_are_left_alone(self):
        phone = Phone(self.web.join()["url"])
        until(lambda: self.web.look()[0])
        phone.willing = False
        phone.info()
        until(lambda: not self.web.look()[0])

    def test_cut_connections_end_early(self):
        phone = Phone(self.web.join()["url"])
        device = until(lambda: self.web.look()[0])[0]
        phone.cut = 250_000
        code, _, data = self.pull(device)
        self.assertEqual(code, 206)
        self.assertEqual(data, DATA[:300_000])
        phone.leave()
        until(lambda: not self.web.look()[0])
        self.assertEqual(self.pull(device)[0], 0)

    def test_wrong_and_old_secrets(self):
        url = self.web.join()["url"]
        self.assertEqual(Phone(url, code="a" * 26).closed, 4001)
        self.assertEqual(Phone(url, origin="http://evil.example").status, 403)
        self.assertEqual(Phone(url, host="evil.example").status, 404)
        good = Phone(url)
        device = until(lambda: self.web.look()[0])[0]
        self.web.join_end()
        self.assertEqual(Phone(url).closed, 4001)                       # the code from the picture is used up
        back = Phone(url, code=good.code)                               # its own secret still works, and replaces the old page
        until(lambda: back.same is True)
        self.assertEqual(self.web.look()[0], [device])
        back.spoil = True                                               # changed on the way
        self.assertEqual(self.pull(device)[2], b"")
        until(lambda: not self.web.look()[0])
        self.web.forget(device)
        self.assertEqual(Phone(url, code=good.code).closed, 4001)

    def test_devices_come_back_after_a_restart(self):
        url = self.web.join()["url"]
        code = (p := Phone(url)) and until(lambda: p.same is True and p.code)
        self.web.close()
        self.web = self.make()
        self.assertEqual(self.web.look(), ([], "web_away"))
        self.assertFalse(self.web.servers)                              # listens only when somebody wants help
        self.web.want()
        until(lambda: self.web.servers)
        self.assertEqual(self.web.port, int(url.split(":")[2].split("/")[0]))
        again = Phone(url, code=code)
        until(lambda: self.web.look()[0])
        self.assertEqual(self.pull(self.web.look()[0][0], 5, 99)[2], DATA[5:100])
        again.leave()

    def test_which_sites_allow_it(self):
        url = self.web.join()["url"]
        Phone(url)
        Phone(url, "iPad", simple=False)                                # Safari 15
        ids = until(lambda: len(self.web.look()[0]) == 2 and self.web.look()[0])
        new, old = sorted(ids, key=lambda i: self.web.info(i)["name"], reverse=True)
        self.assertEqual([self.web.fits(new, self.url, Remote), self.web.fits(old, self.url, Remote)], [True, False])
        Site.strict = True
        self.web.sites.clear()
        self.assertTrue(self.web.fits(old, self.url, Remote))
        Site.cors = "https://other.example"
        self.web.sites.clear()
        self.assertFalse(self.web.fits(new, self.url, Remote))
        Site.cors = "*"
        self.web.sites.clear()
        self.assertFalse(self.web.fits(new, self.url, type("Other", (Remote,), {"size": 5})))
        self.assertFalse(self.web.fits(new, self.url, type("Login", (Remote,), {"private": True})))
        self.assertTrue(self.web.fits(new, self.url, Remote))
        Site.cors = ""                                                  # the site changes its mind: found out by trying
        for _ in range(3):
            self.assertEqual(self.pull(new)[0], 0)
        self.assertFalse(self.web.fits(new, self.url, Remote))

    def test_only_the_page_is_served(self):
        self.web.join()
        status, body, headers = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"join.js", body)
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.web.joining()["note"], "web_opening")
        for path in web.FILES:
            self.assertEqual(self.get(path)[0], 200)
        self.assertEqual(self.get("/inter.woff2")[1][:4], b"wOF2")
        for used in re.findall(rb'(?:src|href)="(/[^"]*)"|url\("(/[^"]*)"\)', body):
            self.assertIn((used[0] or used[1]).decode(), web.FILES)
        for path in ("/web.py", "/../web.py", "/ui/join.html", "/http://example.com/", "/index.html", "/%2e%2e/strings.json"):
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertEqual(self.get("/", Host="evil.example")[0], 404)
        status, part, headers = self.get("/awake.mp4", Range="bytes=0-1")
        self.assertEqual((status, len(part)), (206, 2))
        self.web.join_end()
        until(lambda: not self.web.servers)                             # closed as soon as nobody needs it

    def test_a_page_that_floods_is_stopped(self):
        s = web._Stream(None, 1, "", 0, 0)
        for _ in range(200):
            s.give(bytes(1 << 16))
        self.assertTrue(s.over)
        self.assertLess(s.waiting, 4 * web.WINDOW)


class Networks(unittest.TestCase):
    def test_real_networks_only(self):
        for n in web.networks():
            self.assertNotIn(web.ipaddress.ip_address(n.address), web.IPHONE)
            self.assertFalse(n.address.startswith(("127.", "169.254.")))
            self.assertIn(web.ipaddress.ip_address(n.gateway or n.address), n.network)
        self.assertIsInstance(web.metered(), bool)
        self.assertIsInstance(web.firewall_blocks(), bool)

    def test_a_phone_that_shares_its_internet_is_not_let_in(self):
        server = type("S", (), {"network": web.Network("192.168.43.20", "192.168.43.0/24", "192.168.43.1")})
        let = lambda a: web._Server.verify_request(server, None, (a, 1))
        self.assertTrue(let("192.168.43.7"))
        self.assertFalse(let("192.168.43.1"))
        self.assertFalse(let("8.8.8.8"))


if __name__ == "__main__":
    unittest.main(warnings="ignore")
