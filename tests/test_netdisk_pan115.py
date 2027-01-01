"""115 netdisk, against made-up answers; nothing leaves this computer.  Run: python tests/test_netdisk_pan115.py"""
import base64
import hashlib
import json
import os
import sys
import unittest
import urllib.parse
from email.message import Message
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.net import UserError
from app.netdisk import _m115, base, pan115
from app.netdisk.base import Item, Session

# a key pair of our own, so that the tests can play 115's side
N = int("c18db6512f6471cb3124b1fc74b25e7e0792511a60d604fef77470b08025f64da1e1ff88cce213016484922ad53b2ab3b95f7e960b5505d3c0"
        "9d28b49a2581f47981c5275bb390f383791b1f6b9ca2ccd4fb6b7986e955e34a125829cb27d759ee9bd4dff9956fca213b07338489ae8ccad"
        "2fadbf8385a509b77200c742d005b", 16)
D = int("83a6c188ed2474265271f4429499b29e24c648361a01d8fa1814f2858b54c6f8bd10bcc02f23e2eb82948ddb66984d0e5c1b713ddbcd641e49"
        "185cd4a338b9f0024fdd95c5324e4eefd07ec323eb98f14649fa278ad9e69ef0f1e52bb6fc31ebb683eb0c699085930114aabdc2ade539880"
        "63a7bc58f0da7f3d3717a0289b621", 16)
COOKIES = {"UID": "100_A1_1", "CID": "cid-value", "SEID": "seid-value", "KID": "kid-value"}
CRED = {"cookies": COOKIES, "uid": "100", "nick": "me"}
SHARE_URL = "https://115cdn.com/s/swzabc123456?password=q1w2&#"


def response(body, status=200, headers=()):
    head = Message()
    for name, value in headers:
        head[name] = value
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode()
    return base.Response(status, head, body, "")


def server_reads(data):
    """What a request says, as 115 would read it."""
    raw = base64.b64decode(data)
    plain = b""
    for at in range(0, len(raw), 128):
        block = pow(int.from_bytes(raw[at:at + 128], "big"), D, N).to_bytes(128, "big")
        plain += block[block.index(0, 2) + 1:]
    key, body = plain[:16], plain[16:]
    text = _m115._xor(_m115._xor(body, _m115._XOR)[::-1], _m115._derive(key, 4))
    return key, json.loads(text)


def server_writes(value, key):
    salt = bytes(range(16, 32))
    body = _m115._xor(json.dumps(value).encode(), _m115._derive(key, 4))[::-1]
    plain = salt + _m115._xor(body, _m115._derive(salt, 12))
    out = b""
    for at in range(0, len(plain), 117):
        part = plain[at:at + 117]
        block = b"\x00\x01" + b"\xff" * (125 - len(part)) + b"\x00" + part
        out += pow(int.from_bytes(block, "big"), D, N).to_bytes(128, "big")
    return base64.b64encode(out).decode()


class Asked:
    def __init__(self, url, params, form, headers, cookies):
        self.url, self.params, self.form, self.headers, self.cookies = url, params or {}, form, headers, cookies
        self.path = urllib.parse.urlsplit(url).path


class Site:
    """Stands in for base.request. `answers`: {path: a dict or Response, a function of the request, or a list used up}."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __call__(self, url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
        asked = Asked(url, params, form, headers, cookies)
        self.asked.append(asked)
        answer = self.answers[asked.path]
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(asked)
        return answer if isinstance(answer, base.Response) else response(answer)

    def paths(self):
        return [a.path for a in self.asked]


def app_answer(value, check=None, headers=()):
    def answer(asked):
        key, payload = server_reads(asked.form["data"])
        if check is not None:
            check.append(payload)
        return response({"state": True, "data": server_writes(value, key)}, headers=headers)
    return answer


class Case(unittest.TestCase):
    def site(self, answers):
        site = Site(answers)
        for patch in (mock.patch.object(base, "request", site), mock.patch.object(_m115, "N", N),
                      mock.patch.object(pan115.time, "sleep")):
            patch.start()
            self.addCleanup(patch.stop)
        return site

    def raises(self, key, call, *args):
        with self.assertRaises(UserError) as e:
            call(*args)
        self.assertEqual(e.exception.key, key, e.exception.values)
        return e.exception


def share():
    return pan115.provider.recognize(SHARE_URL)


class Crypto(unittest.TestCase):
    def test_public_key(self):
        self.assertEqual((_m115.N.bit_length(), _m115.E, len(_m115._KTS), len(_m115._XOR)), (1024, 65537, 144, 12))

    def test_vector(self):              # the same wrapping written a second time from the reference, in JavaScript
        text = '{"pickcode":"abcdefghij","pad":"' + "x" * 130 + '"}'
        sealed = _m115.encode(text, bytes(range(16)))
        self.assertEqual(hashlib.sha256(sealed.encode()).hexdigest(),
                         "84b21212163ccb76ce5b4b8bbe49eafeefba3cd6ddd16e9c5909e786586e135b")

    def test_both_ways(self):
        with mock.patch.object(_m115, "N", N):
            key = _m115.new_key()
            for n in (1, 3, 100, 117, 500):
                value = {"v": "中" * n}
                got_key, got = server_reads(_m115.encode(json.dumps(value), key))
                self.assertEqual((got_key, got), (key, value))
                self.assertEqual(json.loads(_m115.decode(server_writes(value, key), key)), value)
            with self.assertRaises(ValueError):
                _m115.decode(base64.b64encode(bytes(128)).decode(), key)


class Links(unittest.TestCase):
    def test_recognize(self):
        p = pan115.provider
        for url, sid, code in (
                (SHARE_URL, "swzabc123456", "q1w2"),
                ("https://115.com/s/swzabc123456", "swzabc123456", ""),
                ("https://anxia.com/s/swzabc123456?password=abcd", "swzabc123456", "abcd"),
                ("https://115.com/swzabc123456-q1w2/", "swzabc123456", "q1w2")):
            found = p.recognize(url)
            self.assertEqual((found.sid, found.code), (sid, code), url)
        for url in ("https://115.com/", "https://115.com/?ct=file", "https://example.com/s/swzabc123456",
                    "https://not115.com/s/swzabc123456", "ftp://115.com/s/swzabc123456"):
            self.assertIsNone(p.recognize(url), url)


class Page:
    def __init__(self, names, domain=".115.com"):
        self.list = [{"name": n, "value": COOKIES[n], "domain": domain, "path": "/"} for n in names]

    def cookies(self):
        return self.list


class SignIn(Case):
    def test_cookies(self):
        self.site({"/": {"state": True, "data": {"user_name": "小明"}}})
        p = pan115.Pan115()
        self.assertIsNone(p.credential(Page(["UID", "CID"])))
        self.assertIsNone(p.credential(Page(["UID", "CID", "SEID"], ".example.com")))
        cred = p.credential(Page(["UID", "CID", "SEID", "KID"]))
        self.assertEqual((cred["cookies"], p.account(Session(cred))), (COOKIES, "小明"))

    def test_old_sign_in_is_not_taken_and_asked_once(self):
        site = self.site({"/": {"state": False, "data": [], "error": "请先登录,后操作！"}})       # as the site answers
        p = pan115.Pan115()
        self.assertIsNone(p.credential(Page(["UID", "CID", "SEID"])))
        self.assertIsNone(p.credential(Page(["UID", "CID", "SEID"])))
        self.assertEqual(len(site.asked), 1)


class Listing(Case):
    def test_share(self):
        pages = [{"state": True, "data": {"count": 3, "list": [
            {"cid": "900", "n": "dir", "fc": 0}, {"fid": "901", "cid": "0", "n": "a.bin", "s": 5, "fc": 1}]}},
            {"state": True, "data": {"count": 3, "list": [{"fid": "902", "cid": "0", "n": "b.bin", "s": "6"}]}}]
        site = self.site({"/webapi/share/snap": pages})
        items = pan115.provider.list(Session(CRED), share())
        self.assertEqual([(i.id, i.name, i.size, i.folder) for i in items],
                         [("900", "dir", 0, True), ("901", "a.bin", 5, False), ("902", "b.bin", 6, False)])
        first, second = site.asked
        self.assertEqual((first.params["share_code"], first.params["receive_code"], first.params["cid"]),
                         ("swzabc123456", "q1w2", "0"))
        self.assertEqual(second.params["offset"], 2)
        self.assertEqual(first.headers["Referer"], "https://115cdn.com/s/swzabc123456?password=q1w2&")
        self.assertEqual(first.cookies, COOKIES)

    def test_own_files(self):
        site = self.site({"/files": {"state": True, "cid": "900", "count": 2, "data": [
            {"cid": "910", "pid": "900", "n": "sub"}, {"fid": "911", "cid": "900", "n": "c.iso", "s": 8, "pc": "pick"}]}})
        items = pan115.provider.list(Session(CRED), None, Item("900", "dir", folder=True))
        self.assertEqual([(i.id, i.folder, i.extra) for i in items], [("910", True, {}), ("911", False, {"pc": "pick"})])
        self.raises("pan_gone", pan115.provider.list, Session(CRED), None, "123")     # the site lists another folder

    def test_own_files_need_a_sign_in(self):
        self.raises("pan_login", pan115.provider.list, Session(), None)


class Addresses(Case):
    URL = "https://cdnfhnfile.115cdn.net/abc/file.bin?t=1&u=100&c=2&s=5"

    def test_share_direct(self):
        payloads = []
        cookie = [("Set-Cookie", "acw_tc=zz; path=/"), ("Set-Cookie", "c9d1=vv; path=/abc/; domain=.115cdn.net")]
        site = self.site({"/app/share/downurl": app_answer({"fn": "a.bin", "fs": "5", "url": {"url": self.URL}},
                                                           payloads, cookie)})
        link = pan115.provider.link(Session(CRED), share(), Item("901", "a.bin", 5))
        self.assertEqual(payloads, [{"share_code": "swzabc123456", "receive_code": "q1w2", "file_id": "901"}])
        self.assertEqual((link.url, link.size, link.connections, link.open), (self.URL, 5, 2, False))
        self.assertEqual(link.headers, {"User-Agent": pan115.CLIENT_UA, "Referer": "https://115.com/"})
        self.assertEqual(link.cookies, [{"name": "c9d1", "value": "vv", "domain": "cdnfhnfile.115cdn.net", "path": "/abc/"}])
        self.assertEqual(site.asked[0].headers["User-Agent"], pan115.CLIENT_UA)
        self.assertEqual(len(site.asked), 1)                    # nothing is saved

    def test_own_file_after_a_redirect(self):
        value = {"911": {"file_name": "c.iso", "file_size": "8", "url": {"url": "https://x.115cdn.net/c.iso?c=0"}}}
        keys = []

        def first(asked):
            keys.append(server_reads(asked.form["data"]))
            return response(b"", 302, [("Location", "https://dl.115cdn.net/files/dl302?x=1"),
                                       ("Set-Cookie", "UID=other; path=/")])

        site = self.site({"/app/chrome/downurl": first,
                          "/files/dl302": lambda asked: {"state": True, "data": server_writes(value, keys[0][0])}})
        link = pan115.provider.link(Session(CRED), None, Item("911", "c.iso", 0, extra={"pc": "pick"}))
        self.assertEqual(keys[0][1], {"pickcode": "pick"})
        self.assertEqual((link.size, link.connections, link.cookies), (8, 0, []))
        self.assertIsNone(site.asked[1].form)

    def test_no_redirect_elsewhere(self):
        site = self.site({"/app/chrome/downurl": response(b"", 302, [("Location", "https://evil.example.com/x")])})
        self.raises("pan_failed", pan115.provider.link, Session(CRED), None, Item("1", "a", extra={"pc": "p"}))
        self.assertEqual(len(site.asked), 1)

    def test_share_needs_a_sign_in(self):
        self.raises("pan_login", pan115.provider.link, Session(), share(), Item("901", "a.bin", 5))

    def test_saved_when_the_site_refuses_and_only_once(self):
        drive = {"0": [], "700": []}

        def files(asked):
            where = asked.params["cid"]
            return {"state": True, "cid": where, "count": len(drive[where]), "data": list(drive[where])}

        def add(asked):
            drive["0"].append({"cid": "700", "n": asked.form["cname"]})
            return {"state": True, "cid": "700"}

        def receive(asked):
            drive["700"].append({"fid": "800", "cid": "700", "n": "a.bin", "s": 5, "pc": "newpick"})
            return {"state": True}

        payloads = []
        site = self.site({
            "/app/share/downurl": {"state": False, "errno": 50029, "error": "当前版本过低"}, "/files": files,
            "/files/add": add, "/share/receive": receive,
            "/app/chrome/downurl": app_answer({"800": {"file_size": 5, "url": {"url": self.URL}}}, payloads)})
        for _ in range(2):
            link = pan115.provider.link(Session(CRED), share(), Item("901", "a.bin", 5))
            self.assertEqual(link.url, self.URL)
        self.assertEqual((site.paths().count("/share/receive"), site.paths().count("/files/add")), (1, 1))
        self.assertEqual(drive["0"][0]["n"], "PinDown")
        saved = next(a for a in site.asked if a.path == "/share/receive")
        self.assertEqual(saved.form, {"share_code": "swzabc123456", "receive_code": "q1w2", "file_id": "901", "cid": "700"})
        self.assertEqual(payloads, [{"pickcode": "newpick"}] * 2)
        self.assertFalse([p for p in site.paths() if "delete" in p or p.startswith("/rb")])

    def test_no_saving_for_named_problems(self):
        site = self.site({"/app/share/downurl": {"state": False, "errno": 1, "error": "仅限VIP会员下载"}})
        self.raises("pan_member", pan115.provider.link, Session(CRED), share(), Item("901", "a.bin", 5))
        self.assertEqual(len(site.asked), 1)


class Errors(Case):
    def key_of(self, key, answer):
        self.site({"/webapi/share/snap": answer})
        return self.raises(key, pan115.provider.list, Session(), share())

    def test_kinds(self):
        self.key_of("pan_gone", {"state": False, "error": "参数错误。", "errno": 990002})     # as the site answers
        self.key_of("pan_gone", {"state": False, "error": "分享已取消", "errno": 4100010})
        self.key_of("pan_code", {"state": False, "error": "访问码错误", "errno": 4100008})
        self.key_of("pan_code", {"state": False, "error": "请输入访问码", "errno": 4100012})
        self.key_of("pan_login", {"state": False, "error": "请重新登录", "errno": 99})
        self.key_of("pan_login", {"state": False, "errNo": 990001, "error": "登录超时，请重新登录。"})
        self.key_of("pan_space", {"state": False, "error": "空间不足", "errno": 1})
        verify = self.key_of("pan_verify", {"state": False, "error": "操作过于频繁，请稍后再试", "errno": 1})
        self.assertTrue(verify.values["url"].startswith("https://115cdn.com/s/swzabc123456"))
        self.key_of("pan_verify", response(b"<!doctype html><title>405</title>", 405))
        self.key_of("pan_verify", response(b"<html>captcha</html>"))
        self.assertEqual(self.key_of("pan_failed", response(b"", 503)).values["detail"], "HTTP 503")
        self.assertEqual(self.key_of("pan_failed", {"state": False, "error": "未知", "errno": 7}).values["detail"], "未知 (7)")


if __name__ == "__main__":
    unittest.main()
