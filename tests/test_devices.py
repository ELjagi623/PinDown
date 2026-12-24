"""The sheet "Add a device": what the pages are told about devices, that every word exists in both languages, and the guides.
Run: python tests/test_devices.py"""
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import core, peers, window as W

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")


def read(*name):
    with open(os.path.join(APP, *name), encoding="utf-8") as f:
        return f.read()


class Way:
    """Phones or computers, some of them away."""

    def __init__(self, states):
        self.names, self.states, self.asked = {i: i.upper() for i in states}, states, []

    def status(self, id):
        return self.states[id]

    def nearby(self):
        return {"found": [], "note": "", "pairing": None}

    def nearby_end(self):
        self.asked.append("end")

    def ask(self, address):
        self.asked.append(address)
        return True

    def answer(self, yes):
        self.asked.append(yes)


def api(**ways):
    """The part of the program behind the sheet, without windows, radios and files."""
    a = object.__new__(W.Api)
    a._ways, a._around, a._settings = ways, [], {"helpers": "auto", "language": "en"}
    return a


def declared(code):
    """What a script gives a name on its outermost level. Two scripts of one page must not use the same: the browser then drops the
    second one as a whole, without a word in the window (the guide for the cable was missing in 1.4.0 because of that)."""
    names = re.findall(r"^(?:async )?(?:function\*?|class) +([\w$]+)", code, re.M)
    for m in re.finditer(r"^(?:let|const) +", code, re.M):
        depth, at, start, fresh = 0, m.end(), m.end(), True
        quote = ""
        while at < len(code):
            c = code[at]
            if quote:
                at += c == "\\"
                quote = "" if c == quote else quote
            elif c in "\"'`":
                quote = c
            elif c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif depth == 0 and fresh and (c == "=" or c in ",;"):
                names += re.findall(r"[\w$]+", code[start:at])
                fresh = c != "="
            if depth == 0 and not quote and c in ",;":
                start, fresh = at + 1, True
                if c == ";":
                    break
            at += 1
    return names


class PagesTests(unittest.TestCase):
    def test_no_name_is_given_twice(self):
        self.assertEqual(declared("let a = f(1, 2), b = \"x;y\", c;\nconst [d, e] = g();\nfunction h() {\n  let i;\n}"), ["h", "a", "b", "c", "d", "e"])
        for page in ("index.html", "guide.html", "card.html", "join.html"):
            seen = {}
            for script in re.findall(r'<script src="([\w-]+\.js)"', read("ui", page)):
                for name in declared(read("ui", script)):
                    self.assertFalse(name in seen, f"{name} in {script} and {seen.get(name)}, {page}")
                    seen[name] = script


class DevicesTests(unittest.TestCase):
    def test_words(self):
        """Every key that the pages use, also those that are put together."""
        texts = json.loads(read("strings.json"))
        self.assertEqual(set(texts["en"]), set(texts["zh"]))
        code = "".join(read("ui", n) for n in ("index.html", "app.js", "devices.js", "walk.js", "welcome.js"))
        keys = set(re.findall(r'data-(?:text|hint|label)="(\w+)"', code)) | set(re.findall(r'\bt\("(\w+[^_])"', code))
        walk = read("ui", "walk.js")
        keys |= set(re.findall(r'(?:head|text|more|wait|button): "(\w+[^_])"', walk)) | set(re.findall(r'path\("(\w+[^_])"\)', walk))
        brands = re.findall(r'"(\w+)"', re.search(r"BRANDS = \[(.*?)\]", walk)[1])
        self.assertEqual(len(brands), 6)
        keys |= {k + b for b in brands for k in ("brand_", "usb_version_", "usb_options_")}
        keys |= {"usb_2_text_xiaomi", "usb_2_more_huawei", "usb_2_more_samsung", "usb_search_options", "usb_4_more", "result_phone", "result_computer",
                 "result_usb", "ios_here_note", "air_apart", "peer_apart", "peer_open", "phone_away", "peer_away", "web_away", "app_blocked", "app_refused",
                 "phone_closed", "phone_unreachable", "peer_unreachable", "peer_closed", "peer_refused", "peer_failed", *peers.REFUSED.values()}
        for language in texts:
            self.assertEqual({k for k in keys if k not in texts[language]}, set(), language)
        for b in brands:                    # the picture needs a page and an entry on it
            self.assertGreaterEqual(len(texts["en"]["usb_version_" + b].split(" > ")), 2)
            self.assertEqual(*(len(texts[x]["usb_options_" + b].split(" > ")) for x in ("en", "zh")))

    def test_pages_fit_together(self):
        """Every element that the scripts reach for is there."""
        page = read("ui", "index.html")
        there = set(re.findall(r'\bid="([\w-]+)"', page))
        asked = set(re.findall(r'\$\("#([\w-]+)', read("ui", "devices.js") + read("ui", "walk.js") + read("ui", "app.js")))
        self.assertEqual({a for a in asked if a not in there}, set())

    def test_who_is_away(self):
        """A paired device that is off is shown as such, with the reason where there is one."""
        a = api(air=Way({"p1": "phone_ready", "p2": "phone_low"}), lan=Way({"c1": "peer_away", "c2": "peer_off"}))
        known = {d["id"]: d for d in a._known()}
        self.assertEqual({i: (d["here"], d["note"]) for i, d in known.items()},
                         {"air:p1": (True, "phone_ready"), "air:p2": (False, "phone_low"), "lan:c1": (False, "peer_away"), "lan:c2": (False, "peer_off")})

    def test_each_page_has_its_own_devices(self):
        a = api(air=Way({}), lan=Way({}))
        self.assertTrue(a.pair_ask("192.168.1.9", "air") and a.pair_ask("192.168.1.8"))
        a.pair_answer(True, "air")
        a.nearby_end("air")
        self.assertEqual((a._ways["air"].asked, a._ways["lan"].asked), (["192.168.1.9", True], ["192.168.1.8", "end"]))
        a.nearby_end()
        self.assertEqual(a._ways["air"].asked[-1], "end")
        self.assertEqual(a.nearby("nobody")["note"], "unavailable")
        self.assertFalse(api().pair_ask("192.168.1.9"))

    def test_the_tool_from_google_comes_by_itself(self):
        a, go = api(), threading.Event()

        def fails():
            go.wait(5)
            raise core.UserError("no_connection")
        with mock.patch.object(core, "adb_path", lambda: None), mock.patch.object(core, "install_adb", fails):
            a.install_adb()
            a.install_adb()                 # asked for twice
            self.assertTrue(a.pairing()["fetching"])
            go.set()
            end = time.time() + 5
            while a._fetching and time.time() < end:
                time.sleep(.01)
            p = a.pairing()
            self.assertEqual((p["fetching"], p["fetch_error"]["key"], p["adb"]), (False, "no_connection", False))

    def test_the_app_is_offered_from_the_published_files(self):
        with mock.patch.dict(sys.modules), mock.patch("app.qr.svg", lambda link: link):
            self.assertRegex(api().phone_app(), r"^https://github\.com/.+/v([\d.]+)/PinDown-\1-android\.apk$")

    def test_two_computers_end_clearly(self):
        """The result stays until the sheet has shown it, and is gone the next time. Nobody there is said within seconds."""
        with tempfile.TemporaryDirectory() as folder:
            p = peers.Peers(os.path.join(folder, "peers.json"), places={"127.0.0.1": "127.0.0.1"}, ports=(1, 2, 3, 4))
            p.pairing = {"state": "done", "name": "Other", "code": ""}
            self.assertEqual(p.nearby()["pairing"]["name"], "Other")
            self.assertFalse(p.nearby()["long"])
            p.opened -= 30
            self.assertTrue(p.nearby()["long"])
            p.nearby_end()
            self.assertIsNone(p.nearby()["pairing"])
            began = time.time()
            with mock.patch.object(peers, "_connect", lambda a, s: time.sleep(1) or (_ for _ in ()).throw(OSError())):
                self.assertTrue(p.ask("192.0.2.1"))
                while p.pairing["state"] == "busy" and time.time() - began < 10:
                    time.sleep(.02)
            self.assertEqual((p.pairing["state"], p.pairing["note"]), ("failed", "peer_unreachable"))
            self.assertLess(time.time() - began, 3, "one address after the other")
            p.close()


if __name__ == "__main__":
    unittest.main()
