"""Checks the hand-over of downloads to other programs. None of them is started: what would be run is only recorded.
Run: python tests/test_others.py"""
import importlib.util
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import test_core as T
from app import core, others

SLOW = 0.02
MAGNET = "magnet:?xt=urn:btih:" + "a" * 40


def own_program(folder):
    """A program that the user could choose. It is never started."""
    if core.WINDOWS:
        path = os.path.join(folder, "MyGet.exe")
        open(path, "wb").close()
    else:
        path = os.path.join(folder, "MyGet.app")
        os.makedirs(path, exist_ok=True)
    return path


def command(program, *args):
    return [program, *args] if core.WINDOWS else ["open", "-a", program, *args]


class AddressTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_what_an_address_is(self):
        self.assertEqual(others.kinds("https://example.com/a.zip?k=1"), {"web"})
        self.assertEqual(others.kinds("ftp://example.com/a.zip"), {"web"})
        self.assertEqual(others.kinds(MAGNET), {"magnet"})
        self.assertEqual(others.kinds("https://example.com/a.TORRENT?k=1"), {"web", "torrent"})
        self.assertEqual(others.kinds("https://example.com/download?id=5", "ubuntu.torrent"), {"web", "torrent"})
        here = os.path.join(self.dir, "a.torrent")
        open(here, "wb").close()
        self.assertEqual(others.kinds(here), {"torrent"})

    def test_what_is_never_handed_over(self):
        """It becomes an argument of another program."""
        for bad in ("", None, "-x", "/d", "--config=a", "a.zip", "file:///c:/windows/notepad.exe", "javascript:alert(1)", "data:,x",
                    "https://", "https://example.com/a\nb", os.path.join(self.dir, "not-there.torrent"), "https://e.com/" + "a" * 30000):
            self.assertEqual(others.kinds(bad), set(), repr(bad)[:60])

    def test_the_thunder_link_holds_the_address(self):
        for address in ("https://example.com/a.zip?k=1&l=%E4%B8%AD", "ftp://example.com/b.iso"):
            self.assertEqual(core.links.unwrap(others.wrapped(address)), address)

    def test_the_address_of_a_download_on_the_list(self):
        task = lambda **k: {"link": "https://example.com/page", "torrent": "", "stream": False, "names": ["a.zip"], **k}
        files = lambda *names: lambda link: ("", [mock.Mock(path=n, page_url="https://files.example.com/" + n) for n in names])

        def fails(link):
            raise core.UserError("denied")

        def never(link):
            self.fail("nothing needs to be asked")
        self.assertEqual(others.address_of(task(), files("a.zip")), "https://files.example.com/a.zip")
        self.assertEqual(others.address_of(task(), files("b.zip", "a.zip")), "https://files.example.com/a.zip", "one file of a repository")
        self.assertEqual(others.address_of(task(), files("renamed-by-the-browser.zip")), "https://files.example.com/renamed-by-the-browser.zip")
        self.assertEqual(others.address_of(task(), fails), "https://example.com/page", "PinDown cannot reach it: the link as it is")
        self.assertEqual(others.address_of(task(names=["a", "b"]), never), "")
        self.assertEqual(others.address_of(task(stream=True), never), "")
        self.assertEqual(others.address_of(task(link=""), never), "")
        self.assertEqual(others.address_of(task(torrent="ab", link=MAGNET, names=["a", "b"]), never), MAGNET)
        kept = os.path.join(self.dir, "kept.torrent")
        open(kept, "wb").close()
        self.assertEqual(others.address_of(task(torrent="ab", link=os.path.join(self.dir, "gone.torrent")), never, kept), kept)


class ProgramTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ran = []
        self.all = {"thunder": os.path.join(self.dir, "Thunder.exe"), "idm": os.path.join(self.dir, "IDMan.exe"),
                    "qbittorrent": os.path.join(self.dir, "qbittorrent.exe")}
        for p in (mock.patch.object(others, "_run", self.ran.append),
                  mock.patch.object(others, "_open", lambda link, program: self.ran.append(["open", link])),
                  mock.patch.object(others, "_thunder", lambda: self.all.get("thunder", "")),
                  mock.patch.object(others, "_idm", lambda: self.all.get("idm", "")),
                  mock.patch.object(others, "_qbittorrent", lambda: self.all.get("qbittorrent", ""))):
            p.start()
            self.addCleanup(p.stop)

    def ids(self, address, own="", name=""):
        return [o["id"] for o in others.offers(address, own, "迅雷", name)]

    def test_who_is_offered(self):
        own = own_program(self.dir)
        self.assertEqual(self.ids("https://example.com/a.zip"), ["thunder", "idm"])
        self.assertEqual(self.ids(MAGNET), ["thunder", "qbittorrent"])
        self.assertEqual(self.ids("https://example.com/a.torrent", own), ["thunder", "idm", "qbittorrent", "own"])
        self.assertEqual([o["name"] for o in others.offers("https://example.com/a.torrent", own, "迅雷")], ["迅雷", "IDM", "qBittorrent", "MyGet"])
        self.assertEqual(self.ids("blob:https://example.com/x", own), [])
        self.all.clear()
        self.assertEqual(self.ids("https://example.com/a.zip"), [])

    @unittest.skipUnless(core.WINDOWS, "the commands of Windows")
    def test_what_is_run(self):
        address, own = "https://example.com/a.zip?x=1&y=2", own_program(self.dir)
        self.assertTrue(others.give("idm", address))
        self.assertTrue(others.give("thunder", address))
        self.assertTrue(others.give("thunder", MAGNET))
        self.assertTrue(others.give("qbittorrent", MAGNET))
        self.assertTrue(others.give("own", address, own))
        self.assertEqual(self.ran, [[self.all["idm"], "/d", address], ["open", others.wrapped(address)], [self.all["thunder"], MAGNET],
                                    [self.all["qbittorrent"], MAGNET], [own, address]])

    def test_what_is_refused(self):
        self.assertFalse(others.give("idm", MAGNET))
        self.assertFalse(others.give("qbittorrent", "https://example.com/a.zip"))
        self.assertFalse(others.give("own", "https://example.com/a.zip"), "none has been chosen")
        self.assertFalse(others.give("nobody", "https://example.com/a.zip"))
        self.assertFalse(others.give("idm", "-h"))
        self.assertEqual(self.ran, [])

    def test_a_program_that_does_not_start(self):
        with mock.patch.object(others, "_run", side_effect=OSError):
            self.assertFalse(others.give("idm", "https://example.com/a.zip"))

    def test_what_may_be_chosen(self):
        self.assertTrue(others.usable(own_program(self.dir)))
        script = os.path.join(self.dir, "x.bat")
        open(script, "wb").close()
        for bad in ("", script, "MyGet.exe", os.path.join(self.dir, "gone.exe")):
            self.assertFalse(others.usable(bad), bad)

    @unittest.skipUnless(core.WINDOWS, "only Windows has a registry")
    def test_an_entry_that_was_left_behind_does_not_count(self):
        there = own_program(self.dir)
        self.assertEqual(others._exe(f'"{there}" "%1"'), there)
        self.assertEqual(others._exe(f"{there} %1"), there)
        self.assertEqual(others._exe(f'"{os.path.join(self.dir, "Thunder.exe.gone.exe")}" "%1"'), "")
        self.assertEqual(others._exe(""), "")


@unittest.skipUnless("webview" in sys.modules or importlib.util.find_spec("webview"), "needs pywebview")
class WindowTests(unittest.TestCase):
    """The question of the browser, the offer for a copied link and the list, with the program's windows left out."""

    def setUp(self):
        from app import window
        self.W, self.dir = window, tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        T.Site.delay, T.Site.cut, T.Site.expired, T.Site.wrong, T.Site.slow, T.Site.line = 0, 0.0, set(), False, 0, 0
        core.find_phones, core.range_command, core.HOME = lambda: ([], "phone_none"), T._real_range, os.path.join(self.dir, "home")
        self.own, self.ran, self.copied, self.cards = own_program(self.dir), [], [], []
        for p in (mock.patch.object(window, "SETTINGS", os.path.join(self.dir, "settings.json")),
                  mock.patch.object(window, "_optional", lambda name: None), mock.patch.object(core, "downloads_folder", lambda: self.dir),
                  mock.patch.object(others, "_run", self.ran.append), mock.patch.object(others, "_thunder", lambda: ""),
                  mock.patch.object(others, "_idm", lambda: ""), mock.patch.object(others, "_qbittorrent", lambda: ""),
                  mock.patch.object(window.extra, "_copy_text", lambda text: self.copied.append(text) or True)):
            p.start()
            self.addCleanup(p.stop)
        self.api = window.Api()
        self.addCleanup(self.api._list.close)
        self.addCleanup(self.api._over.set)
        self.api._settings.update(language="en", other_program=self.own, ask_browser="on", popups="on")

        def pop(mode, seconds, **more):
            self.api._card = {"mode": mode, **more}
            self.cards.append(self.api._card)
            return True
        self.api._pop = pop

    def wait(self, done):
        end = time.time() + 20
        while not done():
            self.assertLess(time.time(), end)
            time.sleep(0.02)

    def browser(self, button):
        """A download in the browser, and what the user presses on the card. Returns the answer to the browser."""
        answer = []
        url = T.BASE + "/file.bin"
        t = threading.Thread(target=lambda: answer.append(self.api._from_browser("download", {"url": url, "name": "a.bin", "size": len(T.DATA)})))
        t.start()
        self.wait(lambda: self.api._card.get("mode") == "browser")
        card = self.api._card
        self.assertEqual(([o["name"] for o in card["others"]], card["copy"]), (["MyGet"], True))
        self.api.card_press(button)
        t.join(20)
        return answer[0], url

    def test_the_browser_stops_for_another_program(self):
        answer, url = self.browser("other:own")
        self.assertEqual((answer, self.ran, self.api._list.tasks), ({"take": True}, [command(self.own, url)], []))

    def test_the_browser_keeps_the_file_if_that_does_not_start(self):
        with mock.patch.object(others, "_run", side_effect=OSError):
            answer, url = self.browser("other:own")
        self.assertEqual(answer, {"take": False})
        self.assertEqual(self.cards[-1]["error"]["key"], "other_failed")

    def test_the_link_is_copied(self):
        answer, url = self.browser("copy")
        self.assertEqual((answer, self.copied, self.ran, self.api._own), ({"take": True}, [url], [], url))

    def test_the_browser_keeps_the_file_if_the_link_is_not_copied(self):
        with mock.patch.object(self.W.extra, "_copy_text", lambda text: False):
            answer, url = self.browser("copy")
        self.assertEqual(answer, {"take": False})

    def test_the_usual_two_answers(self):
        self.assertEqual(self.browser("second")[0], {"take": False})
        self.assertEqual(self.browser("first")[0], {"take": True})
        self.assertEqual((self.ran, self.copied), ([], []))

    def test_a_copied_link_that_cannot_be_added_is_not_dropped_in_silence(self):
        self.api._check(T.BASE + "/file.bin?offer")
        opened = []
        self.api.add = lambda *a, **k: {"error": {"key": "no_connection", "values": {}}}
        self.api._open_new = lambda link, more=None: opened.append(link)
        self.api.card_press("first")
        self.assertEqual((opened, self.api._card), ([T.BASE + "/file.bin?offer"], {}))

    def test_a_copied_link(self):
        url = T.BASE + "/file.bin?offer"
        self.api._check(url)
        card = self.api._card
        self.assertEqual((card["mode"], [o["id"] for o in card["others"]]), ("offer", ["own"]))
        self.api.card_press("other:own")
        self.assertEqual((self.ran, self.api._offer), ([command(self.own, card["address"])], None))

    def test_a_download_on_the_list_goes_over(self):
        T.Site.slow = SLOW
        url = T.BASE + "/file.bin?list"
        self.api.look_up(url)
        id = self.api.add(url, None, None, None, None)["id"]
        self.assertEqual(self.api.others_for(id), {"can": True, "tools": [{"id": "own", "name": "MyGet"}], "own": True})
        self.assertEqual(self.api.hand_over(id, "own"), {"name": "MyGet", "signed": False})
        self.assertEqual(self.ran, [command(self.own, url)])
        self.wait(lambda: self.api._list._task(id)["status"] == "paused")

    def test_what_stays_on_the_list(self):
        url = T.BASE + "/file.bin?stays"
        self.api.look_up(url)
        id = self.api.add(url, None, None, None, None)["id"]
        self.wait(lambda: self.api._list._task(id)["status"] == "finished")
        self.assertFalse(self.api.others_for(id)["can"])
        self.assertEqual(self.api.hand_over(id, "own")["error"]["key"], "other_failed")
        self.assertFalse(self.api.others_for("nothing")["can"])
        self.assertEqual(self.ran, [])

    def test_the_program_is_only_chosen_in_the_file_dialog(self):
        self.api.set("other_program", "C:\\Windows\\System32\\cmd.exe")
        self.assertEqual(self.api._settings["other_program"], self.own)
        self.assertEqual(self.api.other_tools(), {"found": [], "own": "MyGet"})
        self.assertEqual(self.api.forget_program(), {"found": [], "own": ""})
        with mock.patch.object(self.api, "_main", mock.Mock(create_file_dialog=lambda *a, **k: (self.own,))):
            self.assertEqual(self.api.pick_program(), {"found": [], "own": "MyGet"})


if __name__ == "__main__":
    unittest.main()
