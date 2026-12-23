"""Checks what keeps the window stable: .NET at the start, its place on small and missing screens, taking downloads off the list and
back.  Run: python tests/test_window.py"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import test_core as T
import test_manager as M
from app import core, pages, window

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FULL_HD = (0, 0, 1920, 1040)


def read(*path):
    with open(os.path.join(ROOT, "app", *path), encoding="utf-8") as f:
        return f.read()


class StartTests(unittest.TestCase):
    @unittest.skipUnless(core.WINDOWS, "only Windows has .NET")
    def test_dotnet_is_ready_before_anybody_else_can_use_it(self):
        """"clr" can be imported before it is ready, and who uses it then ends the program. So `main` loads it before the threads."""
        order = []

        class Stop(Exception):
            pass

        def api():
            order.append("threads")
            raise Stop
        with mock.patch.object(window, "_already_open", lambda *a: False), mock.patch.object(window, "_say_running"), \
                mock.patch.object(core, "load_dotnet", lambda: order.append(".NET")), mock.patch.object(window, "Api", api):
            self.assertRaises(Stop, window.main)
        self.assertEqual(order, [".NET", "threads"])

    def test_nobody_loads_dotnet_alone(self):
        for name in os.listdir(os.path.join(ROOT, "app")):
            if name.endswith(".py") and name != "core.py":
                self.assertIsNone(re.search(r"^\s*(import clr|from clr\b)", read(name), re.M), name)

    @unittest.skipUnless(core.WINDOWS, "only Windows has .NET")
    def test_the_end_with_a_thread_that_still_uses_dotnet(self):
        """Python.NET must not be taken down under it."""
        code = """if 1:
            import sys, threading, time; sys.path.insert(0, sys.argv[1])
            from app import core, pages, window
            core.load_dotnet()
            import System
            def noisy():
                while True:
                    try: System.Int32.Parse("x")
                    except Exception: pass
            threading.Thread(target=noisy, daemon=True).start(); time.sleep(.3)
            window.main = lambda: 0
            print("fine"); window.run()"""
        r = subprocess.run([sys.executable, "-c", code, ROOT], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "fine"), r.stderr[-1500:])


class PlaceTests(unittest.TestCase):
    def fit(self, place="", screens=(FULL_HD,), scale=1.0):
        """In pixels, as pywebview will make them: (width, height, x, y, whole screen, least height)."""
        f = window._fit(place, list(screens), scale)
        at = [None if f.get(k) is None else int(f[k] * scale) for k in ("width", "height", "x", "y")]
        return (*at, f.get("maximized", False), round(f["min_size"][1] * scale))

    def test_the_first_time(self):
        self.assertEqual(self.fit(), (1000, 720, None, None, False, 560))

    def test_a_laptop_with_a_scaled_screen(self):
        # 1920 x 1080 at 150 %: 720 would reach below the taskbar
        self.assertEqual(self.fit(screens=[(0, 0, 1920, 1008)], scale=1.5), (1500, 1008, None, None, False, 840))
        # 1366 x 768 at 125 %: less than the least height
        self.assertEqual(self.fit(screens=[(0, 0, 1366, 708)], scale=1.25), (1250, 708, None, None, False, 700))
        self.assertEqual(self.fit(screens=[(0, 0, 1366, 696)], scale=1.5), (1366, 696, None, None, False, 696))

    def test_it_comes_back_where_it_was(self):
        self.assertEqual(self.fit("300,120,1100,800,0"), (1100, 800, 300, 120, False, 560))
        self.assertEqual(self.fit("300,120,1100,800,1")[4], True)
        for scale in (1, 1.25, 1.5, 1.75):       # not a pixel further at every start
            self.assertEqual(self.fit("301,123,1101,801,0", scale=scale)[:4], (1101, 801, 301, 123))
        left = (-1920, 0, 0, 1040)
        self.assertEqual(self.fit("-1501,33,1100,800,0", [FULL_HD, left])[:4], (1100, 800, -1501, 33))

    def test_its_screen_is_gone(self):
        self.assertEqual(self.fit("-1500,30,1100,800,0"), (1100, 800, None, None, False, 560))
        self.assertEqual(self.fit("300,-900,1100,800,0")[2:4], (None, None))
        self.assertEqual(self.fit("1880,100,1100,800,0")[2:4], (None, None), "only a corner would be seen")

    def test_the_screen_became_smaller(self):
        w, h, x, y, *_ = self.fit("900,300,1000,720,0", [(0, 0, 1366, 728)])
        self.assertEqual((w, h), (1000, 720))
        self.assertTrue(x >= -8 and x + w <= 1366 + 8 and y >= 0 and y + h <= 728 + 8, (x, y))
        w, h, *_ = self.fit("0,0,1900,1000,0", [(0, 0, 1366, 728)])
        self.assertTrue(w <= 1366 + 16 and h <= 728 + 8)

    def test_nonsense_is_not_followed(self):
        for place in ("a", "1,2,3", "1,2,3,4,5", "1.5,2,3,4,0"):
            self.assertEqual(self.fit(place), (1000, 720, None, None, False, 560))


class UndoTests(M.ManagerTests):
    """Only what is below; the others run in their own file."""

    def files(self):
        return [n for n in os.listdir(self.dir) if n.startswith("gone")]

    def test_back_after_undo_and_it_goes_on(self):
        T.Site.slow = M.SLOW
        id = self.add(name="gone.bin")
        self.moving(id)
        self.assertTrue(self.m.remove(id, 30))
        self.assertIsNone(self.m._task(id))
        time.sleep(0.5)
        self.assertTrue(self.files(), "the pieces must still be there")
        T.Site.slow = 0
        self.m.undo(id)
        t = self.until(id, "finished")
        self.same_data(t["paths"][0])
        self.assertEqual(self.m.removed, {})

    def test_what_was_paused_stays_paused_and_in_its_place(self):
        T.Site.slow = M.SLOW
        ids = [self.add(name=f"gone{i}.bin", category=c) for i, c in enumerate(("other",))]
        self.moving(ids[0])
        self.m.pause()
        self.until(ids[0], "paused")
        old = self.m._task(ids[0])["added"]
        self.m.tasks.insert(0, {**self.m._task(ids[0]), "id": "newer", "added": old + 5})
        self.m.tasks.append({**self.m._task(ids[0]), "id": "older", "added": old - 5})
        self.assertTrue(self.m.remove(ids[0], 30))
        self.m.undo(ids[0])
        self.assertEqual([t["id"] for t in self.m.tasks], ["newer", ids[0], "older"])
        self.assertEqual(self.m._task(ids[0])["status"], "paused")
        self.m.tasks = [t for t in self.m.tasks if t["id"] == ids[0]]

    def test_gone_when_nobody_wants_it_back(self):
        T.Site.slow = M.SLOW
        id = self.add(name="gone.bin")
        self.moving(id)
        self.assertTrue(self.m.remove(id, 1))
        end = time.time() + 20
        while self.files() and time.time() < end:
            time.sleep(0.1)
        self.assertEqual((self.files(), self.m.removed), ([], {}))
        self.m.undo(id)                         # too late: nothing happens
        self.assertEqual(self.m.tasks, [])

    def test_undo_at_the_last_moment(self):
        """The timer already runs and waits for its turn while the download is put back."""
        T.Site.slow = M.SLOW
        id = self.add(name="gone.bin")
        self.moving(id)
        self.m.pause(id)
        self.until(id, "paused")
        with self.m.lock:
            self.m.remove(id, 0.1)
            time.sleep(0.4)
            t, status, timer = self.m.removed[id]
            self.m.undo(id)
        time.sleep(0.5)
        self.assertIsNotNone(self.m._task(id))
        self.assertTrue(self.files())

    def test_the_same_link_again_goes_on(self):
        """Two downloads must not write the same file, and the second one would lose it when the first is really removed."""
        T.Site.slow = M.SLOW
        id = self.add()
        self.moving(id)
        self.m.remove(id, 2)
        T.Site.slow = 0
        self.assertEqual(self.add(), id)
        t = self.until(id, "finished")
        time.sleep(2.2)
        self.same_data(t["paths"][0])

    def test_closing_finishes_the_removal(self):
        T.Site.slow = M.SLOW
        id = self.add(name="gone.bin")
        self.moving(id)
        self.m.remove(id, 60)
        self.m.close()
        self.assertEqual(self.files(), [])

    def test_a_finished_one_comes_back_and_its_file_stays(self):
        id = self.add()
        t = self.until(id, "finished")
        self.assertTrue(self.m.remove(id, 0.5))
        self.m.undo(id)
        self.assertEqual(self.m._task(id)["status"], "finished")
        self.assertTrue(self.m.remove(id, 0.2))
        self.assertNotEqual(self.add(), id, "downloaded again, not put back")
        time.sleep(0.6)
        self.assertEqual(self.m.removed, {})
        self.assertTrue(os.path.exists(t["paths"][0]))

    def test_many_at_once_return_to_their_places(self):
        self.settings["at_once"] = "0"
        ids = [self.add(f"/file.bin?{i}") for i in range(6)]
        self.m.move(ids[4], ids[1])
        before = [t["id"] for t in self.m.tasks]
        self.assertTrue(self.m.remove([ids[1], ids[4]], 30))
        self.assertTrue(self.m.remove([ids[2], ids[5]], 30))
        self.assertEqual([t["id"] for t in reversed(self.m.tasks)], [ids[0], ids[3]])
        self.m.undo([ids[5], ids[1], ids[2], ids[4]])
        self.assertEqual([t["id"] for t in self.m.tasks], before)
        self.assertFalse(self.m.remove(["nobody"], 30))


for _name in [n for n in dir(M.ManagerTests) if n.startswith("test_")]:
    if _name not in vars(UndoTests):
        setattr(UndoTests, _name, None)


class TidyTests(unittest.TestCase):
    def test_only_the_folder_of_the_browser(self):
        mine, other = tempfile.mkdtemp(), tempfile.mkdtemp()
        inside = tempfile.mkdtemp(dir=other)
        try:
            for folder in (mine, inside):
                os.makedirs(os.path.join(folder, "EBWebView", "Default"))
            for folder in (mine, inside, other, "", tempfile.gettempdir(), os.path.join(other, "gone")):
                self.assertTrue(pages.tidy(folder))
            self.assertEqual([os.path.exists(f) for f in (mine, inside, other)], [False, True, True])
        finally:
            shutil.rmtree(other)


class LookTests(unittest.TestCase):
    def test_both_looks_have_every_colour(self):
        css = read("ui", "style.css")
        light, dark = (dict(re.findall(r"(--[\w]+):\s*([^;]+);", css[css.index(a):css.index("\n}", css.index(a))]))
                       for a in (":root {", ':root[data-look="dark"] {'))
        self.assertEqual(set(light) - set(dark), {"--ease"})
        self.assertEqual(set(dark) - set(light), set())
        for number, colors in window.LOOKS.items():         # the title bar and the page are one surface
            page = (dark if number else light)["--bg"].lstrip("#")
            page = "".join(c * 2 for c in page) if len(page) == 3 else page
            self.assertEqual(colors[0].lower(), "#" + page)

    def test_no_white_that_stays_white(self):
        for name in ("style.css", "guide.css", "devices.css"):
            for line in read("ui", name).splitlines():
                if not re.search(r"--\w+:|#qr|-qr|switch|::before|data:image", line):
                    self.assertIsNone(re.search(r"background(-color)?:\s*#(fff|f\wf\wf\w)\b", line), line[:120])

    def test_words(self):
        texts = json.loads(read("strings.json"))
        for language in ("en", "zh"):
            for key in ("look", "look_system", "look_light", "look_dark", "zoom", "undo", "removed", "removed_many", "remove_unfinished",
                        "startup_told", "turn_off"):
                self.assertTrue(texts[language].get(key), key)


if __name__ == "__main__":
    unittest.main()
