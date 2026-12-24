"""How Steam is told about the gate, and what PinDown makes of its logs. Steam is only imitated: nothing here looks for the real one
or tells it anything.
Run: python tests/test_steam.py"""
import http.client
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import test_gate as T
from app import core, gate as G, manager, steam as S

APP = "2347770"


class Standin:
    """A Steam that behaves like the real one of December 2026, as far as is known: see the logs quoted in it."""

    def __init__(self, folder, version="1797911173"):
        self.folder, self.exe, self.version = folder, os.path.join(folder, "steam.exe"), version
        self.installed, self.knows, self.answers = True, True, True
        self.process, self.value, self.cache, self.said, self.told_dead = None, "", "", [], 0
        os.makedirs(os.path.join(folder, "logs"), exist_ok=True)
        os.makedirs(os.path.join(folder, "steamapps"), exist_ok=True)

    # what steam.Client has
    def find(self):
        return self.installed

    def alive(self):
        return self.process

    def say(self, value):
        self.said.append(value)
        if not self.process:
            self.told_dead += 1             # the real one would start now
            return
        if not self.answers:
            return
        self.log("console", f'ExecCommandLine: ""{self.exe}" -silent "+{S.NAME} {value} ""')
        if self.knows:
            self.value = value + " " if value else ""
            self.log("console", f'"{S.NAME}" = "{self.value}"')
        else:
            self.log("console", f'>>> command not found: {S.NAME}')

    # what the user does
    def log(self, name, line, ago=0):
        with open(os.path.join(self.folder, "logs", name + "_log.txt"), "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ", time.localtime(time.time() - ago)) + line + "\n")

    def start(self, ready=True):
        self.process, self.value, self.cache = (len(self.said) * 4 + 1000 + int(time.time() * 10) % 9999, time.time()), "", ""
        for name in ("console", "content"):
            self.log(name, f"Client version: {self.version}")
        if ready:
            self.log("console", "System startup time: 1.39 seconds")

    def end(self):
        self.process = None

    def download(self, done=0, size=48 * T.CHUNK, fresh=True):
        """`fresh`: with a new list of servers; otherwise the one from before is used."""
        self.log("content", f"AppID {APP} update started : download {done}/{size}, store 0/0, reuse 0/0, delta 0/0, stage 0/68049944727 ")
        self.log("content", f"AppID {APP} App update changed : Running Update,Downloading,Staging,")
        if fresh and self.value:
            self.cache = self.value
            self.log("content", f"Enabling local content cache at '{self.value}' as directed {S.NAME}")
            self.log("content", f"Adding cache type 'SLS' on host '{self.value}'")

    def finish(self):
        self.log("content", f"AppID {APP} App update changed : None")


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.client, self.mode, self.told, self.kept = Standin(self.dir), "auto", [], []
        for p in (mock.patch.object(S, "PORTS", (0,)), mock.patch.object(core, "find_devices", lambda want=False: ([], "phone_none")),
                  mock.patch.object(core, "tell"), mock.patch.object(core, "wake")):
            p.start()
            self.addCleanup(p.stop)
        self.s = self.make()

    def make(self, **k):
        s = S.Steam(lambda: self.mode, tell=lambda *a: self.told.append(a), remember=self.kept.append, client=self.client, **k)
        self.addCleanup(s.close)
        return s

    def step(self, n=1, s=None):
        """As if some time had passed in between."""
        s = s or self.s
        for _ in range(n):
            s.asked = -9e9
            s.step()
        return s.note

    def later(self, seconds):
        self.s.said -= seconds


class TellingTests(Case):
    def test_off_means_nothing_at_all(self):
        self.client.start()
        for self.mode in ("", "off"):
            self.assertEqual(self.step(3), {"": "", "off": "steam_off"}[self.mode])
        self.assertEqual((self.client.said, self.s.gate), ([], None))

    def test_told_once_and_taken_back(self):
        self.client.start()
        self.step()
        self.assertEqual(self.step(5), "steam_ready")
        address = f"127.0.0.1:{self.s.gate.port}"
        self.assertEqual(self.client.said, [address])
        self.mode = ""
        self.assertEqual(self.step(3), "")
        self.assertEqual((self.client.said, self.client.value, self.s.gate), ([address, ""], "", None))
        self.assertEqual(self.told, [])

    def test_switched_off_in_the_middle_the_gate_stays_until_steam_rests(self):
        """The real Steam finds no server for its next download if the gate vanishes while it brings something."""
        self.client.start()
        self.step(3)
        gate, address = self.s.gate, self.client.value.strip()
        gate.came = time.monotonic()
        self.assertTrue(self.s.needed())
        self.mode = ""
        self.step(3)
        self.assertEqual((self.client.said, self.s.gate, self.s.ways, self.s.speeds), ([address, ""], gate, {}, {}))
        self.mode = "auto"                      # on again: the same gate
        self.step(3)
        self.assertEqual((self.client.said, self.s.gate, self.s.note), ([address, "", address], gate, "steam_ready"))
        self.mode = ""
        self.step()
        gate.came -= S.LINGER
        self.step()
        self.assertEqual((self.client.said[-1], self.s.gate, self.s.needed()), ("", None, False))
        self.assertEqual(len(self.client.said), 4)

    def test_taken_back_when_pindown_closes(self):
        self.client.start()
        self.step(2)
        port = self.s.gate.port
        self.s.close()
        self.s.close()
        self.assertEqual((self.client.said[1:], self.client.value), ([""], ""))
        with self.assertRaises(OSError):
            T.socket.create_connection(("127.0.0.1", port), 1).close()

    def test_steam_is_never_started(self):
        self.assertEqual(self.step(3), "steam_closed")
        self.client.start()
        self.step(2)
        self.client.end()                       # and PinDown has not noticed yet
        self.s.close()
        self.assertEqual((len(self.client.said), self.client.told_dead), (1, 0))

    def test_gone_between_two_looks(self):
        self.client.start()
        real, calls = self.client.alive, []

        def alive():
            calls.append(1)
            return real() if len(calls) == 1 else None
        with mock.patch.object(self.client, "alive", alive):
            self.step()
        self.assertEqual(self.client.said, [])

    def test_told_again_after_every_start(self):
        for n in range(1, 4):
            self.client.start()
            self.step()
            self.assertEqual(self.step(2), "steam_ready")
            self.assertEqual(len(self.client.said), n)
            self.client.end()
            self.assertEqual(self.step(), "steam_closed")

    def test_not_before_steam_is_ready(self):
        self.client.log("console", "System startup time: 2 seconds", ago=3600)        # of the start before this one
        self.client.start(ready=False)
        self.assertEqual(self.step(3), "steam_joining")
        self.assertEqual(self.client.said, [])
        self.client.log("console", "System startup time: 1.39 seconds")
        self.step()
        self.assertEqual(self.step(), "steam_ready")

    def test_without_logs(self):
        """It has to go without them one day."""
        self.client.process, self.client.answers = (77, time.time() - S.STARTED - 1), False
        self.step()
        self.assertEqual(len(self.client.said), 1)

    def test_not_installed(self):
        self.client.installed = False
        self.assertEqual(self.step(3), "steam_none")
        self.assertEqual(self.told, [])

    def test_the_setting_is_not_known_any_more(self):
        self.client.knows = False
        self.client.start()
        self.step()
        self.assertEqual(self.step(3), "steam_refused")
        self.assertEqual((self.told, self.kept, len(self.client.said)), ([("steam_refused", "steam_usual")], [self.client.version], 1))
        self.client.end()
        self.step()
        self.client.start()                     # the same version: it is not asked again, nor is the user told again
        self.assertEqual(self.step(3), "steam_refused")
        self.assertEqual((len(self.client.said), len(self.told)), (1, 1))
        self.s.close()
        self.assertEqual(len(self.client.said), 1, "there is nothing to take back")
        self.client.knows, self.client.version = True, "1800000000"
        s = self.make(refused=self.kept[-1])
        self.client.end()
        self.step(s=s)
        self.client.start()
        self.step(s=s)
        self.assertEqual((self.step(s=s), self.kept[-1]), ("steam_ready", ""))

    def test_switched_on_once_more(self):
        self.client.knows = False
        self.client.start()
        self.step(3)
        self.s.again()
        self.step(3)
        self.assertEqual(len(self.client.said), 2)

    def test_no_answer(self):
        self.client.answers = False
        self.client.start()
        self.assertEqual(self.step(3), "steam_joining")
        for _ in range(4):
            self.later(S.ANSWER + 1)
            note = self.step(2)
        self.assertEqual((note, len(self.client.said), self.told), ("steam_failed", 2, [("steam_failed", "steam_usual")]))

    def test_after_a_crash_of_pindown(self):
        """Steam still knows the gate, and it is there again under the same number."""
        self.client.start()
        self.step(2)
        port = self.s.gate.port
        self.s.gate.close()                     # nothing was taken back
        with mock.patch.object(S, "PORTS", (port,)):
            s = self.make()
            self.assertEqual(self.step(2, s), "steam_ready")
            self.assertEqual(len(self.client.said), 1)
            s.close()
        self.assertEqual(self.client.said[1:], [""])

    def test_a_port_that_somebody_else_has(self):
        with T.socket.create_server(("127.0.0.1", 0)) as taken, mock.patch.object(S, "PORTS", (taken.getsockname()[1],)):
            self.client.start()
            self.s.start()
            end = time.time() + 5
            while self.s.note != "steam_failed" and time.time() < end:
                time.sleep(0.1)
            self.assertEqual((self.s.note, self.client.said), ("steam_failed", []))


class ClientTests(unittest.TestCase):
    def test_the_words(self):
        """What the real one has accepted, see the module."""
        c = S.Client()
        c.exe = r"D:\Program Files\Steam\steam.exe"
        self.assertEqual(c.command("127.0.0.1:48700"), r'"D:\Program Files\Steam\steam.exe" -silent "+@sForceLocalContentCache 127.0.0.1:48700 "')
        self.assertEqual(c.command(""), r'"D:\Program Files\Steam\steam.exe" -silent "+@sForceLocalContentCache  "')

    @unittest.skipUnless(core.WINDOWS, "Windows only")
    def test_which_process(self):
        c = S.Client()
        c.exe = sys._base_executable            # this very test stands in for it
        pid, began = c.alive()
        self.assertTrue(time.time() - 40 * 86400 < began <= time.time(), began)
        c.exe = os.path.join(tempfile.gettempdir(), os.path.basename(c.exe))         # the same name in another place
        self.assertIsNone(c.alive())


class DownloadTests(Case):
    def setUp(self):
        super().setUp()
        self.server = T.Server(("127.0.0.1", 0), T.Site)
        T.Site.seen, T.Site.limit, T.Site.whole = [], {}, False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(core.limit.set, 0)
        self.lines = [T.Line(4e6), T.Line(4e6)]
        for p in (mock.patch.object(G, "direct", self.lines[0].road), mock.patch.object(G.Gate.__init__, "__defaults__", (lambda: {}, (0,), lambda h, p: h == "127.0.0.1"))):
            p.start()
            self.addCleanup(p.stop)

    def pieces(self, workers=8, count=48):
        """Steam takes them from the cache it knows, in the background."""
        self.port, self.gate, self.bad = self.server.server_port, self.s.gate, []
        t = threading.Thread(target=T.fetch, args=(self, workers, count), daemon=True)
        t.start()
        return t

    def ready(self):
        self.client.start()
        self.step(2)
        self.assertEqual(self.s.note, "steam_ready")

    def test_shown_like_a_download(self):
        with open(os.path.join(self.dir, "steamapps", "libraryfolders.vdf"), "w", encoding="utf-8") as f:
            other = os.path.join(self.dir, "Games")
            f.write('"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % other.replace("\\", "\\\\"))
        os.makedirs(os.path.join(other, "steamapps"))
        with open(os.path.join(other, "steamapps", f"appmanifest_{APP}.acf"), "w", encoding="utf-8") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"%s"\n\t"name"\t\t"Some Game 2"\n}\n' % APP)
        self.ready()
        self.assertFalse(self.s.state()["active"])
        self.client.download(done=10 * T.CHUNK, size=60 * T.CHUNK)
        self.step()
        t = self.pieces()
        for _ in range(4):
            time.sleep(1)
            self.step()
        now = self.s.state()
        self.assertEqual((now["active"], now["title"], now["size"]), (True, "Some Game 2", 60 * T.CHUNK))
        self.assertTrue(3e6 < now["speed"] < 5.5e6, now)
        self.assertTrue(20 * T.CHUNK < now["done"] < 35 * T.CHUNK, now)
        self.assertTrue(now["left"] > 2)
        t.join()
        self.assertEqual(self.bad, [])
        self.client.finish()
        self.step()
        with mock.patch.object(S, "SHOWN", 0):
            self.step()
        self.assertFalse(self.s.active() or self.s.busy())

    def test_devices_join_a_download_that_takes_long(self):
        self.ready()
        with mock.patch.object(core, "find_devices", lambda want=False: (["phone", "pad"], "phone_ready")), mock.patch.object(S, "AFTER", 2), \
                mock.patch.object(core, "road", lambda d: self.lines[1].road if d == "phone" else None):
            self.client.download()
            t = self.pieces(count=60)
            time.sleep(1)
            self.step()
            time.sleep(1)
            self.step()
            self.assertEqual(self.s.ways, {}, "too early")
            for _ in range(5):
                time.sleep(1)
                self.step()
            self.assertEqual(set(self.s.ways), {"phone"}, "the other one cannot do it")
            self.assertGreater(self.s.speeds["phone"], 2e6)
            t.join()
            self.assertEqual(self.bad, [])
            core.tell.assert_called_once()
            core.wake.assert_called_once()
            self.mode = "off"                       # no other devices any more
            self.step()
            self.s.scout.join(6)
            self.assertEqual((self.s.ways, self.client.said[-1]), ({}, ""))

    def test_a_download_from_before(self):
        """Its list of servers was made before Steam knew the gate."""
        self.client.start()
        self.client.download()
        self.step(2)
        self.assertEqual(self.step(3), "steam_ready", "give it a moment")
        with mock.patch.object(S, "APART", -1):
            self.assertEqual(self.step(3), "steam_apart")
            self.assertEqual(self.told, [("steam_apart", "steam_apart_note")], "once")
            self.s.near = lambda: False
            self.assertEqual(self.step(), "steam_ready", "without another device there is nothing to gain")
            self.s.near = lambda: True
            self.client.log("content", f"Enabling local content cache at '{self.client.value}' as directed {S.NAME}")      # with the next list
            self.assertEqual(self.step(), "steam_ready")
            self.client.log("content", f"Forgetting cache type 'SLS' on host '{self.client.value}' due to chunk timeout.")
            self.assertEqual(self.step(), "steam_apart")
            self.client.finish()
            self.assertEqual(self.step(), "steam_ready")
            self.client.log("content", f"AppID {APP} update started : download 5/5, store 0/0")         # there is nothing to fetch
            self.assertEqual(self.step(), "steam_ready")

    def test_a_steam_that_finds_no_server_any_more(self):
        """After the gate has vanished in the middle, only a new start of Steam helps. The user is told, once for each time."""
        self.client.start()
        self.step(3)
        self.client.log("content", "No target sources connected")       # for reasons of its own
        self.step()
        self.assertEqual(self.told, [])
        self.client.log("content", f"Enabling local content cache at '{self.client.value}' as directed {S.NAME}")
        self.client.log("content", f"Forgetting cache type 'SLS' on host '{self.client.value}' due to chunk timeout.")
        self.step()
        self.assertEqual(self.told, [], "it may go on by itself")
        self.client.log("content", "No target sources connected", ago=-2)
        self.step(3)
        self.assertEqual(self.told, [("steam_lost", "steam_lost_note")])

    def test_a_silent_steam_does_not_download(self):
        self.client.start()
        self.client.log("content", f"AppID {APP} update started : download 0/5000, store 0/0", ago=-1)
        self.step(2)
        with mock.patch.object(S, "APART", -1), mock.patch.object(S, "SIGN", -5):
            self.assertEqual(self.step(), "steam_ready")

    def test_limit_with_a_download_of_its_own(self):
        """A torrent keeps to the limit by itself, so it must know that Steam takes a part."""
        core.limit.set(4e6)
        with mock.patch.object(core, "HOME", self.dir):
            m = manager.Manager({"folder": self.dir, "sort": "off", "at_once": "3", "limit": "4", "helpers": "off", "unpack": "off"})
            self.addCleanup(m.close)
            self.assertEqual(m.fair_share(), 4e6)
            m.jobs["x"] = mock.Mock()
            try:
                self.assertEqual(m.fair_share(), 4e6)
                m.guest = lambda: {"pc": 1e6}
                self.assertEqual(m.fair_share(), 2e6)
            finally:
                m.jobs.clear()


class WordsTests(unittest.TestCase):
    def test_every_word_is_there(self):
        import json
        import re
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
        read = lambda *p: open(os.path.join(root, *p), encoding="utf-8").read()
        with open(os.path.join(root, "strings.json"), encoding="utf-8") as f:
            texts = json.load(f)
        used = set(re.findall(r'"(steam_\w+)"', read("steam.py") + read("ui", "steam.js"))) | {"steam"}
        for lang in ("en", "zh"):
            self.assertEqual({k for k in texts[lang] if k == "steam" or k.startswith("steam_")}, used)
        page = read("ui", "index.html")
        for id in re.findall(r'\$\("#([\w-]+)', read("ui", "steam.js")):
            self.assertIn(f'id="{id}"', page)


if __name__ == "__main__":
    unittest.main()
