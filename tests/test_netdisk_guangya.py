"""Guangya with the site's answers made up: nothing goes to the network."""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import netdisk                                   # noqa: E402
from app.net import UserError                             # noqa: E402
from app.netdisk import base, guangya                     # noqa: E402

P = guangya.provider


def answer(value, status=200):
    body = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")
    return base.Response(status, {}, body, "")


def ok(data):
    return answer({"code": 0, "msg": "success", "data": data})


def refusal(code, said="", status=200):
    return answer({"code": code, "msg": said}, status)


def entry(n, name, kind=1, size=0):
    return {"fileId": n, "fileName": name, "resType": kind, "fileSize": size}


class Page:
    url = "https://www.guangyapan.com/"

    def __init__(self, value):
        self.value = value

    def js(self, code):
        return self.value

    def cookies(self):
        return []


def stored(**more):
    return json.dumps({"access_token": "A1", "refresh_token": "R1", "token_type": "Bearer",
                       "expires_at": "2099-01-01T00:00:00.000Z", **more})


class Fake(unittest.TestCase):
    def setUp(self):
        P._tokens.clear()
        self.saved = []
        self.session = base.Session({"access_token": "A1", "refresh_token": "R1", "token_type": "Bearer",
                                     "expires_at": time.time() + 3600, "did": "d1", "device": "v1"},
                                    lambda cred: self.saved.append(dict(cred)))
        self.share = P.recognize("https://www.guangyapan.com/s/abc123?code=wxyz")

    def fake(self, *answers):
        asked, left = [], list(answers)

        def request(url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
            asked.append({"url": url, "method": method, "data": data, "headers": headers or {}})
            return left.pop(0)

        patch = mock.patch.object(base, "request", request)
        patch.start()
        self.addCleanup(patch.stop)
        return asked

    def refused(self, key, call, *args):
        with self.assertRaises(UserError) as caught:
            call(*args)
        self.assertEqual(caught.exception.key, key)
        return caught.exception


class Recognize(unittest.TestCase):
    def test_addresses(self):
        share = P.recognize("https://www.guangyapan.com/s/abc_12-3?code=wxyz#/share")
        self.assertEqual((share.sid, share.code), ("abc_12-3", "wxyz"))
        self.assertEqual(netdisk.find("https://www.guangyapan.com/s/abc123 提取码: wxyz")[0].code, "wxyz")
        for url in ("https://www.guangyapan.com/", "https://guangyapan.com.example.org/s/a", "https://www.123pan.com/s/a-b"):
            self.assertIsNone(P.recognize(url), url)


class Credential(unittest.TestCase):
    def test_signed_in(self):
        cred = P.credential(Page({"cred": stored(), "did": "d1", "device": "wdi10." + "a" * 32 + "b" * 32}))
        self.assertEqual((cred["access_token"], cred["refresh_token"], cred["did"], cred["device"]),
                         ("A1", "R1", "d1", "a" * 32))
        json.dumps(cred)

    def test_not_yet(self):
        for value in (None, {"cred": None}, {"cred": "nonsense"}, {"cred": stored(scope="anonymous")},
                      {"cred": stored(expires_at="2000-01-01T00:00:00Z")}):
            self.assertIsNone(P.credential(Page(value)), value)


class Calls(Fake):
    def test_share_pages_without_sign_in(self):
        asked = self.fake(ok({"accessToken": "S1"}),
                          ok({"list": [entry("f1", "folder", 2)], "hasMore": True, "cursor": "c1"}),
                          ok({"list": [entry("f2", "a.bin", 1, 10)], "hasMore": False, "cursor": ""}))
        items = P.list(base.Session(), self.share)
        self.assertEqual([(i.id, i.name, i.folder, i.size) for i in items],
                         [("f1", "folder", True, 0), ("f2", "a.bin", False, 10)])
        self.assertEqual(asked[0]["data"], {"shareId": "abc123", "code": "wxyz"})
        self.assertNotIn("Authorization", asked[1]["headers"])
        self.assertNotIn("cursor", asked[1]["data"])
        self.assertEqual(asked[2]["data"]["cursor"], "c1")
        self.assertNotIn("S1", netdisk.write("guangya", self.share, items[1]))

    def test_own_pages(self):
        asked = self.fake(ok({"list": [entry(str(n), "x") for n in range(100)], "total": 101}),
                          ok({"list": [entry("100", "y")], "total": 101}))
        self.assertEqual(len(P.list(self.session, None, base.Item("p1", "p", folder=True))), 101)
        self.assertEqual([a["data"]["page"] for a in asked], [0, 1])
        self.assertEqual(asked[0]["data"]["parentId"], "p1")
        self.assertEqual(asked[0]["headers"]["Authorization"], "Bearer A1")

    def test_own_needs_sign_in(self):
        self.refused("pan_login", P.list, base.Session(), None)
        self.refused("pan_login", P.account, base.Session())

    def test_links(self):
        asked = self.fake(ok({"signedURL": "https://cdn.example.com/a?sig=1"}))
        link = P.link(self.session, None, base.Item("f2", "a", 10))
        self.assertEqual((link.url, link.open, link.size, link.cookies), ("https://cdn.example.com/a?sig=1", True, 10, []))
        self.assertIn("Android", link.headers["User-Agent"])
        self.assertTrue(asked[0]["url"].endswith("/get_res_download_url"))
        asked = self.fake(ok({"accessToken": "S1"}), ok({"downloadUrl": "https://cdn.example.com/b"}))
        self.assertEqual(P.link(self.session, self.share, base.Item("f3", "b")).url, "https://cdn.example.com/b")
        self.assertEqual(asked[1]["data"], {"fileId": "f3", "accessToken": "S1"})

    def test_share_token_is_asked_again(self):
        P._tokens[("abc123", "wxyz")] = "OLD"
        asked = self.fake(refusal(210), ok({"accessToken": "NEW"}), ok({"list": []}))
        self.assertEqual(P.list(self.session, self.share), [])
        self.assertEqual(asked[2]["data"]["accessToken"], "NEW")

    def test_renews_the_sign_in(self):
        asked = self.fake(refusal(117, "无效token", 401),
                          answer({"access_token": "A2", "refresh_token": "R2", "expires_in": 7200}),
                          ok({"list": [], "total": 0}))
        P.list(self.session, None)
        self.assertEqual(asked[1]["data"]["refresh_token"], "R1")
        self.assertEqual(asked[2]["headers"]["Authorization"], "Bearer A2")
        self.assertEqual((self.saved[-1]["access_token"], self.saved[-1]["refresh_token"]), ("A2", "R2"))

    def test_ended_sign_in(self):
        self.session.cred["expires_at"] = 1
        self.fake(answer({"error": "invalid_grant"}, 400))
        self.refused("pan_login", P.list, self.session, None)
        P._tokens[("abc123", "wxyz")] = "S1"                       # a public share still opens
        asked = self.fake(answer({"error": "invalid_grant"}, 400), ok({"list": []}))
        self.assertEqual(P.list(self.session, self.share), [])
        self.assertNotIn("Authorization", asked[1]["headers"])

    def test_account(self):
        self.fake(answer({"name": "", "phone_number": "+86 13812345678"}))
        self.assertEqual(P.account(self.session), "+86 138****5678")

    def test_errors_opening_a_share(self):
        for code, key in ((209, "pan_code"), (112, "pan_gone"), (201, "pan_gone"), (202, "pan_gone"),
                          (9, "pan_verify"), (999, "pan_failed")):
            P._tokens.clear()
            self.fake(refusal(code, "说法"))
            error = self.refused(key, P.list, base.Session(), self.share)
            if key == "pan_verify":
                self.assertEqual(error.values["url"], self.share.url)
        self.fake(answer(b"<html>", 502))
        self.refused("pan_failed", P.list, base.Session(), self.share)

    def test_errors_fetching(self):
        item = base.Item("f1", "a")
        for session, code, key in ((base.Session(), 207, "pan_login"), (self.session, 207, "pan_member"),
                                   (self.session, 254, "pan_member"), (self.session, 205, "pan_member"),
                                   (self.session, 112, "pan_failed")):
            P._tokens[("abc123", "wxyz")] = "S1"
            self.fake(refusal(code))
            self.refused(key, P.link, session, self.share, item)
        self.fake(ok({}))
        self.refused("pan_failed", P.link, self.session, None, item)


if __name__ == "__main__":
    unittest.main()
