"""The Xunlei netdisk (app/netdisk/xunlei.py) against made-up answers; nothing goes over the network.
Run: python tests/test_netdisk_xunlei.py"""
import base64
import json
import os
import sys
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from app import netdisk
from app.net import UserError
from app.netdisk import base, xunlei

NOW = 1_800_000_000
SHARE = "https://pan.xunlei.com/s/VNabcdefghij123456789?pwd=x7k2#"


def jwt(exp, mark="a"):
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp, "m": mark}).encode()).decode().rstrip("=")
    return f"eyJ.{body}.sig{mark}"


def signed_in(**more):
    return {"access_token": "ACCESS-1", "refresh_token": "REFRESH-1", "expires": NOW + 3600, "user_id": "u1",
            "device_id": "d" * 32, "device_sign": "", "client_id": "Xqp0kJBXWhwaTpB6", **more}


def file(id, name, size=10, **more):
    return {"kind": "drive#file", "id": id, "name": name, "size": str(size), **more}


def folder(id, name):
    return {"kind": "drive#folder", "id": id, "name": name, "size": "0"}


class Fake:
    """Stands in for base.request. `on(part, answer)`: the next call whose "METHOD path" holds `part` gets this answer;
    the last one given for a part stays. Captcha tokens are handed out by itself."""

    def __init__(self):
        self.routes, self.calls, self.captchas = [], [], 0

    def on(self, part, *answers):
        self.routes.append((part, list(answers)))

    def __call__(self, url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
        method = method or ("GET" if data is None else "POST")
        call = {"url": url, "method": method, "params": dict(params or {}), "data": data, "headers": dict(headers or {}),
                "path": urllib.parse.urlsplit(url).path}
        self.calls.append(call)
        line = f"{method} {call['path']}"
        for part, answers in self.routes:
            if part == line or (part.endswith("*") and line.startswith(part[:-1])):
                answer = answers.pop(0) if len(answers) > 1 else answers[0]
                if callable(answer):
                    answer = answer(call)
                status, body = answer if isinstance(answer, tuple) else (200, answer)
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                return base.Response(status, None, raw, url)
        if line == "POST /v1/shield/captcha/init":
            self.captchas += 1
            return base.Response(200, None, json.dumps({"captcha_token": f"CAP-{self.captchas}", "expires_in": 300}).encode(), url)
        raise AssertionError("not expected: " + line)

    def made(self, line):
        return [c for c in self.calls if f"{c['method']} {c['path']}" == line]


class Page:
    def __init__(self, url, stored=None, cookies=()):
        self.url, self.stored, self._cookies, self.asked = url, stored, list(cookies), 0

    def js(self, code):
        self.asked += 1
        return self.stored

    def cookies(self):
        return self._cookies


class Case(unittest.TestCase):
    module = xunlei
    kind = xunlei.Xunlei

    def setUp(self):
        self.fake = Fake()
        patch = mock.patch.object(base, "request", self.fake)
        patch.start()
        self.addCleanup(patch.stop)
        self.pan = self.kind()
        self.pan._now = lambda: NOW
        self.pan._sleep = lambda s: None
        self.saved = []

    def session(self, cred=None):
        return base.Session(signed_in() if cred is None else cred, lambda c: self.saved.append(dict(c)))

    def raises(self, key, call, *args):
        with self.assertRaises(UserError) as caught:
            call(*args)
        self.assertEqual(caught.exception.key, key, caught.exception.values)
        return caught.exception


class Links(Case):
    def test_recognize(self):
        share = self.pan.recognize(SHARE)
        self.assertEqual((share.provider, share.sid, share.code), ("xunlei", "VNabcdefghij123456789", "x7k2"))
        self.assertEqual(self.pan.recognize("https://pan.xunlei.com/s/VNabcdefghij123456789").code, "")
        for url in ("https://pan.xunlei.com/", "https://pan.xunlei.com.evil.example/s/VNabcdefgh",
                    "https://mypikpak.com/s/VOabcdefgh", "magnet:?xt=urn:btih:00"):
            self.assertIsNone(self.pan.recognize(url), url)

    def test_code_written_beside_the_link(self):
        found = netdisk.find("链接：https://pan.xunlei.com/s/VNabcdefghij123456789 提取码：q2w3")
        self.assertEqual([(s.provider, s.code) for s in found], [("xunlei", "q2w3")])

    def test_kept_link(self):
        item = base.Item("f1", "a b.mkv", 5, extra={"h": "HH", "a": ["d1"]})
        link = netdisk.write("xunlei", self.pan.recognize(SHARE), item)
        p, share, back = netdisk.read(link)
        self.assertEqual((p.key, share.sid, share.code), ("xunlei", "VNabcdefghij123456789", "x7k2"))
        self.assertEqual((back.id, back.name, back.size, back.extra), ("f1", "a b.mkv", 5, {"h": "HH", "a": ["d1"]}))

    def test_signature(self):
        # the server took signatures made this way (tried without an account); this holds the salts and their order
        self.assertEqual(self.pan.captcha_sign("Xqp0kJBXWhwaTpB6", "0123456789abcdef" * 2, "1700000000000"),
                         "1.d369c8e43059980d99632c641f71a0cf")


class SignIn(Case):
    def stored(self, end=NOW + 7200, **more):
        cred = {"access_token": jwt(end), "refresh_token": "REFRESH-WEB", "token_type": "Bearer", "sub": "u9",
                "expires_at": xunlei.datetime.datetime.fromtimestamp(end, xunlei.datetime.timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%S.000Z"), **more}
        return {"credentials_Xqp0kJBXWhwaTpB6": json.dumps(cred), "deviceid": "wdi10." + "a1" * 32}

    def test_signed_in(self):
        cred = self.pan.credential(Page("https://pan.xunlei.com/", self.stored()))
        self.assertEqual((cred["refresh_token"], cred["expires"], cred["user_id"], cred["client_id"]),
                         ("REFRESH-WEB", NOW + 7200, "u9", "Xqp0kJBXWhwaTpB6"))
        self.assertEqual((cred["device_id"], cred["device_sign"]), (("a1" * 32)[:32], "wdi10." + "a1" * 32))
        self.assertEqual(self.fake.calls, [])

    def test_not_yet(self):
        self.assertIsNone(self.pan.credential(Page("https://pan.xunlei.com/", {})))
        self.assertIsNone(self.pan.credential(Page("https://pan.xunlei.com/", None)))
        self.assertIsNone(self.pan.credential(Page("https://pan.xunlei.com/", self.stored(end=NOW - 5))))
        elsewhere = Page("https://example.com/", self.stored())
        self.assertIsNone(self.pan.credential(elsewhere))
        self.assertEqual(elsewhere.asked, 0)        # nothing is read from another site

    def test_end_from_the_token_and_device_from_the_cookie(self):
        stored = self.stored(expires_at=None)
        del stored["deviceid"]
        page = Page("https://pan.xunlei.com/", stored, [{"name": "deviceid", "value": "wdi10." + "b2" * 32}])
        cred = self.pan.credential(page)
        self.assertEqual((cred["expires"], cred["device_id"]), (NOW + 7200, ("b2" * 32)[:32]))

    def test_account(self):
        self.fake.on("GET /v1/user/me", {"name": "小明", "sub": "u1"})
        self.assertEqual(self.pan.account(self.session()), "小明")
        self.assertEqual(self.fake.calls[0]["headers"]["Authorization"], "Bearer ACCESS-1")

    def test_renewed_and_kept(self):
        self.fake.on("POST /v1/auth/token", {"access_token": "ACCESS-2", "refresh_token": "REFRESH-2", "expires_in": 7200})
        self.fake.on("GET /drive/v1/files", {"files": []})
        old = signed_in(expires=NOW - 1)
        session = self.session(dict(old))
        self.assertEqual(self.pan.list(session, None), [])
        self.assertEqual((session.cred["access_token"], session.cred["refresh_token"], session.cred["expires"]),
                         ("ACCESS-2", "REFRESH-2", NOW + 7200))
        self.assertEqual(self.saved[-1]["refresh_token"], "REFRESH-2")
        sent = self.fake.made("POST /v1/auth/token")[0]["data"]
        self.assertEqual(sent, {"client_id": "Xqp0kJBXWhwaTpB6", "grant_type": "refresh_token", "refresh_token": "REFRESH-1"})
        # somebody who still has the old sign-in in hand gets the new one: the old refresh token is not used twice
        other = self.session(dict(old))
        self.pan.list(other, None)
        self.assertEqual(other.cred["access_token"], "ACCESS-2")
        self.assertEqual(len(self.fake.made("POST /v1/auth/token")), 1)

    def test_sign_in_ended(self):
        self.fake.on("POST /v1/auth/token", (400, {"error": "invalid_grant", "error_code": 4126}))
        self.raises("pan_login", self.pan.list, self.session(signed_in(expires=0)), None)
        self.raises("pan_login", self.pan.list, self.session({}), None)

    def test_server_trouble_is_not_a_sign_out(self):
        self.fake.on("POST /v1/auth/token", (502, b"<html>bad gateway</html>"))
        self.raises("pan_failed", self.pan.list, self.session(signed_in(expires=0)), None)

    def test_refused_token_is_renewed_once(self):
        refused = (401, {"error": "unauthenticated", "error_code": 16})
        self.fake.on("GET /drive/v1/files", refused, {"files": [file("f1", "a")]})
        self.fake.on("POST /v1/auth/token", {"access_token": "ACCESS-2", "expires_in": 7200})
        self.assertEqual([i.id for i in self.pan.list(self.session(), None)], ["f1"])
        self.assertEqual(self.fake.made("GET /drive/v1/files")[-1]["headers"]["Authorization"], "Bearer ACCESS-2")
        self.fake.routes[0] = ("GET /drive/v1/files", [refused])
        self.raises("pan_login", self.pan.list, self.session(), None)


class Checks(Case):
    def test_headers_and_captcha(self):
        self.fake.on("GET /drive/v1/files", {"files": []})
        self.pan.list(self.session(), None)
        self.pan.list(self.session(), None)
        init = self.fake.made("POST /v1/shield/captcha/init")
        self.assertEqual(len(init), 1)              # one token serves until it ends
        sent = init[0]["data"]
        self.assertEqual((sent["action"], sent["device_id"], sent["meta"]["user_id"]), ("GET:/drive/v1/files", "d" * 32, "u1"))
        self.assertEqual(sent["meta"]["captcha_sign"],
                         self.pan.captcha_sign("Xqp0kJBXWhwaTpB6", "d" * 32, str(NOW * 1000)))
        head = self.fake.made("GET /drive/v1/files")[0]["headers"]
        self.assertEqual((head["X-Captcha-Token"], head["X-Device-Id"]), ("CAP-1", "d" * 32))

    def test_a_person_is_wanted(self):
        self.fake.on("POST /v1/shield/captcha/init", {"url": "https://xluser-ssl.xunlei.com/check?x=1", "captcha_token": "no"})
        e = self.raises("pan_verify", self.pan.list, self.session(), None)
        self.assertEqual(e.values["url"], "https://xluser-ssl.xunlei.com/check?x=1")
        self.assertEqual([c["path"] for c in self.fake.calls], ["/v1/shield/captcha/init"])     # nothing else is tried

    def test_refused_captcha_is_tried_once_more(self):
        refused = (400, {"error": "captcha_invalid", "error_code": 9})
        self.fake.on("GET /drive/v1/files", refused, {"files": []})
        self.pan.list(self.session(), None)
        self.assertEqual(self.fake.captchas, 2)
        self.fake.routes[0] = ("GET /drive/v1/files", [refused])
        e = self.raises("pan_verify", self.pan.list, self.session(), None)
        self.assertEqual(e.values["url"], "https://pan.xunlei.com/")

    def test_problems(self):
        for body, key in (({"error": "file_space_not_enough"}, "pan_space"), ({"error": "file_not_found"}, "pan_gone"),
                          ({"error": "vip_required"}, "pan_member"), ({"error": "strange", "error_description": "odd"},
                                                                      "pan_failed")):
            self.fake.routes = [("GET /drive/v1/files", [(400, body)])]
            self.raises(key, self.pan.list, self.session(), None)

    def test_no_token_in_the_message(self):
        self.fake.on("GET /drive/v1/files", (400, {"error": "x", "error_description": "token ACCESS-1 is odd"}))
        e = self.raises("pan_failed", self.pan.list, self.session(), None)
        self.assertNotIn("ACCESS-1", e.values["detail"])


class Listing(Case):
    def test_own_in_pages(self):
        self.fake.on("GET /drive/v1/files",
                     {"files": [folder("d1", "films"), file("f1", "a.bin", 7, hash="H1")], "next_page_token": "n"},
                     {"files": [file("f2", "b.bin"), file("f3", "gone", trashed=True)], "next_page_token": ""})
        items = self.pan.list(self.session(), None)
        self.assertEqual([(i.id, i.name, i.size, i.folder) for i in items],
                         [("d1", "films", 0, True), ("f1", "a.bin", 7, False), ("f2", "b.bin", 10, False)])
        self.assertEqual(items[1].extra, {"h": "H1"})
        calls = self.fake.made("GET /drive/v1/files")
        self.assertEqual([c["params"]["page_token"] for c in calls], ["", "n"])
        self.pan.list(self.session(), None, items[0])
        self.assertEqual(self.fake.made("GET /drive/v1/files")[-1]["params"]["parent_id"], "d1")

    def test_share(self):
        self.fake.on("GET /drive/v1/share",
                     {"share_status": "OK", "pass_code_token": "TICKET", "files": [folder("d1", "films")]})
        self.fake.on("GET /drive/v1/share/detail", {"share_status": "OK", "files": [file("f1", "a.mkv")]})
        share = self.pan.recognize(SHARE)
        top = self.pan.list(self.session(), share)
        self.assertEqual(self.fake.made("GET /drive/v1/share")[0]["params"]["pass_code"], "x7k2")
        inside = self.pan.list(self.session(), share, top[0])
        asked = self.fake.made("GET /drive/v1/share/detail")[0]["params"]
        self.assertEqual((asked["parent_id"], asked["pass_code_token"]), ("d1", "TICKET"))
        self.assertEqual(inside[0].extra, {"a": ["d1"]})
        self.assertNotIn("TICKET", json.dumps([i.extra for i in top + inside]))

    def test_share_needs_a_sign_in(self):
        self.assertTrue(self.pan.share_needs_login)
        self.raises("pan_login", self.pan.list, self.session({}), self.pan.recognize(SHARE))

    def test_share_code_and_end(self):
        share = self.pan.recognize(SHARE)
        for state, key in (("PASS_CODE_EMPTY", "pan_code"), ("PASS_CODE_ERROR", "pan_code"), ("NOT_FOUND", "pan_gone"),
                           ("EXPIRED", "pan_gone"), ("SENSITIVE_RESOURCE", "pan_failed")):
            self.fake.routes = [("GET /drive/v1/share", [{"share_status": state, "files": []}])]
            self.raises(key, self.pan.list, self.session(), share)


class Fetching(Case):
    URL = "https://vod0001-aliyun08-vip-lixian.xunlei.com/download/?fid=zz&e=1"

    def detail(self, url=None):
        return {"id": "x", "size": "10", "links": {"application/octet-stream": {"url": url or self.URL}},
                "web_content_link": "https://slow.example/"}

    def test_own_file(self):
        self.fake.on("GET /drive/v1/files/f1", self.detail())
        link = self.pan.link(self.session(), None, base.Item("f1", "a", 10))
        self.assertEqual((link.url, link.open, link.connections, link.size, link.cookies), (self.URL, True, 8, 10, []))
        self.assertEqual(link.headers["Referer"], "https://pan.xunlei.com/")
        self.assertIn("Mozilla", link.headers["User-Agent"])
        self.assertNotIn("Authorization", link.headers)

    def test_address_with_the_token_stays_here(self):
        self.fake.on("GET /drive/v1/files/f1", {"web_content_link": "https://x.example/?t=ACCESS-1"})
        self.assertFalse(self.pan.link(self.session(), None, base.Item("f1", "a", 10)).open)

    def test_no_address(self):
        self.fake.on("GET /drive/v1/files/f1", {"phase": "PHASE_TYPE_PENDING"})
        self.raises("pan_failed", self.pan.link, self.session(), None, base.Item("f1", "a", 10))

    def item(self):
        return base.Item("s1", "a.mkv", 10, extra={"h": "H1", "a": ["d1"]})

    def share_routes(self, inside, restore, folders=None):
        """`inside`: what the folder PinDown holds, one answer after the other."""
        def listing(call):
            if call["params"]["parent_id"] == "":
                return {"files": folders if folders is not None else [folder("pd", "PinDown")]}
            return {"files": inside.pop(0) if len(inside) > 1 else inside[0]}
        self.fake.on("GET /drive/v1/files", listing)
        self.fake.on("GET /drive/v1/share", {"share_status": "OK", "pass_code_token": "TICKET", "files": []})
        self.fake.on("POST /drive/v1/share/restore", restore)
        self.fake.on("GET /drive/v1/files/*", self.detail())

    def fetch(self):
        return self.pan.link(self.session(), self.pan.recognize(SHARE), self.item())

    def test_saved_first(self):
        self.share_routes([[]], {"share_status": "OK", "params": {"trace_file_ids": json.dumps({"s1": "mine"})}}, folders=[])
        self.fake.on("POST /drive/v1/files", {"file": {"id": "pd"}})
        self.assertEqual(self.fetch().url, self.URL)
        self.assertEqual(self.fake.made("POST /drive/v1/files")[0]["data"],
                         {"kind": "drive#folder", "name": "PinDown", "parent_id": ""})
        sent = self.fake.made("POST /drive/v1/share/restore")[0]["data"]
        self.assertEqual(sent, {"share_id": "VNabcdefghij123456789", "pass_code": "x7k2", "pass_code_token": "TICKET",
                                "file_ids": ["s1"], "ancestor_ids": ["d1"], "parent_id": "pd", "specify_parent_id": True})
        self.assertEqual(self.fake.calls[-1]["path"], "/drive/v1/files/mine")
        self.nothing_deleted()

    def nothing_deleted(self):
        for c in self.fake.calls:
            self.assertIn(c["method"], ("GET", "POST"))
            self.assertNotRegex(c["path"], r"[Dd]elete|[Tt]rash")

    def test_not_saved_twice(self):
        self.share_routes([[file("old", "a(1).mkv", 10, hash="H1")]], {})
        self.fetch()
        self.assertEqual(self.fake.made("POST /drive/v1/share/restore"), [])
        self.assertEqual(self.fake.calls[-1]["path"], "/drive/v1/files/old")

    def test_other_file_of_the_same_name_is_not_taken(self):
        self.share_routes([[file("other", "a.mkv", 11)], [file("other", "a.mkv", 11), file("new", "a(1).mkv", 10, hash="H1")]],
                          {"restore_status": "RESTORE_COMPLETE"})
        self.fetch()
        self.assertEqual(self.fake.calls[-1]["path"], "/drive/v1/files/new")

    def test_waits_for_the_task(self):
        self.share_routes([[]], {"share_status": "OK", "restore_task_id": "t1"})
        self.fake.on("GET /drive/v1/tasks/t1", {"phase": "PHASE_TYPE_RUNNING"},
                     {"phase": "PHASE_TYPE_COMPLETE", "params": {"trace_file_ids": json.dumps({"s1": "mine"})}})
        self.fetch()
        self.assertEqual(len(self.fake.made("GET /drive/v1/tasks/t1")), 2)
        self.assertEqual(self.fake.calls[-1]["path"], "/drive/v1/files/mine")

    def test_task_fails_for_lack_of_room(self):
        self.share_routes([[]], {"restore_task_id": "t1"})
        self.fake.on("GET /drive/v1/tasks/t1", {"phase": "PHASE_TYPE_ERROR", "message": "Storage space is not enough"})
        self.raises("pan_space", self.fetch)

    def test_no_room(self):
        self.share_routes([[]], (400, {"error": "file_space_not_enough", "error_code": 8}))
        self.raises("pan_space", self.fetch)

    def test_own_share(self):
        self.share_routes([[]], (400, {"error": "file_restore_own", "error_code": 9}))
        self.fetch()
        self.assertEqual(self.fake.calls[-1]["path"], "/drive/v1/files/s1")


if __name__ == "__main__":
    unittest.main()
