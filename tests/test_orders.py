"""Checks orders from the command line, what the window accepts as settings, and the list of files for the clipboard.
Run: python tests/test_orders.py"""
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from app import core, extra, orders  # noqa: E402


class OrderTests(unittest.TestCase):
    def setUp(self):
        self.home, self.dir = core.HOME, tempfile.TemporaryDirectory()
        core.HOME = self.dir.name

    def tearDown(self):
        core.HOME = self.home
        self.dir.cleanup()

    def test_what_is_meant_for_the_window(self):
        for words, console, said in ((["/d", "x"], True, True), (["/S"], True, True), (["https://a.org/x"], True, False), (["https://a.org/x"], None, True),
                                     (["x", "-o", "y"], True, False), (["--help"], None, False), ([], None, False), (["/tmp/x.torrent"], True, False)):
            self.assertEqual(orders.meant(words, console), said, words)

    def test_reading(self):
        folder = os.path.join(self.dir.name, "a b")
        self.assertEqual(orders.read(["/d", "https://a.org/x?a=1&b=2", "/p", folder, "/f", "y.zip", "/n", "/Q", "/h"]),
                         {"link": "https://a.org/x?a=1&b=2", "folder": folder, "name": "y.zip", "quiet": True, "quit": True})
        self.assertEqual(orders.read(["https://a.org/x"]), {"link": "https://a.org/x"})
        self.assertEqual(orders.read(["/s"]), {"start": True})
        self.assertEqual(orders.read(["x.torrent"]), {"link": os.path.abspath("x.torrent")})
        for bad in (["/d"], ["/h"], ["-x"]):
            self.assertIsNone(orders.read(bad))

    def test_each_is_given_once_and_not_for_ever(self):
        orders.send({"link": "a"})
        orders.send({"link": "b"})
        self.assertEqual([o["link"] for o in orders.take()], ["a", "b"])
        self.assertEqual(orders.take(), [])
        orders.send({"link": "old"})
        for n in os.listdir(os.path.join(self.dir.name, "orders")):
            os.utime(os.path.join(self.dir.name, "orders", n), (time.time() - 9999,) * 2)
        self.assertEqual(orders.take(), [])
        with open(os.path.join(self.dir.name, "orders", "1.json"), "w") as f:
            f.write("nonsense")
        self.assertEqual(orders.take(), [])


class LeaveTests(unittest.TestCase):
    def left(self, away, busy=False, obeying=0):
        class Window(extra.Extra):
            _leave_after, _leaving, _away, _obeying = True, False, away, obeying
            gone = False

            def _busy(self):
                return busy

            def quit(self):
                self.gone = True
        w = Window.__new__(Window)
        w._leave_when_done()
        time.sleep(0.1)
        return w.gone, w._leave_after

    def test_q_ends_it_only_in_the_background_and_when_all_is_done(self):
        self.assertEqual(self.left(True), (True, False))
        self.assertEqual(self.left(False), (False, False))
        self.assertEqual(self.left(True, busy=True), (False, True))
        self.assertEqual(self.left(True, obeying=1), (False, True))


class StartTests(unittest.TestCase):
    def test_each_part_can_be_the_first(self):
        """The command line, the window and the tests begin with different ones."""
        for name in ("book", "cli", "core", "extra", "grab", "kinds", "lists", "manager", "orders", "peek", "queues", "stream"):
            r = subprocess.run([sys.executable, "-c", f"import app.{name}"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ""), name)


class SettingTests(unittest.TestCase):
    def test_only_what_is_allowed(self):
        for key, value, said in (("allowance", "0", True), ("allowance", "400/5", True), ("allowance", "0/5", False), ("allowance", "1e9/5", False),
                                 ("connections", "32", True), ("connections", "33", False), ("limit", "2.5", True), ("limit", "-1", False),
                                 ("again", "keep", False), ("scan", "own", True), ("anything", "x", True)):
            self.assertEqual(extra.good(key, value), said, (key, value))
        for key in extra.GOOD:
            self.assertTrue(extra.good(key, {**extra.NEW, "limit": "0"}[key]), key)

    def test_files_for_the_clipboard(self):
        data = extra._drop_list(["C:\\a.zip", "D:\\课件\\b.pdf"])
        head = struct.unpack("<5I", data[:20])
        self.assertEqual((head[0], head[4]), (20, 1))
        self.assertEqual(data[20:].decode("utf-16-le"), "C:\\a.zip\0D:\\课件\\b.pdf\0\0")


class WordTests(unittest.TestCase):
    def test_every_word_of_the_new_sheets_is_there(self):
        with open(os.path.join(ROOT, "app", "strings.json"), encoding="utf-8") as f:
            words = json.load(f)
        self.assertEqual(set(words["en"]), set(words["zh"]))
        used = set()
        for name in ("more.js", "app.js", "index.html"):
            with open(os.path.join(ROOT, "app", "ui", name), encoding="utf-8") as f:
                text = f.read()
            used |= set(re.findall(r'\bt\(\s*"(\w+)"', text)) | set(re.findall(r'data-(?:text|label|hint)="(\w+)"', text))
            if name == "more.js":
                used |= set(re.findall(r'\["\w+", "(?:text|switch|select|days|folder|program|password)", "(\w+)"', text))
                used |= set(re.findall(r', "(\w+_note)"\]', text)) | set(re.findall(r'(?:title|add|empty): "(\w+)"', text))
        self.assertEqual({k for k in used if k not in words["en"]}, set())


if __name__ == "__main__":
    unittest.main()
