# SPDX-License-Identifier: AGPL-3.0-or-later
"""Aliyun Drive, with made-up answers of the site. No network."""
import email.message
import hashlib
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import netdisk  # noqa: E402
from app.net import UserError  # noqa: E402
from app.netdisk import _secp256k1, aliyun, base  # noqa: E402

FILE = {"file_id": "f1", "name": "a.bin", "size": 10, "type": "file", "content_hash": "aa11"}
DIR = {"file_id": "d1", "name": "folder", "type": "folder"}
SIGNED = "https://cn-beijing-data.aliyundrive.net/x?x-oss-signature=s"


class Fake:
    """Stands in for base.request: `routes` maps a part of the address to an answer, a list of answers or a function."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
        self.calls.append((url, data, headers or {}))
        for part, answer in self.routes.items():
            if part in url:
                if isinstance(answer, list):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                if callable(answer):
                    answer = answer(data, headers)
                status, body = answer if isinstance(answer, tuple) else (200, answer)
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                return base.Response(status, email.message.Message(), raw, url)
        raise AssertionError("unexpected request " + url)

    def to(self, part):
        return [c for c in self.calls if part in c[0]]


def session(**cred):
    saved = []
    cred = {"access_token": "AT", "refresh_token": "RT", "expires": time.time() + 3600, "user_id": "u1",
            "drive_id": "backup", "resource_drive_id": "res", "nick_name": "n", **cred}
    s = base.Session(cred, lambda c: saved.append(dict(c)))
    s.saved = saved
    return s


TOKEN = {"get_share_token": {"share_token": "ST", "expires_in": 7200}}


class Case(unittest.TestCase):
    def setUp(self):
        self.p = aliyun.Aliyun()
        self.share = self.p.recognize("https://www.alipan.com/s/AbCdEf12345?pwd=ab12")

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
        for url in ("https://www.alipan.com/s/AbCdEf12345", "https://www.aliyundrive.com/s/AbCdEf12345/folder/6abc",
                    "https://alipan.com/s/AbCdEf12345?password=ab12"):
            self.assertEqual(self.p.recognize(url).sid, "AbCdEf12345", url)
        self.assertEqual(self.share.code, "ab12")
        for url in ("https://www.alipan.com/drive", "https://evil.com/s/AbCdEf12345", "https://pan.baidu.com/s/1abc"):
            self.assertIsNone(self.p.recognize(url), url)

    def test_code_written_next_to_the_link(self):
        share = netdisk.find("https://www.alipan.com/s/AbCdEf12345 提取码: x9y8")[0]
        self.assertEqual((share.provider, share.code), ("aliyun", "x9y8"))


class Page:
    def __init__(self, url, kept, cookies=()):
        self.url, self.kept, self._cookies = url, kept, list(cookies)

    def js(self, code):
        return self.kept

    def cookies(self):
        return self._cookies


class Credential(Case):
    kept = {"access_token": "AT", "refresh_token": "RT", "user_id": "u1", "nick_name": "N", "default_drive_id": "d",
            "expire_time": "2999-01-01T00:00:00Z"}

    def test_signed_in(self):
        cookie = {"name": "cna", "value": "dev%2Fice", "domain": ".alipan.com"}
        cred = self.p.credential(Page("https://www.alipan.com/drive", json.dumps(self.kept), [cookie]))
        self.assertEqual((cred["access_token"], cred["refresh_token"], cred["drive_id"], cred["device_id"]),
                         ("AT", "RT", "d", "dev/ice"))

    def test_not_yet(self):
        self.assertIsNone(self.p.credential(Page("https://www.alipan.com/", None)))
        self.assertIsNone(self.p.credential(Page("https://passport.alipan.com/login", json.dumps(self.kept))))
        self.assertIsNone(self.p.credential(Page("https://www.alipan.com/", "not json")))
        old = {**self.kept, "expire_time": "2020-01-01T00:00:00Z"}
        self.assertIsNone(self.p.credential(Page("https://www.alipan.com/drive", json.dumps(old))))


class Tokens(Case):
    def test_renews_and_keeps(self):
        f = self.fake({"account/token": {"access_token": "AT2", "refresh_token": "RT2", "expires_in": 7200},
                       "file/list": {"items": [FILE]}})
        first, second = session(expires=0), session(expires=0)
        self.p.list(first, None, base.Item("d1", "x", folder=True, extra={"drive": "res"}))
        self.assertEqual(first.saved[-1]["refresh_token"], "RT2")
        self.assertEqual(f.to("file/list")[0][2]["Authorization"], "Bearer AT2")
        # another copy of the old sign-in gets the same new tokens without spending the refresh token again
        self.assertEqual(self.p._token(second), "AT2")
        self.assertEqual(len(f.to("account/token")), 1)

    def test_refused_token_is_renewed_once(self):
        f = self.fake({"account/token": {"access_token": "AT2", "refresh_token": "RT2", "expires_in": 7200},
                       "file/list": [(401, {"code": "AccessTokenInvalid", "message": "x"}), {"items": []}]})
        self.p.list(session(), None, base.Item("d1", "x", folder=True, extra={"drive": "res"}))
        self.assertEqual(len(f.to("file/list")), 2)

    def test_ended(self):
        self.fake({"account/token": (400, {"code": "InvalidParameter.RefreshToken", "message": ""})})
        self.raises("pan_login", self.p.list, session(expires=0), None)
        self.raises("pan_login", self.p.list, base.Session(), None)


class Lists(Case):
    def test_share_as_visitor_with_pages(self):
        f = self.fake({**TOKEN, "list_by_share": [{"items": [DIR], "next_marker": "m"}, {"items": [FILE]}]})
        items = self.p.list(base.Session(), self.share)
        self.assertEqual([(i.id, i.folder, i.size) for i in items], [("d1", True, 0), ("f1", False, 10)])
        self.assertEqual(items[1].extra, {"sha1": "AA11"})
        call = f.to("list_by_share")[0]
        self.assertEqual((call[1]["parent_file_id"], call[2]["x-share-token"]), ("root", "ST"))
        self.assertNotIn("Authorization", call[2])
        self.assertEqual(f.to("get_share_token")[0][1], {"share_id": "AbCdEf12345", "share_pwd": "ab12"})

    def test_share_link_to_a_folder(self):
        f = self.fake({**TOKEN, "list_by_share": {"items": []}})
        self.p.list(None, self.p.recognize("https://www.alipan.com/s/AbCdEf12345/folder/6abc"))
        self.assertEqual(f.to("list_by_share")[0][1]["parent_file_id"], "6abc")

    def test_own_top_shows_both_drives(self):
        f = self.fake({"file/list": {"items": [FILE]}})
        s = session(drives_asked=True)
        top = self.p.list(s, None)
        self.assertEqual([i.name for i in top], ["资源库", "备份盘"])
        inside = self.p.list(s, None, top[0])
        self.assertEqual((inside[0].extra["drive"], f.to("file/list")[0][1]["parent_file_id"]), ("res", "root"))
        json.dumps([i.extra for i in top + inside])

    def test_one_drive(self):
        self.fake({"file/list": {"items": [FILE]}, "user/get": {"user_id": "u1", "default_drive_id": "d"}})
        items = self.p.list(session(drive_id="", resource_drive_id=""), None)
        self.assertEqual(items[0].id, "f1")

    def test_device_signature_only_when_asked_for(self):
        f = self.fake({"create_session": {"result": True, "success": True},
                       "file/list": [(400, {"code": "DeviceSessionSignatureInvalid", "message": "x"}), {"items": []}]})
        s = session()
        self.p.list(s, None, base.Item("d1", "x", folder=True, extra={"drive": "res"}))
        headers = f.to("file/list")[1][2]
        self.assertEqual(headers["X-Signature"], s.cred["signature"])
        self.assertEqual(headers["X-Device-Id"], s.cred["device_id"])
        self.assertEqual(len(s.cred["signature"]), 130)
        self.assertEqual(f.to("create_session")[0][1]["pubKey"], _secp256k1.public_key(int(s.cred["device_key"], 16)))
        self.assertEqual(s.saved[-1]["signature"], s.cred["signature"])


class Links(Case):
    item = base.Item("f1", "a.bin", 10, extra={"sha1": "AA11"})

    def test_own(self):
        self.fake({"get_download_url": {"url": SIGNED, "size": 10}})
        link = self.p.link(session(), None, base.Item("f1", "a.bin", 10, extra={"drive": "res"}))
        self.assertEqual((link.url, link.open, link.cookies, link.size), (SIGNED, True, [], 10))
        self.assertEqual(link.headers["Referer"], "https://www.alipan.com/")

    def test_share_direct(self):
        f = self.fake({**TOKEN, "get_share_link_download_url": {"download_url": SIGNED}})
        self.assertEqual(self.p.link(session(), self.share, self.item).url, SIGNED)
        self.assertFalse(f.to("batch"))

    def test_share_needs_sign_in(self):
        self.fake({})
        self.raises("pan_login", self.p.link, base.Session(), self.share, self.item)

    def saving(self, listing, batch):
        return self.fake({**TOKEN, "get_share_link_download_url": (410, b""),
                          "createWithFolders": lambda data, h: {"file_id": "dir-" + data["name"]},
                          "file/list": listing, "adrive/v4/batch": batch, "get_download_url": {"url": SIGNED}})

    def test_share_saved_once_and_nothing_deleted(self):
        copy = {"file_id": "f1", "name": "a.bin", "size": 10, "type": "file", "content_hash": "AA11", "file_id": "c1"}
        f = self.saving([{"items": []}, {"items": [copy]}],
                        {"responses": [{"id": "0", "status": 201, "body": {"file_id": "c1"}}]})
        s = session(drives_asked=True)
        for _ in range(2):
            self.assertEqual(self.p.link(s, self.share, self.item).url, SIGNED)
        self.assertEqual(len(f.to("batch")), 1)
        made = [c[1]["name"] for c in f.to("createWithFolders")]
        self.assertEqual(made[:2], ["PinDown", "AbCdEf12345"])
        body = f.to("batch")[0][1]["requests"][0]["body"]
        self.assertEqual((body["to_drive_id"], body["to_parent_file_id"]), ("res", "dir-AbCdEf12345"))
        self.assertEqual(f.to("get_download_url")[0][1]["file_id"], "c1")
        self.assertFalse([c for c in f.calls if "trash" in c[0] or "delete" in c[0]])

    def test_no_space(self):
        self.saving({"items": []}, {"responses": [{"id": "0", "status": 400,
                                                   "body": {"code": "QuotaExhausted.Drive", "message": "full"}}]})
        self.raises("pan_space", self.p.link, session(drives_asked=True), self.share, self.item)


class Errors(Case):
    def test_keys(self):
        for status, code, key in ((404, "NotFound.ShareLink", "pan_gone"), (400, "ShareLink.Cancelled", "pan_gone"),
                                  (400, "InvalidResource.SharePwd", "pan_code"), (403, "NeedCaptcha", "pan_verify"),
                                  (400, "SomethingElse", "pan_failed")):
            self.p = aliyun.Aliyun()
            with mock.patch.object(base, "request", Fake({"get_share_token": (status, {"code": code, "message": "m"})})):
                error = self.raises(key, self.p.list, base.Session(), self.share)
            if key == "pan_verify":
                self.assertEqual(error.values["url"], self.share.url)

    def test_slider_page(self):
        self.fake({"get_share_token": (200, b"<html>_____tmd_____/punish</html>")})
        self.raises("pan_verify", self.p.list, base.Session(), self.share)

    def test_signature_problem_is_not_a_human_check(self):
        self.assertEqual(aliyun._refusal(400, {"code": "DeviceSessionSignatureInvalid", "message": "m"}).key, "pan_failed")


class Curve(unittest.TestCase):
    def test_known_vector(self):
        # the widely published RFC 6979 vector for secp256k1: key 1, SHA-256, "Satoshi Nakamoto"
        r, s, v = _secp256k1.sign(1, b"Satoshi Nakamoto")
        self.assertEqual(f"{r:064x}", "934b1ea10a4b3c1757e2b0c017d0b6143ce3c9a7e6a4a49860d7a6ab210ee3d8")
        self.assertEqual(f"{s:064x}", "2442ce9d2b916064108014783e923ec36b49743e2ffa1c4496f01a512aafd9e5")
        self.assertIn(v, (0, 1))

    def test_public_key(self):
        self.assertEqual(_secp256k1.public_key(2)[:66],
                         "04c6047f9441ed7d6d3045406e95c07cd85c778e4b8cef3ca7abac09b95c709ee5")
        self.assertIsNone(_secp256k1.multiply(_secp256k1.N))

    def test_recovery_number(self):
        n, p = _secp256k1.N, _secp256k1.P
        for d in (7, 123456789, n - 5):
            message = b"x%d" % d
            r, s, v = _secp256k1.sign(d, message)
            self.assertLessEqual(s, n // 2)
            x = r + (n if v & 2 else 0)
            y = pow(x ** 3 + 7, (p + 1) // 4, p)
            if y & 1 != v & 1:
                y = p - y
            e = int.from_bytes(hashlib.sha256(message).digest(), "big")
            w = pow(r, -1, n)
            found = _secp256k1.add(_secp256k1.multiply(s * w % n, (x, y)), _secp256k1.multiply(-e * w % n))
            self.assertEqual(found, _secp256k1.multiply(d))


if __name__ == "__main__":
    unittest.main()
