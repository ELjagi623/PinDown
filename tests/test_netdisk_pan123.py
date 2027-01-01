"""123 cloud with the site's answers made up: nothing goes to the network."""
import base64
import json
import sys
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import netdisk                                   # noqa: E402
from app.net import UserError                             # noqa: E402
from app.netdisk import base, pan123                      # noqa: E402

P = pan123.provider


def answer(value, status=200, headers=None):
    body = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")
    return base.Response(status, headers or {}, body, "")


def ok(data):
    return answer({"code": 0, "message": "ok", "data": data})


def jwt(ends):
    part = base64.urlsafe_b64encode(json.dumps({"exp": ends}).encode()).decode().rstrip("=")
    return f"x.{part}.y"


def entry(n, name, kind=0, size=0):
    return {"FileId": n, "FileName": name, "Type": kind, "Size": size, "Etag": f"e{n}", "S3KeyFlag": f"{n}-0"}


class Page:
    url = "https://www.123pan.cn/"

    def __init__(self, value):
        self.value = value

    def js(self, code):
        return self.value

    def cookies(self):
        return []


class Fake(unittest.TestCase):
    def fake(self, *answers):
        asked, left = [], list(answers)

        def request(url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
            asked.append({"url": url, "method": method, "params": params, "data": data, "headers": headers or {}})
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
        for url in ("https://www.123pan.com/s/Ab1c-D2ef", "https://www.123684.com/s/Ab1c-D2ef.html",
                    "https://www.123865.com/s/Ab1c-D2ef", "https://123952.com/s/Ab1c-D2ef",
                    "https://www.123912.com/ps/Ab1c-D2ef", "https://1234.share.123pan.cn/123pan/Ab1c-D2ef"):
            share = P.recognize(url)
            self.assertEqual((share.provider, share.sid, share.code), ("pan123", "Ab1c-D2ef", ""), url)

    def test_code_in_the_address(self):
        self.assertEqual(P.recognize("https://www.123pan.com/s/Ab1c-D2ef?pwd=x1Y2").code, "x1Y2")
        self.assertEqual(P.recognize("https://www.123pan.com/s/Ab1c-D2ef%E6%8F%90%E5%8F%96%E7%A0%81%3Aabcd").code, "abcd")

    def test_code_written_next_to_it(self):
        share = netdisk.find("链接：https://www.123pan.com/s/Ab1c-D2ef?提取码:Qq11")[0]
        self.assertEqual((share.sid, share.code), ("Ab1c-D2ef", "Qq11"))

    def test_others(self):
        for url in ("https://www.123pan.com/", "https://not123pan.com/s/a-b", "https://pan.baidu.com/s/1abc",
                    "ftp://www.123pan.com/s/a-b", "https://123pan.com.example.org/s/a-b"):
            self.assertIsNone(P.recognize(url), url)


class Credential(unittest.TestCase):
    def test_signed_in(self):
        token = jwt(time.time() + 1000)
        cred = P.credential(Page({"token": json.dumps(token), "uuid": "u1"}))
        self.assertEqual(cred, {"token": token, "uuid": "u1"})

    def test_not_yet(self):
        for value in (None, {"token": None, "uuid": None}, {"token": '""'}, {"token": jwt(time.time() - 10)}):
            self.assertIsNone(P.credential(Page(value)))


class Calls(Fake):
    def setUp(self):
        self.session = base.Session({"token": "T0KEN", "uuid": "u1"})
        self.share = P.recognize("https://www.123pan.com/s/Ab1c-D2ef?pwd=abcd")

    def test_share_pages_without_sign_in(self):
        asked = self.fake(ok({"InfoList": [entry(1, "folder", 1)], "Next": "1"}),
                          ok({"InfoList": [entry(2, "a.bin", 0, 10)], "Next": "-1"}))
        items = P.list(base.Session(), self.share)
        self.assertEqual([(i.id, i.name, i.folder, i.size) for i in items], [("1", "folder", True, 0), ("2", "a.bin", False, 10)])
        self.assertEqual(asked[0]["params"]["SharePwd"], "abcd")
        self.assertEqual(asked[1]["params"]["Page"], 2)
        self.assertNotIn("Authorization", asked[0]["headers"])

    def test_own_files_are_signed(self):
        asked = self.fake(ok({"InfoList": [entry(3, "b", 0, 5), {**entry(4, "gone"), "Trashed": True}], "Next": "-1"}))
        folder = base.Item(9, "f", folder=True)
        self.assertEqual([i.name for i in P.list(self.session, None, folder)], ["b"])
        params = asked[0]["params"]
        self.assertEqual(params["parentFileId"], "9")
        extra = [(k, v) for k, v in params.items() if k.isdigit()]
        self.assertEqual(len(extra), 1)
        now, chance, check = extra[0][1].split("-")
        stamp = int(extra[0][0])
        self.assertEqual(int(check), zlib.crc32(f"{now}|{chance}|/api/file/list/new|web|3|{stamp}".encode()))
        self.assertEqual(asked[0]["headers"]["Authorization"], "Bearer T0KEN")

    def test_own_needs_sign_in(self):
        self.refused("pan_login", P.list, base.Session(), None)
        self.refused("pan_login", P.account, base.Session())

    def test_account(self):
        self.fake(ok({"Nickname": "", "Passport": "13812345678"}))
        self.assertEqual(P.account(self.session), "138****5678")

    def test_share_link_through_the_redirector(self):
        inner = "https://dl.example.cn/v3/download?auth=1&auto_redirect=0"
        outer = "https://web.example.cn/download-v2?params=" + base64.b64encode(inner.encode()).decode()
        asked = self.fake(ok({"dispatchList": [{"prefix": "https://web.example.cn"}],
                              "downloadPath": outer[len("https://web.example.cn"):]}),
                          ok({"redirect_url": "https://cdn.example.cn/a.bin?sig=1"}))
        item = base.Item(2, "a.bin", 10, extra={"etag": "e2", "s3": "2-0", "type": 0})
        link = P.link(self.session, self.share, item)
        self.assertEqual(link.url, "https://cdn.example.cn/a.bin?sig=1")
        self.assertEqual(link.headers["Referer"], "https://dl.example.cn/")
        self.assertEqual((link.open, link.size, link.cookies), (True, 10, []))
        self.assertTrue(asked[0]["url"].endswith("/v2/share/download/info"))
        self.assertEqual(asked[0]["data"], {"ShareKey": "Ab1c-D2ef", "FileID": 2, "S3keyFlag": "2-0", "Size": 10, "Etag": "e2"})
        self.assertEqual(asked[1]["url"], inner)
        self.assertNotIn("Authorization", asked[1]["headers"])

    def test_own_link_old_form_and_302(self):
        asked = self.fake(ok({"DownloadUrl": "https://a.example.cn/f?x=1"}),
                          answer(b"", 302, {"Location": "https://b.example.cn/f"}))
        link = P.link(self.session, None, base.Item(5, "c", 1, extra={"etag": "e", "s3": "s", "type": 0}))
        self.assertEqual(link.url, "https://b.example.cn/f")
        self.assertEqual(asked[0]["data"]["fileName"], "c")

    def test_address_that_is_the_file(self):
        self.fake(ok({"DownloadUrl": "https://a.example.cn/f"}), answer(b"\x00\x01", 206))
        self.assertEqual(P.link(self.session, None, base.Item(5, "c")).url, "https://a.example.cn/f")

    def test_errors(self):
        for code, said, key in ((20101, "未登录", "pan_login"), (401, "cookie token is empty", "pan_login"),
                                (5103, "此分享不存在", "pan_gone"), (5103, "提取码错误", "pan_code"),
                                (5104, "分享链接已失效", "pan_gone"), (5113, "您今日下载流量已超出限制", "pan_member"),
                                (1, "请完成安全验证", "pan_verify"), (400, "非法请求，源文件不存在", "pan_gone"),
                                (7, "别的事", "pan_failed")):
            self.fake(answer({"code": code, "message": said, "data": None}))
            error = self.refused(key, P.list, base.Session(), self.share)
            if key == "pan_verify":
                self.assertEqual(error.values["url"], self.share.url)
        self.fake(answer(b"<html>", 502))
        self.refused("pan_failed", P.list, base.Session(), self.share)

    def test_nothing_secret_is_written_down(self):
        self.fake(ok({"InfoList": [entry(1, "a", 0, 1)], "Next": "-1"}))
        item = P.list(self.session, self.share)[0]
        self.assertNotIn("T0KEN", netdisk.write("pan123", self.share, item))


if __name__ == "__main__":
    unittest.main()
