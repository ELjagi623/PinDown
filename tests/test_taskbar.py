"""Checks the progress on the icon of PinDown: what is shown when, and that Windows takes it.  Run: python tests/test_taskbar.py"""
import ctypes
import unittest

import test_core as T
from app import core, taskbar
from app.taskbar import BUSY, FAILED, NONE, NORMAL, PAUSED


def run(done, size):
    return {"done": done, "size": size}


class ShapeTests(unittest.TestCase):
    def setUp(self):
        self.s = taskbar.Shape()

    def look(self, running=(), moving=False, rest=None, seen=False):
        return self.s.look(list(running), moving or bool(running), rest or {}, seen)

    def test_progress_weighted_by_size(self):
        self.assertEqual(self.look([run(10, 100), run(890, 900)]), (NORMAL, 900))
        self.assertEqual(self.look([run(10, 100), run(5, 0)]), (BUSY, 0))       # one size is unknown
        self.assertEqual(self.look(moving=True), (BUSY, 0))                     # between two files: as before
        self.assertEqual(self.look(), (NONE, 0))

    def test_paused(self):
        self.look([run(1, 2)])
        self.assertEqual(self.look(rest={"a": ("paused", 1, 4)}), (PAUSED, 250))
        self.assertEqual(self.look(rest={"a": ("paused", 0, 0)}), (PAUSED, taskbar.SLIVER))
        self.assertEqual(self.look([run(1, 2)], rest={"a": ("paused", 1, 4)}), (NORMAL, 500))

    def test_failed_until_it_was_seen(self):
        self.look()
        rest = {"a": ("error", 0, 4), "b": ("paused", 1, 2)}
        self.assertEqual(self.look(rest=rest), (FAILED, 1000))
        self.assertEqual(self.look(rest=rest, seen=True), (PAUSED, 500))
        self.assertEqual(self.look(rest=rest), (PAUSED, 500))
        self.look(rest={})                          # taken up again, and it fails once more
        self.assertEqual(self.look(rest=rest), (FAILED, 1000))

    def test_what_was_there_at_the_start_says_nothing(self):
        rest = {"a": ("error", 0, 4), "b": ("paused", 1, 2)}
        self.assertEqual(self.look(rest=rest), (NONE, 0))

    def test_the_badge_on_a_mac(self):
        self.assertEqual([taskbar.badge(s) for s in ((NONE, 0), (NORMAL, 457), (BUSY, 0), (PAUSED, 30), (FAILED, 1000))], ["", "45%", "…", "‖", "!"])


@unittest.skipUnless(core.WINDOWS, "the taskbar is Windows'")
class ButtonTests(unittest.TestCase):
    def setUp(self):
        u = self.u = ctypes.windll.user32
        u.CreateWindowExW.restype = ctypes.c_void_p
        # a tool window that is never shown: nothing appears, not on the taskbar either
        self.hwnd = u.CreateWindowExW(0x80 | 0x08000000, "STATIC", "test", 0x80000000, -12000, 0, 100, 100, None, None, None, None)
        self.b = taskbar.Button(lambda: self.hwnd)

    def tearDown(self):
        self.u.DestroyWindow(ctypes.c_void_p(self.hwnd))

    def test_windows_takes_every_state(self):
        self.b.show((NONE, 0))
        self.assertIsNone(self.b.list)              # nothing to do, nothing is made
        for shape, calls in (((NORMAL, 300), 2), ((PAUSED, 300), 2), ((FAILED, 1000), 2), ((BUSY, 0), 1), ((NONE, 0), 1)):
            self.b.show(shape)
            self.assertEqual((self.b.sent, self.b.results), (shape, [0] * calls))

    def test_only_what_changes_is_said_except_to_a_new_button(self):
        self.b.show((NORMAL, 1))
        self.b.until, self.b.results = 0, []
        self.b.show((NORMAL, 1))
        self.assertEqual(self.b.results, [])
        self.b.again()
        self.b.show((NORMAL, 1))
        self.assertEqual(self.b.results, [0, 0])
        self.b.until, self.b.there, old = 0, (False, 12345), self.b.list        # the Explorer has started again
        self.b.show((NORMAL, 1))
        self.assertIsNot(self.b.list, old)
        self.assertEqual(self.b.results, [0, 0])

    def test_nothing_comes_out(self):
        def gone():
            raise RuntimeError("the window is gone")
        taskbar.Button(gone).show((NORMAL, 1))


if __name__ == "__main__":
    unittest.main()
