"""The copy of the extension from the Edge store: the package that is sent there, the addresses the program answers, and
one download although both copies ask about it.
Run: python tests/test_store.py"""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from app import bridge, core

STORE = "a" * 32


class PackageTests(unittest.TestCase):
    @unittest.skipUnless(core.WINDOWS, "package.ps1 runs on Windows")
    def test_the_package_for_the_store(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(ROOT, "package.ps1"),
                            "-Extension", "-Out", out], capture_output=True, text=True, errors="replace", timeout=120, creationflags=core.NO_WINDOW)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        source = os.path.join(ROOT, "extension")
        with open(os.path.join(source, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        path = r.stdout.strip().splitlines()[-1]
        self.assertEqual(os.path.basename(path), f"PinDown-{manifest['version']}-edge.zip")
        with zipfile.ZipFile(path) as z:
            names = {os.path.relpath(os.path.join(at, f), source).replace(os.sep, "/") for at, _, files in os.walk(source) for f in files}
            self.assertEqual(sorted(z.namelist()), sorted(names))                       # all of it, the manifest at the top
            packed = json.loads(z.read("manifest.json").decode("utf-8"))               # no mark before it
            del manifest["key"]
            self.assertEqual(packed, manifest)                                          # only the key is gone
            for name in names - {"manifest.json"}:
                with open(os.path.join(source, name), "rb") as f:
                    self.assertEqual(z.read(name), f.read(), name)
            for language in ("en", "zh_CN"):
                texts = json.loads(z.read(f"_locales/{language}/messages.json").decode("utf-8"))
                self.assertTrue(0 < len(texts["description"]["message"]) <= 132, language)

    def test_the_locales_say_the_same_things(self):
        keys = []
        for language in ("en", "zh_CN"):
            with open(os.path.join(ROOT, "extension", "_locales", language, "messages.json"), encoding="utf-8") as f:
                keys.append(set(json.load(f)))
        self.assertEqual(*keys)


class BridgeTests(unittest.TestCase):
    def serve(self, answer):
        server = bridge.start(answer, ports=(0,))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def ask(self, id, action="download", data={"url": "https://example.com/a.zip"}, agent="Edg/150"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request("POST", "/" + action, json.dumps(data), {"Origin": f"chrome-extension://{id}", "User-Agent": agent})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, json.loads(body) if body else None

    def test_the_store_copy_is_answered_only_once_its_id_is_known(self):
        self.serve(lambda action, data: {"app": "PinDown"})
        self.assertEqual(self.ask(STORE, "ping", {})[0], 403)
        self.assertEqual(self.ask("", "ping", {})[0], 403)                      # the empty place for the ID admits nobody
        self.assertEqual(self.ask(bridge.EXTENSION, "ping", {}), (200, {"app": "PinDown", "store": ""}))
        with mock.patch.object(bridge, "STORE", STORE):
            for id in (bridge.EXTENSION, STORE):
                self.assertEqual(self.ask(id, "ping", {}), (200, {"app": "PinDown", "store": STORE}))
            self.assertEqual(self.ask("b" * 32, "ping", {})[0], 403)

    def test_both_copies_ask_about_one_download(self):
        taken, go = [], threading.Event()

        def answer(action, data):
            taken.append((action, data["browser"], data["url"]))
            go.wait(10)                                             # PinDown may still be asking the user
            return {"take": True, "number": len(taken)}
        self.serve(answer)
        with mock.patch.object(bridge, "STORE", STORE):
            got = []
            threads = [threading.Thread(target=lambda id=id: got.append(self.ask(id))) for id in (bridge.EXTENSION, STORE)]
            for t in threads:
                t.start()
            time.sleep(0.5)                                         # both are there
            go.set()
            for t in threads:
                t.join(20)
            self.assertEqual(got, [(200, {"take": True, "number": 1})] * 2)
            self.assertEqual(len(taken), 1)
            self.assertEqual(self.ask(STORE)[1]["number"], 2)       # both have had their answer: asked again, it is wanted again
            other = {"url": "https://example.com/c.zip"}            # one after the other counts as well
            self.assertEqual([self.ask(id, data=other)[1]["number"] for id in (bridge.EXTENSION, STORE)], [3, 3])
            self.assertEqual(len(taken), 3)

    def test_what_is_not_the_same_download_is_not_held_back(self):
        taken = []
        self.serve(lambda action, data: taken.append(data.get("url")) or {"take": True})
        with mock.patch.object(bridge, "STORE", STORE):
            self.ask(bridge.EXTENSION)
            self.ask(bridge.EXTENSION)                              # the same copy again: the user wants it again
            self.ask(STORE, data={"url": "https://example.com/b.zip"})
            self.ask(STORE, agent="Chrome/150")                     # another browser
            self.assertEqual(len(taken), 4)
            self.ask(bridge.EXTENSION, "batch", {"items": []})      # only single downloads are compared
            self.ask(STORE, "batch", {"items": []})
            self.assertEqual(len(taken), 6)
            with mock.patch.object(bridge, "TWICE", 0):
                time.sleep(0.05)
                self.ask(STORE)                                     # long after: a new one
            self.assertEqual(len(taken), 7)

    def test_a_download_that_fails_fails_for_both(self):
        asked = []

        def answer(action, data):
            asked.append(1)
            raise ValueError("no")
        self.serve(answer)
        with mock.patch.object(bridge, "STORE", STORE):
            for id in (bridge.EXTENSION, STORE):
                self.assertEqual(self.ask(id), (500, {"take": False}))     # the browser downloads it
        self.assertEqual(len(asked), 1)


if __name__ == "__main__":
    unittest.main()
