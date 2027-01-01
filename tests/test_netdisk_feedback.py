"""Checks that the user hears about what happens with a netdisk: offers, checks of the site, empty folders, signing in.

Run: python tests/test_netdisk_feedback.py
"""
import glob
import json
import os
import re
import shutil
import tempfile
import threading
import time
import types
import unittest

import test_core as T
from app import core, netdisk, window
from app.netdisk import accounts, base, engine
from app.netdisk import window as pan

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app")
PREFIX = "netdisk://quark/x"


class Browser:
    """Stands for a webview window."""

    def __init__(self, cookies=()):
        self.loaded, self.cookies, self.destroyed = [], list(cookies), False
        self.events = types.SimpleNamespace(closed=Event(), shown=Event())

    def load_url(self, url):
        self.loaded.append(url)

    def get_current_url(self):
        return self.loaded[-1] if self.loaded else ""

    def destroy(self):
        self.destroyed = True


class Event:
    def __iadd__(self, handler):
        self.handler = handler
        return self

    def wait(self, timeout=None):
        return True


def until(what, seconds=5):
    end = time.time() + seconds
    while not what() and time.time() < end:
        time.sleep(0.02)
    return what()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        core.HOME = os.path.join(self.dir, "home")
        netdisk._found = None
        engine.verify.clear()

    def tearDown(self):
        for key in ("baidu", "quark", "pan115", "tianyi", "pan123"):
            accounts.forget(key)
            engine.forget(key)
        netdisk._found = None
        shutil.rmtree(self.dir, ignore_errors=True)

    def api(self, tasks=()):
        class Api(pan.Pan):
            def __init__(api):
                api._begin_pan()
                api._settings, api._offer, api._own = {"language": "zh"}, None, ""
                api._corner = api._main = None
                api._list = types.SimpleNamespace(lock=threading.RLock(), tasks=list(tasks), found={}, resumed=[])
                api._list.resume = api._list.resumed.extend

            def _dark(api):
                return False
        return Api()


class WordsTests(unittest.TestCase):
    def test_every_problem_has_words_in_both_languages(self):
        with open(os.path.join(APP, "strings.json"), encoding="utf-8") as f:
            words = json.load(f)
        keys = set()
        for path in glob.glob(os.path.join(APP, "netdisk", "*.py")):
            with open(path, encoding="utf-8") as f:
                keys |= set(re.findall(r'(?:UserError|_error)\(\s*"([a-z_0-9]+)"', f.read()))
        self.assertIn("pan_no_files", keys)
        for language in ("zh", "en"):
            self.assertEqual([k for k in sorted(keys) if k not in words[language]], [], language)


class CookieTests(Base):
    def sign(self, key, cred):
        accounts.put(key, cred)
        return netdisk.providers()[key], accounts.session(key)

    def test_the_kept_sign_in_goes_into_the_browser_and_what_the_check_sets_comes_back(self):
        for key, domain, name, cred in (("quark", "quark.cn", "__pus", {"cookies": {"__pus": "a"}, "at": time.time()}),
                                        ("pan115", "115.com", "UID", {"cookies": {"UID": "a"}}),
                                        ("tianyi", "189.cn", "COOKIE_LOGIN_USER", {"cookies": {"COOKIE_LOGIN_USER": "a"}})):
            provider, session = self.sign(key, cred)
            [given] = provider.browser_cookies(session)
            self.assertEqual((given["name"], given["value"], given["domain"].endswith(domain)), (name, "a", True), key)
            provider.keep_cookies(session, [{"name": "passed", "value": "1", "domain": "." + domain},
                                            {"name": name, "value": "", "domain": "." + domain},
                                            {"name": "other", "value": "1", "domain": "evil.example"}])
            self.assertEqual(accounts._read(key)["cred"]["cookies"], {name: "a", "passed": "1"}, key)

    def test_baidu(self):
        old = {"name": "BDUSS", "value": "a", "domain": ".baidu.com", "path": "/", "secure": True}
        provider, session = self.sign("baidu", {"token": "t", "cookies": [old]})
        self.assertEqual(provider.browser_cookies(session), [old])
        provider.keep_cookies(session, [{**old, "name": "passed", "value": "1"}])
        self.assertEqual([c["name"] for c in accounts._read("baidu")["cred"]["cookies"]], ["BDUSS", "passed"])
        self.assertEqual(accounts._read("baidu")["cred"]["token"], "t")

    def test_a_sign_in_of_tokens_has_none(self):
        provider, session = self.sign("pan123", {"token": "t"})
        self.assertEqual(provider.browser_cookies(session), [])


class CheckTests(Base):
    def setUp(self):
        super().setUp()
        self.made = made = []

        class Login:
            def __init__(login, netdisk, title, colour, signed, url="", stay=False, ended=None, cookies=()):
                login.key, login.url, login.stay, login.ended, login.cookies = netdisk.key, url, stay, ended, list(cookies)
                login.window, login.closed, login.done = Browser(), threading.Event(), False
                made.append(login)
        self.kept = pan.Login, window._dress
        pan.Login, window._dress = Login, lambda *a, **k: None

    def tearDown(self):
        pan.Login, window._dress = self.kept
        super().tearDown()

    def test_a_check_opens_the_page_of_the_check_with_the_sign_in(self):
        accounts.put("quark", {"cookies": {"__pus": "a"}})
        url = "https://pan.quark.cn/s/abcd"
        failed = {"id": "1", "status": "error", "error": {"key": "pan_verify", "values": {"url": url}}, "link": PREFIX}
        api = self.api([failed])                    # after a restart, only the list knows the page
        self.assertEqual(api.pan_login("quark", True), {})
        login = self.made[-1]
        self.assertEqual((login.url, login.stay, [c["name"] for c in login.cookies]), (url, True, ["__pus"]))
        self.assertIsNotNone(login.ended)
        engine.verify["quark"] = "https://pan.quark.cn/check"
        login.closed.set()
        api.pan_login("quark", True)
        self.assertEqual(self.made[-1].url, "https://pan.quark.cn/check")

    def test_signing_in_is_not_a_check(self):
        accounts.put("quark", {"cookies": {"__pus": "a"}})
        self.api().pan_login("quark")
        login = self.made[-1]
        self.assertEqual((login.url, login.stay, login.cookies, login.ended), ("", False, [], None))

    def test_signing_in_goes_on_with_what_waited_for_a_check(self):
        tasks = [{"id": k, "status": "error", "error": {"key": k, "values": {}}, "link": PREFIX}
                 for k in ("pan_login", "pan_verify", "pan_space")]
        api = self.api(tasks)
        login = types.SimpleNamespace(key="quark", stay=False, done=False, error=None, close=lambda: None,
                                      provider=netdisk.providers()["quark"])
        kept, engine.call = engine.call, lambda *a: "somebody"
        try:
            api._pan_signed_in(login, {"cookies": {"__pus": "a"}})
        finally:
            engine.call = kept
        self.assertEqual(api._list.resumed, ["pan_login", "pan_verify"])


class LoginTests(Base):
    def setUp(self):
        super().setUp()
        self.put, self.browser = [], Browser()
        self.kept = pan.webview.create_window, pan._put_cookies, pan._Page.cookies, pan.MAC, core.WINDOWS
        pan.webview.create_window = lambda *a, **k: self.browser
        pan._put_cookies = lambda w, cookies: self.put.append((list(w.loaded), cookies))
        pan._Page.cookies = lambda page: [{"name": "passed", "value": "1", "domain": ".quark.cn"}]
        pan.MAC = core.WINDOWS = False

    def tearDown(self):
        pan.webview.create_window, pan._put_cookies, pan._Page.cookies, pan.MAC, core.WINDOWS = self.kept
        super().tearDown()

    def test_the_check_has_the_sign_in_before_the_page_and_saves_when_it_is_closed(self):
        accounts.put("quark", {"cookies": {"__pus": "a"}, "at": time.time()})
        provider = netdisk.providers()["quark"]
        asked = []
        provider.credential = lambda page: asked.append(page)
        tasks = [{"id": "1", "status": "error", "error": {"key": "pan_verify", "values": {}}, "link": PREFIX}]
        api = self.api(tasks)
        go = threading.Event()
        resume = api._list.resume
        api._list.resume = lambda ids: go.wait(5) and resume(ids)
        try:
            login = api._login = pan.Login(provider, "t", "#fff", api._pan_signed_in, "https://pan.quark.cn/s/abcd", True,
                                           api._pan_checked, provider.browser_cookies(accounts.session("quark")))
            self.assertTrue(until(lambda: login.seen))
            self.assertEqual(self.put[0][0], [])            # before the page was asked for
            self.assertEqual(self.browser.loaded, ["https://pan.quark.cn/s/abcd"])
            login._closed()                                 # the user closes it
            self.assertEqual(api.pan_login_state(), {"key": "quark", "done": False})       # still being taken over
            go.set()
            self.assertTrue(until(lambda: not login.settling))
        finally:
            del provider.credential
        self.assertEqual(asked, [])
        self.assertEqual(api.pan_login_state(), {"key": "", "done": False})
        self.assertEqual(api._list.resumed, ["1"])
        self.assertEqual(accounts._read("quark")["cred"]["cookies"], {"__pus": "a", "passed": "1"})

    def test_a_window_that_fails_says_so(self):
        def refuse(url):
            raise RuntimeError("gone")
        self.browser.load_url = refuse
        api = self.api()
        api._login = pan.Login(netdisk.providers()["quark"], "t", "#fff", api._pan_signed_in)
        self.assertTrue(until(lambda: api._login.closed.is_set()))
        self.assertEqual(api.pan_login_state()["error"], {"key": "pan_failed", "values": {"detail": "RuntimeError"}})

    def test_a_sign_in_that_cannot_be_kept_is_told(self):
        def refuse(*a):
            raise PermissionError()
        kept, accounts.put = accounts.put, refuse
        try:
            api = self.api()
            login = api._login = types.SimpleNamespace(key="quark", stay=False, done=False, error=None, settling=False,
                                                       closed=threading.Event())
            login.close = login.closed.set
            api._pan_signed_in(login, {})
        finally:
            accounts.put = kept
        self.assertEqual(api.pan_login_state()["error"]["values"], {"detail": "PermissionError"})


class ShareTests(Base):
    """A share link that reaches window.Api by another way than the clipboard watcher or the field for links."""
    SHARE = {"key": "quark", "url": "https://pan.quark.cn/s/abcd", "code": ""}

    def test_a_copied_link_in_disguise_is_offered(self):
        offered = []
        fake = types.SimpleNamespace(_ready_card=lambda: None, _over=threading.Event(), _offer=None,
                                     look_up=lambda link: {"pan": self.SHARE}, _pan_offer=offered.append)
        window.Api._check(fake, "https://pan.quark.cn/s/abcd")
        self.assertEqual(offered, [self.SHARE])

    def test_the_offer(self):
        api, popped = self.api(), []
        api._ready_card, api._pop = lambda: None, lambda mode, seconds, **more: popped.append((mode, more["state"]))
        self.assertTrue(api._pan_copied("看看 https://pan.quark.cn/s/abcd 提取码: 1a2b"))
        self.assertEqual((api._offer["state"], api._offer["code"], api._offer["title"]), ("netdisk", "1a2b", "夸克网盘"))
        self.assertEqual(popped, [("offer", "netdisk")])

    def test_sent_from_a_phone(self):
        opened = []
        fake = types.SimpleNamespace(_pan_shares=lambda link: [], _over=threading.Event(), look_up=lambda link: {"pan": self.SHARE},
                                     _open_pan=opened.append)
        window.Api._fetch_for_phone(fake, "pan.quark.cn/s/abcd", "phone")
        self.assertEqual(opened, [self.SHARE])

    def test_from_the_browser(self):
        opened, api = [], self.api()
        api._open_pan, api._ready_card = opened.append, lambda: None
        api._settings.update(browser_seen="on")
        api._browser_called, api._leaving = lambda browser: None, False
        got = window.Api._from_browser(api, "download", {"url": "https://pan.quark.cn/s/abcd", "chosen": True})
        self.assertEqual((got, [s["url"] for s in opened]), ({"take": True}, ["https://pan.quark.cn/s/abcd"]))


class FolderTests(Base):
    def test_an_empty_folder_is_named_as_such(self):
        class Empty(base.Provider):
            key, login_url, share_needs_login = "pan123", "", False

            def list(self, session, share, folder=None):
                return []
        netdisk._found = {"pan123": Empty()}
        link = netdisk.write("pan123", None, base.Item("d", "Folder", 0, True))
        with self.assertRaises(core.UserError) as raised:
            engine.look_up(link)
        self.assertEqual(raised.exception.key, "pan_no_files")

    def test_what_could_not_be_added_is_said_also_when_something_was(self):
        bad = {"key": "pan_no_files", "values": {}}
        fake = types.SimpleNamespace(_offer=None, add=lambda link, *a, **k: {"id": "1"} if link == "a" else {"error": bad})
        self.assertEqual(window.Api.add_all(fake, ["a", "b"], None), {"id": "1", "failed": bad})
        self.assertEqual(window.Api.add_all(fake, ["a"], None), {"id": "1"})
        self.assertEqual(window.Api.add_all(fake, ["b"], None), {"error": bad})


if __name__ == "__main__":
    unittest.main()
