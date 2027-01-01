# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tianyi Cloud, with made-up answers of the site. No network."""
import email.message
import json
import os
import sys
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import netdisk  # noqa: E402
from app.net import UserError  # noqa: E402
from app.netdisk import base, tianyi  # noqa: E402

CDN = "https://media.example.ctyunxs.cn/f?Signature=s&token=t"
DOWN = "//download.cloud.189.cn/file/downloadFile.action?sk=K&amp;sig=1"
FILE = {"id": 123456789012345678, "name": "a.bin", "size": 10, "md5": "abc"}
INFO = {"res_code": 0, "shareId": 55, "fileId": "900", "isFolder": True, "needAccessCode": 1, "shareMode": 1}


def reply(status=200, body=None, headers=(), url=""):
    message = email.message.Message()
    for name, value in headers:
        message[name] = value
    raw = body if isinstance(body, bytes) else json.dumps(body if body is not None else {}).encode()
    return base.Response(status, message, raw, url)


class Fake:
    """Stands in for base.request: `routes` maps a part of the address to an answer, a list of answers or a function."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
        sent = {**(params or {}), **(form or {})}
        self.calls.append((url, sent, headers or {}, dict(cookies or {})))
        for part, answer in self.routes.items():
            if part in url:
                if isinstance(answer, list):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                if callable(answer):
                    answer = answer(sent, cookies)
                return answer if isinstance(answer, base.Response) else reply(body=answer)
        raise AssertionError("unexpected request " + url)

    def to(self, part):
        return [c for c in self.calls if part in c[0]]


def session():
    saved = []
    s = base.Session({"cookies": {"COOKIE_LOGIN_USER": "C1"}, "name": "n"}, lambda c: saved.append(dict(c["cookies"])))
    s.saved = saved
    return s


def redirect(url):
    return reply(302, b"", [("Location", url)])


def listing(files=(), folders=()):
    return {"res_code": 0, "fileListAO": {"count": len(files) + len(folders), "fileList": list(files),
                                          "folderList": list(folders)}}


class Case(unittest.TestCase):
    def setUp(self):
        self.p = tianyi.Tianyi()
        self.share = self.p.recognize("https://cloud.189.cn/t/AbCdEf123456?accessCode=ab12")
        patch = mock.patch.object(tianyi.time, "sleep")
        patch.start()
        self.addCleanup(patch.stop)

    def fake(self, routes):
        f = Fake(routes)
        patch = mock.patch.object(base, "request", f)
        patch.start()
        self.addCleanup(patch.stop)
        return f

    def raises(self, key, call, *args):
        with self.assertRaises(UserError) as caught:
            call(*args)
        self.assertEqual(caught.exception.key, key, caught.exception.values)
        return caught.exception


class Recognize(Case):
    def test_links(self):
        for url in ("https://cloud.189.cn/t/AbCdEf123456", "https://cloud.189.cn/web/share?code=AbCdEf123456",
                    "https://h5.cloud.189.cn/share.html#/t/AbCdEf123456",
                    "https://cloud.189.cn/t/AbCdEf123456%EF%BC%88%E8%AE%BF%E9%97%AE%E7%A0%81%EF%BC%9Az9x8%EF%BC%89"):
            self.assertEqual(self.p.recognize(url).sid, "AbCdEf123456", url)
        self.assertEqual(self.p.recognize(url).code, "z9x8")
        self.assertEqual(self.share.code, "ab12")
        for url in ("https://cloud.189.cn/web/main", "https://evil.cn/t/AbCdEf123456", "https://189.cn/t/AbCdEf"):
            self.assertIsNone(self.p.recognize(url), url)

    def test_code_written_next_to_the_link(self):
        for text in ("https://cloud.189.cn/t/AbCdEf123456（访问码：x9y8）", "https://cloud.189.cn/t/AbCdEf123456 (访问码:x9y8)"):
            share = netdisk.find(text)[0]
            self.assertEqual((share.sid, share.code), ("AbCdEf123456", "x9y8"), text)


class Page:
    def __init__(self, url, cookies):
        self.url, self._cookies = url, cookies

    def cookies(self):
        return self._cookies


def cookie(name, value, domain=".cloud.189.cn"):
    return {"name": name, "value": value, "domain": domain, "path": "/", "secure": False}


class Credential(Case):
    def test_signed_in(self):
        f = self.fake({"getUserInfoForPortal": reply(body={"res_code": 0, "nickName": "N"},
                                                     headers=[("Set-Cookie", "COOKIE_LOGIN_USER=C2; Path=/")])})
        cred = self.p.credential(Page("https://cloud.189.cn/web/main/", [
            cookie("COOKIE_LOGIN_USER", "C1"), cookie("other", "x", "open.e.189.cn")]))
        self.assertEqual(cred, {"cookies": {"COOKIE_LOGIN_USER": "C2"}, "name": "N"})
        self.assertNotIn("other", f.calls[0][3])

    def test_not_yet(self):
        f = self.fake({"getUserInfoForPortal": reply(400, {"errorCode": "InvalidSessionKey", "errorMsg": "null"})})
        self.assertIsNone(self.p.credential(Page("https://open.e.189.cn/login", [cookie("COOKIE_LOGIN_USER", "old")])))
        self.assertIsNone(self.p.credential(Page("https://cloud.189.cn/web/", [cookie("JSESSIONID", "j")])))
        self.assertFalse(f.calls)
        old = Page("https://cloud.189.cn/web/", [cookie("COOKIE_LOGIN_USER", "old")])
        self.assertIsNone(self.p.credential(old))
        self.assertIsNone(self.p.credential(old))
        self.assertEqual(len(f.calls), 1)          # an ended sign-in is not asked about every second


class Lists(Case):
    def test_share_as_visitor(self):
        f = self.fake({"getShareInfoByCodeV2": INFO, "checkAccessCode": {"res_code": 0, "shareId": 55},
                       "listShareDir": listing([FILE], [{"id": 7, "name": "d"}])})
        items = self.p.list(base.Session(), self.share)
        self.assertEqual([(i.id, i.folder, i.size) for i in items],
                         [("7", True, 0), ("123456789012345678", False, 10)])
        self.assertEqual(items[1].extra, {"md5": "ABC"})
        call = f.to("listShareDir")[0]
        self.assertEqual((call[1]["fileId"], call[1]["shareDirFileId"], call[1]["accessCode"]), ("900", "900", "ab12"))
        self.assertEqual(call[3], {"share_55": "ab12"})
        self.p.list(base.Session(), self.share, items[0])
        self.assertEqual(f.to("listShareDir")[1][1]["fileId"], "7")
        self.assertEqual(len(f.to("getShareInfoByCodeV2")), 1)

    def test_pages(self):
        many = [{"id": n, "name": str(n), "size": 1} for n in range(70)]
        f = self.fake({"listFiles": lambda p, c: {"res_code": 0, "fileListAO": {
            "count": 70, "fileList": many[(p["pageNum"] - 1) * 60:p["pageNum"] * 60]}}})
        self.assertEqual(len(self.p.list(session(), None)), 70)
        self.assertEqual(len(f.calls), 2)
        self.assertEqual(f.calls[0][1]["folderId"], "-11")

    def test_missing_or_wrong_code(self):
        self.fake({"getShareInfoByCodeV2": INFO,
                   "checkAccessCode": reply(400, {"res_code": "ShareAccessCodeNotMatch", "res_message": "no"})})
        self.raises("pan_code", self.p.list, base.Session(), self.p.recognize("https://cloud.189.cn/t/AbCdEf123456"))
        self.raises("pan_code", self.p.list, base.Session(), self.share)

    def test_not_signed_in(self):
        self.fake({})
        self.raises("pan_login", self.p.list, base.Session(), None)
        self.raises("pan_login", self.p.link, base.Session(), self.share, base.Item("1", "a"))

    def test_renewed_cookie_is_kept(self):
        self.fake({"listFiles": reply(body=listing(), headers=[
            ("Set-Cookie", "COOKIE_LOGIN_USER=C2; Domain=.cloud.189.cn"), ("Set-Cookie", "other=1")])})
        s = session()
        self.p.list(s, None)
        self.assertEqual(s.cred["cookies"], {"COOKIE_LOGIN_USER": "C2"})
        self.assertEqual(s.saved[-1], {"COOKIE_LOGIN_USER": "C2"})


class Links(Case):
    item = base.Item("123", "a.bin", 10, extra={"md5": "ABC"})

    def test_own_goes_to_the_storage(self):
        f = self.fake({"getFileDownloadUrl": {"res_code": 0, "fileDownloadUrl": DOWN},
                       "download.cloud.189.cn": redirect(CDN), "ctyunxs.cn": reply(206, b"x")})
        link = self.p.link(session(), None, self.item)
        self.assertEqual((link.url, link.open, link.cookies, link.connections, link.size), (CDN, True, [], 32, 10))
        hop = f.to("downloadFile")[0]
        self.assertEqual(hop[0], "https://download.cloud.189.cn/file/downloadFile.action?sk=K&sig=1")
        self.assertEqual(hop[3], {})               # no cookies unless the address asks for them

    def test_address_without_redirect_is_not_open(self):
        self.fake({"getFileDownloadUrl": {"res_code": 0, "fileDownloadUrl": DOWN},
                   "downloadFile": reply(206, b"x")})
        self.assertFalse(self.p.link(session(), None, self.item).open)

    def test_address_that_needs_cookies(self):
        self.fake({"getFileDownloadUrl": {"res_code": 0, "fileDownloadUrl": DOWN},
                   "downloadFile": lambda p, cookies: reply(206, b"x") if cookies else reply(403, b"")})
        link = self.p.link(session(), None, self.item)
        self.assertFalse(link.open)
        self.assertEqual(link.cookies, [{"name": "COOKIE_LOGIN_USER", "value": "C1", "domain": ".189.cn", "path": "/"}])
        self.assertNotIn("Cookie", link.headers)

    def routes(self, **more):
        def address(params, cookies):
            if "shareId" in params:
                return reply(400, {"res_code": "ShareNotFoundFlatDir", "res_message": "save it"})
            return reply(body={"res_code": 0, "fileDownloadUrl": CDN})
        return {"getShareInfoByCodeV2": INFO, "checkAccessCode": {"res_code": 0, "shareId": 55},
                "getFileDownloadUrl": address, "ctyunxs.cn": reply(200, b""), **more}

    def test_share_saved_once_and_nothing_deleted(self):
        saved = []

        def files(params, cookies):
            if params["folderId"] == "-11":
                return listing()
            if params["folderId"] == "P":
                return listing()
            return listing(saved)

        def task(form, cookies):
            saved.append({"id": "c1", "name": "a.bin", "size": 10, "md5": "abc"})
            return {"res_code": 0, "taskId": "T"}

        f = self.fake(self.routes(
            listFiles=files, createFolder=lambda form, c: {"res_code": 0, "id": "P" if form["folderName"] == "PinDown"
                                                           else "S"},
            createBatchTask=task, checkBatchTask=[{"res_code": 0, "taskStatus": 3}, {"res_code": 0, "taskStatus": 4}]))
        s = session()
        for _ in range(2):
            self.assertEqual(self.p.link(s, self.share, self.item).url, CDN)
        self.assertEqual(len(f.to("createBatchTask")), 1)
        form = f.to("createBatchTask")[0][1]
        self.assertEqual((form["type"], form["targetFolderId"], form["shareId"]), ("SHARE_SAVE", "S", "55"))
        self.assertEqual(json.loads(form["taskInfos"])[0]["fileId"], "123")
        self.assertEqual(f.to("getFileDownloadUrl")[-1][1]["fileId"], "c1")
        self.assertEqual(f.to("createFolder")[0][1]["parentFolderId"], "-11")

    def test_no_space(self):
        self.fake(self.routes(listFiles=listing(), createFolder={"res_code": 0, "id": "P"},
                              createBatchTask={"res_code": 0, "taskId": "T"},
                              checkBatchTask={"res_code": 0, "taskStatus": 5, "errorCode": "InsufficientStorageSpace"}))
        self.raises("pan_space", self.p.link, session(), self.share, self.item)

    def test_share_direct(self):
        f = self.fake({"getShareInfoByCodeV2": INFO, "checkAccessCode": {"res_code": 0, "shareId": 55},
                       "getFileDownloadUrl": {"res_code": 0, "fileDownloadUrl": CDN}, "ctyunxs.cn": reply(200, b"")})
        self.assertTrue(self.p.link(session(), self.share, self.item).open)
        self.assertEqual(f.to("getFileDownloadUrl")[0][1]["shareId"], "55")
        self.assertFalse(f.to("createBatchTask"))


class Errors(Case):
    def test_keys(self):
        for status, body, key in (
                (400, {"res_code": "ShareInfoNotFound"}, "pan_gone"),
                (400, {"res_code": "ShareExpiredError"}, "pan_gone"),
                (400, {"errorCode": "InvalidSessionKey", "errorMsg": "x", "success": None}, "pan_login"),
                (400, {"errorCode": "UserDayFlowOverLimited"}, "pan_member"),
                (200, {"res_code": "NeedVerifyCode"}, "pan_verify"),
                (200, {"res_code": "Other", "res_message": "why"}, "pan_failed")):
            with mock.patch.object(base, "request", Fake({"getShareInfo": reply(status, body)})):
                self.raises(key, tianyi.Tianyi().list, base.Session(), self.share)

    def test_redirected_to_sign_in(self):
        self.fake({"listFiles": redirect("https://open.e.189.cn/")})
        self.raises("pan_login", self.p.list, session(), None)


if __name__ == "__main__":
    unittest.main()
