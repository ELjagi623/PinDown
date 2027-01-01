# SPDX-License-Identifier: AGPL-3.0-or-later
"""Aliyun Drive (alipan.com, aliyundrive.com), after the work of GeZi-downloader and LinkSwift (AGPL-3.0, see NOTICE.md in this
folder).

The sign-in is the one of the web app: its tokens are read from the login window and renewed here. A share is listed without
signing in. When the site does not give the address of a shared file directly, the file is first saved into the user's drive
under PinDown/<share id>; nothing there is ever deleted."""
import calendar
import json
import re
import secrets
import sys
import threading
import time
import urllib.parse

from ..net import UserError
from . import _secp256k1, base

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
WEB = "https://www.alipan.com"
HOSTS = ("www.alipan.com", "alipan.com", "www.aliyundrive.com", "aliyundrive.com")
API = "https://api.aliyundrive.com"
TOKEN_URL = "https://auth.aliyundrive.com/v2/account/token"
CANARY = "client=web,app=adrive,version=v6.8.12"
SHARE_CANARY = "client=web,app=share,version=v2.3.1"
APP_ID = "5dde4e1bdf9e4966b387ba58f4b3fdc3"         # the web app's, part of what the device signature signs
FOLDER = "PinDown"
CONNECTIONS = 64                                    # GeZi's default for this site
EXPIRE = 14400                                      # seconds for which a download address is asked for

TOKEN_ENDED = ("AccessTokenInvalid", "AccessTokenExpired")
UNSIGNED = ("DeviceSessionSignatureInvalid", "UserDeviceIllegality", "UserDeviceOffline")
SIGNED_OUT = TOKEN_ENDED + ("UserNotLogin", "RefreshTokenExpired", "InvalidParameter.RefreshToken")
_CHECK = re.compile(r"captcha|needverify|verifycode|punish|_____tmd_____", re.I)        # a human check, not "signature invalid"


def _refusal(status, answer, url=""):
    """The UserError for an answer that is not a success."""
    code = str(answer.get("code") or "")
    if "SharePwd" in code:
        return UserError("pan_code")
    if code.startswith(("ShareLink.", "NotFound.ShareLink", "NotFound.File")) or "RecycleBin" in code:
        return UserError("pan_gone")
    if code in SIGNED_OUT:
        return UserError("pan_login")
    if code.startswith("QuotaExhausted"):
        return UserError("pan_space")
    if "vip" in code.lower():
        return UserError("pan_member")
    if _CHECK.search(code):
        return UserError("pan_verify", url=url or WEB + "/drive")
    said = answer.get("message") or ""
    return UserError("pan_failed", detail=f"{said} ({code or status})".strip() if said or code else f"HTTP {status}")


def _post(url, body, headers, page=""):
    """(status, answer dict) of one call. A busy site is asked again."""
    head = {"User-Agent": UA, "Referer": WEB + "/", "Origin": WEB, "Accept": "application/json, text/plain, */*", **headers}
    for wait in (1, 2, None):
        r = base.request(url, data=body, headers=head)
        if (r.status == 429 or r.status >= 500) and wait:
            time.sleep(wait)
            continue
        break
    if not r.body.strip():
        return r.status, {}
    try:
        answer = json.loads(r.body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        if _CHECK.search(r.body[:20000].decode("utf-8", "replace")):        # the firewall's slider page
            raise UserError("pan_verify", url=page or WEB + "/drive")
        raise UserError("pan_failed", detail=f"HTTP {r.status}")
    return r.status, answer if isinstance(answer, dict) else {}


def _ok(status, answer):
    return 200 <= status < 300 and not (answer.get("code") and answer.get("message") is not None)


def _when(text):
    """Seconds since 1970 of "2027-01-01T08:00:00Z" or with fractions, or 0."""
    try:
        return calendar.timegm(time.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def _signed_in(session):
    return bool(session and (session.cred.get("access_token") or session.cred.get("refresh_token")))


def _item(entry, **extra):
    if entry.get("content_hash"):
        extra["sha1"] = str(entry["content_hash"]).upper()
    return base.Item(entry.get("file_id") or "", entry.get("name") or "", entry.get("size") or 0,
                     entry.get("type") == "folder", extra)


class Aliyun(base.Provider):
    key = "aliyun"
    name_zh, name_en = "阿里云盘", "Aliyun Drive"
    login_url = WEB + "/drive"
    connections = CONNECTIONS
    share_needs_login = False

    def __init__(self):
        self._renewed = {}                  # old refresh token: what it was exchanged for, for other copies of the sign-in
        self._shares = {}                   # (share id, code): (share token, until when)
        self._saved = {}                    # (share id, file id, drive): id of the saved copy
        self._lock = threading.RLock()      # a refresh token works only once
        self._save_lock = threading.Lock()

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url.strip())
        if parts.scheme.lower() not in ("http", "https") or (parts.hostname or "") not in HOSTS:
            return None
        found = re.match(r"/s/([A-Za-z0-9]{6,})", parts.path)
        if not found:
            return None
        query = urllib.parse.parse_qs(parts.query)
        code = (query.get("pwd") or query.get("password") or [""])[0]
        return base.Share(self.key, url.strip(), found[1], code if re.fullmatch(r"[A-Za-z0-9]{4,8}", code) else "")

    # ------------------------------------------------------------ sign-in

    def credential(self, page):
        if (urllib.parse.urlsplit(page.url).hostname or "") not in HOSTS:
            return None
        kept = page.js("localStorage.getItem('token')")
        try:
            kept = json.loads(kept) if isinstance(kept, str) else kept
        except ValueError:
            return None
        if not isinstance(kept, dict) or not kept.get("access_token") or not kept.get("refresh_token"):
            return None
        expires = _when(kept.get("expire_time"))
        if expires and expires <= time.time():      # an old sign-in: wait until the web app has renewed or dropped it
            return None
        cred = {"access_token": kept["access_token"], "refresh_token": kept["refresh_token"],
                "expires": expires or int(time.time()) + 3600, "user_id": kept.get("user_id") or "",
                "nick_name": kept.get("nick_name") or kept.get("user_name") or "",
                "drive_id": kept.get("default_drive_id") or "", "resource_drive_id": kept.get("resource_drive_id") or ""}
        # the web app's own device id, so that signing requests later does not add another device to the account
        device = next((c["value"] for c in page.cookies()
                       if c.get("name") == "cna" and c.get("domain", "").lstrip(".").endswith(("alipan.com", "aliyundrive.com"))), "")
        if device:
            cred["device_id"] = urllib.parse.unquote(device)
        return cred

    def _renew(self, session, stale):
        """A new access token in place of `stale`, unless somebody else has already fetched one."""
        with self._lock:
            cred = session.cred
            if cred.get("access_token") != stale:
                return
            for _ in range(len(self._renewed)):
                newer = self._renewed.get(cred.get("refresh_token"))
                if not newer:
                    break
                cred.update(newer)
            if cred.get("access_token") != stale and cred.get("expires", 0) > time.time():
                session.save()
                return
            old = cred.get("refresh_token")
            if not old:
                raise UserError("pan_login")
            status, answer = _post(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": old}, {})
            if not answer.get("access_token"):
                error = _refusal(status, answer)
                if status in (400, 401, 403) and error.key == "pan_failed":
                    error = UserError("pan_login")
                raise error
            new = {"access_token": answer["access_token"], "refresh_token": answer.get("refresh_token") or old,
                   "expires": int(time.time()) + int(answer.get("expires_in") or 3600)}
            for name, field in (("user_id", "user_id"), ("nick_name", "nick_name"), ("drive_id", "default_drive_id"),
                                ("resource_drive_id", "resource_drive_id")):
                if answer.get(field):
                    new[name] = answer[field]
            if new["refresh_token"] != old:
                self._renewed[old] = new
            cred.update(new)
            session.save()

    def _token(self, session):
        if not _signed_in(session):
            raise UserError("pan_login")
        cred = session.cred
        if not cred.get("access_token") or cred.get("expires", 0) - 300 < time.time():
            if cred.get("refresh_token"):
                self._renew(session, cred.get("access_token"))
            elif cred.get("expires", 0) < time.time():
                raise UserError("pan_login")
        return cred["access_token"]

    def _api(self, session, url, body=None, share_token="", canary=CANARY):
        """(status, answer) of a call as the signed-in user, renewing the token or the device session once if asked for."""
        url = url if url.startswith("https://") else API + url
        renewed = signed = False
        while True:
            token = self._token(session)
            cred = session.cred
            head = {"Authorization": "Bearer " + token, "X-Canary": canary}
            if share_token:
                head["x-share-token"] = share_token
            if cred.get("signature"):
                head.update({"X-Device-Id": cred["device_id"], "X-Signature": cred["signature"]})
            status, answer = _post(url, body or {}, head)
            code = str(answer.get("code") or "")
            if code in TOKEN_ENDED and not renewed and cred.get("refresh_token"):
                renewed = True
                self._renew(session, token)
            elif code in UNSIGNED and not signed:
                signed = True
                self._sign_device(session)
            else:
                return status, answer

    def _must(self, session, url, body=None, page="", **kw):
        status, answer = self._api(session, url, body, **kw)
        if not _ok(status, answer):
            raise _refusal(status, answer, page)
        return answer

    def _sign_device(self, session):
        """Open a "device session": the site wants some calls signed with a secp256k1 key that it has been told about."""
        with self._lock:
            cred = session.cred
            if not cred.get("user_id"):
                self._user(session)
            cred.setdefault("device_id", secrets.token_hex(16))
            if not cred.get("device_key"):
                cred["device_key"] = f"{secrets.randbelow(_secp256k1.N - 1) + 1:064x}"
            key = int(cred["device_key"], 16)
            r, s, v = _secp256k1.sign(key, f"{APP_ID}:{cred['device_id']}:{cred['user_id']}:0".encode())
            signature = f"{r:064x}{s:064x}{v:02x}"
            status, answer = _post(API + "/users/v1/users/device/create_session",
                                   {"deviceName": "PinDown", "pubKey": _secp256k1.public_key(key),
                                    "modelName": "Mac网页版" if sys.platform == "darwin" else "Windows网页版"},
                                   {"Authorization": "Bearer " + self._token(session), "X-Canary": CANARY,
                                    "X-Device-Id": cred["device_id"], "X-Signature": signature})
            if not _ok(status, answer) or not answer.get("result"):
                raise _refusal(status, answer)
            cred["signature"] = signature
            session.save()

    def _user(self, session):
        answer = self._must(session, "/v2/user/get")
        cred = session.cred
        cred["user_id"] = answer.get("user_id") or cred.get("user_id", "")
        cred["nick_name"] = answer.get("nick_name") or answer.get("user_name") or cred.get("nick_name", "")
        cred["drive_id"] = answer.get("backup_drive_id") or answer.get("default_drive_id") or cred.get("drive_id", "")
        cred["resource_drive_id"] = answer.get("resource_drive_id") or cred.get("resource_drive_id", "")
        session.save()

    def _drives(self, session):
        """(id of the resource drive, id of the backup drive); either may be ""."""
        cred = session.cred
        if not cred.get("drives_asked"):
            if not (cred.get("drive_id") and cred.get("resource_drive_id")):
                self._user(session)
            cred["drives_asked"] = True
            session.save()
        resource, backup = cred.get("resource_drive_id") or "", cred.get("drive_id") or ""
        if not resource and not backup:
            cred.pop("drives_asked")
            raise UserError("pan_failed", detail="no drive found")
        return resource, "" if backup == resource else backup

    def account(self, session):
        if not session.cred.get("nick_name"):
            self._user(session)
        return session.cred.get("nick_name", "")

    # ------------------------------------------------------------ files

    def list(self, session, share, folder=None):
        if share is not None:
            start = re.match(r"/s/[A-Za-z0-9]+/folder/([A-Za-z0-9]+)", urllib.parse.urlsplit(share.url).path)
            parent = folder.id if folder else start[1] if start else "root"
            return self._pages(lambda marker: self._shared(
                session, share, "/adrive/v2/file/list_by_share",
                {"share_id": share.sid, "parent_file_id": parent, "limit": 100, "order_by": "name",
                 "order_direction": "ASC", "marker": marker}))
        self._token(session)                # an ended sign-in is said here, not only inside the first folder
        if folder:
            return self._own(session, folder.extra["drive"], folder.extra.get("parent") or folder.id)
        resource, backup = self._drives(session)
        if resource and backup:
            return [base.Item("drive-" + drive, name, folder=True, extra={"drive": drive, "parent": "root"})
                    for drive, name in ((resource, "资源库"), (backup, "备份盘"))]
        return self._own(session, resource or backup, "root")

    @staticmethod
    def _pages(ask, **extra):
        found, marker = [], ""
        for _ in range(500):
            answer = ask(marker)
            found += [_item(entry, **extra) for entry in answer.get("items") or []]
            marker = answer.get("next_marker") or ""
            if not marker:
                break
        return found

    def _own(self, session, drive, parent):
        def ask(marker):
            body = {"drive_id": drive, "parent_file_id": parent, "limit": 200, "all": False, "fields": "*",
                    "order_by": "name", "order_direction": "ASC"}
            if marker:
                body["marker"] = marker
            return self._must(session, "/adrive/v3/file/list", body)
        return self._pages(ask, drive=drive)

    def link(self, session, share, item):
        self._token(session)
        if share is None:
            return self._own_link(session, item.extra["drive"], item.id, item.size)
        status, answer = self._shared_as_user(session, share, "/v2/file/get_share_link_download_url",
                                              {"share_id": share.sid, "file_id": item.id, "expire_sec": 600})
        url = answer.get("download_url") or answer.get("url")
        if _ok(status, answer) and url:
            return self._link(url, answer.get("size") or item.size)
        error = _refusal(status, answer, share.url)
        if error.key in ("pan_login", "pan_verify", "pan_member") or status == 429 or status >= 500:
            raise error
        # every other refusal leaves saving the file and fetching the copy
        drive, file_id = self._keep(session, share, item)
        return self._own_link(session, drive, file_id, item.size)

    def _own_link(self, session, drive, file_id, size):
        answer = self._must(session, "/v2/file/get_download_url",
                            {"drive_id": drive, "file_id": file_id, "expire_sec": EXPIRE})
        url = answer.get("url") or answer.get("cdn_url")
        if not url:
            raise UserError("pan_failed", detail="no download address")
        return self._link(url, answer.get("size") or size)

    @staticmethod
    def _link(url, size):
        # a signed storage address: no token and no cookies, but it is only served with this Referer
        return base.Link(url, {"User-Agent": UA, "Referer": WEB + "/"}, open=True, connections=CONNECTIONS, size=int(size))

    # ------------------------------------------------------------ shares

    def _share_token(self, share):
        token, until = self._shares.get((share.sid, share.code), ("", 0))
        if until - 300 > time.time():
            return token
        status, answer = _post(API + "/v2/share_link/get_share_token",
                               {"share_id": share.sid, "share_pwd": share.code}, {"X-Canary": SHARE_CANARY}, share.url)
        if not _ok(status, answer) or not answer.get("share_token"):
            raise _refusal(status, answer, share.url)
        token = answer["share_token"]
        self._shares[share.sid, share.code] = token, time.time() + int(answer.get("expires_in") or 7200)
        return token

    def _shared_as_user(self, session, share, path, body):
        """(status, answer) of a signed-in call about a share, with a new share token if the kept one has run out."""
        for again in (True, False):
            status, answer = self._api(session, path, body, self._share_token(share), SHARE_CANARY)
            if answer.get("code") != "ShareLinkTokenInvalid" or not again:
                return status, answer
            self._shares.pop((share.sid, share.code), None)

    def _shared(self, session, share, path, body):
        """The answer of a call that reads a share: as a visitor, and as the user only if the site insists."""
        for again in (True, False):
            status, answer = _post(API + path, body, {"x-share-token": self._share_token(share),
                                                      "X-Canary": SHARE_CANARY}, share.url)
            if answer.get("code") != "ShareLinkTokenInvalid" or not again:
                break
            self._shares.pop((share.sid, share.code), None)
        if answer.get("code") in TOKEN_ENDED and _signed_in(session):
            status, answer = self._shared_as_user(session, share, path, body)
        if not _ok(status, answer):
            raise _refusal(status, answer, share.url)
        return answer

    def _make(self, session, drive, parent, name):
        """The folder of this name, made if it is not there."""
        answer = self._must(session, "/adrive/v2/file/createWithFolders",
                            {"drive_id": drive, "parent_file_id": parent, "name": name, "type": "folder",
                             "check_name_mode": "refuse"})
        if not answer.get("file_id"):
            raise UserError("pan_failed", detail="the folder could not be made")
        return answer["file_id"]

    def _keep(self, session, share, item):
        """(drive, file id) of this shared file in the user's own drive, saving it there if it is not there yet."""
        resource, backup = self._drives(session)
        drive = resource or backup
        with self._save_lock:
            key = share.sid, item.id, drive
            folder = self._make(session, drive, self._make(session, drive, "root", FOLDER), share.sid)

            def there(file_id=""):
                sha1 = item.extra.get("sha1")
                for e in self._own(session, drive, folder):
                    if not e.folder and e.size == item.size and (
                            e.id == file_id or (e.extra.get("sha1") == sha1 if sha1 else e.name == item.name)):
                        return e.id

            saved = there(self._saved.get(key, ""))
            if not saved:
                saved = self._copy(session, share, item, drive, folder) or there()
                if not saved:
                    raise UserError("pan_failed", detail="the file was not saved")
            self._saved[key] = saved
            return drive, saved

    def _copy(self, session, share, item, drive, folder):
        request = {"id": "0", "method": "POST", "url": "/file/copy", "headers": {"Content-Type": "application/json"},
                   "body": {"share_id": share.sid, "file_id": item.id, "to_drive_id": drive, "to_parent_file_id": folder,
                            "auto_rename": True}}
        status, answer = self._shared_as_user(session, share, "/adrive/v4/batch",
                                              {"requests": [request], "resource": "file"})
        replies = answer.get("responses") or []
        if not _ok(status, answer) or not replies:
            raise _refusal(status, answer, share.url)
        status, answer = int(replies[0].get("status") or 0), replies[0].get("body") or {}
        if not 200 <= status < 300:
            raise _refusal(status, answer, share.url)
        task = answer.get("async_task_id")
        for _ in range(60 if task else 0):
            state = str(self._must(session, "/v2/async_task/get", {"async_task_id": task}).get("state")).lower()
            if state in ("succeed", "success"):
                break
            if state in ("failed", "fail", "cancelled"):
                raise UserError("pan_failed", detail="saving the file failed")
            time.sleep(0.5)
        return answer.get("file_id")


provider = Aliyun()
