"""What the scripts of the extension decide, run by Node (extension_stand.js) against the real bridge with a stand-in for
PinDown, at ports of the test. No browser: how the browser and the pages behave is for test_extension.py.
Run: python tests/test_extension_logic.py"""
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from app import bridge, core


def free(n=3):
    """Ports nobody has, for one test: tests/all.py runs them at the same time."""
    held = [socket.socket() for _ in range(n)]
    for s in held:
        s.bind(("127.0.0.1", 0))
    ports = tuple(s.getsockname()[1] for s in held)
    for s in held:
        s.close()
    return ports

STORE = "a" * 32


@unittest.skipUnless(shutil.which("node"), "Node is not installed")
class ExtensionLogicTests(unittest.TestCase):
    def setUp(self):
        self.asked, self.servers, self.ports, self.language = [], [], free(), "en"
        self.addCleanup(setattr, bridge, "STORE", bridge.STORE)
        bridge.STORE = ""

    def tearDown(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()

    def pindown(self):
        def answer(action, data):
            if action != "ping":
                self.asked.append((action, data))
            return {"app": "PinDown", "extension": "9.9.9", "language": self.language, "helpers": "auto", "note": "", "running": [], "devices": [], "take": True}
        server = bridge.start(answer, ports=self.ports)
        self.assertIsNotNone(server, "the ports of the test are in use")
        self.servers.append(server)

    def case(self, name, start=None, store=None):
        p = subprocess.Popen(["node", os.path.join(HERE, "extension_stand.js"), name, ",".join(map(str, self.ports)), STORE], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", creationflags=core.NO_WINDOW)
        late = threading.Timer(60, p.kill)
        late.start()
        self.addCleanup(late.cancel)
        said = ""
        for line in p.stdout:
            said = line.strip()
            if said.startswith("@"):
                {"@start": start, "@store": store}[said]()
                p.stdin.write("done\n")
                p.stdin.flush()
        errors = p.stderr.read()
        p.wait()
        for f in (p.stdin, p.stdout, p.stderr):
            f.close()
        self.assertEqual(p.returncode, 0, errors[-3000:])
        return json.loads(said)

    def test_the_popup_starts_pindown_and_connects_by_itself(self):
        self.assertLess(self.case("start", start=self.pindown)["seconds"], 8)

    def test_the_words_follow_pindown_unless_another_language_is_chosen(self):
        self.language = "zh"
        self.case("language", start=self.pindown)

    def test_a_start_that_is_not_possible_is_said(self):
        self.case("failed")

    def test_what_was_asked_for_while_closed_is_offered(self):
        self.assertEqual(self.case("waiting", start=self.pindown), {"name": "notes one.zip"})
        self.assertEqual([(a, d["url"], d["chosen"]) for a, d in self.asked], [("download", "https://example.com/notes%20one.zip", True)])

    def test_nothing_of_a_private_window_is_kept(self):
        self.case("private")

    def test_what_comes_from_a_private_window_says_so(self):
        self.pindown()
        self.case("marked")
        by_hand = ["download", "links", "links", "grab", "download", "download", "batch", "download"]
        private, ordinary = self.asked[:len(by_hand)], self.asked[len(by_hand):]
        self.assertEqual([a for a, d in private], by_hand)
        self.assertEqual([d.get("private") for a, d in private], [True] * len(by_hand))
        self.assertEqual([a for a, d in ordinary], by_hand + ["download"])     # the browser's own download: not from a private one
        self.assertEqual([d for a, d in ordinary if "private" in d], [])

    def test_the_copy_from_the_store_takes_over_from_the_folders(self):
        self.pindown()
        self.case("copies", store=lambda: setattr(bridge, "STORE", STORE))
        self.assertEqual([(a, d["url"]) for a, d in self.asked],            # each download once
                         [("download", "https://example.com/file.zip"), ("download", "https://example.com/second.zip")])


if __name__ == "__main__":
    unittest.main()
