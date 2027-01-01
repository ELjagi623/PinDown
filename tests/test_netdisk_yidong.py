"""China Mobile Cloud, against made-up answers; nothing leaves this computer.  Run: python tests/test_netdisk_yidong.py"""
import base64
import gzip
import json
import os
import sys
import unittest
from email.message import Message
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.net import UserError
from app.netdisk import _aes, base, yidong
from app.netdisk.base import Item, Session

TOKEN = "SECRETTOKEN|1|RCS|1999999999999|x"
AUTH = "Basic " + base64.b64encode(f"pc:13800001234:{TOKEN}".encode()).decode()
CRED = {"authorization": AUTH, "account": "13800001234", "nick": "138****1234", "skey": "SK", "token": "T0KEN",
        "encrypted": "ENC"}
SHARE_URL = "https://yun.139.com/shareweb/#/w/i/2nBxAbCdEfGh"


def response(body, status=200):
    if isinstance(body, (dict, list)):
        body = json.dumps(body, ensure_ascii=False).encode()
    return base.Response(status, Message(), body, "")


class Site:
    """Stands in for base.request. `answers`: {end of the path: a dict, or a function of the request, or a list used up
    one by one}. Share answers are encrypted as the site does it."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __call__(self, url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
        shared = url.startswith(yidong.SHARE)
        path = url[len(yidong.SHARE if shared else yidong.PERSONAL):]
        body = json.loads(yidong.unseal(data.decode()) if shared else data)
        self.asked.append((path, body, headers, data))
        answer = self.answers[path]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(body)
        if isinstance(answer, base.Response):
            return answer
        if shared:
            return response(yidong.seal(json.dumps(answer, ensure_ascii=False)).encode())
        return response(answer)

    def paths(self):
        return [a[0] for a in self.asked]


def ok(data):
    return {"success": True, "code": "0000", "data": data}


def share_ok(data):
    return {"resultCode": "0", "desc": "", "data": data}


def with_site(answers):
    site = Site(answers)
    return site, mock.patch.object(base, "request", site)


class Crypto(unittest.TestCase):
    def test_fips_197(self):
        plain = bytes.fromhex("00112233445566778899aabbccddeeff")
        for bits, want in ((128, "69c4e0d86a7b0430d8cdb78070b4c55a"), (192, "dda97ca4864cdfe06eaf70a0ec0d7191"),
                           (256, "8ea2b7ca516745bfeafc49904b496089")):
            key = bytes(range(bits // 8))
            sealed = _aes.cbc_encrypt(key, bytes(16), plain)
            self.assertEqual(sealed[:16].hex(), want)
            self.assertEqual(_aes.cbc_decrypt(key, bytes(16), sealed), plain)

    def test_sp800_38a_cbc(self):
        key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
        iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
        plain = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51")
        want = "7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2"
        self.assertEqual(_aes.cbc_encrypt(key, iv, plain)[:32].hex(), want)
        self.assertEqual(_aes.cbc_decrypt(key, iv, _aes.cbc_encrypt(key, iv, plain)), plain)

    def test_lengths_and_padding(self):
        for n in (0, 1, 15, 16, 17, 100):
            data = os.urandom(n)
            sealed = _aes.cbc_encrypt(b"k" * 16, b"v" * 16, data)
            self.assertEqual(len(sealed), n // 16 * 16 + 16)
            self.assertEqual(_aes.cbc_decrypt(b"k" * 16, b"v" * 16, sealed), data)
        with self.assertRaises(ValueError):
            _aes.cbc_decrypt(b"k" * 16, b"v" * 16, b"short")

    def test_envelope(self):
        sealed = yidong.seal('{"a":"中"}', iv=bytes(16))
        self.assertEqual(base64.b64decode(sealed)[:16], bytes(16))
        self.assertEqual(yidong.unseal(sealed), '{"a":"中"}')
        self.assertIsNone(yidong.unseal('{"resultCode":"0"}'))
        iv = bytes(16)
        packed = base64.b64encode(iv + _aes.cbc_encrypt(yidong.SHARE_KEY, iv, gzip.compress(b'{"z":1}'))).decode()
        self.assertEqual(yidong.unseal(packed), '{"z":1}')

    def test_signature(self):            # the expected value was made with JavaScript's encodeURIComponent and md5
        body = json.dumps({"fileId": "abc 中文+/&=!~*().-_'\U0001F600"}, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(yidong.sign(body, "2027-01-01 12:00:00", "0123456789abcdef"),
                         "BDD401B3F6EA9626B08440AF8164D038")


class Links(unittest.TestCase):
    def test_recognize(self):
        p = yidong.provider
        for url, sid, code in (
                (SHARE_URL, "2nBxAbCdEfGh", ""),
                ("https://caiyun.139.com/m/i?2qidFWnpLs4ua", "2qidFWnpLs4ua", ""),
                ("https://caiyun.139.com/w/i/2qidFWnpLs4ua?pwd=ab12", "2qidFWnpLs4ua", "ab12"),
                ("https://yun.139.com/shareweb/?linkID=2qidFWnpLs4ua&pwd=ab12", "2qidFWnpLs4ua", "ab12"),
                ("https://yun.139.com/link/w/i/2qidFWnpLs4ua", "2qidFWnpLs4ua", "")):
            share = p.recognize(url)
            self.assertEqual((share.sid, share.code), (sid, code), url)
        for url in ("https://yun.139.com/w/", "https://yun.139.com/w/#/login", "https://yun.139.com/m/#/login",
                    "https://example.com/w/i/abcdef", "https://evilyun.139.com.example.org/w/i/abcdef", "not a link"):
            self.assertIsNone(p.recognize(url), url)


class Page:
    def __init__(self, cookies):
        self.list = [{"name": n, "value": v, "domain": d, "path": "/"} for n, v, d in cookies]

    def cookies(self):
        return self.list


class SignIn(unittest.TestCase):
    def test_from_authorization_cookie(self):
        site, patched = with_site({"/file/list": ok({"items": []})})
        with patched:
            p = yidong.Yidong()
            self.assertIsNone(p.credential(Page([("skey", "x", ".139.com")])))
            cred = p.credential(Page([("authorization", AUTH.replace(" ", "%20"), ".yun.139.com"), ("skey", "SK", ".139.com"),
                                      ("authorization", "Basic other", ".example.com")]))
        self.assertEqual((cred["authorization"], cred["account"], cred["nick"], cred["skey"]),
                         (AUTH, "13800001234", "138****1234", "SK"))
        self.assertEqual(p.account(Session(cred)), "138****1234")

    def test_from_auth_token(self):
        site, patched = with_site({"/file/list": ok({"items": []})})
        with patched:
            cred = yidong.Yidong().credential(Page([("auth_token", "tok", ".139.com"), ("ORCHES-I-ACCOUNT-ENCRYPT",
                                                    base64.b64encode(b"13800001234").decode(), ".139.com")]))
        self.assertEqual(base64.b64decode(cred["authorization"][6:]), b"pc:13800001234:tok")

    def test_old_sign_in_is_not_taken_and_asked_once(self):
        site, patched = with_site({"/file/list": {"success": False, "code": "200000401", "message": "x"}})
        with patched:
            p = yidong.Yidong()
            page = Page([("authorization", AUTH, ".yun.139.com")])
            self.assertIsNone(p.credential(page))
            self.assertIsNone(p.credential(page))
        self.assertEqual(len(site.asked), 1)


class Listing(unittest.TestCase):
    def share(self):
        share = yidong.provider.recognize(SHARE_URL)
        share.code = "ab12"
        return share

    def test_share_without_signing_in(self):
        pages = [share_ok({"getOutLinkInfoResp": {
            "caLst": [{"caID": "d1", "caName": "文件夹"}],
            "coLst": [{"coID": "f1", "coName": "a.bin", "coSize": 5, "coType": 3},
                      {"coID": "f2", "coName": "song.mp3", "coSize": 9, "coType": 2}]}}),
            share_ok({"getOutLinkInfoResp": {"caLst": [], "coLst": []}})]
        site, patched = with_site({"/IOutLink/getOutLinkInfoV6": pages})
        with patched:
            items = yidong.provider.list(Session(), self.share())
        self.assertEqual([(i.id, i.name, i.size, i.folder) for i in items],
                         [("d1", "文件夹", 0, True), ("f1", "a.bin", 5, False), ("f2", "song.mp3", 9, False)])
        first = site.asked[0][1]["getOutLinkInfoReq"]
        self.assertEqual((first["linkID"], first["passwd"], first["pCaID"], first["bNum"]), ("2nBxAbCdEfGh", "ab12", "root", 1))
        self.assertEqual(site.asked[1][1]["getOutLinkInfoReq"]["bNum"], 201)
        self.assertNotIn("Authorization", site.asked[0][2])
        self.assertNotIn(b"linkID", site.asked[0][3])               # encrypted

    def test_share_subfolder(self):
        site, patched = with_site({"/IOutLink/getOutLinkInfoV6": share_ok({"caLst": None, "coLst": None})})
        with patched:
            self.assertEqual(yidong.provider.list(Session(), self.share(), Item("d1", "x", folder=True)), [])
        self.assertEqual(site.asked[0][1]["getOutLinkInfoReq"]["pCaID"], "d1")

    def test_own_files(self):
        def answer(body):
            if body["parentFileId"] == "/":
                return {"success": False, "code": "999", "message": "no such folder"}
            if body["pageInfo"]["pageCursor"] is None:
                return ok({"items": [{"fileId": "F", "name": "dir", "type": "folder"}], "nextPageCursor": "c1"})
            return ok({"items": [{"fileId": "G", "name": "b.iso", "type": "file", "size": "7"}], "nextPageCursor": "null"})

        site, patched = with_site({"/file/list": answer})
        with patched:
            items = yidong.provider.list(Session(CRED), None)
        self.assertEqual([(i.id, i.size, i.folder) for i in items], [("F", 0, True), ("G", 7, False)])
        headers, body = site.asked[-1][2], site.asked[-1][3]
        self.assertEqual(headers["Authorization"], AUTH)
        stamp, random, signature = headers["mcloud-sign"].split(",")
        self.assertEqual(signature, yidong.sign(body.decode(), stamp, random))

    def test_own_files_need_a_sign_in(self):
        with self.assertRaises(UserError) as e:
            yidong.provider.list(Session(), None)
        self.assertEqual(e.exception.key, "pan_login")


class Addresses(unittest.TestCase):
    def share(self):
        share = yidong.provider.recognize(SHARE_URL)
        share.code = "ab12"
        return share

    def test_own_file(self):
        site, patched = with_site({"/file/getDownloadUrl": ok({"url": "https://obs.example.com/f?sig=abc", "size": 12})})
        with patched:
            link = yidong.provider.link(Session(CRED), None, Item("G", "b.iso"))
        self.assertEqual((link.url, link.open, link.size, link.connections, link.cookies),
                         ("https://obs.example.com/f?sig=abc", True, 12, 64, []))
        self.assertEqual(link.headers, {"User-Agent": yidong.PC_UA, "Referer": "https://yun.139.com/"})

    def test_address_with_the_token_stays_here(self):
        site, patched = with_site({"/file/getDownloadUrl": ok({"url": "https://x.example.com/f?auth=T0KEN"})})
        with patched:
            self.assertFalse(yidong.provider.link(Session(CRED), None, Item("G", "b")).open)

    def test_share_direct(self):
        site, patched = with_site({"/IOutLink/dlFromOutLinkV3": share_ok({"redrUrl": "https://obs.example.com/s?sig=1"})})
        with patched:
            link = yidong.provider.link(Session(CRED), self.share(), Item("f1", "a.bin", 5))
        self.assertEqual((link.url, link.size, link.open), ("https://obs.example.com/s?sig=1", 5, True))
        path, body, headers, sent = site.asked[0]
        self.assertEqual(body["dlFromOutLinkReqV3"]["coIDLst"], {"item": ["f1"]})
        stamp, random, signature = headers["mcloud-sign"].split(",")
        self.assertEqual(signature, yidong.sign(sent.decode(), stamp, random))      # over the cipher text
        self.assertEqual((headers["mcloud-skey"], headers["x-m4c-token"]), ("SK", "T0KEN"))
        self.assertEqual(site.paths(), ["/IOutLink/dlFromOutLinkV3"])               # nothing is saved

    def test_share_needs_a_sign_in(self):
        with self.assertRaises(UserError) as e:
            yidong.provider.link(Session(), self.share(), Item("f1", "a.bin", 5))
        self.assertEqual(e.exception.key, "pan_login")

    def test_saved_when_the_site_refuses_and_only_once(self):
        drive = {"/": [], "P": []}

        def listing(body):
            return ok({"items": drive[body["parentFileId"]]})

        def create(body):
            drive["/"].append({"fileId": "P", "name": body["name"], "type": "folder"})
            return ok({"fileId": "P"})

        def task(body):
            drive["P"].append({"fileId": "N", "name": "a.bin", "type": "file", "size": 5})
            return share_ok({"taskID": "t1"})

        done = share_ok({"batchOprTask": {"taskStatus": 2, "progress": 100},
                         "contentList": {"idRspInfo": [{"srcId": "f1", "rstId": "N", "reason": "0"}]}})
        site, patched = with_site({
            "/IOutLink/dlFromOutLinkV3": {"resultCode": "12345", "desc": "暂不支持"}, "/file/list": listing,
            "/file/create": create, "/IBatchOprTask/createOuterLinkBatchOprTask": task,
            "/IBatchOprTask/queryBatchOprTaskDetail": [share_ok({"batchOprTask": {"taskStatus": 1, "progress": 10}}), done],
            "/file/getDownloadUrl": ok({"url": "https://obs.example.com/n?sig=2"})})
        with patched, mock.patch.object(yidong.time, "sleep"):
            for _ in range(2):
                link = yidong.provider.link(Session(CRED), self.share(), Item("f1", "a.bin", 5))
                self.assertEqual(link.url, "https://obs.example.com/n?sig=2")
        self.assertEqual(site.paths().count("/IBatchOprTask/createOuterLinkBatchOprTask"), 1)
        self.assertEqual(site.paths().count("/file/create"), 1)
        self.assertEqual(drive["/"][0]["name"], "PinDown")
        saved = next(a for a in site.asked if a[0] == "/IBatchOprTask/createOuterLinkBatchOprTask")[1]
        self.assertEqual(saved["createOuterLinkBatchOprTaskReq"]["taskInfo"]["contentInfoList"], ["/f1"])
        self.assertFalse([p for p in site.paths() if "Trash" in p or "delete" in p.lower()])

    def test_no_saving_for_named_problems(self):
        site, patched = with_site({"/IOutLink/dlFromOutLinkV3": {"resultCode": "1", "desc": "仅会员可下载"}})
        with patched, self.assertRaises(UserError) as e:
            yidong.provider.link(Session(CRED), self.share(), Item("f1", "a.bin", 5))
        self.assertEqual(e.exception.key, "pan_member")
        self.assertEqual(len(site.asked), 1)


class Errors(unittest.TestCase):
    def key_of(self, answer):
        site, patched = with_site({"/IOutLink/getOutLinkInfoV6": answer})
        with patched, self.assertRaises(UserError) as e:
            yidong.provider.list(Session(), yidong.provider.recognize(SHARE_URL))
        self.assertEqual(site.paths(), ["/IOutLink/getOutLinkInfoV6"])       # the code is never fetched from the site
        return e.exception

    def test_kinds(self):
        gone = {"resultCode": "200000727", "desc": "外链不存在/外链被分享者取消", "data": None, "success": True,
                "code": "200000727"}                       # as the site answers, success and all
        self.assertEqual(self.key_of(gone).key, "pan_gone")
        self.assertEqual(self.key_of({"resultCode": "9188", "desc": "x"}).key, "pan_code")
        self.assertEqual(self.key_of({"resultCode": "01000003", "desc": "x"}).key, "pan_login")
        verify = self.key_of({"resultCode": "7", "desc": "请完成安全验证"})
        self.assertEqual((verify.key, verify.values["url"]), ("pan_verify", SHARE_URL))
        self.assertEqual(self.key_of({"resultCode": "7", "desc": "空间不足"}).key, "pan_space")
        other = self.key_of({"resultCode": "9530", "desc": "参数错误"})
        self.assertEqual((other.key, other.values["detail"]), ("pan_failed", "参数错误 (9530)"))
        self.assertEqual(self.key_of(response(b"<html>", 502)).values["detail"], "HTTP 502")
        self.assertEqual(self.key_of(response(b"<html>")).key, "pan_failed")


if __name__ == "__main__":
    unittest.main()
