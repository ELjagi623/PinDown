"""How tests/browser.py ends its browser: it asks it to close, so that the profile is saved, and kills it only if it does
not. No browser is started here: a small program of Python stands for it.
Run: python tests/test_browser.py"""
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import browser

# Listens like the debugging port; told to close, it "saves" (says so) and ends. With "deaf" it takes no notice.
STANDIN = """
import json, socket, sys, time
s = socket.create_server(("127.0.0.1", 0))
print(s.getsockname()[1], flush=True)
c = s.accept()[0]
got = b""
while b"\\r\\n\\r\\n" not in got:
    got += c.recv(4096)
c.sendall(b"HTTP/1.1 101 Switching Protocols\\r\\n\\r\\n")
frame = c.recv(4096)
words = json.loads(bytes(b ^ frame[2 + i % 4] for i, b in enumerate(frame[6:])))
if sys.argv[1] == "deaf":
    c.close()
    time.sleep(60)
print(got.split()[1].decode(), words["method"], flush=True)
"""


class CloseTests(unittest.TestCase):
    def standin(self, how="good"):
        p = subprocess.Popen([sys.executable, "-c", STANDIN, how], stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        b = object.__new__(browser.Browser)
        b.process, b.port, b.path, b.turn = p, int(p.stdout.readline()), "/devtools/browser/x", io.BytesIO()
        return b

    def test_it_is_asked_to_close(self):
        b = self.standin()
        with mock.patch.object(b.process, "kill") as kill:
            b.close()
        kill.assert_not_called()
        self.assertEqual((b.process.returncode, b.process.stdout.read().split()), (0, ["/devtools/browser/x", "Browser.close"]))
        self.assertTrue(b.turn.closed)

    def test_one_that_does_not_is_killed(self):
        b = self.standin("deaf")
        wait = b.process.wait
        with mock.patch.object(b.process, "wait", lambda timeout=None: wait(timeout and 0.5)):      # not the 15 seconds
            b.close()
        self.assertNotEqual(b.process.poll(), None)
        self.assertNotEqual(b.process.returncode, 0)

    def test_one_that_never_opened_its_port_is_killed_at_once(self):
        b = self.standin()
        b.path = ""
        b.close()
        self.assertNotEqual(b.process.returncode, 0)


if __name__ == "__main__":
    unittest.main()
