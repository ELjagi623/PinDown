"""Baidu Netdisk against made-up answers, nothing goes to the network.  Run: python tests/test_netdisk_baidu.py"""
import json
import os
import sys
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import netdisk
from app.net import UserError
from app.netdisk import baidu, base

TOKEN = "121.secret-token"
WEB = [{"name": n, "value": v, "domain": d, "path": "/", "secure": True} for n, v, d in (
    ("BDUSS", "secret-bduss", ".baidu.com"), ("BAIDUID", "ABC:FG=1", ".baidu.com"),
    ("STOKEN", "secret-stoken", ".pan.baidu.com"), ("STOKEN", "other-stoken", ".passport.baidu.com"))]
CDN = "https://d1.baidupcs.com/file/abc?sign=xyz&expires=8h"
SURL = "abc-DEF_123"


class Headers(dict):
    def __init__(self, plain=(), cookies=()):
        super().__init__(plain)
        self.set = [f"{k}={v}; path=/" for k, v in cookies]

    def get_all(self, name):
        return self.set if name == "Set-Cookie" else None


def answer(body=None, status=200, location="", cookies=()):
    raw = body if isinstance(body, bytes) else json.dumps(body if body is not None else {}).encode()
    return base.Response(status, Headers({"Location": location} if location else {}, cookies), raw, "")


class Site:
    """Stands for base.request: `routes` is [(a piece of the address with its parameters, answer or list of answers)]."""

    def __init__(self, *routes):
        self.routes, self.asked = [(k, v if isinstance(v, list) else [v]) for k, v in routes], []

    def __call__(self, url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        self.asked.append({"url": url, "form": form, "headers": headers or {}, "cookies": cookies})
        for piece, answers in self.routes:
            if piece in url:
                return answers.pop(0) if len(answers) > 1 else answers[0]
        raise AssertionError("not expected: " + url)

    def to(self, piece):
        return [a for a in self.asked if piece in a["url"]]


class Page:
    def __init__(self, url, cookies=()):
        self.url, self._cookies, self.went = url, list(cookies), []

    def cookies(self):
        return self._cookies

    def goto(self, url):
        self.went.append(url)


def signed_in(**extra):
    return base.Session({"token": TOKEN, "expires": time.time() + 1000, "cookies": WEB, **extra})


def entry(fs_id, name, size=10, folder=0, path=None):
    return {"fs_id": fs_id, "server_filename": name, "size": size, "isdir": folder, "path": path or "/" + name}


METAS = ("method=filemetas", answer({"errno": 0, "list": [{"dlink": "https://d.pcs.baidu.com/file/abc?fid=1", "size": 10}]}))
REDIRECT = ("d.pcs.baidu.com/file/abc", answer(b"", 302, CDN))
FINAL = ("d1.baidupcs.com", answer(b"x", 206))


class Case(unittest.TestCase):
    def setUp(self):
        self.p = baidu.Baidu()

    def site(self, *routes):
        site = Site(*routes)
        patch = mock.patch.object(base, "request", site)
        patch.start()
        self.addCleanup(patch.stop)
        return site

    def fails(self, key, call, *args):
        with self.assertRaises(UserError) as caught:
            call(*args)
        self.assertEqual(caught.exception.key, key)
        shown = str(caught.exception.values)
        self.assertNotIn(TOKEN, shown)
        self.assertNotIn("secret", shown)
        return caught.exception


class Recognize(Case):
    def test_shapes(self):
        for url in (f"https://pan.baidu.com/s/1{SURL}", f"http://yun.baidu.com/s/1{SURL}/",
                    f"https://pan.baidu.com/s/1{SURL}#list/path=%2F", f"https://pan.baidu.com/share/init?surl={SURL}",
                    f"https://pan.baidu.com/wap/init?surl={SURL}"):
            share = self.p.recognize(url)
            self.assertEqual((share.provider, share.sid, share.code), ("baidu", SURL, ""), url)
        self.assertEqual(self.p.recognize(f"https://pan.baidu.com/s/1{SURL}?pwd=a1b2").code, "a1b2")
        self.assertEqual(self.p.recognize(f"https://pan.baidu.com/share/init?surl={SURL}&pwd=a1b2").code, "a1b2")

    def test_others(self):
        for url in ("https://pan.baidu.com/", "https://pan.baidu.com/disk/main", "https://example.com/s/1abc",
                    "https://pan.baidu.com.evil.com/s/1abc", "https://pan.baidu.com/share/init", "ftp://pan.baidu.com/s/1abc",
                    "https://pan.baidu.com/s/1"):
            self.assertIsNone(self.p.recognize(url), url)

    def test_in_text(self):
        share = netdisk.find(f"链接: https://pan.baidu.com/s/1{SURL} 提取码: x9y8 复制这段内容")[0]
        self.assertEqual((share.provider, share.sid, share.code), ("baidu", SURL, "x9y8"))


class Credential(Case):
    DONE = f"https://openapi.baidu.com/oauth/2.0/login_success#expires_in=2592000&access_token={TOKEN}&scope=basic+netdisk"

    def test_not_signed_in(self):
        for url in ("https://pan.baidu.com/", "https://passport.baidu.com/v2/", baidu.AUTHORIZE):
            page = Page(url, WEB[1:2])
            self.assertIsNone(self.p.credential(page))
            self.assertEqual(page.went, [])

    def test_web_sign_in_then_token(self):
        page = Page("https://pan.baidu.com/disk/main", WEB + [{"name": "x", "value": "1", "domain": "evilbaidu.com"}])
        self.assertIsNone(self.p.credential(page))
        self.assertIsNone(self.p.credential(page))                  # still loading: not sent again
        self.assertEqual(page.went, [baidu.AUTHORIZE])
        page.url, page._cookies = baidu.AUTHORIZE, WEB[:2]
        self.assertIsNone(self.p.credential(page))                  # the user has not agreed yet
        page.url = self.DONE
        cred = self.p.credential(page)
        self.assertEqual(cred["token"], TOKEN)
        self.assertGreater(cred["expires"], time.time() + 2000000)
        self.assertEqual(len(cred["cookies"]), 4)                   # what pan.baidu.com had is kept
        json.dumps(cred)

    def test_no_token_in_address(self):
        self.assertIsNone(self.p.credential(Page("https://openapi.baidu.com/oauth/2.0/login_success#error=denied")))

    def test_account(self):
        site = self.site(("method=uinfo", answer({"errno": 0, "netdisk_name": "小明", "baidu_name": "xm"})))
        saved = []
        session = base.Session({"token": TOKEN}, saved.append)
        self.assertEqual(self.p.account(session), "小明")
        self.assertEqual(self.p.account(session), "小明")
        self.assertEqual((len(site.asked), len(saved)), (1, 1))


class Own(Case):
    def test_list_pages_and_folder(self):
        site = self.site(("method=list", [answer({"errno": 0, "list": [entry(n, f"f{n}") for n in range(1000)]}),
                                          answer({"errno": 0, "list": [entry(2000, "课件", 0, 1)]})]))
        items = self.p.list(signed_in(), None)
        self.assertEqual(len(items), 1001)
        self.assertTrue(items[-1].folder)
        self.assertIn("dir=%2F&", site.asked[0]["url"])
        self.assertIn("start=1000", site.asked[1]["url"])
        self.p.list(signed_in(), None, items[-1])
        self.assertIn("dir=%2F" + urllib.parse.quote("课件"), site.asked[2]["url"])
        self.assertEqual(site.asked[0]["headers"]["User-Agent"], "pan.baidu.com")

    def test_link_is_open_when_the_cdn_address_holds_no_token(self):
        site = self.site(METAS, REDIRECT, FINAL)
        link = self.p.link(signed_in(), None, base.Item(1, "a.zip", 10))
        self.assertEqual((link.url, link.open, link.size, link.connections), (CDN, True, 10, baidu.CONNECTIONS))
        self.assertEqual((link.headers, link.cookies), ({"User-Agent": "pan.baidu.com"}, []))
        self.assertEqual(site.to("d.pcs.baidu.com")[0]["headers"]["Range"], "bytes=0-0")

    def test_link_is_not_open_with_a_token_in_it(self):
        self.site(METAS, ("d.pcs.baidu.com", answer(b"x", 206)))
        self.assertFalse(self.p.link(signed_in(), None, base.Item(1, "a.zip", 10)).open)
        self.site(METAS, ("d.pcs.baidu.com/file/abc?", answer(b"", 302, CDN + "&access_token=" + TOKEN)), FINAL)
        self.assertFalse(self.p.link(signed_in(), None, base.Item(1, "a.zip", 10)).open)


class Errors(Case):
    def test_own(self):
        self.fails("pan_login", self.p.list, base.Session(), None)
        self.fails("pan_login", self.p.list, base.Session({"token": TOKEN, "expires": 1}), None)
        for errno, key in ((-6, "pan_login"), (111, "pan_login"), (-9, "pan_gone"), (31034, "pan_failed")):
            self.site(("method=list", answer({"errno": errno})))
            self.fails(key, self.p.list, signed_in(), None)

    def test_dlink_refused(self):
        for code, status, key in ((31045, 401, "pan_login"), (31066, 404, "pan_gone"), (31362, 403, "pan_failed")):
            self.site(METAS, ("d.pcs.baidu.com", answer({"error_code": code, "error_msg": "no"}, status)))
            self.fails(key, self.p.link, signed_in(), None, base.Item(1, "a", 1))
        self.site(METAS, ("d.pcs.baidu.com", answer(b"<html>", 403)))
        self.fails("pan_failed", self.p.link, signed_in(), None, base.Item(1, "a", 1))

    def test_share(self):
        share = self.p.recognize(f"https://pan.baidu.com/s/1{SURL}?pwd=a1b2")
        for errno, key in ((-9, "pan_code"), (-12, "pan_code"), (105, "pan_gone"), (-62, "pan_verify"),
                           (9019, "pan_verify"), (2, "pan_failed")):
            self.p = baidu.Baidu()
            self.site(("/share/verify", answer({"errno": errno})), ("pan.baidu.com/", answer(b"")))
            error = self.fails(key, self.p.list, base.Session(), share)
            if key == "pan_verify":
                self.assertEqual(error.values["url"], f"https://pan.baidu.com/s/1{SURL}?pwd=a1b2")
        for errno, key in ((140, "pan_gone"), (117, "pan_gone"), (-21, "pan_gone"), (-9, "pan_code")):
            self.site(("/share/list", answer({"errno": errno})), ("pan.baidu.com/", answer(b"")))
            self.fails(key, self.p.list, base.Session(), self.p.recognize(f"https://pan.baidu.com/s/1{SURL}"))


class Shares(Case):
    LIST = {"errno": 0, "share_id": 555, "uk": 777, "list": [
        {"fs_id": "9", "server_filename": "a.zip", "size": "10", "isdir": "0", "path": "/s/a.zip"},
        {"fs_id": "8", "server_filename": "dir", "size": "0", "isdir": "1", "path": "/s/dir"}]}
    ITEM = base.Item(9, "a.zip", 10, extra={"path": "/s/a.zip", "shareid": "555", "uk": "777"})
    START = (("/share/verify", answer({"errno": 0, "randsk": "ab%2Fcd"})),
             ("gettemplatevariable", answer({"errno": 0, "result": {"bdstoken": "bt"}})),
             ("/share/tplconfig", answer({"errno": 0, "data": {"sign": "sg", "timestamp": 5}})))

    def share(self):
        return self.p.recognize(f"https://pan.baidu.com/s/1{SURL}?pwd=a1b2")

    def test_list_without_sign_in(self):
        site = self.site(("/share/verify", answer({"errno": 0, "randsk": "ab%2Fcd"})), ("/share/list", answer(self.LIST)),
                         ("pan.baidu.com/", answer(b"", cookies=[("BAIDUID", "visitor")])))
        self.assertFalse(self.p.share_needs_login)
        items = self.p.list(base.Session(), self.share())
        self.assertEqual([(i.id, i.name, i.size, i.folder) for i in items], [("9", "a.zip", 10, False), ("8", "dir", 0, True)])
        self.assertEqual(items[0].extra, self.ITEM.extra)
        asked = site.to("/share/list")[0]
        self.assertEqual(asked["cookies"], {"BAIDUID": "visitor", "BDCLND": "ab%2Fcd"})
        self.assertIn(f"shorturl={SURL}&", asked["url"])
        self.assertIn("root=1", asked["url"])
        self.assertEqual(site.to("/share/verify")[0]["form"]["pwd"], "a1b2")
        self.p.list(base.Session(), self.share(), items[1])
        self.assertIn("dir=%2Fs%2Fdir", site.to("/share/list")[1]["url"])
        self.assertEqual(len(site.to("/share/verify")), 1)          # the key is kept

    def test_kept_key_runs_out(self):
        site = self.site(("/share/verify", answer({"errno": 0, "randsk": "k"})),
                         ("/share/list", [answer(self.LIST), answer({"errno": -9}), answer(self.LIST)]))
        self.p.list(signed_in(), self.share())
        self.assertEqual(len(self.p.list(signed_in(), self.share())), 2)
        self.assertEqual(len(site.to("/share/verify")), 2)

    def test_link_needs_sign_in(self):
        self.fails("pan_login", self.p.link, base.Session(), self.share(), self.ITEM)
        self.fails("pan_login", self.p.link, base.Session({"token": TOKEN}), self.share(), self.ITEM)

    def test_link_direct(self):
        site = self.site(*self.START, REDIRECT, FINAL, (
            "/api/sharedownload", answer({"errno": 0, "list": [{"dlink": "https://d.pcs.baidu.com/file/abc?fid=9"}]})))
        link = self.p.link(signed_in(), self.share(), self.ITEM)
        self.assertEqual((link.url, link.open, link.size), (CDN, True, 10))
        asked = site.to("/api/sharedownload")[0]
        self.assertEqual(json.loads(asked["form"]["extra"]), {"sekey": "ab/cd"})
        self.assertEqual((asked["form"]["uk"], asked["form"]["primaryid"], asked["form"]["fid_list"]), ("777", "555", "[9]"))
        self.assertEqual(asked["cookies"]["STOKEN"], "secret-stoken")      # pan.baidu.com's, not passport's
        self.assertIn("sign=sg", asked["url"])
        self.assertFalse(site.to("/share/transfer"))

    def test_link_saves_the_file_first(self):
        site = self.site(
            *self.START, METAS, REDIRECT, FINAL,
            ("/api/sharedownload", answer({"errno": 0, "list": "ZW5jcnlwdGVk"})),
            ("method=list", answer({"errno": -9})), ("method=create", answer({"errno": 0})),
            ("/share/transfer", answer({"errno": 0, "extra": {"list": [{"to_fs_id": 4242}]}})))
        link = self.p.link(signed_in(), self.share(), self.ITEM)
        self.assertTrue(link.open)
        self.assertEqual([a["form"]["path"] for a in site.to("method=create")], ["/PinDown", "/PinDown/555"])
        self.assertEqual(site.to("/share/transfer")[0]["form"], {"fsidlist": "[9]", "path": "/PinDown/555"})
        self.assertIn("4242", urllib.parse.unquote(site.to("method=filemetas")[0]["url"]))
        self.assertFalse([a for a in site.asked if "delete" in a["url"] or "filemanager" in a["url"]])

    def test_saved_file_is_not_saved_again(self):
        site = self.site(*self.START, METAS, REDIRECT, FINAL, ("/api/sharedownload", answer({"errno": 118})),
                         ("method=list", answer({"errno": 0, "list": [entry(4242, "a.zip", 10)]})))
        self.p.link(signed_in(), self.share(), self.ITEM)
        self.assertFalse(site.to("/share/transfer"))

    def test_human_check_is_not_gone_around(self):
        for errno in (-20, 9019):
            site = self.site(*self.START, ("/api/sharedownload", answer({"errno": errno})))
            self.fails("pan_verify", self.p.link, signed_in(), self.share(), self.ITEM)
            self.assertFalse(site.to("/share/transfer") + site.to("method=list"))

    def test_save_refused(self):
        for body, key in (({"errno": -10}, "pan_space"), ({"errno": 12, "info": [{"errno": -32}]}, "pan_space"),
                          ({"errno": 120}, "pan_member"), ({"errno": -6}, "pan_login"), ({"errno": -62}, "pan_verify"),
                          ({"errno": 111}, "pan_failed")):
            self.site(*self.START, ("/api/sharedownload", answer({"errno": 0, "list": "x"})),
                      ("method=list", answer({"errno": 0, "list": []})), ("/share/transfer", answer(body)))
            self.fails(key, self.p.link, signed_in(), self.share(), self.ITEM)

    def test_web_sign_in_ended(self):
        self.site(("/share/verify", answer({"errno": 0, "randsk": "k"})), ("gettemplatevariable", answer({"errno": -6})))
        self.fails("pan_login", self.p.link, signed_in(), self.share(), self.ITEM)


class Written(Case):
    def test_kept_link_holds_nothing_secret(self):
        p = netdisk.provider("baidu")
        share = p.recognize(f"https://pan.baidu.com/s/1{SURL}")
        share.code = "a1b2"
        kept = netdisk.write("baidu", share, Shares.ITEM)
        _, back, item = netdisk.read(kept)
        self.assertEqual((back.sid, back.code, item.id, item.extra), (SURL, "a1b2", "9", Shares.ITEM.extra))


if __name__ == "__main__":
    unittest.main()
