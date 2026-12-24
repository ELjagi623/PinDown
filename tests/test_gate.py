"""Steam's pieces through the gate. Steam, its servers and the other devices are only imitated; each device has a line of its own
with a limit.
Run: python tests/test_gate.py            the tests
     python tests/test_gate.py measure    how much faster it becomes (about two minutes)"""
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
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import adapters, core, gate as G, net, roads
from app.wireless import _hang_up

roads.LOCAL_OK = adapters.LOCAL_OK = True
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
    mute = {}                               # path -> how often it says nothing
    whole = False                           # it knows no parts, like Steam's own servers

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.seen.append((self.headers["Host"], self.path, self.headers.get("Range")))
        if len(self.headers.get_all("Host")) != 1:              # what real servers do
            self.send_error(400)
            return
        if self.mute.get(self.path):
            self.mute[self.path] -= 1
            time.sleep(20)
            self.close_connection = True
            return
        number, _, size = self.path.rpartition("/")[2].partition("x")
        data = piece(int(number)) * int(size or 1)
        total, lo = len(data), 0
        if (r := self.headers.get("Range")) and not self.whole:
            lo = int(r[6:].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {lo}-{total - 1}/{total}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(total - lo))
        self.send_header("Content-Type", "application/x-steam-chunk")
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
        Site.seen, Site.limit, Site.mute, Site.whole = [], {}, {}, False
        self.server = Server(("127.0.0.1", 0), Site)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_port
        self.lines = [Line(r) for r in rates]
        G.direct = self.lines[0].road
        self.away = set()
        self.gate = G.Gate(lambda: {f"d{i}": line.road for i, line in enumerate(self.lines) if i and not line.gone},
                           known=lambda host, port: host == "127.0.0.1", **k)

    def close(self):
        self.gate.close()
        for line in self.lines:
            line.leave()
        self.server.shutdown()
        self.server.server_close()


def fetch(setting, workers, pieces, alone=False, on=lambda n: None):
    """Takes pieces from a list, over this many connections, as Steam does. Returns the seconds it took."""
    todo, bad, began = queue.Queue(), [], time.perf_counter()
    for n in range(pieces):
        todo.put(n)

    def work():
        conn = None
        while True:
            try:
                n = todo.get_nowait()
            except queue.Empty:
                return
            for attempt in range(5):
                try:
                    if not conn:
                        conn = http.client.HTTPConnection("127.0.0.1", setting.port if alone else setting.gate.port, timeout=30)
                        if alone:                   # without the gate: over the line of this computer
                            conn.sock = setting.lines[0].road("127.0.0.1", setting.port)
                    conn.putrequest("GET", f"/depot/1/chunk/{n}", skip_host=True)
                    conn.putheader("host", f"127.0.0.1:{setting.port}")         # Steam writes it like this
                    conn.endheaders()
                    r = conn.getresponse()
                    data = r.read()
                    if r.status != 200 or data != piece(n):
                        raise OSError(f"{r.status}, {len(data)} bytes")
                    on(n)
                    break
                except (OSError, http.client.HTTPException) as e:
                    conn.close()
                    conn = None
                    bad.append(repr(e))
            else:
                bad.append(f"piece {n} is missing")
    threads = [threading.Thread(target=work) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    setting.bad = bad
    return time.perf_counter() - began


def ask(setting, path="/depot/1/chunk/0", method="GET", **headers):
    """(status, body) of one request. `headers`: with _ for -"""
    c = http.client.HTTPConnection("127.0.0.1", setting.gate.port, timeout=20)
    c.request(method, path, headers={"Host": f"127.0.0.1:{setting.port}", **{k.replace("_", "-"): v for k, v in headers.items()}})
    r = c.getresponse()
    got = r.status, r.read()
    c.close()
    return got


class GateTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(core.limit.set, 0)

    def make(self, *rates, **k):
        s = Setting(*rates, **k)
        self.addCleanup(s.close)
        return s

    def test_steam_pieces_take_all_devices(self):
        s = self.make(4e6, 4e6, 4e6)
        took = fetch(s, 16, 48)
        self.assertEqual(s.bad, [])
        self.assertLess(took, 48 * CHUNK / 4e6 * 0.6)
        self.assertTrue(all(n > 6 * CHUNK for n in s.gate.shares().values()), s.gate.shares())

    def test_the_server_is_named_once(self):
        """Steam writes "host" in small letters. Named twice, real servers answer 400."""
        s = self.make(0)
        c = http.client.HTTPConnection("127.0.0.1", s.gate.port, timeout=10)
        self.addCleanup(c.close)
        for name in ("host", "Host", "HOST"):
            c.putrequest("GET", "/depot/1/chunk/7", skip_host=True)
            c.putheader(name, f"127.0.0.1:{s.port}")
            c.endheaders()
            r = c.getresponse()
            self.assertEqual((r.status, r.read()), (200, piece(7)), name)
        self.assertEqual({h for h, _, _ in Site.seen}, {f"127.0.0.1:{s.port}"})

    def test_a_device_leaves_and_steam_sees_nothing(self):
        s = self.make(4e6, 4e6)
        fetch(s, 16, 40, on=lambda n: n == 10 and s.lines[1].leave())
        self.assertEqual(s.bad, [])
        self.assertTrue(any(r for _, _, r in Site.seen), "nothing was continued")
        self.assertGreaterEqual(s.gate.total, 40 * CHUNK)
        self.assertEqual(list(s.gate.shares()), ["pc"])

    def test_a_server_that_hangs_up(self):
        for whole in (False, True):             # Steam's own servers send the whole piece again
            s = self.make(0, 0)
            Site.whole, Site.limit["/depot/1/chunk/0"] = whole, 300000
            fetch(s, 1, 1)
            self.assertEqual(s.bad, [])
            self.assertEqual(Site.seen[-1][2], "bytes=300000-")

    def test_this_computer_alone_tries_twice(self):
        """Steam gives up the gate, and the other devices with it, as soon as one piece fails."""
        for whole in (False, True):
            s = self.make(0)
            Site.whole, Site.limit["/depot/1/chunk/0"] = whole, 300000
            fetch(s, 1, 1)
            self.assertEqual((s.bad, len(Site.seen)), ([], 2))
        s = self.make(0)
        Site.mute["/depot/1/chunk/0"] = 1
        self.assertLess(fetch(s, 1, 1), G.MUTE + 2)
        self.assertEqual((s.bad, len(Site.seen)), ([], 2))

    def test_not_more_than_twice(self):
        s = self.make(0)
        Site.mute["/depot/1/chunk/0"] = 9
        began = time.monotonic()
        self.assertEqual(ask(s)[0], 502)
        self.assertLess(time.monotonic() - began, G.MUTE + G.STALL + 2)
        self.assertEqual(len(Site.seen), 2)

    def test_a_device_that_cannot_reach_the_server(self):
        s, tries = self.make(0, 0), []

        def blocked(host, port):
            tries.append(host)
            raise OSError("no connection")
        s.lines[1].road = blocked
        fetch(s, 6, 40)
        self.assertEqual(s.bad, [])
        self.assertLess(len(tries), 8, "it was asked again and again")

    def test_a_device_that_comes_back_is_asked_again_soon(self):
        s, out = self.make(4e6, 4e6), []
        self.addCleanup(setattr, G, "SOON", G.SOON)
        G.SOON, there = 1, s.lines[1].road

        def road(host, port):
            if out:
                raise OSError("the cable is out")
            return there(host, port)
        s.lines[1].road = road
        fetch(s, 8, 16)
        self.assertGreater(s.gate.shares()["d1"], 0)
        out.append(1)
        for sock in s.lines[1].socks:
            _hang_up(sock)
        fetch(s, 8, 16)
        out.clear()
        time.sleep(1.2)
        before = s.gate.shares()["d1"]
        fetch(s, 8, 24)
        self.assertEqual(s.bad, [])
        self.assertGreater(s.gate.shares()["d1"], before, "it is back, but was left out")

    def test_a_login_page_in_the_network_of_a_phone(self):
        s = self.make(0, 0)

        def portal(host, port):
            near, far = socket.socketpair()
            self.addCleanup(far.close)
            far.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 5\r\n\r\nlogin")
            return near
        s.lines[1].road = portal
        fetch(s, 6, 20)
        self.assertEqual(s.bad, [])

    def test_a_device_that_is_not_welcome(self):
        s = self.make(0, 0)

        def refused(host, port):
            near, far = socket.socketpair()
            self.addCleanup(far.close)
            far.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return near
        s.lines[1].road = refused
        fetch(s, 6, 20)
        self.assertEqual(s.bad, [])
        self.assertEqual(s.gate.ways["d1"].row, 0, "other servers may like it")

    def test_a_device_that_becomes_very_slow(self):
        s = self.make(0, 3e3)
        s.gate.ways["pc"].rate = 1e4 + 1            # so that the other one is taken first
        with mock.patch.object(G, "STALL", 2), mock.patch.object(core.Limiter, "room", lambda self, most: min(most, 2048)):
            began = time.monotonic()
            while "d1" not in s.gate.ways or not s.gate.ways["d1"].got:
                fetch(s, 6, 6)
                self.assertEqual(s.bad, [])
                self.assertLess(time.monotonic() - began, 40)

    def test_connections_that_waited_too_long(self):
        """The server has closed all of them meanwhile. That is nobody's fault."""
        s = self.make(20e6)
        fetch(s, 12, 24)
        waiting = [c for idle in s.gate.ways["pc"].idle.values() for c, _ in idle]
        self.assertGreater(len(waiting), 3)
        for c in waiting:
            c.sock.shutdown(socket.SHUT_RDWR)
        fetch(s, 1, 1)
        self.assertEqual((s.bad, s.gate.ways["pc"].row), ([], 0))

    def test_the_limit_counts_for_all(self):
        s = self.make(0, 0)
        core.limit.set(4e6)
        took = fetch(s, 8, 16)
        self.assertEqual(s.bad, [])
        self.assertTrue(3.2 < took < 6, took)

    def test_steam_is_not_left_without_an_answer(self):
        """With a low limit everybody has enough to do for long. No piece may wait for its turn until Steam gives up."""
        s = self.make(0)
        core.limit.set(5e5)
        began, first = time.monotonic(), []

        def one(n):
            c = http.client.HTTPConnection("127.0.0.1", s.gate.port, timeout=60)
            c.request("GET", f"/depot/1/chunk/{n}", headers={"Host": f"127.0.0.1:{s.port}"})
            c.getresponse().read(1000)
            first.append(time.monotonic() - began)
            c.close()
        threads = [threading.Thread(target=one, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(first), 8)
        self.assertLess(max(first), G.PATIENCE + 4)

    def test_web_pages_reach_nothing(self):
        s = self.make(0)
        good = f"127.0.0.1:{s.port}"
        for path, headers in (("/", {}), ("/depot/1/chunk/1", {"Host": "example.com"}), ("/depot/1/chunk/1", {"Host": f"localhost:{s.gate.port}"}),
                              ("/depot/1/chunk/1", {"Origin": "https://example.com"}), ("/depot/1/chunk/1", {"Referer": "https://example.com/"}),
                              ("/depot/1/chunk/1", {"Sec_Fetch_Site": "cross-site"}), (f"http://{good}/depot/1/chunk/1", {})):
            self.assertEqual(ask(s, path, **headers)[0], 403, (path, headers))
        for method in ("POST", "PUT", "OPTIONS"):
            self.assertEqual(ask(s, method=method)[0], 403)
        self.assertEqual(ask(s, "127.0.0.1:80", "CONNECT")[0], 403)
        self.assertEqual(Site.seen, [])

    def test_only_steam_servers(self):
        for good in ("cache1-hkg1.steamcontent.com", "STEAMCONTENT.com.", "fastly.cdn.steampipe.steamcontent.com", "xz.pphimalayanrt.com"):
            self.assertTrue(G.known(good, 80) and G.known(good, 443), good)
            self.assertFalse(G.known(good, 8080), good)
        for other in ("evilsteamcontent.com", "store.steampowered.com", "login.steampowered.com", "steamcontent.com.evil.org", "127.0.0.1", "akamaized.net", ""):
            self.assertFalse(G.known(other, 80), other)

    def test_only_this_computer_can_reach_it(self):
        self.assertEqual(self.make(0).gate.door.getsockname()[0], "127.0.0.1")

    def test_a_port_that_is_taken(self):
        with socket.create_server(("127.0.0.1", 0)) as taken:
            port = taken.getsockname()[1]
            g = G.Gate(ports=(port, 0))
            self.addCleanup(g.close)
            self.assertNotEqual(g.port, port)
            self.assertRaises(OSError, G.Gate, ports=(port,))

    def test_closing_leaves_nothing_behind(self):
        s = self.make(1e6, 1e6)
        threading.Thread(target=fetch, args=(s, 8, 40), daemon=True).start()
        time.sleep(1.5)
        s.gate.close()
        time.sleep(1)
        self.assertEqual(s.gate.open, set())


def measure():
    M = 1e6
    for rates in ((5, 5), (5, 5, 5), (5, 5, 5, 5), (5, 2, 1), (2, 5, 5)):
        size, speed = 80 if len(set(rates)) == 1 else 150, {}       # MB
        for alone in (True, False):
            s = Setting(*(r * M for r in rates))
            speed[alone] = size * CHUNK / fetch(s, 10, size, alone) / M
            bad = len(s.bad)
            s.close()
        print(f"lines of {' + '.join(map(str, rates))} MB/s, this computer first: {speed[True]:.1f} alone, {speed[False]:.1f} together, "
              f"x {speed[False] / speed[True]:.2f}, {bad} errors", flush=True)
    s = Setting(0, 0)
    print(f"the most the gate itself can carry: {1500 * CHUNK / fetch(s, 16, 1500) / M:.0f} MB/s")
    s.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["measure"]:
        measure()
    else:
        unittest.main()
