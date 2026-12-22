"""New versions: a make-believe release on this computer."""
import hashlib
import http.server
import json
import os
import re
import socketserver
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from app import core, update  # noqa: E402

SETUP = os.urandom(3_000_000)


class Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    feed, data, asked = {}, SETUP, []

    def log_message(self, *a):
        pass

    def do_GET(self):
        Site.asked.append(self.path)
        body = json.dumps(Site.feed).encode() if self.path.endswith("update.json") else Site.data
        if Site.feed is None:
            body, code = b"", 404
        else:
            code = 200
        m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
        self.send_response(206 if m and code == 200 else code)
        if m and code == 200:
            lo, hi = int(m[1]), min(int(m[2] or len(body)), len(body) - 1)
            self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(body)}")
            body = body[lo:hi + 1]
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 64                     # a Mac turns away connections that do not fit in the queue
    daemon_threads = True

    def server_bind(self):                      # the usual one asks the network for this computer's name, which takes long on a Mac
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, *a):         # curl hangs up as soon as it has enough
        pass


class UpdateTests(unittest.TestCase):
    def setUp(self):
        server = Server(("127.0.0.1", 0), Site)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for target, name, value in ((core, "HOME", folder.name), (update, "FEED", base + "/update.json"),
                                    (update, "FILES", base + "/v{version}/{name}"), (update, "place", lambda: folder.name)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        Site.feed, Site.data, Site.asked = self.release("99.0.1"), SETUP, []
        self.said = []
        self.u = update.Updater(self.said.append)

    def release(self, version):
        return {"version": version, "setup": {"name": f"PinDown-{version}-setup.exe", "size": len(SETUP),
                                              "sha256": hashlib.sha256(SETUP).hexdigest()}}

    def test_numbers(self):
        self.assertEqual(update.number("1.10.2"), (1, 10, 2))
        for bad in ("1.2", "1.2.x", "", None, "1.2.3-beta", 5, "../1.2.3"):
            self.assertIsNone(update.number(bad))
        self.assertGreater(update.number("1.10.0"), update.number("1.9.9"))
        self.assertEqual(update.code("1.2.3"), 10203)

    def test_a_new_version_is_found_downloaded_and_remembered(self):
        self.u.check()
        self.assertEqual((self.u.state, self.u.version), ("available", "99.0.1"))
        self.u.download()
        self.assertEqual(self.said, ["available", "loading", "ready"])
        with open(self.u.path, "rb") as f:
            self.assertEqual(f.read(), SETUP)
        again = update.Updater()                # started anew: nothing is downloaded twice
        Site.asked = []
        again.check()
        self.assertEqual((again.state, Site.asked), ("ready", ["/update.json"]))
        Site.feed = self.release(update.__version__)            # it was installed: tidy up
        last = update.Updater()
        last.check()
        self.assertEqual((last.state, os.path.exists(last.folder)), ("latest", False))

    def test_old_and_equal_versions_are_no_news(self):
        for v in (update.__version__, "0.9.9"):
            Site.feed = self.release(v)
            self.u.check()
            self.assertEqual(self.u.state, "latest")

    def test_trouble_is_no_news_either(self):
        good = self.release("99.0.1")
        for bad in (None, [], {}, {"version": "99.0.1"}, {**good, "version": "99"}, {**good, "setup": {**good["setup"], "name": "..\\x.exe"}},
                    {**good, "setup": {**good["setup"], "name": "a/../b.exe"}}, {**good, "setup": {**good["setup"], "sha256": "00"}}):
            Site.feed = bad
            self.u.check()
            self.assertEqual(self.u.state, "offline", bad)

    def test_a_damaged_or_false_file_is_never_installed(self):
        self.u.check()
        Site.data = bytes(len(SETUP))
        self.u.download()
        self.assertEqual(self.u.state, "failed")
        with mock.patch("subprocess.Popen") as run:
            self.assertFalse(self.u.install())
        run.assert_not_called()
        Site.data = SETUP
        self.u.check()
        self.u.download()
        self.assertEqual(self.u.state, "ready")
        with open(self.u.path, "r+b") as f:         # changed on the disk after the download
            f.write(b"evil")
        with mock.patch("subprocess.Popen") as run:
            self.assertFalse(self.u.install())
        run.assert_not_called()

    def test_installer_is_told_what_to_replace(self):
        self.u.check()
        self.u.download()
        with mock.patch("subprocess.Popen") as run, mock.patch.dict(os.environ, {"_PYI_ARCHIVE_FILE": "x"}):
            self.assertTrue(self.u.install("zh"))
        args, env = run.call_args[0][0], run.call_args[1]["env"]
        self.assertEqual(args[0], self.u.path)
        self.assertTrue({"/UPDATE=1", "/LANG=zh", "/PORTABLE=1", f"/DIR={core.HOME}"} <= set(args))
        self.assertNotIn("_PYI_ARCHIVE_FILE", env)
        open(os.path.join(core.HOME, "unins000.exe"), "w").close()
        with mock.patch("subprocess.Popen") as run:
            self.u.install()
        self.assertNotIn("/PORTABLE=1", run.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
