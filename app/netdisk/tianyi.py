# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tianyi Cloud (cloud.189.cn), after the work of GeZi-downloader and LinkSwift (AGPL-3.0, see NOTICE.md in this folder).

The sign-in is the cookies of the web app; the site exchanges them now and then, and the new ones are kept. A share is listed
without signing in. When the site does not give the address of a shared file directly, the file is first saved into the user's
netdisk under PinDown/<share code>; nothing there is ever deleted.

The site ties a sign-in to the address of the computer: the login window and PinDown must reach it the same way."""
import json
import random
import re
import threading
import time
import urllib.parse

from ..net import UserError
from . import base

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
SITE = "https://cloud.189.cn"
WEB = SITE + "/web/"
API = SITE + "/api/"
ROOT = "-11"                        # the top of one's own files; "0" is another, special folder
FOLDER = "PinDown"
CONNECTIONS = 32                    # GeZi's default for this site: many more are throttled
PAGE = 60
SIGNED = ("COOKIE_LOGIN_USER", "LOGIN_USER")
ROTATED = SIGNED + ("JSESSIONID",)

SIGNED_OUT = {"InvalidSessionKey", "CommonInvalidSessionKey", "InvalidAccessToken", "UserNotLogin", "SafeAccessLoginTimeout"}
GONE = {"ShareNotFound", "ShareInfoNotFound", "ShareExpired", "ShareExpiredError", "ShareCanceled", "ShareNotFoundFlatDir",
        "ShareAuditNotPass", "FileNotFound"}
NO_SPACE = re.compile(r"InsufficientStorageSpace|SpaceNotEnough|StorageSpaceNotEnough", re.I)
ALLOWANCE = re.compile(r"FlowOverLimit|TrafficOverLimit|NeedVip|VipRequired", re.I)
CHECK = re.compile(r"captcha|validateCode|verifyCode|needVerify|验证码", re.I)
OK = ("", "0", "SUCCESS", "Success", "success")


def _code(answer):
    for name in ("res_code", "errorCode", "code"):
        if answer.get(name) not in (None, ""):
            return str(answer[name])
    return ""


def _refusal(status, answer, url=""):
    """The UserError for an answer that is not a success."""
    code = _code(answer)
    code = code if code not in OK else str(answer.get("errorCode") or "")
    said = str(answer.get("res_message") or answer.get("errorMsg") or answer.get("message") or "")
    if code in SIGNED_OUT or status == 401 or 300 <= status < 400 or "check ip error" in said.lower():
        return UserError("pan_login")
    if code in GONE:
        return UserError("pan_gone")
    if "AccessCode" in code:
        return UserError("pan_code")
    if NO_SPACE.search(code):
        return UserError("pan_space")
    if ALLOWANCE.search(code):
        return UserError("pan_member")
    if CHECK.search(code + " " + said):
        return UserError("pan_verify", url=url or WEB)
    return UserError("pan_failed", detail=f"{said} ({code})".strip() if code not in OK else said or f"HTTP {status}")


def _signed_in(session):
    return bool(session and any(session.cred.get("cookies", {}).get(n) for n in SIGNED))


def _call(jar, path, params=None, form=None, extra_cookies=None):
    """(response, answer dict) of one API call with the cookies `jar`; what the site exchanges is put into `jar`."""
    head = {"User-Agent": UA, "Accept": "application/json;charset=UTF-8", "Sign-Type": "1", "Referer": WEB}
    if form is not None:
        head["Origin"] = SITE
    r = base.request(API + path + ".action", params={**(params or {}), "noCache": str(random.random())}, form=form,
                     headers=head, cookies={**jar, **(extra_cookies or {})} or None)
    for name, value in r.cookies().items():
        if name in ROTATED and value and value.lower() != "deleted" and jar:
            jar[name] = value
    if 300 <= r.status < 400:
        return r, {}
    try:
        answer = json.loads(r.body.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        if CHECK.search(r.body[:20000].decode("utf-8", "replace")):
            raise UserError("pan_verify", url=WEB)
        raise UserError("pan_failed", detail=f"HTTP {r.status}")
    return r, answer


def _good(r, answer):
    if not 200 <= r.status < 300:
        return False
    return not isinstance(answer, dict) or (_code(answer) in OK and answer.get("success") is not False)


def _item(entry, folder):
    extra = {"md5": str(entry["md5"]).upper()} if entry.get("md5") else {}
    return base.Item(entry.get("id") or entry.get("fileId") or "", entry.get("name") or entry.get("fileName") or "",
                     0 if folder else entry.get("size") or 0, folder, extra)


def _entries(ask):
    """All pages of a folder; `ask(number)` gives the answer for one."""
    found, seen = [], set()
    for number in range(1, 1000):
        answer = ask(number)
        part = answer.get("fileListAO") or answer
        page = [_item(e, True) for e in part.get("folderList") or []] + [_item(e, False) for e in part.get("fileList") or []]
        new = [i for i in page if i.id not in seen]
        seen.update(i.id for i in new)
        found += new
        count = int(part.get("count") or 0)
        if not new or (len(found) >= count if count else len(page) < PAGE):
            break
    return found


class Tianyi(base.Provider):
    key = "tianyi"
    name_zh, name_en = "天翼云盘", "Tianyi Cloud"
    login_url = WEB
    connections = CONNECTIONS
    share_needs_login = False

    def __init__(self):
        self._shares = {}                   # (share code, access code): what the site says about it
        self._refused = ("", 0)             # a sign-in cookie that did not work, and when it was tried
        self._save_lock = threading.Lock()

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url.strip())
        if parts.scheme.lower() not in ("http", "https") or (parts.hostname or "") not in (
                "cloud.189.cn", "h5.cloud.189.cn", "m.cloud.189.cn"):
            return None
        query = urllib.parse.parse_qs(parts.query)
        path = urllib.parse.unquote(parts.path)
        found = re.match(r"/t/([A-Za-z0-9]+)", path) or re.search(r"/t/([A-Za-z0-9]+)", parts.fragment)
        sid = found[1] if found else (query.get("code") or query.get("shareCode") or [""])[0] \
            if "share" in path else ""
        if not re.fullmatch(r"[A-Za-z0-9]{4,}", sid):
            return None
        code = (query.get("accessCode") or [""])[0]
        if not code:                        # "…/t/xxxx（访问码：abcd）" copied as one address
            written = re.search(r"访问码\s*[:：]\s*([A-Za-z0-9]{4})", urllib.parse.unquote(url))
            code = written[1] if written else ""
        return base.Share(self.key, url.strip(), sid, code if re.fullmatch(r"[A-Za-z0-9]{4,8}", code) else "")

    # ------------------------------------------------------------ sign-in

    def credential(self, page):
        host = urllib.parse.urlsplit(page.url).hostname or ""
        if host != "cloud.189.cn" and not host.endswith(".cloud.189.cn"):
            return None
        kept = [c for c in page.cookies() if c.get("domain", "").lstrip(".") in ("189.cn", "cloud.189.cn")]
        jar = {c["name"]: c["value"] for c in sorted(kept, key=lambda c: len(c["domain"].lstrip(".")))}
        mark = "".join(jar.get(n, "") for n in SIGNED)
        if not mark or (mark == self._refused[0] and time.monotonic() - self._refused[1] < 10):
            return None
        # the login window may still hold the cookies of an ended sign-in, so the site is asked whether they work
        try:
            r, answer = _call(jar, "open/user/getUserInfoForPortal")
        except UserError:
            return None
        if not _good(r, answer):
            if _code(answer) in SIGNED_OUT or r.status in (301, 302, 401):
                self._refused = (mark, time.monotonic())
                return None
        return {"cookies": jar, "name": answer.get("nickName") or answer.get("loginName") or ""}

    def browser_cookies(self, session):
        return base.jar_cookies(session, "cloud.189.cn")

    def keep_cookies(self, session, cookies):
        if session.cred.get("cookies"):
            base.keep_jar(session, base.of_domain(cookies, "189.cn"))

    def _ask(self, session, path, params=None, form=None, url="", share_cookie=None):
        """The answer of a call, if it is not a refusal. Signed in if the user is; cookies the site renews are kept."""
        jar = dict(session.cred.get("cookies") or {}) if session else {}
        before = dict(jar)
        r, answer = _call(jar, path, params, form, share_cookie)
        changed = {name: value for name, value in jar.items() if before.get(name) != value}
        if changed:
            session.cred["cookies"] = {**session.cred.get("cookies", {}), **changed}
            session.save()
        if not _good(r, answer):
            raise _refusal(r.status, answer if isinstance(answer, dict) else {}, url)
        return answer

    def _own(self, session, path, params=None, form=None, **kw):
        if not _signed_in(session):
            raise UserError("pan_login")
        return self._ask(session, path, params, form, **kw)

    def account(self, session):
        if not session.cred.get("name"):
            answer = self._own(session, "open/user/getUserInfoForPortal")
            session.cred["name"] = answer.get("nickName") or answer.get("loginName") or ""
            session.save()
        return session.cred["name"]

    # ------------------------------------------------------------ files

    def list(self, session, share, folder=None):
        if share is None:
            return self._folder(session, folder.id if folder else ROOT)
        info = self._share(session, share)
        file_id = folder.id if folder else info["fileId"]
        is_folder = True if folder else info["isFolder"]
        params = {"fileId": file_id, "isFolder": "true" if is_folder else "false", "shareId": info["shareId"],
                  "shareMode": info["shareMode"], "accessCode": share.code, "pageSize": PAGE, "iconOption": 5,
                  "orderBy": "lastOpTime", "descending": "true"}
        if is_folder:
            params["shareDirFileId"] = file_id
        return _entries(lambda number: self._ask(session, "open/share/listShareDir", {**params, "pageNum": number},
                                                 url=share.url, share_cookie=self._pass(share, info)))

    def _folder(self, session, folder_id):
        return _entries(lambda number: self._own(session, "open/file/listFiles", {
            "folderId": folder_id, "pageNum": number, "pageSize": PAGE, "iconOption": 5, "orderBy": "lastOpTime",
            "descending": "true", "mediaType": 0}))

    def link(self, session, share, item):
        if not _signed_in(session):
            raise UserError("pan_login")
        if share is None:
            return self._download(session, {"fileId": item.id, "dt": 1}, item.size)
        info = self._share(session, share)
        try:
            return self._download(session, {"fileId": item.id, "dt": 1, "shareId": info["shareId"]}, item.size,
                                  share.url, self._pass(share, info))
        except UserError as e:
            if e.key in ("pan_login", "pan_verify", "pan_member", "no_connection"):
                raise
        # every other refusal leaves saving the file and fetching the copy
        return self._download(session, {"fileId": self._keep(session, share, info, item), "dt": 1}, item.size)

    def _download(self, session, params, size, url="", share_cookie=None):
        answer = self._own(session, "open/file/getFileDownloadUrl", params, url=url, share_cookie=share_cookie)
        address = str(answer.get("fileDownloadUrl") or "").replace("&amp;", "&")
        if not address:
            raise UserError("pan_failed", detail="no download address")
        if address.startswith("//"):
            address = "https:" + address
        if address.startswith("http://download.cloud.189.cn"):
            address = "https" + address[4:]
        address, jar = self._resolve(address, dict(session.cred.get("cookies") or {}))
        parts = urllib.parse.urlsplit(address)
        named = {name.lower() for name in urllib.parse.parse_qs(parts.query)}
        # Only an address that the site has sent on to its storage is known to hold nothing of the account.
        free = (not jar and parts.hostname not in ("cloud.189.cn", "download.cloud.189.cn")
                and not named & {"sessionkey", "accesstoken"})
        cookies = [{"name": n, "value": v, "domain": ".189.cn", "path": "/"} for n, v in (jar or {}).items()]
        return base.Link(address, {"User-Agent": UA, "Referer": WEB}, cookies, free, CONNECTIONS, int(size))

    @staticmethod
    def _resolve(url, jar):
        """Follow the redirects of a download address: (address, the cookies it needs, or None if it needs none)."""
        send = None
        for _ in range(8):
            host = urllib.parse.urlsplit(url).hostname or ""
            ours = host == "189.cn" or host.endswith(".189.cn")
            r = base.request(url, headers={"User-Agent": UA, "Referer": WEB, "Range": "bytes=0-0"},
                             cookies=send if ours else None)
            if r.status in (301, 302, 303, 307, 308) and r.header("Location"):
                url = urllib.parse.urljoin(url, r.header("Location"))
                if (urllib.parse.urlsplit(url).hostname or "") == "open.e.189.cn":
                    raise UserError("pan_login")
                continue
            if r.status in (200, 206):
                return url, send if ours else None
            if send or not ours:
                break
            send = jar                      # the first answer without cookies was a refusal: once with them
        raise UserError("pan_failed", detail=f"HTTP {r.status}")

    # ------------------------------------------------------------ shares

    def _share(self, session, share):
        """What is needed to read a share: {shareId, fileId, isFolder, shareMode}. The access code is checked here."""
        known = self._shares.get((share.sid, share.code))
        if known:
            return known
        answer = self._ask(session, "open/share/getShareInfoByCodeV2", {"shareCode": share.sid}, url=share.url)
        share_id = answer.get("shareId")
        if str(answer.get("needAccessCode")) in ("1", "True") or not share_id:
            if not share.code:
                raise UserError("pan_code")
            checked = self._ask(session, "open/share/checkAccessCode",
                                {"shareCode": share.sid, "accessCode": share.code}, url=share.url)
            share_id = (checked.get("shareId") if isinstance(checked, dict) else checked) or share_id
            if not share_id:
                raise UserError("pan_code")
        info = {"shareId": str(share_id), "fileId": str(answer.get("fileId") or ""),
                "isFolder": str(answer.get("isFolder")) in ("1", "True", "true"),
                "shareMode": str(answer.get("shareMode") or 1)}
        self._shares[share.sid, share.code] = info
        return info

    @staticmethod
    def _pass(share, info):
        return {"share_" + info["shareId"]: share.code} if share.code else None

    def _make(self, session, parent, name):
        """The id of the folder of this name, made if it is not there."""
        for found in self._folder(session, parent):
            if found.folder and found.name == name:
                return found.id
        answer = self._own(session, "open/file/createFolder", form={"parentFolderId": parent, "folderName": name})
        if not answer.get("id"):
            raise UserError("pan_failed", detail="the folder could not be made")
        return str(answer["id"])

    def _keep(self, session, share, info, item):
        """The id of this shared file in the user's own netdisk, saving it there if it is not there yet."""
        with self._save_lock:
            folder = self._make(session, self._make(session, ROOT, FOLDER), share.sid)

            def there(where):
                md5 = item.extra.get("md5")
                for e in self._folder(session, where):
                    if not e.folder and e.name == item.name and e.size == item.size and (
                            not md5 or e.extra.get("md5", md5) == md5):
                        return e.id

            saved = there(folder)
            if saved:
                return saved
            if not self._copy(session, share, info, item, folder):      # another file of this name is in the way
                folder = self._make(session, folder, item.id)
                saved = there(folder)
                if saved:
                    return saved
                if not self._copy(session, share, info, item, folder):
                    raise UserError("pan_failed", detail="a file of this name is in the way")
            for wait in (0, 0.8, 1.6, 3):
                time.sleep(wait)
                saved = there(folder)
                if saved:
                    return saved
            raise UserError("pan_failed", detail="the file was not saved")

    def _copy(self, session, share, info, item, folder):
        """Save one file of a share into `folder`. False if a file of the same name is there."""
        tasks = json.dumps([{"fileId": item.id, "fileName": item.name, "isFolder": 0}], ensure_ascii=False)
        task = self._own(session, "open/batch/createBatchTask", url=share.url, share_cookie=self._pass(share, info),
                         form={"type": "SHARE_SAVE", "taskInfos": tasks, "targetFolderId": folder,
                               "shareId": info["shareId"], "copyType": 1}).get("taskId")
        if not task:
            raise UserError("pan_failed", detail="the file was not saved")
        for _ in range(60):
            answer = self._own(session, "open/batch/checkBatchTask", form={"taskId": task, "type": "SHARE_SAVE"},
                               url=share.url)
            status = int(answer.get("taskStatus") or 0)
            if answer.get("errorCode"):
                raise _refusal(200, answer, share.url)
            if status == 2:
                return False
            if status in (-1, 5) or (status == 4 and answer.get("failedCount")):
                raise UserError("pan_failed", detail="saving the file failed")
            if status == 4:
                return True
            time.sleep(0.8)
        raise UserError("pan_failed", detail="saving the file takes too long")


provider = Tianyi()
