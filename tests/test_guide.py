"""Checks what connects a browser: the folder of the extension, the question at the first start, and who has called.
Run: python tests/test_guide.py"""
import http.client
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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from app import bridge, core, guide, window

APP = os.path.dirname(os.path.abspath(guide.__file__))


def write(root, **files):
    for name, text in files.items():
        path = os.path.join(root, *name.replace("_dot_", ".").split("__"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


class GuideTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.source = os.path.join(self.dir, "program", "extension")
        write(self.source, manifest_dot_json='{"version": "1.0.0"}', background_dot_js="one", fonts__a_dot_woff2="letters")
        self.here = {"edge": "C:\\edge.exe", "chrome": "C:\\chrome.exe"}
        for p in (mock.patch.object(core, "HOME", os.path.join(self.dir, "home")), mock.patch.object(window, "EXTENSION", self.source),
                  mock.patch.object(window, "SETTINGS", os.path.join(self.dir, "home", "settings.json")),
                  mock.patch.object(window, "_optional", lambda name: None), mock.patch.object(guide, "icon", lambda program: "data:," + program),
                  mock.patch.object(guide, "_where", lambda b: self.here.get(b, "")), mock.patch.object(guide, "_usual", lambda: "chrome")):
            p.start()
            self.addCleanup(p.stop)

    def open(self, **settings):
        if settings:
            write(os.path.join(self.dir, "home"), settings_dot_json=json.dumps(settings))
        api = window.Api()
        self.addCleanup(api._list.close)
        return api

    def read(self, name):
        with open(os.path.join(guide.folder(), *name.split("/")), encoding="utf-8") as f:
            return f.read()

    # ---- the folder

    @unittest.skipUnless(core.WINDOWS, "Windows only")
    def test_the_icon_is_read_without_dotnet(self):
        """The tray icon loads .NET in another thread at the same moment: two at once ended the program at its first start."""
        code = "import sys; sys.path.insert(0, sys.argv[1]); from app import guide; before = 'clr' in sys.modules; " \
               "print(guide.icon(sys.executable)[:32], before or 'clr' not in sys.modules)"
        r = subprocess.run([sys.executable, "-c", code, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))], capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "data:image/png;base64,iVBORw0KGg True", r.stderr)

    def test_folder_is_laid_out_and_kept_up_to_date(self):
        self.assertEqual(guide.lay_out(self.source), guide.folder())
        self.assertEqual((self.read("background.js"), self.read("fonts/a.woff2")), ("one", "letters"))
        before = os.stat(os.path.join(guide.folder(), "fonts", "a.woff2")).st_mtime_ns
        write(self.source, manifest_dot_json='{"version": "1.1.0"}', background_dot_js="two")
        write(guide.folder(), old_dot_js="of the last version")
        order, replace = [], os.replace
        with mock.patch.object(guide.os, "replace", lambda a, b: (order.append(os.path.basename(b)), replace(a, b))):
            guide.lay_out(self.source)
        self.assertEqual(order, ["background.js", "manifest.json"])         # only what differs, the version last
        self.assertEqual(self.read("background.js"), "two")
        self.assertFalse(os.path.exists(os.path.join(guide.folder(), "old.js")))
        self.assertEqual(os.stat(os.path.join(guide.folder(), "fonts", "a.woff2")).st_mtime_ns, before)

    def test_start_updates_the_folder_only_if_it_is_used(self):
        self.open()
        self.assertFalse(os.path.exists(guide.folder()))
        guide.lay_out(self.source)
        write(self.source, background_dot_js="two")
        self.open()
        self.assertEqual(self.read("background.js"), "two")

    def test_folder_that_cannot_be_written(self):
        api = self.open()
        with mock.patch.object(guide.shutil, "copyfile", side_effect=OSError):
            self.assertEqual(api.guide_browsers()["path"], self.source)

    def test_real_extension_arrives_complete(self):
        real = os.path.join(os.path.dirname(APP), "extension")
        guide.lay_out(real)
        self.assertEqual(guide._files(real), guide._files(guide.folder()))

    # ---- the question at the start

    def test_new_user_is_asked_once(self):
        api = self.open()
        self.assertEqual(api.guide_first(), {"browsers": ["data:,C:\\chrome.exe", "data:,C:\\edge.exe"]})      # the usual one first
        api.guide_answered()
        self.assertIsNone(api.guide_first())
        self.assertIsNone(self.open().guide_first())

    def test_connected_user_is_not_asked(self):
        self.assertIsNone(self.open(language="zh", browser_seen="on", version_seen="1.2.0").guide_first())

    def test_nobody_is_asked_without_a_browser(self):
        self.here = {}
        api = self.open()
        self.assertIsNone(api.guide_first())
        g = api.guide_browsers()["browsers"]
        self.assertEqual([(b["id"], b["here"]) for b in g], [("edge", False), ("chrome", False)])     # the settings still lead to the steps
        self.assertFalse(api.guide_start("edge"))

    # ---- who has called

    def test_calls(self):
        api = self.open()
        with mock.patch.object(guide.webview, "create_window"), mock.patch.object(guide, "_corner", lambda: (0, 0)), \
                mock.patch.object(window, "_dress"):
            api.guide_open()
        self.assertIsNone(api.guide_done("edge"))
        api._from_browser("ping", {"browser": "edge"})
        self.assertEqual(api.guide_done("edge"), "edge")
        self.assertEqual(api.guide_done("chrome"), "edge")          # another one than the user had chosen: also fine
        self.assertEqual((api._settings["browsers"], api._settings["browser_seen"]), ("edge", "on"))
        time.sleep(0.02)
        api.guide_again()
        time.sleep(0.02)
        api._from_browser("ping", {"browser": "edge"})              # the one that was connected before says hello again
        self.assertIsNone(api.guide_done("chrome"))
        api._from_browser("ping", {"browser": "chrome"})
        self.assertEqual(api.guide_done("chrome"), "chrome")
        self.assertEqual(api._settings["browsers"], "edge,chrome")
        self.assertEqual([b["id"] for b in self.open().guide_browsers()["browsers"]], ["chrome", "edge"])

    def test_bridge_tells_the_browsers_apart(self):
        asked = []
        server = bridge.start(lambda action, data: asked.append(data["browser"]) or {}, ports=(0,))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        chrome = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
        for agent in (chrome, chrome + " Edg/160.0.0.0"):
            c = http.client.HTTPConnection("127.0.0.1", server.server_port)
            c.request("POST", "/ping", '{"browser": "nonsense"}', {"Origin": f"chrome-extension://{bridge.EXTENSION}", "User-Agent": agent})
            self.assertEqual(c.getresponse().status, 200)
            c.close()
        self.assertEqual(asked, ["chrome", "edge"])

    def test_browser_inherits_nothing_of_the_bootloader(self):
        with mock.patch.dict(os.environ, {"_PYI_ARCHIVE_FILE": "x", "_MEIPASS2": "x", "KEPT": "x"}), mock.patch.object(guide.subprocess, "Popen") as p:
            self.assertTrue(guide.start("browser"))
        self.assertIn("--new-window", p.call_args[0][0])
        self.assertEqual([k for k in p.call_args[1]["env"] if k.startswith(("_PYI", "_MEI", "KEPT"))], ["KEPT"])

    # ---- the store

    def test_edge_gets_the_extension_from_the_store_once_there_is_one(self):
        api = self.open()
        self.assertEqual([b["store"] for b in api.guide_browsers()["browsers"]], ["", ""])        # none yet: the folder, as ever
        page = "https://microsoftedge.microsoft.com/addons/detail/pindown/abc"
        with mock.patch.object(guide, "STORE", page), mock.patch.object(guide, "start", return_value=True) as start:
            self.assertEqual({b["id"]: b["store"] for b in api.guide_browsers()["browsers"]}, {"edge": page, "chrome": ""})
            self.assertTrue(api.guide_start("edge", True))
            self.assertEqual(start.call_args[0], (self.here["edge"], page))
            for browser, store in (("edge", False), ("chrome", True)):
                api.guide_start(browser, store)
                self.assertIsNone(start.call_args[0][1])

    def test_store_address_and_id_belong_together(self):
        if guide.STORE:
            self.assertTrue(bridge.STORE and guide.STORE.startswith("https://microsoftedge.microsoft.com/addons/detail/")
                            and guide.STORE.endswith(bridge.STORE))

    # ---- the pages

    def test_words_and_pictures(self):
        def read(*name):
            with open(os.path.join(APP, *name), encoding="utf-8") as f:
                return f.read()
        texts, code = json.loads(read("strings.json")), read("ui", "guide.html") + read("ui", "guide.js")
        keys = set(re.findall(r'data-text="(\w+)"', code)) | set(re.findall(r'\b(?:own|t)\("(\w+[^_])"', code)) | {f"guide_{n}" for n in (1, 2, 3, 4)} | \
            {"guide_1_text", "guide_2_text_edge", "guide_2_text_chrome", "guide_3_text_edge", "guide_3_text_chrome", "guide_4_text",
             "guide_1_opened", "guide_1_by_hand", "guide_mode_edge", "guide_mode_chrome", "guide_store", "guide_store_text",
             "guide_store_opened", "guide_store_open", "guide_store_get", "guide_by_folder", "guide_by_store", "guide_done_store"}
        self.assertGreater(len(keys), 20)
        for language in texts:
            self.assertEqual({k for k in keys if k not in texts[language]}, set(), language)
        for b in guide.BROWSERS:
            for n in (1, 2, 3):
                path = os.path.join(APP, "ui", "guide", f"{b}-{n}.webp")
                self.assertTrue(1000 < os.path.getsize(path) < 60_000, path)


if __name__ == "__main__":
    unittest.main()
