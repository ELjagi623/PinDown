"""Checks the Quark and UC netdisks against made-up answers of the site; nothing goes over the network.
Run: python tests/test_netdisk_quark.py"""
import email.message
import json
import os
import sys
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from app import netdisk
from app.net import UserError
from app.netdisk import base, quark, uc

FID, DIR, NEW, SAVE = "a" * 32, "d" * 32, "b" * 32, "c" * 32


def answer(data=None, status=200, code=0, message="ok", cookies=(), body=None, metadata=None):
    headers = email.message.Message()
    for line in cookies:
        headers.add_header("Set-Cookie", line)
    if body is None:
        body = json.dumps({"status": status, "code": code, "message": message, "data": data,
                           "metadata": metadata or {}}).encode("utf-8")
    return base.Response(status, headers, body, "")


def refused(code, message="", status=400):
    return answer(status=status, code=code, message=message)


LOGIN = refused(31001, "require login [guest]", 401)
TOKEN = answer({"stoken": "st/ok=="})
ADDRESS = answer([{"fid": FID, "file_name": "a.bin", "size": 10, "download_url": "https://dl.pan.quark.cn/x?sig=1"}],
                 cookies=["__puus=new; Path=/", "__pus=; Max-Age=0"])


def record(fid=FID, name="a.bin", size=10, folder=False, token="tok1"):
    return {"fid": fid, "file_name": name, "size": size, "dir": folder, "share_fid_token": token}


def listing(*records, total=None):
    return answer({"list": list(records)}, metadata={"_total": len(records) if total is None else total})


class Site:
    """Stands in for base.request. Answers are given per end of the path; a list is used up one by one."""

    def __init__(self, **routes):
        self.routes = {k.replace("_", "/").replace("path/list", "path_list").replace("acquire/dl/token", "acquire_dl_token"): v
                       for k, v in routes.items()}
        self.asked = []

    def __call__(self, url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
        path = urllib.parse.urlsplit(url).path
        self.asked.append(mock.Mock(url=url, path=path, params=params or {}, data=data, headers=headers, cookies=cookies))
        for end, reply in sorted(self.routes.items(), key=lambda kv: -len(kv[0])):
            if path.endswith("/" + end):
                if isinstance(reply, list):
                    reply = reply.pop(0)
                if isinstance(reply, Exception):
                    raise reply
                return reply
        raise AssertionError("not expected: " + path)

    def paths(self):
        return [a.path.replace("/1/clouddrive/", "") for a in self.asked]


class Case(unittest.TestCase):
    pan = quark.Quark

    def setUp(self):
        self.p = self.pan()
        self.p.pause = lambda s: None
        self.p.social_url = ""          # the token way is checked on its own, in TokenWay
        self.saved = []
        self.share = self.p.recognize("https://pan.quark.cn/s/abc123def456" if self.pan is quark.Quark
                                      else "https://drive.uc.cn/s/0ba8ff14f51a4?public=1")

    def session(self, signed=True):
        cred = {"cookies": {"__pus": "p1", "__puus": "u1"}, "at": time.time()} if signed else {}
        return base.Session(cred, lambda c: self.saved.append(dict(c["cookies"])))

    def site(self, **routes):
        site = Site(**routes)
        patch = mock.patch.object(base, "request", site)
        patch.start()
        self.addCleanup(patch.stop)
        return site

    def raises(self, key, call, *args):
        with self.assertRaises(UserError) as caught:
            call(*args)
        self.assertEqual(caught.exception.key, key, caught.exception.values)
        return caught.exception


class Recognize(unittest.TestCase):
    def test_links(self):
        q, u = quark.provider, uc.provider
        for url, sid, code in (("https://pan.quark.cn/s/8e1d86190e5c", "8e1d86190e5c", ""),
                               ("https://pan.quark.cn/s/8e1d86190e5c?pwd=Ab12", "8e1d86190e5c", "Ab12"),
                               ("http://pan.quark.cn/s/pwd1234#/list/share?passcode=zz99", "pwd1234", "zz99")):
            s = q.recognize(url)
            self.assertEqual((s.provider, s.sid, s.code), ("quark", sid, code), url)
            self.assertIsNone(u.recognize(url))
        s = u.recognize("https://drive.uc.cn/s/0ba8ff14f51a4?public=1")
        self.assertEqual((s.provider, s.sid, s.code), ("uc", "0ba8ff14f51a4", ""))
        for url in ("https://pan.quark.cn.evil.com/s/abcd1234", "https://evil.com/s/abcd?u=pan.quark.cn",
                    "https://pan.quark.cn/list", "ftp://pan.quark.cn/s/abcd1234", "https://www.uc.cn/s/abcd1234"):
            self.assertIsNone(q.recognize(url), url)
            self.assertIsNone(u.recognize(url), url)

    def test_code_written_beside_the_link(self):
        found = netdisk.find("链接：https://pan.quark.cn/s/abc123def456 提取码：x7Yz")
        self.assertEqual([(s.provider, s.sid, s.code) for s in found], [("quark", "abc123def456", "x7Yz")])

    def test_folder_named_in_the_link(self):
        p = quark.provider
        for url, start in ((f"https://pan.quark.cn/s/abcd1234#/list/share/{DIR}-name", DIR),
                           (f"https://pan.quark.cn/s/abcd1234/{DIR}", DIR), ("https://pan.quark.cn/s/abcd1234", "0")):
            self.assertEqual(p._start(p.recognize(url)), start, url)


class Page:
    def __init__(self, *cookies):
        self.url = "https://pan.quark.cn/"
        self._cookies = [{"name": n, "value": v, "domain": d, "path": "/", "secure": True} for n, v, d in cookies]

    def cookies(self):
        return self._cookies


class SignIn(Case):
    def test_not_yet(self):
        site = self.site()
        self.assertIsNone(self.p.credential(Page()))
        self.assertIsNone(self.p.credential(Page(("__puus", "u", ".quark.cn"))))
        self.assertIsNone(self.p.credential(Page(("__pus", "", ".quark.cn"), ("__puus", "u", ".quark.cn"))))
        self.assertIsNone(self.p.credential(Page(("__pus", "p", ".uc.cn"), ("__puus", "u", ".evilquark.cn"))))
        self.assertEqual(site.asked, [])

    def test_signed_in(self):
        self.site(file_sort=answer({"list": []}, cookies=["__puus=u2; Path=/"]))
        page = Page(("__pus", "p", ".quark.cn"), ("__puus", "u", "pan.quark.cn"), ("x", "1", ".other.com"))
        cred = self.p.credential(page)
        self.assertEqual(cred["cookies"], {"__pus": "p", "__puus": "u2"})
        json.dumps(cred)

    def test_an_ended_sign_in_is_not_taken(self):
        site = self.site(file_sort=LOGIN)
        page = Page(("__pus", "old", ".quark.cn"), ("__puus", "old", ".quark.cn"))
        self.assertIsNone(self.p.credential(page))
        self.assertIsNone(self.p.credential(page))
        self.assertEqual(len(site.asked), 1)            # not asked again at once

    def test_name(self):
        site = self.site(account_info=answer({"nickname": "Kim"}))
        self.assertEqual(self.p.account(self.session()), "Kim")
        self.assertTrue(site.asked[0].url.startswith("https://pan.quark.cn/"))

    def test_no_name(self):
        self.site(account_info=answer({}), file_sort=listing())
        self.assertEqual(self.p.account(self.session()), "")

    def test_ended(self):
        self.site(account_info=answer({}), file_sort=LOGIN, config=LOGIN)
        self.raises("pan_login", self.p.account, self.session())
        self.raises("pan_login", self.p.account, self.session(signed=False))


class Listing(Case):
    def test_share_without_sign_in(self):
        site = self.site(sharepage_token=TOKEN, sharepage_detail=listing(record(DIR, "Folder", 0, True), record()))
        session = self.session(signed=False)
        items = self.p.list(session, self.share)
        self.assertEqual([(i.id, i.name, i.size, i.folder) for i in items], [(DIR, "Folder", 0, True), (FID, "a.bin", 10, False)])
        self.assertEqual(items[1].extra, {"t": "tok1", "p": "0"})
        self.assertEqual(site.asked[0].data, {"pwd_id": "abc123def456", "passcode": ""})
        self.assertEqual(site.asked[1].params["stoken"], "st/ok==")
        self.assertIsNone(site.asked[1].cookies)
        self.assertEqual(session.cred, {})
        below = self.p.list(session, self.share, items[0])
        self.assertEqual(site.asked[-1].params["pdir_fid"], DIR)
        self.assertEqual(below[1].extra["p"], DIR)
        self.assertEqual(site.paths().count("share/sharepage/token"), 1)

    def test_pages(self):
        first = listing(*[record(str(n)) for n in range(50)], total=51)
        site = self.site(sharepage_token=TOKEN, sharepage_detail=[first, listing(record("last"), total=51)])
        self.assertEqual(len(self.p.list(self.session(False), self.share)), 51)
        self.assertEqual([a.params.get("_page") for a in site.asked[1:]], [1, 2])

    def test_own_files(self):
        site = self.site(file_sort=listing(record(token=None)))
        items = self.p.list(self.session(), None)
        self.assertEqual((items[0].name, items[0].extra), ("a.bin", {}))
        self.assertEqual(site.asked[0].params["pdir_fid"], "0")
        self.assertEqual(site.asked[0].cookies, {"__pus": "p1", "__puus": "u1"})
        self.assertIn("quark-cloud-drive", site.asked[0].headers["User-Agent"])
        self.raises("pan_login", self.p.list, self.session(False), None)


class Fetching(Case):
    def item(self):
        return base.Item(FID, "a.bin", 10, extra={"t": "tok1", "p": "0"})

    def test_own_file(self):
        site = self.site(file_download=ADDRESS)
        session = self.session()
        link = self.p.link(session, None, base.Item(FID, "a.bin", 10))
        self.assertEqual(link.url, "https://dl.pan.quark.cn/x?sig=1")
        self.assertEqual((link.open, link.size, link.connections), (False, 10, 512))
        self.assertEqual(link.headers, {"User-Agent": site.asked[0].headers["User-Agent"], "Referer": "https://pan.quark.cn/"})
        self.assertEqual({c["name"]: (c["value"], c["domain"]) for c in link.cookies},
                         {"__pus": ("p1", ".quark.cn"), "__puus": ("new", ".quark.cn")})
        self.assertEqual(site.asked[0].data, {"fids": [FID]})
        self.assertEqual(self.saved, [{"__pus": "p1", "__puus": "new"}])          # the empty __pus is not taken
        self.raises("pan_login", self.p.link, self.session(False), None, self.item())

    def test_share_without_saving(self):
        site = self.site(sharepage_token=TOKEN, file_download=ADDRESS)
        self.p.link(self.session(), self.share, self.item())
        self.assertEqual(site.paths(), ["share/sharepage/token", "file/download"])
        self.assertEqual(site.asked[1].data, {"fids": [FID], "fids_token": ["tok1"], "pwd_id": "abc123def456", "stoken": "st/ok=="})

    def test_share_needs_sign_in_to_fetch(self):
        self.site(sharepage_token=TOKEN, file_download=refused(31001, "require login [pc web guest only allows single image]", 401))
        self.raises("pan_login", self.p.link, self.session(False), self.share, self.item())

    def test_old_token_of_the_share(self):
        site = self.site(sharepage_token=TOKEN, file_download=[refused(14001, "Bad Parameter: [token]"), ADDRESS],
                         sharepage_detail=listing(record(token="tok2")))
        self.p.link(self.session(), self.share, self.item())
        self.assertEqual(site.asked[-1].data["fids_token"], ["tok2"])

    def test_file_taken_out_of_the_share(self):
        self.site(sharepage_token=TOKEN, file_download=refused(14001, "Bad Parameter"), sharepage_detail=listing())
        self.raises("pan_gone", self.p.link, self.session(), self.share, self.item())

    def saving(self, there=(), task=None, **more):
        routes = dict(sharepage_token=TOKEN, file_info_path_list=answer([]), clouddrive_file=answer({"fid": DIR}),
                      file_sort=listing(*there), sharepage_save=answer({"task_id": "t1"}),
                      clouddrive_task=task or [answer({"status": 0}), answer({"status": 2, "save_as": {"save_as_top_fids": [NEW]}})],
                      file_download=[refused(23018, "download file size limit"), ADDRESS])
        return self.site(**{**routes, **more})

    def test_saved_first_when_the_site_insists(self):
        site = self.saving()
        link = self.p.link(self.session(), self.share, self.item())
        self.assertTrue(link.url)
        self.assertEqual(site.paths(), ["share/sharepage/token", "file/download", "file/info/path_list", "file", "file/sort",
                                        "share/sharepage/save", "task", "task", "file/download"])
        made, save = site.asked[3], site.asked[5]
        self.assertEqual(made.data["dir_path"], "/PinDown")
        self.assertEqual((save.data["to_pdir_fid"], save.data["fid_list"], save.data["fid_token_list"]), (DIR, [FID], ["tok1"]))
        self.assertEqual(site.asked[-1].data, {"fids": [NEW]})
        self.assertFalse([p for p in site.paths() if "delete" in p or "recycle" in p])

    def test_saved_before(self):
        site = self.saving(there=[record(SAVE, "a.bin", 10)],
                           file_info_path_list=answer([{"file_path": "/PinDown", "fid": DIR}]))
        self.p.link(self.session(), self.share, self.item())
        self.assertNotIn("share/sharepage/save", site.paths())
        self.assertEqual(site.asked[-1].data, {"fids": [SAVE]})

    def test_no_room(self):
        self.saving(sharepage_save=refused(23018, "capacity limit"))
        self.raises("pan_space", self.p.link, self.session(), self.share, self.item())

    def test_no_room_found_later(self):
        self.saving(task=[answer({"status": 3, "failed_code": 32003})])
        self.raises("pan_space", self.p.link, self.session(), self.share, self.item())

    def test_saving_never_ends(self):
        self.saving(task=answer({"status": 0}))
        self.raises("pan_failed", self.p.link, self.session(), self.share, self.item())


class Problems(Case):
    def says(self, key, reply):
        self.site(sharepage_token=reply)
        self.p._stokens.clear()
        return self.raises(key, self.p.list, self.session(False), self.share)

    def test_errors(self):
        self.says("pan_code", refused(41008, "需要提取码", 404))
        self.says("pan_code", refused(41007, "提取码错误"))
        self.says("pan_gone", refused(41006, "分享不存在", 404))
        self.says("pan_gone", refused(14001, "Bad Parameter: [分享链接不存在]"))
        self.says("pan_gone", refused(41011, "文件涉及违规内容"))
        self.says("pan_member", refused(1, "该功能为会员专享"))
        self.assertEqual(self.says("pan_failed", refused(500, "busy", 500)).values, {"detail": "busy"})
        self.says("pan_failed", answer(status=502, body=b"<html>bad gateway</html>"))

    def test_human_check(self):
        for reply in (answer(status=200, body=b'<script src="/_____tmd_____/punish?x"></script>'), refused(1, "请完成安全验证")):
            self.assertEqual(self.says("pan_verify", reply).values, {"url": self.share.url})

    def test_no_connection(self):
        self.says("no_connection", UserError("no_connection"))


class Renewing(Case):
    def test_after_a_refusal(self):
        site = self.site(file_sort=[LOGIN, listing(record())], config=answer({}, cookies=["__puus=u2; Path=/"]))
        self.assertEqual(len(self.p.list(self.session(), None)), 1)
        self.assertEqual(site.asked[1].cookies, {"__pus": "p1"})              # the old one is left out
        self.assertEqual(site.asked[2].cookies, {"__pus": "p1", "__puus": "u2"})
        self.assertEqual(self.saved, [{"__pus": "p1", "__puus": "u2"}])

    def test_before_it_runs_out(self):
        site = self.site(file_sort=listing(), config=answer({}, cookies=["__puus=u2"]))
        session = self.session()
        session.cred["at"] = 0
        self.p.list(session, None)
        self.p.list(session, None)
        self.assertEqual(site.paths(), ["config", "file/sort", "file/sort"])

    def test_ended_for_good(self):
        self.site(file_sort=LOGIN, config=LOGIN)
        self.raises("pan_login", self.p.list, self.session(), None)


class Uc(Case):
    pan = uc.UC

    def test_its_own_hosts_and_identity(self):
        site = self.site(sharepage_token=TOKEN, sharepage_detail=listing(record()),
                         file_download=ADDRESS, account_info=answer({"nickname": "U"}), file_sort=listing())
        session = self.session()
        item = self.p.list(session, self.share)[0]
        link = self.p.link(session, self.share, item)
        self.assertEqual(self.p.account(session), "U")
        self.assertTrue(all(a.url.startswith("https://pc-api.uc.cn/") for a in site.asked[:-1]))
        self.assertTrue(site.asked[-1].url.startswith("https://drive.uc.cn/"))
        self.assertNotIn("uc-cloud-drive", site.asked[-1].headers["User-Agent"])
        self.assertEqual({a.params["pr"] for a in site.asked[:-1]}, {"UCBrowser"})
        self.assertIn("ucpan_other_ch", link.headers["User-Agent"])
        self.assertEqual(link.headers["Referer"], "https://drive.uc.cn/")
        self.assertEqual({c["domain"] for c in link.cookies}, {".uc.cn"})


def social(token="soc1", lasts=3600):
    return answer({"token": token, "expired_timestamp": int((time.time() + lasts) * 1000)})


class TokenWay(Case):
    def setUp(self):
        super().setUp()
        del self.p.social_url           # as Quark has it

    def item(self):
        return base.Item(FID, "a.bin", 10, extra={"t": "tok1", "p": "0"})

    def own(self, session):
        return self.p.link(session, None, base.Item(FID, "a.bin", 10))

    def asked_the_old_way(self, call, body):
        self.assertEqual((call.data, call.params["ve"]), (body, "3.14.2"))
        self.assertIn("quark-cloud-drive/3.14.2", call.headers["User-Agent"])

    def test_own_file(self):
        site = self.site(acquire_dl_token=social(), file_download=ADDRESS)
        session = self.session()
        link = self.own(session)
        token, address = site.asked
        self.assertEqual(token.url, "https://drive-social-api.quark.cn/1/clouddrive/chat/conv/file/acquire_dl_token"
                         "?pr=ucpro&fr=pc&sys=win32&ve=6.9.7.761&fr=win&la=zh-CN&ch=pckk%40product_guanwan")
        now = token.data["msg_id"][:-3]
        self.assertEqual(token.data, {"conversation_id": "300000" + now, "conversation_type": 3, "msg_id": now + "000"})
        self.assertLess(abs(int(now) - time.time()), 5)
        self.assertEqual(address.url,
                         "https://drive-pc.quark.cn/1/clouddrive/file/download?pr=ucpro&fr=pc&sys=win32&ve=6.9.7.761")
        self.assertEqual(address.data, {"fids": [FID], "speedup_session": "", "token": "soc1"})
        for call in site.asked:
            self.assertIn("QuarkPC/6.9.7.761", call.headers["User-Agent"])
            self.assertEqual(call.cookies["__pus"], "p1")
        self.assertEqual(link.headers, {"User-Agent": address.headers["User-Agent"]})
        self.assertEqual({c["name"] for c in link.cookies}, {"__pus", "__puus"})
        self.assertEqual((link.open, link.size), (False, 10))
        self.assertEqual(session.cred["social"]["token"], "soc1")
        self.assertTrue(self.saved)

    def test_token_is_kept_and_renewed_once_when_it_runs_out(self):
        site = self.site(acquire_dl_token=social("soc2"), file_download=ADDRESS)
        session = self.session()
        session.cred["social"] = {"token": "old", "expired_timestamp": int((time.time() + 30) * 1000)}   # under a minute
        self.own(session)
        self.own(session)
        self.assertEqual(site.paths(), ["chat/conv/file/acquire_dl_token", "file/download", "file/download"])
        self.assertEqual([a.data["token"] for a in site.asked[1:]], ["soc2", "soc2"])

    def test_own_file_when_the_token_is_refused(self):
        site = self.site(acquire_dl_token=refused(14001, "no"), file_download=ADDRESS)
        session = self.session()
        link = self.own(session)
        self.assertEqual(site.paths(), ["chat/conv/file/acquire_dl_token", "file/download"])
        self.asked_the_old_way(site.asked[-1], {"fids": [FID]})
        self.assertEqual(link.headers["Referer"], "https://pan.quark.cn/")
        self.assertNotIn("social", session.cred)

    def test_own_file_when_the_address_is_refused(self):
        for reply, kept in ((refused(14001, "no"), False), (refused(23018, "download file size limit"), True),
                            (answer([]), True)):
            site = self.site(acquire_dl_token=social(), file_download=[reply, ADDRESS])
            session = self.session()
            self.assertTrue(self.own(session).url)
            self.assertEqual("social" in session.cred, kept)
            self.asked_the_old_way(site.asked[-1], {"fids": [FID]})
            mock.patch.stopall()

    def test_share(self):
        site = self.site(sharepage_token=TOKEN, acquire_dl_token=social(),
                         file_download=answer(ADDRESS.json()["data"], cookies=["__pugs=g1; Path=/"]))
        link = self.p.link(self.session(), self.share, self.item())
        self.assertEqual(site.paths(), ["share/sharepage/token", "chat/conv/file/acquire_dl_token", "file/download"])
        self.assertEqual(site.asked[-1].data, {"fids": [FID], "fids_token": ["tok1"], "pwd_id": "abc123def456",
                                               "stoken": "st/ok==", "speedup_session": "", "token": "soc1"})
        self.assertEqual({c["name"]: c["value"] for c in link.cookies}, {"__pugs": "g1"})
        self.assertFalse(link.open)
        self.assertNotIn("soc1", json.dumps([self.item().extra, vars(self.share), link.url, link.headers]))

    def test_share_without_a_token(self):
        for signed, replies in ((True, refused(14001, "no")), (False, None)):
            site = self.site(sharepage_token=TOKEN, acquire_dl_token=replies, file_download=ADDRESS)
            self.p.link(self.session(signed), self.share, self.item())
            self.assertEqual(site.asked[-1].data["token"], "")
            self.assertIn("QuarkPC", site.asked[-1].headers["User-Agent"])
            self.assertEqual("chat/conv/file/acquire_dl_token" in site.paths(), signed)
            mock.patch.stopall()
            self.p._stokens.clear()

    def test_share_refused_falls_back_to_the_old_request(self):
        site = self.site(sharepage_token=TOKEN, acquire_dl_token=social(),
                         file_download=[refused(14001, "no"), ADDRESS])
        session = self.session()
        link = self.p.link(session, self.share, self.item())
        self.asked_the_old_way(site.asked[-1], {"fids": [FID], "fids_token": ["tok1"], "pwd_id": "abc123def456",
                                                "stoken": "st/ok=="})
        self.assertEqual(link.headers["Referer"], "https://pan.quark.cn/")
        self.assertIn("social", session.cred)               # the script keeps it here

    def test_saved_copy_is_fetched_as_an_own_file(self):
        big = refused(23018, "download file size limit")
        site = self.site(sharepage_token=TOKEN, acquire_dl_token=social(), file_info_path_list=answer([]),
                         clouddrive_file=answer({"fid": DIR}), file_sort=listing(), sharepage_save=answer({"task_id": "t1"}),
                         clouddrive_task=answer({"status": 2, "save_as": {"save_as_top_fids": [NEW]}}),
                         file_download=[big, big, ADDRESS])
        link = self.p.link(self.session(), self.share, self.item())
        self.assertEqual(site.asked[-1].data, {"fids": [NEW], "speedup_session": "", "token": "soc1"})
        self.assertEqual({c["name"] for c in link.cookies}, {"__pus", "__puus"})
        self.assertEqual(site.paths().count("chat/conv/file/acquire_dl_token"), 1)

    def test_no_connection_is_not_a_refusal(self):
        self.site(acquire_dl_token=social(), file_download=UserError("no_connection"))
        session = self.session()
        self.raises("no_connection", self.own, session)
        self.assertIn("social", session.cred)

    def test_uc_has_no_such_way(self):
        self.assertEqual(uc.UC.social_url, "")


class Kept(unittest.TestCase):
    def test_link_of_the_list(self):
        share = quark.provider.recognize("https://pan.quark.cn/s/abcd1234?pwd=ab12")
        item = base.Item(FID, "a b.bin", 10, extra={"t": "tok", "p": "0"})
        p, back, again = netdisk.read(netdisk.write("quark", share, item))
        self.assertEqual((p.key, back.sid, back.code, again.id, again.extra), ("quark", "abcd1234", "ab12", FID, item.extra))


if __name__ == "__main__":
    unittest.main()
