"""The PikPak netdisk (app/netdisk/pikpak.py) against made-up answers; nothing goes over the network. What it shares with Xunlei
is tested in test_netdisk_xunlei.py.
Run: python tests/test_netdisk_pikpak.py"""
import json
import unittest

from test_netdisk_xunlei import NOW, Case, Page, base, file, folder, jwt, netdisk, signed_in
from app.netdisk import pikpak

SHARE = "https://mypikpak.com/s/VOabcdefghij123456789"


def mine(**more):
    return signed_in(client_id="YUMx5nI8ZU8Ap8pm", **more)


class PikPakCase(Case):
    kind = pikpak.PikPak

    def session(self, cred=None):
        return super().session(mine() if cred is None else cred)


class Links(PikPakCase):
    def test_recognize(self):
        share = self.pan.recognize(SHARE + "?pwd=ab12")
        self.assertEqual((share.provider, share.sid, share.code), ("pikpak", "VOabcdefghij123456789", "ab12"))
        self.assertIsNone(self.pan.recognize("https://pan.xunlei.com/s/VNabcdefgh"))
        self.assertEqual(netdisk.recognize(SHARE).provider, "pikpak")

    def test_signature(self):
        self.assertEqual(self.pan.captcha_sign("YUMx5nI8ZU8Ap8pm", "0123456789abcdef" * 2, "1700000000000"),
                         "1.81abef7a2a707b5e3bcb06b976d800c3")

    def test_one_action_for_all_files(self):
        url = "https://api-drive.mypikpak.com/drive/v1/"
        self.assertEqual(self.pan._action("GET", url + "files/abc"), "GET:/drive/v1/files")
        self.assertEqual(self.pan._action("GET", url + "tasks/abc"), "GET:/drive/v1/tasks")
        self.assertEqual(self.pan._action("POST", url + "share/restore"), "POST:/drive/v1/share/restore")


class SignIn(PikPakCase):
    def stored(self, client="YUMx5nI8ZU8Ap8pm"):
        cred = {"access_token": jwt(NOW + 7200), "refresh_token": "REFRESH-WEB", "sub": "u9"}
        return {f"credentials_{client}": json.dumps(cred), "deviceid": "wdi10." + "c3" * 32}

    def test_signed_in(self):
        cred = self.pan.credential(Page("https://mypikpak.com/drive/all", self.stored()))
        self.assertEqual((cred["refresh_token"], cred["expires"], cred["device_id"]), ("REFRESH-WEB", NOW + 7200, ("c3" * 32)[:32]))
        self.assertIsNone(self.pan.credential(Page("https://accounts.example.com/", self.stored())))
        self.assertIsNone(self.pan.credential(Page("https://mypikpak.com/", self.stored(client="SomeOtherClient1"))))

    def test_renewed_without_a_secret(self):
        self.fake.on("POST /v1/auth/token", {"access_token": "ACCESS-2", "refresh_token": "REFRESH-2", "expires_in": 7200})
        self.fake.on("GET /drive/v1/files", {"files": []})
        session = self.session(mine(expires=NOW + 10))
        self.pan.list(session, None)
        sent = self.fake.made("POST /v1/auth/token")[0]
        self.assertEqual(sent["url"], "https://user.mypikpak.com/v1/auth/token")
        self.assertEqual(set(sent["data"]), {"client_id", "grant_type", "refresh_token"})
        self.assertEqual(session.cred["refresh_token"], "REFRESH-2")


class Listing(PikPakCase):
    OK = {"share_status": "OK", "pass_code_token": "TICKET", "files": [folder("folderAAAA", "films"), file("fileAAAAAA", "a")]}

    def test_share_without_signing_in(self):
        self.assertFalse(self.pan.share_needs_login)
        self.fake.on("GET /drive/v1/share", self.OK)
        self.fake.on("GET /drive/v1/share/detail", {"share_status": "OK", "files": [file("fileBBBBBB", "b")]})
        share = self.pan.recognize(SHARE)
        top = self.pan.list(self.session({}), share)
        self.assertEqual([(i.name, i.folder) for i in top], [("films", True), ("a", False)])
        inside = self.pan.list(self.session({}), share, top[0])
        self.assertEqual(inside[0].extra, {"a": ["folderAAAA"]})
        for c in self.fake.calls:
            self.assertNotIn("Authorization", c["headers"])

    def test_ended_sign_in_still_lists_a_share(self):
        self.fake.on("POST /v1/auth/token", (400, {"error": "invalid_grant"}))
        self.fake.on("GET /drive/v1/share", self.OK)
        self.assertEqual(len(self.pan.list(self.session(mine(expires=0)), self.pan.recognize(SHARE))), 2)

    def test_address_into_a_folder(self):
        self.fake.on("GET /drive/v1/share", self.OK)
        self.fake.on("GET /drive/v1/share/detail", {"share_status": "OK", "files": [file("fileBBBBBB", "b")]})
        items = self.pan.list(self.session({}), self.pan.recognize(SHARE + "/folderAAAA/folderBBBB"))
        self.assertEqual(self.fake.made("GET /drive/v1/share/detail")[0]["params"]["parent_id"], "folderBBBB")
        self.assertEqual(items[0].extra["a"], ["folderAAAA", "folderBBBB"])

    def test_wrong_code(self):
        self.fake.on("GET /drive/v1/share", {"share_status": "PASS_CODE_ERROR", "files": []})
        self.raises("pan_code", self.pan.list, self.session({}), self.pan.recognize(SHARE))


class Fetching(PikPakCase):
    URL = "https://dl-a10b-0001.mypikpak.com/download/?fid=zz&g=1"

    def test_file_of_a_share_needs_a_sign_in(self):
        self.raises("pan_login", self.pan.link, self.session({}), self.pan.recognize(SHARE), base.Item("fileAAAAAA", "a", 10))

    def test_saved_into_pindown(self):
        self.fake.on("GET /drive/v1/files", lambda call: {"files": [folder("pd", "PinDown")] if not call["params"]["parent_id"] else []})
        self.fake.on("GET /drive/v1/share", {"share_status": "OK", "pass_code_token": "TICKET", "files": []})
        self.fake.on("POST /drive/v1/share/restore", {"share_status": "OK", "restore_task_id": "task1"})
        self.fake.on("GET /drive/v1/tasks/task1",
                     {"phase": "PHASE_TYPE_COMPLETE", "params": {"trace_file_ids": '{"fileAAAAAA":"mineAAAAAA"}'}})
        self.fake.on("GET /drive/v1/files/mineAAAAAA", {"size": "10", "web_content_link": self.URL})
        link = self.pan.link(self.session(), self.pan.recognize(SHARE), base.Item("fileAAAAAA", "a", 10))
        self.assertEqual((link.url, link.open, link.connections), (self.URL, True, 32))
        self.assertEqual(link.headers["Referer"], "https://mypikpak.com/")
        actions = [c["data"]["action"] for c in self.fake.made("POST /v1/shield/captcha/init")]
        self.assertIn("POST:/drive/v1/share/restore", actions)


if __name__ == "__main__":
    unittest.main()
