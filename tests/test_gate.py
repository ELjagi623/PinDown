"""Programs that download through the gate, with devices that are only imitated: each has a line of its own with a limit.
Run: python tests/test_gate.py            the tests
     python tests/test_gate.py measure    how much faster it becomes, for programs of different kinds (about six minutes)"""
import hashlib
import http.client
import http.server
import os
import queue
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import core, gate as G, net, roads
from app.wireless import _hang_up

roads.LOCAL_OK = True
net.proxy = lambda url: None
CHUNK = 1 << 20
SEED = hashlib.shake_128(b"pindown").digest(CHUNK + 256)


def piece(n):
    """What the server has under this number."""
    return SEED[n % 256:n % 256 + CHUNK]


class Server(http.server.ThreadingHTTPServer):
    daemon_threads, request_queue_size = True, 128

    def handle_error(self, *a):
        pass


class Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen, limit = [], {}                    # (host, path, Range); path -> bytes after which the server hangs up, once

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.seen.append((self.headers["Host"], self.path, self.headers.get("Range")))
        number, _, size = self.path.rpartition("/")[2].partition("x")
        data = piece(int(number)) * int(size or 1)
        total, lo = len(data), 0
        if r := self.headers.get("Range"):
            lo = int(r[6:].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {lo}-{total - 1}/{total}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(total - lo))
        self.send_header("ETag", '"1"')
        self.end_headers()
        cut = self.limit.pop(self.path, None)
        self.wfile.write(data[lo:lo + cut] if cut else data[lo:])
        if cut:
            self.close_connection = True


class Line:
    """The line of one device: everything that comes through it shares `rate` bytes per second. rate 0: no limit."""

    def __init__(self, rate, delay=0.02):
        self.limiter, self.delay, self.gone, self.socks, self.count = core.Limiter(), delay, False, [], 0
        self.limiter.set(rate)

    def carry(self, far):
        near, mine = socket.socketpair()
        for s in (near, mine):                  # or half a megabyte waits in here, unseen
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        self.socks += [far, mine]
        self.count += 1

        def down():
            try:
                while data := far.recv(self.limiter.room(32768)):
                    self.limiter.take(len(data))
                    mine.sendall(data)
            except OSError:
                pass
            _hang_up(mine)

        def up():
            try:
                while data := mine.recv(65536):
                    time.sleep(self.delay)
                    far.sendall(data)
            except OSError:
                pass
            _hang_up(far)
        for f in (down, up):
            threading.Thread(target=f, daemon=True).start()
        return near

    def road(self, host, port):
        if self.gone:
            raise OSError("away")
        time.sleep(self.delay)
        return self.carry(socket.create_connection((host, port), 5))

    def leave(self):
        self.gone = True
        for s in self.socks:
            _hang_up(s)


class Setting:
    """A server, this computer and other devices, each with its line, and a gate."""

    def __init__(self, *rates, **k):
        Site.seen, Site.limit = [], {}
        self.server = Server(("127.0.0.1", 0), Site)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_port
        self.lines = [Line(r) for r in rates]
        G.direct = self.lines[0].road
        self.away = set()
        k.setdefault("shared", ("127.0.0.1", "localhost"))
        self.gate = G.Gate(lambda: {f"d{i}": line.road for i, line in enumerate(self.lines) if i and not line.gone},
                           steam=("127.0.0.1",), **k)

    def close(self):
        self.gate.close()
        for line in self.lines:
            line.leave()
        self.server.shutdown()
        self.server.server_close()


def fetch(setting, how, workers, pieces, hosts=1, big=1, on=lambda n: None):
    """A program with this many connections takes pieces from a list, as launchers do. Seconds it took."""
    todo, bad, began = queue.Queue(), [], time.perf_counter()
    for n in range(pieces):
        todo.put(n)

    def work(k):
        conn = None
        while True:
            try:
                n = todo.get_nowait()
            except queue.Empty:
                return
            for attempt in range(5):
                try:
                    there = f"127.0.0.1:{setting.port}"
                    if not conn:
                        if how == "alone":              # without the gate: over the line of this computer
                            conn = http.client.HTTPConnection("127.0.0.1", setting.port, timeout=30)
                            conn.sock = setting.lines[0].road("127.0.0.1", setting.port)
                        else:
                            conn = http.client.HTTPConnection("127.0.0.1", setting.gate.port, timeout=30)
                            if how == "tunnel":
                                conn.set_tunnel("127.0.0.1", setting.port)
                    path = f"/depot/1/chunk/{n}x{big}"
                    conn.request("GET", f"http://{there}{path}" if how == "proxy" else path, headers={"Host": there})
                    r = conn.getresponse()
                    data = r.read()
                    if r.status != 200 or data != piece(n) * big:
                        raise OSError(f"{r.status}, {len(data)} bytes")
                    on(n)
                    break
                except (OSError, http.client.HTTPException) as e:
                    conn.close()
                    conn = None
                    bad.append(repr(e))
            else:
                bad.append(f"piece {n} is missing")
    threads = [threading.Thread(target=work, args=(k,)) for k in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    setting.bad = bad
    return time.perf_counter() - began


class GateTests(unittest.TestCase):
    def make(self, *rates, **k):
        s = Setting(*rates, **k)
        self.addCleanup(s.close)
        return s

    def test_steam_pieces_take_all_devices(self):
        s = self.make(4e6, 4e6, 4e6)
        took = fetch(s, "cache", 32, 48)
        self.assertEqual(s.bad, [])
        self.assertLess(took, 48 * CHUNK / 4e6 * 0.6)
        self.assertTrue(all(n > 6 * CHUNK for n in s.gate.shares().values()), s.gate.shares())

    def test_a_device_leaves_and_steam_sees_nothing(self):
        s = self.make(4e6, 4e6)
        fetch(s, "cache", 16, 40, on=lambda n: n == 10 and s.lines[1].leave())
        self.assertEqual(s.bad, [])
        self.assertTrue(any(r for _, _, r in Site.seen), "nothing was continued")

    def test_a_server_that_hangs_up(self):
        s = self.make(0, 0)
        Site.limit["/depot/1/chunk/0x1"] = 300000
        fetch(s, "cache", 1, 1)
        self.assertEqual(s.bad, [])
        self.assertEqual(Site.seen[-1][2], "bytes=300000-")

    def test_connections_with_encryption_are_shared(self):
        s = self.make(4e6, 4e6)
        fetch(s, "tunnel", 8, 24)
        self.assertEqual(s.bad, [])
        self.assertTrue(s.lines[1].count >= 3)

    def test_a_device_whose_connections_wait_is_not_slow(self):
        s = self.make(0, 0)
        now = time.monotonic()
        pc, d1 = s.gate._choose("localhost", 1, tunnel="a"), s.gate._choose("localhost", 1, tunnel="b")
        self.assertEqual({pc.device, d1.device}, {"pc", "d1"})
        for w in (pc, d1):
            w.rate = 2e6
        pc.tunnels["a"], pc.mark, d1.mark = now - 60, (now - 60, 0), (now - 1, 0)      # a minute of silence
        self.assertEqual(s.gate._choose("localhost", 1, tunnel="c").device, "pc")

    def test_everything_else_leaves_from_this_computer(self):
        s = self.make(0, 0, shared=("steamcontent.com",))
        for how in ("tunnel", "proxy"):
            fetch(s, how, 6, 12)
            self.assertEqual(s.bad, [])
        self.assertEqual(s.lines[1].count, 0)

    def test_web_pages_reach_nothing(self):
        s = self.make(0)
        for path, host in (("/", f"127.0.0.1:{s.port}"), ("/depot/1/chunk/1", "example.com")):
            c = http.client.HTTPConnection("127.0.0.1", s.gate.port, timeout=5)
            c.request("GET", path, headers={"Host": host})
            self.assertEqual(c.getresponse().status, 403)
            c.close()
        self.assertEqual(Site.seen, [])

    def test_a_device_that_cannot_reach_the_server(self):
        s = self.make(0, 0)
        def blocked(host, port):
            raise OSError("no connection")
        s.lines[1].road = blocked
        for how in ("tunnel", "cache"):
            fetch(s, how, 6, 12)
            self.assertEqual(s.bad, [])

    def test_names(self):
        self.assertTrue(G.among("cache1-hkg1.steamcontent.com", G.SHARED) and G.among("STEAMCONTENT.com.", G.STEAM))
        for other in ("evilsteamcontent.com", "store.steampowered.com", "login.steampowered.com", "steamcontent.com.evil.org"):
            self.assertFalse(G.among(other, G.SHARED), other)


def measure():
    M = 1e6
    kinds = [("Steam, content cache, 32 connections, 1 MB each", "cache", 32, 1), ("proxy without encryption, 8 connections", "proxy", 8, 1),
             ("proxy with https, 12 connections", "tunnel", 12, 1), ("proxy with https, 4 connections", "tunnel", 4, 1),
             ("one file over one connection, https", "tunnel", 1, 30)]
    for rates in ((5, 5), (5, 5, 5), (5, 5, 5, 5), (5, 2, 1), (2, 5, 5)):
        print(f"\nlines of {' + '.join(map(str, rates))} MB/s, together {sum(rates)}; this computer has {rates[0]}")
        size, alone = 60 if len(set(rates)) == 1 else 150, 0        # MB
        for name, how, workers, big in [("without the gate, 8 connections", "alone", 8, 1), *kinds]:
            s = Setting(*(r * M for r in rates))
            speed = size * CHUNK / fetch(s, how, workers, size // big, big=big) / M
            alone = alone or speed
            print(f"  {name:50} {speed:5.1f} MB/s   x {speed / alone:.2f}   {len(s.bad)} errors   "
                  f"{' '.join(f'{n / M:.0f}' for n in s.gate.shares().values())}", flush=True)
            s.close()
    s = Setting(0, 0)
    for how in ("cache", "tunnel"):
        took = fetch(s, how, 16, 1500)
        print(f"\nthe most the gate itself can carry, {how}: {1500 * CHUNK / took / M:.0f} MB/s")
    s.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["measure"]:
        measure()
    else:
        unittest.main()
