"""What networks do to downloads: they vanish, want a login, or need a proxy.  Run: python tests/test_net.py

Everything between PinDown and the "internet" goes through a small gate on this computer that can be shut, or lead to a login
page. No setting of this computer is touched."""
import base64
import http.server
import json
import os
import re
import select
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

import test_core as T
from app import core, manager, net, stream

SEEN = []                                       # what the proxies were asked for


class Page(http.server.BaseHTTPRequestHandler):
    """The login page of a campus: it answers for every site."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = b"<!DOCTYPE html><html>Please sign in" + b"." * 3000
        self.send_response(200 if self.path.startswith("/sign-in") else 302)
        if not self.path.startswith("/sign-in"):
            self.send_header("Location", "/sign-in?from=" + urllib.parse.quote(self.path))
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Known(http.server.BaseHTTPRequestHandler):
    """The address that is asked whether the internet is there."""
    protocol_version = "HTTP/1.1"
    asked = 0

    def log_message(self, *a):
        pass

    def do_GET(self):
        Known.asked += 1
        self.send_response(200)
        self.send_header("Content-Length", "4")
        self.end_headers()
        self.wfile.write(b"here")


def serve(handler):
    s = T.Quiet(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s.server_port


PAGE, KNOWN = serve(Page), serve(Known)


def pipe(a, b, note=lambda n: None):
    try:
        while True:
            for s in select.select([a, b], [], [], 30)[0] or [None]:
                data = s and s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)
                note(len(data))
    except (OSError, ValueError):
        pass
    finally:
        a.close()
        b.close()


class Gate:
    """A cable that can be pulled. `way`: "open", "gone", or "page" for the login page."""

    def __init__(self, port):
        self.to, self.way, self.live, self.ear = port, "open", set(), None
        self.port = 0
        self.listen()

    def listen(self):
        self.ear = socket.socket()
        if not core.WINDOWS:                    # there the port stays taken for a while after the last connection
            self.ear.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.ear.bind(("127.0.0.1", self.port))
        self.ear.listen(64)
        self.port = self.ear.getsockname()[1]
        threading.Thread(target=self.run, args=(self.ear,), daemon=True).start()

    def run(self, ear):
        while True:
            try:
                c = ear.accept()[0]
            except OSError:
                return
            try:
                there = socket.create_connection(("127.0.0.1", PAGE if self.way == "page" else self.to))
            except OSError:
                c.close()
                continue
            self.live |= {c, there}
            threading.Thread(target=pipe, args=(c, there), daemon=True).start()

    def turn(self, way):
        self.way, live, self.live = way, self.live, set()
        if way == "gone" and self.ear:
            self.ear.close()
            self.ear = None
        for s in live:
            try:
                s.shutdown(2)
            except OSError:
                pass
        if way != "gone" and not self.ear:
            self.listen()


class Proxy:
    """A small program like Clash. `kind`: "http" or "socks"; `word`: the login it wants."""

    def __init__(self, kind="http", word=""):
        self.kind, self.word, self.ear = kind, word, socket.socket()
        self.ear.bind(("127.0.0.1", 0))
        self.ear.listen(64)
        self.port = self.ear.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def close(self):
        self.ear.close()

    def run(self):
        while True:
            try:
                c = self.ear.accept()[0]
            except OSError:
                return
            threading.Thread(target=self.one, args=(c,), daemon=True).start()

    def one(self, c):
        try:
            (self.http if self.kind == "http" else self.socks)(c)
        except (OSError, ValueError, IndexError):
            c.close()

    def http(self, c):
        data = b""
        while b"\r\n\r\n" not in data:
            more = c.recv(65536)
            if not more:
                return c.close()
            data += more
        head, _, rest = data.partition(b"\r\n\r\n")
        if self.word and b"basic " + base64.b64encode(self.word.encode()).lower() not in head.lower():
            c.sendall(b"HTTP/1.1 407 No\r\nContent-Length: 0\r\n\r\n")
            return c.close()
        how, url, _ = head.split(b"\r\n")[0].decode().split()
        SEEN.append(url)
        p = urllib.parse.urlsplit(url if how != "CONNECT" else "//" + url)
        there = socket.create_connection((p.hostname, p.port or 80))
        if how == "CONNECT":
            c.sendall(b"HTTP/1.1 200 Connection established\r\nX-Proxy: yes\r\n\r\n")
        else:                                   # one request for each connection, as simple proxies do
            path = p.path + ("?" + p.query if p.query else "")
            there.sendall(head.replace(url.encode(), path.encode(), 1) + b"\r\nConnection: close\r\n\r\n" + rest)
        pipe(c, there)

    def socks(self, c):
        ways = c.recv(300)[2:]
        if self.word:
            if 2 not in ways:
                c.sendall(b"\5\xff")
                return c.close()
            c.sendall(b"\5\2")
            said = c.recv(600)
            n = said[1]
            good = said[2:2 + n] + b":" + said[3 + n:] == self.word.encode()
            c.sendall(b"\1" + (b"\0" if good else b"\1"))
            if not good:
                return c.close()
        else:
            c.sendall(b"\5\0")
        ask = c.recv(600)
        host = ask[5:5 + ask[4]].decode() if ask[3] == 3 else socket.inet_ntoa(ask[4:8])
        SEEN.append(f"{host}:{int.from_bytes(ask[-2:])}")
        there = socket.create_connection((host, int.from_bytes(ask[-2:])))
        c.sendall(b"\5\0\0\1\0\0\0\0\0\0")
        pipe(c, there)


class Case(unittest.TestCase):
    def setUp(self):
        T.Site.delay, T.Site.cut, T.Site.expired, T.Site.wrong, T.Site.slow, T.Site.line = 0, 0.0, set(), False, 0, 0
        core.helpers[:] = []
        self.dir = tempfile.mkdtemp()
        self.site, self.known = Gate(T.server.server_port), Gate(KNOWN)
        self.base = f"http://127.0.0.1:{self.site.port}"
        SEEN.clear()
        probe = (f"http://127.0.0.1:{self.known.port}/", 200, b"here")
        for what, name, value in ((core, "find_phones", lambda: ([], "phone_none")), (core, "wake", lambda s, asleep=False: None),
                                  (core, "tell", lambda d, t: None), (core, "together", False), (core, "range_command", T._real_range),
                                  (core, "HOME", os.path.join(self.dir, "home")), (core, "NET_PATIENCE", 4), (core, "SITE_PATIENCE", 4),
                                  (net, "PROBES", [probe]), (net, "_inside", lambda h: False), (net, "_private", lambda h: False),
                                  (net, "_state", net.OK), (net, "_begun", float("-inf")), (net, "SELDOM", 2), (net, "DEAD", 1), (net, "FRESH", 0),
                                  (net, "ALIVE", 0.5), (net.urllib.request, "getproxies", lambda: {}), (net.urllib.request, "proxy_bypass", lambda h: False)):
            p = mock.patch.object(what, name, value)
            p.start()
            self.addCleanup(p.stop)
        net.use("system")

    def tearDown(self):
        for g in (self.site, self.known):
            g.turn("gone")
        shutil.rmtree(self.dir, ignore_errors=True)

    def turn(self, way):
        self.site.turn(way)
        self.known.turn(way)

    def until(self, what, wait=40):
        end = time.time() + wait
        while time.time() < end:
            if what():
                return
            time.sleep(0.05)
        self.fail("this did not happen in time")

    def begin(self, path="/file.bin", mode="off"):
        self.job = core.Download(core.look_up(self.base + path)[1], self.dir, mode)
        self.job.start()
        self.addCleanup(self.job.stop)
        return self.job

    def fail_key(self, job=None):
        f = (job or self.job).snapshot()["last_fail"]
        return f and f.key

    def good(self, job, name="file.bin", kept=0):
        job.thread.join(60)
        self.assertEqual((job.stage, job.error and job.error.key), ("finished", None))
        with open(os.path.join(self.dir, name), "rb") as f:
            self.assertEqual(f.read(), T.DATA)


class Gone(Case):
    def test_the_network_goes_in_the_middle_and_comes_back(self):
        for way, key in (("gone", "waiting_network"), ("page", "network_login")):
            with self.subTest(way):
                T.Site.slow = 0.02
                job = self.begin()
                self.until(lambda: job.snapshot()["done"] > 1_000_000)
                self.turn(way)
                self.until(lambda: self.fail_key() == key)
                kept = job.snapshot()["done"]
                time.sleep(6)                   # longer than anybody has patience for a server
                self.assertEqual((job.stage, self.fail_key()), ("downloading", key))
                self.assertGreaterEqual(job.snapshot()["done"], kept)
                T.Site.slow = 0
                self.turn("open")
                self.good(job)
                self.assertLess(job.bytes["pc"], len(T.DATA) * 1.3, "what was there must not be fetched again")
                os.remove(os.path.join(self.dir, "file.bin"))

    def test_a_server_that_is_gone_is_said_so(self):
        T.Site.slow = 0.02
        job = self.begin()
        self.until(lambda: job.snapshot()["done"] > 500_000)
        self.site.turn("gone")
        self.until(lambda: self.fail_key() == "no_server")
        job.thread.join(30)
        self.assertEqual((job.stage, job.error.key), ("error", "no_server"))
        began = time.time()
        why = net.explain(core.UserError("no_connection"), self.base + "/file.bin")
        self.assertEqual(why.key, "no_server")
        self.assertLess(time.time() - began, 3)
        with mock.patch.object(net, "_known", lambda host: False):
            self.assertEqual(net.explain(core.UserError("no_connection"), "https://nobody.example/x").key, "no_site")
        self.assertEqual(net.explain(core.UserError("not_found"), self.base + "/x").key, "not_found")

    def test_pausing_while_waiting(self):
        T.Site.slow = 0.02
        job = self.begin()
        self.until(lambda: job.snapshot()["done"] > 500_000)
        self.turn("gone")
        self.until(lambda: self.fail_key() == "waiting_network")
        began = time.time()
        job.stop()
        job.thread.join(5)
        self.assertEqual(job.stage, "paused")
        self.assertLess(time.time() - began, 3)

    def test_a_file_that_cannot_be_split(self):
        """No part of a login page may get into it, whether its size is known or not, and a break is not the end."""
        for size in (len(T.DATA), -1):
            with self.subTest(size):
                net._begun = float("-inf")      # a fast computer is here again while the last answer still counts
                files = core.look_up(self.base + "/norange")[1]
                files[0].size = size
                self.turn("page")
                job = self.job = core.Download(files, self.dir, "off")
                job.start()
                self.until(lambda: self.fail_key() == "network_login")
                self.assertEqual(os.path.getsize(job.entries[0].part), max(size, 0))
                with open(job.entries[0].part, "rb") as f:
                    self.assertFalse(f.read(4096).strip(b"\0"))
                self.turn("gone")
                self.until(lambda: self.fail_key() == "waiting_network")
                with mock.patch.object(job, "_whole_once", side_effect=AssertionError):     # it waits, instead of trying all the time
                    time.sleep(3)
                self.assertEqual(self.fail_key(), "waiting_network")
                self.turn("open")
                self.good(job, "evil.bin")
                os.remove(os.path.join(self.dir, "evil.bin"))

    def test_a_break_in_a_file_that_cannot_be_split(self):
        class Shy(http.server.BaseHTTPRequestHandler):
            log_message, times = T.Site.log_message, 0

            def do_GET(self):
                Shy.times += "Range" not in self.headers
                self.send_response(200)
                self.send_header("Content-Length", str(len(T.DATA)))
                self.end_headers()
                self.wfile.write(T.DATA if Shy.times > 2 or "Range" in self.headers else T.DATA[:2_000_000])
        job = core.Download(core.look_up(f"http://127.0.0.1:{serve(Shy)}/x.bin")[1], self.dir, "off")
        job.start()
        self.until(lambda: self.fail_key(job) == "starts_over")
        self.good(job, "x.bin")
        self.assertEqual(Shy.times, 3)

    def test_the_link_is_read_when_the_network_is_back(self):
        settings = {"folder": self.dir, "sort": "off", "at_once": "3"}
        for way, key in (("gone", "waiting_network"), ("page", "network_login")):
            with self.subTest(way):
                T.Site.slow = 0.02
                m = manager.Manager(settings)
                m.look_up(self.base + "/file.bin")
                id = m.add(self.base + "/file.bin")["id"]
                self.until(lambda: m._task(id)["done"] > 500_000)
                m.close()
                T.Site.slow = 0
                self.turn(way)
                m = manager.Manager(settings)       # as after the computer was started
                self.addCleanup(m.close)
                self.until(lambda: (m.state()["live"].get(id, {}).get("retry") or {}).get("key") == key)
                time.sleep(5)
                self.assertEqual((m._task(id)["status"], m.busy(), m.state()["live"][id]["stage"]), ("running", True, "reading"))
                m.pause(id)
                self.until(lambda: m._task(id)["status"] == "paused", 5)
                m.resume(id)
                time.sleep(1)
                self.turn("open")
                self.until(lambda: m._task(id)["status"] == "finished")
                with open(m._task(id)["paths"][0], "rb") as f:
                    self.assertEqual(f.read(), T.DATA)
                os.remove(m._task(id)["paths"][0])
                m.remove(id)
                m.close()

    def test_a_server_that_does_not_answer_after_a_start(self):
        m = manager.Manager({"folder": self.dir, "sort": "off", "at_once": "3"})
        self.addCleanup(m.close)
        found = m.look_up(self.base + "/file.bin")
        self.site.turn("gone")
        m.found.clear()
        id = m.add(self.base + "/file.bin", found=found)["id"]
        self.until(lambda: m._task(id)["status"] == "error", 30)
        self.assertEqual(m._task(id)["error"]["key"], "no_server")

    def test_an_error_of_an_earlier_version_goes_on(self):
        os.makedirs(core.HOME)
        m = manager.Manager({"folder": self.dir, "sort": "off", "at_once": "3"})
        found = m.look_up(self.base + "/file.bin")
        id = m.add(self.base + "/file.bin", found=found, start=time.time() + 9999)["id"]
        m.close()
        with open(m.path, encoding="utf-8") as f:
            tasks = json.load(f)
        tasks[0].update(status="error", error={"key": "no_connection", "values": {}}, start=None)
        del tasks[0]["page"], tasks[0]["signed"], tasks[0]["relinked"]
        with open(m.path, "w", encoding="utf-8") as f:
            json.dump(tasks, f)
        m = manager.Manager(m.settings)
        self.addCleanup(m.close)
        self.until(lambda: m._task(id)["status"] == "finished")

    def test_many_that_wait_do_not_ask_all_the_time(self):
        self.turn("page")
        with mock.patch.object(net, "SELDOM", 20):
            stop = threading.Event()
            for _ in range(30):
                threading.Thread(target=net.wait, args=(stop.is_set,), daemon=True).start()
            before, asks = net._begun, 0
            end = time.time() + 6
            while time.time() < end:
                asks, before = asks + (net._begun != before), net._begun
                time.sleep(0.01)
            stop.set()
        self.assertLess(asks, 5)

    def test_a_video_in_parts(self):
        body = [os.urandom(188 * 500) for _ in range(30)]
        parts = [b"".join(b"\x47" + b[i + 1:i + 188] for i in range(0, len(b), 188)) for b in body]

        class Film(http.server.BaseHTTPRequestHandler):
            protocol_version, log_message = "HTTP/1.1", T.Site.log_message

            def do_GET(self):
                n = re.search(r"(\d+)\.ts", self.path)
                data = parts[int(n[1])] if n else ("#EXTM3U\n#EXT-X-TARGETDURATION:4\n" + "".join(
                    f"#EXTINF:4,\n{i}.ts\n" for i in range(len(parts))) + "#EXT-X-ENDLIST\n").encode()
                if n:
                    time.sleep(0.6)
                self.send_response(200)
                self.send_header("Content-Type", "text/html")           # some sites call everything that
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.site.to = serve(Film)
        for way, key in (("page", "network_login"), ("gone", "waiting_network")):
            files = stream.look_up(self.base + "/film.m3u8")[1]
            job = stream.StreamDownload(files, self.dir, "off")
            with mock.patch.object(job, "_join", lambda entry: [job.wait_for(s) for _, _, s in job.plan.segments()] and "ts"):
                job.start()
                self.until(lambda: job.base)
                self.turn(way)
                self.until(lambda: self.fail_key(job) == key)
                time.sleep(5)
                self.assertEqual((job.stage, job.missing), ("downloading", 0))
                self.turn("open")
                job.thread.join(40)
            self.assertEqual((job.stage, job.error and job.error.key, job.missing), ("finished", None, 0))
            with open(job.entries[0].target, "rb") as f:
                self.assertEqual(f.read(), b"".join(parts))
            os.remove(job.entries[0].target)


class Ways(Case):
    def set(self, address):
        net.urllib.request.getproxies = lambda: {"http": address, "https": address} if address else {}

    def test_the_proxy_of_the_system(self):
        """For the question and for all pieces, from the moment it is switched on, and without it once it is closed."""
        for kind, scheme in (("http", ""), ("socks", "socks4://")):         # Windows calls every SOCKS proxy that
            with self.subTest(kind):
                self.set(None)
                SEEN.clear()
                self.good(self.begin())
                os.remove(os.path.join(self.dir, "file.bin"))
                self.assertEqual(SEEN, [])
                p = Proxy(kind)
                self.set(f"{scheme}127.0.0.1:{p.port}")
                before = len(T.Site.asked)
                self.good(self.begin())
                os.remove(os.path.join(self.dir, "file.bin"))
                self.assertGreaterEqual(len(SEEN), len(T.Site.asked) - before, "none goes past it")      # one may end before it arrives
                p.close()                       # the program is closed, the setting stays
                time.sleep(1)
                SEEN.clear()
                self.good(self.begin())
                os.remove(os.path.join(self.dir, "file.bin"))
                self.assertEqual(SEEN, [])

    def test_the_proxy_is_closed_in_the_middle(self):
        p = Proxy()
        self.set(f"http://127.0.0.1:{p.port}")
        T.Site.slow = 0.02
        job = self.begin()
        self.until(lambda: job.snapshot()["done"] > 500_000)
        self.assertTrue(SEEN)
        p.close()
        self.site.turn("page")                  # cuts what is open
        self.site.turn("open")
        T.Site.slow = 0
        self.good(job)

    def test_the_users_choice(self):
        system, own = Proxy(), Proxy("http", "me:p%w\"d")
        self.set(f"http://127.0.0.1:{system.port}")
        net.use("none")
        self.good(self.begin())
        self.assertEqual(SEEN, [])
        os.remove(os.path.join(self.dir, "file.bin"))
        commands, real = [], core.subprocess.Popen
        with mock.patch.object(core.subprocess, "Popen", lambda c, **k: (commands.append(c), real(c, **k))[1]):
            for kind in ("http", "socks5"):
                own.kind = kind.rstrip("5")
                net.use("own", f"{kind}://me:p%25w%22d@127.0.0.1:{own.port}")
                SEEN.clear()
                self.good(self.begin())
                self.assertTrue(SEEN)
                os.remove(os.path.join(self.dir, "file.bin"))
                c = stream._Web()
                self.assertEqual(c.read(self.base + "/file.bin")[1][:65536], T.DATA[:65536])
                c.close()
        self.assertNotIn("me:", str(commands), "a password must not be visible in the list of programs")

    def test_addresses(self):
        for text, means in (("127.0.0.1:7890", "http://127.0.0.1:7890"), (" http://proxy.example.com:8080/ ", "http://proxy.example.com:8080"),
                            ("https://127.0.0.1:7890", "http://127.0.0.1:7890"), ("socks5://a:b@host.x", "socks5h://a:b@host.x:1080"),
                            ("[::1]:80", "http://[::1]:80"), ("", None), ("ftp://x:1", None), ("a b:1", None), ("x:99999", None), ("x:1/path", None)):
            self.assertEqual(net.form(text), means, text)

    @unittest.skipUnless(core.WINDOWS, "only Windows runs setup scripts for us")
    def test_a_setup_script(self):
        class Script(http.server.BaseHTTPRequestHandler):
            log_message = T.Site.log_message

            def do_GET(self):
                body = b'function FindProxyForURL(u, h) { return h == "a.example.com" ? "PROXY 127.0.0.1:7890; DIRECT" : "DIRECT"; }'
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ns-proxy-autoconfig")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        script = f"http://127.0.0.1:{serve(Script)}/x.pac"
        self.assertEqual(net._ask_script(script, "https", "a.example.com"), "127.0.0.1:7890")
        self.assertIsNone(net._ask_script(script, "https", "b.example.com"))

    def test_this_computer_never_goes_through_a_proxy(self):
        for p in ("127.0.0.1", "localhost", "::1", "x.localhost"):
            self.assertTrue(NET_INSIDE(p), p)
        self.assertFalse(NET_INSIDE("example.com"))
        self.assertTrue(NET_PRIVATE("10.1.2.3") and NET_PRIVATE("100.64.0.1") and not NET_PRIVATE("1.1.1.1") and not NET_PRIVATE("example.com"))


NET_INSIDE, NET_PRIVATE = net._inside, net._private


class Again(Case):
    """The same file from another address, and files behind a login."""

    def setUp(self):
        super().setUp()
        case = self
        self.token, self.data, self.tag, self.slow = "a", T.DATA, None, 0.02

        class Signed(http.server.BaseHTTPRequestHandler):
            protocol_version, log_message = "HTTP/1.1", T.Site.log_message

            def do_GET(self):
                if self.path.startswith("/member"):
                    if f"sid={case.token}" not in (self.headers.get("Cookie") or ""):
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.send_header("Content-Length", "6")
                        self.end_headers()
                        return self.wfile.write(b"<html>")
                elif f"t={case.token}" not in self.path:
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                m, all = re.match(r"bytes=(\d+)-(\d+)", self.headers.get("Range") or ""), len(case.data)
                lo, hi = (int(m[1]), min(int(m[2]), all - 1)) if m and "plain" not in self.path else (0, all - 1)
                self.send_response(206 if m and "plain" not in self.path else 200)
                if m and "plain" not in self.path:
                    self.send_header("Content-Range", f"bytes {lo}-{hi}/{all}")
                if case.tag:
                    self.send_header("ETag", case.tag)
                self.send_header("Content-Length", str(hi - lo + 1))
                self.end_headers()
                for i in range(lo, hi + 1, 8192):
                    self.wfile.write(case.data[i:min(i + 8192, hi + 1)])
                    time.sleep(case.slow)
        self.site.to = serve(Signed)
        self.m = self.open()

    def open(self):
        m = manager.Manager({"folder": self.dir, "sort": "off", "at_once": "3"})
        self.addCleanup(m.close)
        return m

    def half(self, link, visitor=None):
        self.m.look_up(link, visitor)
        id = self.m.add(link)["id"]
        self.until(lambda: self.m._task(id)["done"] > 1_500_000)
        self.m.pause(id)
        self.until(lambda: self.m._task(id)["status"] == "paused")
        self.slow = 0
        return id, self.m._task(id)["done"]

    def ended(self, id):
        self.until(lambda: self.m._task(id)["status"] in ("finished", "error"))
        t = self.m._task(id)
        return t["error"]["key"] if t["error"] else t["status"]

    def test_a_new_address_goes_on_with_what_is_there(self):
        id, kept = self.half(self.base + "/x.bin?t=a")
        self.token, came = "b", []
        self.m.look_up(self.base + "/x.bin?t=b")
        with mock.patch.object(core._Entry, "begin", lambda e: came.append("from zero")):
            self.m.relink(id, self.base + "/x.bin?t=b")
            self.assertEqual(self.ended(id), "finished")
        self.assertEqual(came, [])
        with open(self.m._task(id)["paths"][0], "rb") as f:
            self.assertEqual(f.read(), T.DATA)

    def test_a_new_address_that_leads_to_another_file(self):
        id, kept = self.half(self.base + "/x.bin?t=a")
        self.data, self.token = os.urandom(len(T.DATA)), "b"
        self.m.look_up(self.base + "/x.bin?t=b")
        self.m.relink(id, self.base + "/x.bin?t=b")
        self.assertEqual(self.ended(id), "other_file")
        self.assertGreaterEqual(self.m._task(id)["done"], kept)
        self.data, self.token = T.DATA, "c"     # the right one, after all
        self.m.look_up(self.base + "/x.bin?t=c")
        self.m.relink(id, self.base + "/x.bin?t=c")
        self.assertEqual(self.ended(id), "finished")
        with open(self.m._task(id)["paths"][0], "rb") as f:
            self.assertEqual(f.read(), T.DATA)

    def test_an_address_that_would_begin_at_zero_is_refused(self):
        id, _ = self.half(self.base + "/x.bin?t=a")
        self.m.look_up(self.base + "/plain/x.bin?t=a")
        with self.assertRaises(core.UserError) as e:
            self.m.relink(id, self.base + "/plain/x.bin?t=a")
        self.assertEqual(e.exception.key, "link_restarts")
        self.assertEqual(self.m._task(id)["status"], "paused")

    def test_a_new_mark_for_the_same_file(self):
        self.tag = '"one"'
        id, kept = self.half(self.base + "/x.bin?t=a")
        self.tag = '"two"'
        self.m.found.clear()
        with mock.patch.object(core._Entry, "begin", side_effect=AssertionError):
            self.m.resume(id)
            self.assertEqual(self.ended(id), "finished")
        # and for another one of the same size: it begins again, as the user did not promise that it is the same
        self.tag, self.slow = '"one"', 0.02
        id, kept = self.half(self.base + "/y.bin?t=a")
        self.tag, self.data = '"two"', os.urandom(len(T.DATA))
        self.m.found.clear()
        self.m.resume(id)
        self.assertEqual(self.ended(id), "finished")
        with open(self.m._task(id)["paths"][0], "rb") as f:
            self.assertEqual(f.read(), self.data)

    def visitor(self, word):
        return core.Visitor([{"name": "sid", "value": word, "domain": "127.0.0.1", "hostOnly": True, "path": "/"}], self.base + "/list")

    def test_a_login_after_a_restart(self):
        link = self.base + "/member/x.bin"
        id, kept = self.half(link, self.visitor("a"))
        self.m.resume(id)
        self.m.close()
        with open(self.m.path, encoding="utf-8") as f:
            self.assertNotIn("sid", f.read())
        self.m = self.open()
        self.until(lambda: self.m.wanted())
        self.assertEqual(self.m.state()["live"][id]["retry"]["key"], "waiting_browser")
        self.assertEqual(self.m.wanted(), [{"id": id, "link": link}])
        self.assertTrue(self.m.visit(id, self.visitor("a")))
        self.assertEqual(self.ended(id), "finished")
        self.assertFalse(self.m.signed())

    def test_a_login_that_has_run_out(self):
        link = self.base + "/member/x.bin"
        id, kept = self.half(link, self.visitor("a"))
        self.token = "b"
        self.m.close()
        self.m = self.open()
        with mock.patch.object(manager, "BROWSER_PATIENCE", 1):
            self.m.resume(id)
            self.assertEqual(self.ended(id), "sign_in_again")
        self.assertTrue(self.m.visit(id, self.visitor("a")))        # the browser has nothing better yet
        self.assertEqual(self.ended(id), "sign_in_again")
        self.assertFalse(self.m.visit(id, self.visitor("a")))
        self.assertTrue(self.m.visit(id, self.visitor("b")))        # now the user has signed in
        self.assertEqual(self.ended(id), "finished")

    def test_the_download_is_begun_once_more_in_the_browser(self):
        id, kept = self.half(self.base + "/x.bin?t=a", self.visitor("a"))
        self.token = "b"
        new = self.m.look_up(self.base + "/get?t=b", self.visitor("b"), "x.bin")[1]
        self.assertIsNone(self.m.continues(new))                    # nobody has asked for that
        self.assertEqual(self.m.expect(id), self.base + "/list")
        self.assertEqual(self.m.continues(new), id)
        self.m.relink(id, self.base + "/get?t=b")
        self.assertEqual(self.ended(id), "finished")


if __name__ == "__main__":
    unittest.main()
