"""Checks the download core against a small local server that misbehaves on purpose.

The "phone" here is a second local curl, so no real phone or internet is needed.
Run: python tests/test_core.py
"""
import hashlib
import http.server
import io
import json
import os
import random
import re
import subprocess
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from app import core  # noqa: E402

DATA = random.Random(1).randbytes(5 * 1024 * 1024 + 123)
SHA = hashlib.sha256(DATA).hexdigest()
core.PIECE_MIN = core.PIECE_MAX = 256 * 1024


class Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    delay, cut, expired, wrong, slow, starts = 0, 0.0, set(), False, 0, 0
    busy = (0, 0.0)             # parts from this byte on are refused until this time
    line, turn, gate = 0, 0.0, threading.Lock()     # bytes per second for everybody together
    asked = []

    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", **h):
        self.send_response(code)
        for k, v in h.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/page":
            return self.reply(200, b"<html>", Content_Type="text/html")
        if path == "/signed":
            return self.reply(302, Location=f"/file.bin?t={time.time_ns()}")
        if path == "/norange":
            return self.reply(200, DATA, Content_Disposition='attachment; filename="../../evil.bin"')
        if path in ("/private.bin", "/member"):     # both need a login; the second then hands out an open link
            if self.headers.get("Cookie") != 'sid=a"b\\c' or "Mozilla" not in self.headers["User-Agent"]:
                return self.reply(403)
            if path == "/member":
                return self.reply(302, Location="/file.bin?signed")
            path = "/file.bin"
        if path != "/file.bin":
            return self.reply(404)
        if self.path in Site.expired:
            return self.reply(403)
        m = re.match(r"bytes=(\d+)-(\d+)$", self.headers.get("Range") or "")
        if not m:
            return self.reply(200, DATA)
        lo, hi = int(m[1]), min(int(m[2]), len(DATA) - 1)
        Site.starts += hi > lo
        Site.asked.append((lo, hi))
        if Site.busy[0] and lo >= Site.busy[0] and time.time() < Site.busy[1]:
            return self.reply(503)
        body = DATA[lo:hi + 1]
        if Site.wrong and lo:
            body = bytes(len(body))
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(DATA)}")
        self.send_header("ETag", '"v1"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        time.sleep(Site.delay)
        if lo and random.random() < Site.cut:
            self.wfile.write(body[:len(body) // 2])
            self.wfile.flush()
            self.connection.close()
            self.close_connection = True
            return
        if Site.line:
            for i in range(0, len(body), 8192):
                with Site.gate:
                    Site.turn = max(Site.turn, time.time()) + 8192 / Site.line
                    wait = Site.turn - time.time()
                time.sleep(max(wait, 0))
                self.wfile.write(body[i:i + 8192])
            return
        if Site.slow:
            for i in range(0, len(body), 4096):
                self.wfile.write(body[i:i + 4096])
                time.sleep(Site.slow)
            return
        self.wfile.write(body)


class Quiet(http.server.ThreadingHTTPServer):
    request_queue_size = 64                     # a Mac turns away connections that do not fit in the queue
    daemon_threads = True

    def server_bind(self):                      # the usual one asks the network for this computer's name, which takes long on a Mac
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, *a):
        pass


server = Quiet(("127.0.0.1", 0), Site)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"
_real_range = core.range_command


class Tests(unittest.TestCase):
    def setUp(self):
        Site.delay, Site.cut, Site.expired, Site.wrong, Site.slow, Site.line = 0, 0.0, set(), False, 0, 0
        Site.asked, core.helpers[:], Site.busy = [], [], (0, 0.0)
        self.phones = ["fake"]
        core.find_phones = lambda: (list(self.phones), "test")
        core.wake = lambda serial, asleep=False: None
        core.tell, core.together = lambda device, title: None, False
        core.range_command = lambda d, u, lo, hi: _real_range("pc", u, lo, hi)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def get(self, path="/file.bin", sha=None, wait=60, mode="always"):
        files = core.look_up(BASE + path)[1]
        if sha:
            files[0].sha256 = sha
        d = core.Download(files, self.dir, mode)
        d.start()
        if wait:
            d.thread.join(wait)
            self.assertFalse(d.thread.is_alive(), "download hangs")
        return d

    def check(self, d, name="file.bin"):
        self.assertEqual((d.stage, d.error), ("finished", None))
        with open(os.path.join(self.dir, name), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), SHA)
        self.assertEqual(os.listdir(self.dir), [name], "leftover files")

    def test_both_devices_share_the_work(self):
        Site.slow = 0.02
        d = self.get(sha=SHA)
        self.check(d)
        self.assertGreater(d.useful["pc"], 0)
        self.assertGreater(d.useful["fake"], 0)
        self.assertEqual(sum(d.useful.values()), len(DATA))
        self.assertEqual(d.snapshot()["done"], len(DATA))

    def test_no_phone(self):
        self.phones = []
        self.check(self.get())

    def test_broken_connections_are_retried(self):
        Site.cut = 0.2
        self.check(self.get(sha=SHA))

    def test_expired_link_is_renewed(self):
        Site.delay = 0.3
        d = self.get("/signed", wait=0)
        time.sleep(0.8)
        Site.expired = {d.entries[0].remote._link.removeprefix(BASE)}
        d.thread.join(60)
        self.check(d)

    def test_pause_then_resume_keeps_progress(self):
        Site.delay = 0.4
        d = self.get(wait=0)
        for _ in range(200):
            time.sleep(0.05)
            if d.entries[0].done:
                break
        d.stop()
        d.thread.join(10)
        self.assertEqual(d.stage, "paused")
        kept = d.snapshot()["done"]
        self.assertGreater(kept, 0)
        Site.delay = 0
        d2 = self.get()
        self.check(d2)
        self.assertEqual(sum(d2.useful.values()), len(DATA) - kept)

    def test_pause_keeps_unfinished_pieces(self):
        """No piece is complete yet when pausing; the part that arrived must still count."""
        Site.slow = 0.05
        d = self.get(sha=SHA, wait=0)
        for _ in range(200):
            time.sleep(0.05)
            if d.snapshot()["done"] > 200_000:
                break
        d.stop()
        d.thread.join(10)
        kept = d.snapshot()["done"]
        self.assertEqual(len(d.entries[0].done), 0)
        self.assertGreater(kept, 100_000)
        Site.slow = 0
        d2 = self.get(sha=SHA)
        self.check(d2)
        self.assertEqual(sum(d2.useful.values()), len(DATA) - kept)

    def test_phone_unplugged_midway(self):
        Site.delay = 0.4
        d = self.get(wait=0)
        time.sleep(1)
        self.phones = []
        d.thread.join(60)
        self.check(d)

    def test_phone_that_never_works_does_not_stop_the_pc(self):
        core.range_command = lambda dev, u, lo, hi: _real_range(
            "pc", u if dev == "pc" else BASE + "/missing", lo, hi)
        d = self.get()
        self.check(d)
        self.assertEqual(d.useful.get("fake", 0), 0)

    def test_corrupted_download_is_rejected(self):
        Site.wrong = True
        d = self.get(sha=SHA)
        self.assertEqual(d.stage, "error")
        self.assertEqual(d.error.key, "bad_checksum")
        self.assertNotIn("file.bin", os.listdir(self.dir))

    def test_site_without_ranges_and_hostile_name(self):
        d = self.get("/norange")
        self.check(d, "evil.bin")

    def test_existing_file_is_not_overwritten(self):
        with open(os.path.join(self.dir, "file.bin"), "w") as f:
            f.write("mine")
        d = self.get()
        self.assertEqual(d.stage, "finished")
        self.assertEqual(sorted(os.listdir(self.dir)), ["file (1).bin", "file.bin"])
        with open(os.path.join(self.dir, "file.bin")) as f:
            self.assertEqual(f.read(), "mine")

    def test_site_down_gives_up_with_a_message(self):
        core.SITE_PATIENCE, old = 2, core.SITE_PATIENCE
        try:
            files = core.look_up(BASE + "/file.bin")[1]
            files[0].page_url = files[0]._link = BASE + "/missing"
            d = core.Download(files, self.dir)
            d.start()
            d.thread.join(40)
            self.assertEqual(d.stage, "error")
            self.assertEqual(d.error.key, "not_found")
        finally:
            core.SITE_PATIENCE = old

    def test_a_part_that_stays_refused_while_others_bring_data_is_not_a_failure(self):
        big = 4 * 1024 * 1024
        with mock.patch.multiple(core, PIECE_MIN=big, PIECE_MAX=big, WORKERS=2, SITE_PATIENCE=2):
            Site.slow = 0.008                       # the other part takes longer than the site's patience
            Site.busy = big, time.time() + 4.5
            d = self.get(mode="off")
        self.check(d)
        self.assertGreaterEqual(sum(lo == big for lo, hi in Site.asked), 3)     # refused, refused again, then served

    def test_same_download_twice_at_once_is_refused(self):
        Site.delay = 0.5
        a = self.get(wait=0)
        time.sleep(0.3)
        b = self.get()
        self.assertEqual(b.error.key, "already_running")
        a.thread.join(60)
        self.check(a)

    def test_every_message_exists_in_both_languages(self):
        app = os.path.dirname(core.__file__)
        with open(os.path.join(app, "strings.json"), encoding="utf-8") as f:
            texts = json.load(f)
        self.assertEqual(texts["en"].keys(), texts["zh"].keys())
        with open(core.__file__, encoding="utf-8") as f:
            used = set(re.findall(r'UserError\("(\w+)"', f.read()))
        self.assertLessEqual(used, texts["en"].keys())

    def test_command_line(self):
        def run(*args):
            return subprocess.run([sys.executable, os.path.join(ROOT, "pindown.py"), *args],
                                  capture_output=True, text=True, encoding="utf-8")
        r = run(BASE + "/file.bin", "-o", self.dir, "--no-phone")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.dir, "file.bin"), "rb") as f:
            self.assertEqual(f.read(), DATA)
        self.assertIn(os.path.join(self.dir, "file.bin"), r.stdout)
        self.assertEqual(run(BASE + "/missing", "-o", self.dir).returncode, 1)
        self.assertIn("file.bin", run(BASE + "/file.bin", "--list").stdout)

    VISITOR = {"cookies": [{"name": "sid", "value": 'a"b\\c', "domain": "127.0.0.1", "hostOnly": True, "path": "/"},
                           {"name": "other", "value": "x", "domain": "example.com", "path": "/"}],
               "referer": "http://127.0.0.1/list", "agent": "Mozilla/5.0"}

    def test_login_of_the_browser(self):
        commands = []
        core.range_command = lambda d, *a: (commands.append((d, _real_range("pc", *a))), commands[-1][1])[1]
        for path, phone_helps in (("/private.bin", False), ("/member", True)):
            with self.assertRaises(core.UserError):
                core.look_up(BASE + path)
            commands.clear()
            Site.slow = 0.02
            f = core.look_up(BASE + path, core.Visitor(**self.VISITOR))[1][0]
            self.assertEqual(f.private, not phone_helps)
            f.path, f.sha256 = "x.bin", SHA
            d = core.Download([f], self.dir)
            d.start()
            d.thread.join(40)
            self.check(d, "x.bin")
            self.assertEqual("fake" in {device for device, _ in commands}, phone_helps)
            self.assertNotIn('a"b', str(commands), "cookies must not be visible in the list of programs")
            os.remove(os.path.join(self.dir, "x.bin"))

    def test_cookies_only_go_where_the_browser_sends_them(self):
        c = lambda **k: {"name": "n", "value": "v", "path": "/", "domain": ".a.com", **k}
        for cookie, url, sent in ((c(), "https://dl.a.com/x", True), (c(), "https://a.com.evil.com/x", False), (c(), "https://xa.com/", False),
                                  (c(domain="a.com", hostOnly=True), "https://dl.a.com/x", False), (c(secure=True), "http://a.com/", False),
                                  (c(path="/in"), "https://a.com/in/x", True), (c(path="/in"), "https://a.com/inside", False),
                                  (c(value="v\r\nX: 1"), "https://a.com/", False)):
            self.assertEqual("n=v" in core.Visitor([cookie]).cookie(url), sent, (cookie, url))
        v = core.Visitor([], "https://a.com/secret?id=1", "Mozilla")
        self.assertEqual([v.headers(u).get("Referer") for u in ("https://a.com/f", "https://b.com/f", "http://a.com/f")],
                         ["https://a.com/secret?id=1", "https://a.com/", None])

    def test_connections_are_reused(self):
        Site.starts = 0
        self.phones = []
        self.check(self.get(sha=SHA))               # 21 pieces
        self.assertLess(Site.starts, 14)

    def test_speed_test(self):
        Site.slow = 0.02                            # every connection has its own limit, so the phone helps
        test = core.SpeedTest()
        test.SITES, test.WARM, test.MEASURE = (BASE + "/missing", BASE + "/file.bin"), 0.3, 1.5
        test.start()
        test.thread.join(30)
        s = test.snapshot()
        self.assertEqual((s["stage"], s["error"]), ("tested", None))
        gain = (s["result"]["pc"] + s["result"]["phone"]) / s["result"]["alone"]
        self.assertTrue(1.5 < gain < 2.6, gain)
        self.assertFalse(test.procs, "a connection is still open")

    def test_speed_test_needs_a_phone_and_can_be_stopped(self):
        self.phones = []
        test = core.SpeedTest()
        test.start()
        test.thread.join(5)
        self.assertEqual((test.stage, test.error.key), ("test_failed", "no_phone"))
        self.phones, Site.slow = ["fake"], 0.02
        test = core.SpeedTest(core.look_up(BASE + "/file.bin")[1][0])
        test.SITES = (BASE + "/file.bin",) * 2
        test.start()
        time.sleep(1)
        test.stop()
        test.thread.join(8)
        self.assertEqual((test.thread.is_alive(), test.stage), (False, "stopped"))

    def test_only_download_links_are_picked_from_copied_text(self):
        for text, link in {
            "看 https://github.com/a/b/releases/download/v1/x.zip。很好": "https://github.com/a/b/releases/download/v1/x.zip",
            "huggingface.co/datasets/a/b": "https://huggingface.co/datasets/a/b",
            "https://huggingface.co/a/b/tree/main": "https://huggingface.co/a/b/tree/main",
            "https://x.com/get?file=setup.exe&k=1": "https://x.com/get?file=setup.exe&k=1",
            "https://huggingface.co/docs/hub": None, "https://x.com/unsubscribe?id=3": None,
            "https://www.youtube.com/watch?v=1": None, "https://github.com/a/b/blob/main/a.zip": None, "hello": None,
        }.items():
            self.assertEqual(core.find_link(text), link, text)

    def test_links_in_a_text_that_was_pasted(self):
        for text, links in (("https://x.com/a.zip\r\n\r\nhttps://x.com/get?id=1\nhttps://x.com/a.zip\n", ["https://x.com/a.zip", "https://x.com/get?id=1"]),
                            ("Part 1: https://x.com/a.zip, part 2: https://x.com/b.zip. More at https://x.com/help", ["https://x.com/a.zip", "https://x.com/b.zip"]),
                            ("see https://x.com/get?id=1 and https://x.com/2", ["https://x.com/get?id=1"]),
                            ("hf.co/a/b\nmagnet:?xt=urn:btih:abc", ["hf.co/a/b", "magnet:?xt=urn:btih:abc"]), ("Note: nothing here", []), ("", []),
                            ('"' + os.path.join(self.dir, "my file.torrent") + '"', [os.path.join(self.dir, "my file.torrent")])):
            self.assertEqual(core.links_in(text), links, text)
        many = "\n".join(f"https://x.com/{i}.zip" for i in range(core.LINKS + 50))
        self.assertEqual((len(core.find_links(many)), len(core.links_in(many))), (core.LINKS, core.LINKS + 1))
        long = "\n".join(f"magnet:?xt=urn:btih:{i:040}&tr={'x' * 1500}" for i in range(300))
        self.assertEqual("\n".join(core.links_in(long)), long)

    def limited(self, rate):
        core.limit.set(rate)
        self.addCleanup(core.limit.set, 0)

    def test_the_limit_holds_for_all_devices_together(self):
        core.find_phones = lambda: (["fake"], "phone_ready")
        self.limited(len(DATA) / 4)
        began = time.time()
        d = self.get(sha=SHA)
        self.check(d)
        self.assertTrue(3.5 < time.time() - began < 8, time.time() - began)
        self.assertLess(sum(d.bytes.values()), len(DATA) * 1.1, "nothing is fetched twice for the sake of speed")

    def test_the_limit_can_change_while_downloading(self):
        self.limited(len(DATA) / 60)
        began = time.time()
        d = self.get(sha=SHA, wait=0)
        time.sleep(2)
        self.assertLess(d.snapshot()["done"], len(DATA) / 8)
        core.limit.set(0)
        d.thread.join(20)
        self.check(d)
        self.assertLess(time.time() - began, 15)

    def test_the_limit_does_not_mind_when_the_clock_is_put_back(self):
        self.limited(len(DATA) / 4)
        real, back = time.time, time.time() + 1.5
        with mock.patch.object(core.time, "time", lambda: real() - (3600 if real() > back else 0)):
            d = self.get(sha=SHA, wait=0)
            d.thread.join(20)
        self.check(d)

    def test_the_limit_does_not_call_the_phone(self):
        self.fast()
        calls = []
        core.find_phones = lambda: calls.append(1) or (["fake"], "phone_ready")
        self.limited(len(DATA) / 5)
        d = self.get(mode="auto")
        self.check(d)
        self.assertEqual((calls, set(d.useful)), ([], {"pc"}))

    def test_bad_links(self):
        for bad in ("", "hello", "file:///c:/x", BASE + "/page", BASE + "/missing", "https://huggingface.co/Qwen"):
            with self.assertRaises(core.UserError, msg=bad):
                core.look_up(bad)

    def test_safe_names(self):
        self.assertEqual(core.safe_path("../../a/b.txt"), os.path.join("a", "b.txt"))
        self.assertEqual(core.safe_path("C:\\x\\con.txt"), os.path.join("C_", "x", "_con.txt"))
        self.assertEqual(core.safe_path(""), "download.bin")

    def test_link_cannot_run_commands_on_the_phone(self):
        cmd = _real_range("S", "http://x/a'; rm -rf /; '$(id)", 0, 1)[-1]
        import shlex
        self.assertIn("http://x/a'; rm -rf /; '$(id)", shlex.split(cmd))

    def test_token_only_goes_to_hugging_face(self):
        for u in ("https://huggingface.co.evil.com/a", "http://huggingface.co/a", "https://evil.com/huggingface.co"):
            self.assertFalse(core.is_hf(u))
        self.assertTrue(core.is_hf("https://huggingface.co/a/b"))

    # ---- when other devices help

    def play(self, computer, phone=0, line=1e9, size=1e9, seconds=3600, comes=3):
        """Run the advisor against a make-believe network with a make-believe clock, once per second.
        Speeds may be functions of the time. Returns [(second, new state), ...]."""
        a, got, here, log, state = core.Advisor(), {"pc": 0.0, "x": 0.0}, 0, [], None
        value = lambda v, t: v(t) if callable(v) else v
        for t in range(seconds):
            left = size - sum(got.values())
            if left <= 0:
                log.append((t, "end"))
                break
            s = a.update(1000 + t, got, left, settled=t >= 9)
            here = here + 1 if s == "help" else 0
            if s != state:
                log.append((t, s))
                state = s
            pc, x = value(computer, t), value(phone, t) if here > comes else 0
            share = min(1, value(line, t) / max(pc + x, 1))
            got["pc"] += pc * share
            got["x"] += x * share
        return log

    def test_short_downloads_need_no_help(self):
        self.assertEqual(self.play(20e6, 20e6), [(0, "alone"), (50, "end")])

    def test_help_is_called_once_and_stays(self):
        log = self.play(5e6, 5e6)
        self.assertEqual([s for _, s in log], ["alone", "soon", "help", "end"])
        self.assertLess(log[2][0], 12)
        self.assertLess(log[-1][0], 115)

    def test_nobody_is_sent_home_whatever_the_speed_does(self):
        r = random.Random(3)
        for computer, line in ((5e6, 5e6), (lambda t: 5e6 if t < 15 else 80e6, 1e9), (lambda t: r.uniform(2e6, 30e6), 1e9)):
            log = self.play(computer, 1e6, line=line, size=5e9)
            self.assertEqual([s for _, s in log if s != "soon"][-2:], ["help", "end"])
            self.assertEqual([s for _, s in log].count("help"), 1)

    def test_a_speed_that_stays_low_later_calls_help(self):
        log = self.play(lambda t: 40e6 if t < 20 else 2e6, 10e6, size=2e9)
        self.assertEqual([s for _, s in log if s != "soon"], ["alone", "help", "end"])
        self.assertTrue(25 <= log[-2][0] <= 42, log)

    def test_a_short_dip_does_not_call_help(self):
        log = self.play(lambda t: 2e6 if 20 <= t < 25 else 40e6, 10e6, size=2e9)
        self.assertNotIn("help", [s for _, s in log])

    def fast(self):
        """The same rules with a fast clock, for real downloads."""
        names = ("LONG", "START", "ALONE", "LATER")
        old = {n: getattr(core.Advisor, n) for n in names}, core.GROW_WAIT, core.WORKERS_MAX
        for n, v in zip(names, (1.5, 0.2, 0.7, 1.5)):
            setattr(core.Advisor, n, v)
        core.GROW_WAIT, core.WORKERS_MAX = 0.2, 8
        def back():
            for n, v in old[0].items():
                setattr(core.Advisor, n, v)
            core.GROW_WAIT, core.WORKERS_MAX = old[1:]
        self.addCleanup(back)

    def test_auto_calls_the_phone_for_a_slow_download(self):
        self.fast()
        Site.slow = 0.06
        d = self.get(mode="auto", sha=SHA)
        self.check(d)
        self.assertGreater(d.useful.get("fake", 0), len(DATA) / 10)

    def test_auto_leaves_the_phone_alone_when_it_is_fast(self):
        calls = []
        core.find_phones = lambda: calls.append(1) or (["fake"], "phone_ready")
        d = self.get(mode="auto")
        self.check(d)
        self.assertEqual((calls, set(d.useful)), ([], {"pc"}))

    def test_the_phone_stays_when_the_computer_gets_fast_and_helps_the_next_one_too(self):
        self.fast()
        self.addCleanup(setattr, core, "together", False)
        told, old = [], core.tell
        core.tell = lambda d, title: told.append(d)
        self.addCleanup(setattr, core, "tell", old)
        Site.slow, seen = 0.06, []
        d = self.get(mode="auto", wait=0)
        while d.thread.is_alive():
            s = d.snapshot()
            if s["phones"]:
                Site.slow = 0.01
            if not seen or seen[-1] != s["phones"]:
                seen.append(s["phones"])
            time.sleep(0.02)
        self.check(d)
        self.assertEqual(seen, [[], ["fake"]])          # it came once and never left
        self.assertEqual((told, core.together), (["fake"], True))
        Site.slow, folder = 0.02, tempfile.mkdtemp(dir=self.dir)
        d = core.Download(core.look_up(BASE + "/file.bin")[1], folder, "auto")
        d.advisor.LONG = 0                              # alone it would never call anybody
        d.start()
        d.thread.join(60)
        self.assertEqual((d.stage, d.error), ("finished", None))
        self.assertGreater(d.useful.get("fake", 0), 0)

    def test_off_and_changing_the_setting_while_downloading(self):
        Site.slow = 0.04
        d = self.get(mode="off", wait=0)
        time.sleep(1.5)
        self.assertEqual((d.snapshot()["note"], set(d.bytes)), ("standby", {"pc"}))
        d.mode = "always"
        d.thread.join(60)
        self.check(d)
        self.assertGreater(d.useful.get("fake", 0), 0)

    class Helper:
        """Devices without a cable, played by local curls. `trick` changes what a connection does."""

        def __init__(self, *names, trick=None, fits=lambda d, u, r: True, phone_ids=()):
            self.ids, self.trick, self.fits, self.calls, self.opened = list(names), trick, fits, 0, []
            self.phone_ids = dict(zip(names, phone_ids))

        def want(self):
            self.calls += 1

        def look(self):
            return list(self.ids), "phone_ready" if self.ids else "phone_away"

        def info(self, d):
            return {"name": d[4:].title(), "kind": d[:3], "phone_id": self.phone_ids.get(d, d)}

        def open(self, d, url, lo, hi, headers):
            self.opened.append((d, headers))
            p = subprocess.Popen(_real_range("pc", url, lo, hi), stdout=subprocess.PIPE, creationflags=core.NO_WINDOW)
            return self.trick(p) if self.trick else p

    def test_several_devices_at_once(self):
        air, web = self.Helper("air:one", "air:two"), self.Helper("web:three")
        core.helpers[:] = [air, web]
        core.WORKERS, old = 3, core.WORKERS
        self.addCleanup(setattr, core, "WORKERS", old)
        Site.slow = 0.03
        d = self.get(sha=SHA)
        self.check(d)
        self.assertEqual({k for k, v in d.useful.items() if v}, {"pc", "fake", "air:one", "air:two", "web:three"})
        self.assertEqual(sum(d.snapshot()["by"].values()), len(DATA))
        colors = [core.about(k)["color"] for k in d.useful]
        self.assertEqual(len(set(colors)), 5, "every device has its own colour")
        self.assertEqual((core.about("air:one")["name"], core.about("air:one")["kind"]), ("One", "air"))
        self.assertTrue(air.calls and web.calls)

    def test_the_same_phone_counts_once(self):
        core.helpers[:] = [self.Helper("air:abc", "air:def", phone_ids=("abc", "def"))]
        old, core.adb = core.adb, lambda *a, **k: 'Broadcast completed: result=-1, data="id:abc"'
        core._ids.clear()
        self.addCleanup(lambda: (setattr(core, "adb", old), core._ids.clear()))
        self.assertEqual(core.find_devices()[0], ["fake", "air:def"])
        color = core.about("fake")["color"]
        self.phones = []                            # the cable is pulled out
        self.assertEqual(core.find_devices()[0], ["air:abc", "air:def"])
        self.assertEqual(core.about("air:abc")["color"], color)

    def test_the_app_decides_for_its_phone(self):
        app = self.Helper("air:abc", phone_ids=("abc",))
        core.helpers[:] = [app]
        old, core.adb = core.adb, lambda *a, **k: 'Broadcast completed: result=-1, data="id:abc"'
        core._ids.clear()
        core._colors.clear()
        self.addCleanup(lambda: (setattr(core, "adb", old), core._ids.clear()))
        look, app.look = app.look, lambda: ([], "phone_none")                   # it cannot be reached before it is paired
        self.assertEqual(core.find_devices(), (["fake"], "phone_ready"))        # the app is there, but not paired: curl
        app.names, app.look, color = {"abc": "A"}, look, core.about("fake")["color"]
        self.assertEqual(core.find_devices(), (["air:abc"], "phone_ready"))     # paired: only the app
        self.assertEqual(core.about("air:abc")["color"], color)
        app.look = lambda: ([], "phone_metered")
        self.assertEqual(core.find_devices(), ([], "phone_metered"))            # it refuses a hotspot, so curl must not go on
        app.look = lambda: 1 / 0
        self.assertEqual(core.find_devices(), ([], "phone_none"))

    def test_a_helper_only_gets_what_it_can_fetch(self):
        self.phones = []
        no = self.Helper("web:no", fits=lambda d, u, r: False)
        core.helpers[:] = [no]
        Site.slow = 0.03
        d = self.get(sha=SHA, wait=0)
        time.sleep(1.5)
        self.assertEqual(no.opened, [])
        d.thread.join(60)
        self.check(d)

    def test_a_helper_that_vanishes_or_hangs_costs_nothing(self):
        def silent(p):                              # connected, but nothing ever comes and kill() has no effect
            p.kill()
            class Hang(io.RawIOBase):
                def readable(self): return True
                def readinto(self, b): time.sleep(20); return 0
            class Fake:
                stdout = io.BufferedReader(Hang())
                poll, kill, wait = lambda s: None, lambda s: None, lambda s: 0
            return Fake()
        def half(p):                                # stops after a few bytes, with an error
            real = p.stdout
            class Half(io.RawIOBase):
                left = 60_000
                def readable(self): return True
                def readinto(self, b):
                    if self.left <= 0:
                        raise ValueError("gone")
                    n = real.readinto(memoryview(b)[:self.left])
                    self.left -= n
                    return n
            class Fake:
                stdout, poll, kill, wait = io.BufferedReader(Half()), p.poll, p.kill, p.wait
            return Fake()
        self.phones = []
        for trick, most in ((silent, 17), (half, 14)):
            with self.subTest(trick.__name__):
                core.helpers[:] = [self.Helper("web:bad", trick=trick)]
                Site.slow, began = 0.02, time.time()
                d = self.get(sha=SHA)
                self.check(d)
                self.assertLess(time.time() - began, most)
                os.remove(os.path.join(self.dir, "file.bin"))

    def test_cookies_never_reach_a_helper(self):
        helper = self.Helper("air:one")
        self.phones, core.helpers[:] = [], [helper]
        core.range_command = _real_range
        Site.slow = 0.02
        f = core.look_up(BASE + "/member", core.Visitor(**self.VISITOR))[1][0]
        d = core.Download([f], self.dir)
        d.start()
        d.thread.join(40)
        self.assertEqual(d.stage, "finished")
        self.assertTrue(helper.opened)
        self.assertNotIn("Cookie", str(helper.opened))

    def test_checksum_from_github(self):
        name, digest = "tool v1.zip", SHA
        class Api(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                ok = self.path == "/repos/o/r/releases/tags/v1"
                self.send_response(200 if ok else 404)
                self.end_headers()
                self.wfile.write(json.dumps({"assets": [{"name": name, "size": len(DATA), "digest": "sha256:" + digest}]}).encode())
        api = Quiet(("127.0.0.1", 0), Api)
        threading.Thread(target=api.serve_forever, daemon=True).start()
        old, core.GITHUB_API = core.GITHUB_API, f"http://127.0.0.1:{api.server_port}"
        self.addCleanup(lambda: (setattr(core, "GITHUB_API", old), api.shutdown(), api.server_close()))
        url = "https://github.com/o/r/releases/download/v1/tool%20v1.zip"
        self.assertEqual(core.github_digest(url, len(DATA)), SHA)
        self.assertIsNone(core.github_digest(url, 5))
        self.assertIsNone(core.github_digest(url.replace("v1/", "v2/"), len(DATA)))
        for digest, stage in ((SHA, "finished"), ("0" * 64, "error")):
            f = core.RemoteFile(url, "tool.zip", len(DATA), etag='"v1"')
            f.link = lambda bad=None: BASE + "/file.bin"
            d = core.Download([f], self.dir, "off")
            d.start()
            d.thread.join(30)
            self.assertEqual((d.stage, d.checked), (stage, int(stage == "finished")))

    def test_a_killed_program_loses_nothing(self):
        """The process is ended from outside in the middle, as by Task Manager. Finished pieces are not fetched again."""
        Site.slow = 0.02
        code = f"""if 1:
            import sys, time
            sys.path.insert(0, {ROOT!r})
            from app import core
            core.PIECE_MIN = core.PIECE_MAX = 256 * 1024
            core.SAVE_EVERY = 0.3
            real = core.range_command
            core.find_phones, core.wake = lambda: (["fake"], "x"), lambda s, asleep=False: None
            core.range_command = lambda d, *a: real("pc", *a)
            core.Download(core.look_up({BASE + "/file.bin"!r})[1], {self.dir!r}).start()
            time.sleep(60)"""
        p = subprocess.Popen([getattr(sys, "_base_executable", None) or sys.executable, "-c", code])   # not the starter of a venv
        state, saved = os.path.join(self.dir, "file.bin.part.json"), {}
        end = time.time() + 30
        while time.time() < end and not (len(saved.get("done", ())) >= 3 and len(saved.get("by", {})) == 2):
            time.sleep(0.1)
            try:
                with open(state, encoding="utf-8") as f:
                    saved = json.load(f)
            except (OSError, ValueError):
                pass
        p.kill()
        p.wait()
        time.sleep(0.5)
        with open(state, encoding="utf-8") as f:
            saved = json.load(f)
        piece, have = saved["piece"], dict(saved["have"])
        kept = sum(min(piece, len(DATA) - n * piece) for n in saved["done"]) + sum(have.values())
        self.assertGreater(len(saved["done"]), 2)
        self.assertLess(len(saved["done"]), 20)
        self.assertEqual(sum(saved["by"].values()), kept, "what each device brought must match the pieces")
        Site.slow, Site.asked = 0, []
        d = self.get()
        self.check(d)
        for lo, hi in Site.asked:
            for n in saved["done"] if hi > lo else ():
                self.assertFalse(lo < (n + 1) * piece and hi >= n * piece, f"piece {n} was fetched again")
        self.assertEqual(sum(d.useful.values()), len(DATA) - kept)
        by = d.snapshot()["by"]
        self.assertEqual(sum(by.values()), len(DATA))
        self.assertGreaterEqual(by["fake"], saved["by"]["fake"])


if __name__ == "__main__":
    unittest.main()
