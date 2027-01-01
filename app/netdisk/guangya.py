# SPDX-License-Identifier: AGPL-3.0-or-later
"""Guangya netdisk (guangyapan.com), after the work of LinkSwift (AGPL-3.0, see NOTICE.md in this folder); the calls that list
files are those of the site's own web page.

The sign-in is the token the web app keeps in the page's storage; it is renewed here when it runs out. A share is listed without
signing in, and nothing is saved into the user's netdisk."""
import datetime
import json
import re
import threading
import time
import urllib.parse

from ..net import UserError
from . import base

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
DOWNLOAD_UA = "Mozilla/5.0 (Linux; Android) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/34.0.1847.131 Safari/537.36"
SITE = "https://www.guangyapan.com"
API = "https://api.guangyapan.com/nd.bizuserres.s/v1"
ACCOUNT = "https://account.guangyapan.com/v1"
CLIENT_ID = "aMe-8VSlkrbQXpUR"        # the web app's own, not a secret
PAGE, MOST_PAGES = 100, 1000
FOLDER = 2                          # resType of a folder

HOSTS = re.compile(r"(?:^|\.)guangyapan\.com$", re.I)
PATH = re.compile(r"/s/([A-Za-z0-9_-]+)")
STORED = r"""(() => {
    if (!/(^|\.)guangyapan\.com$/.test(location.hostname)) return null;
    let cred = localStorage.getItem("credentials_%s");
    for (let i = 0; !cred && i < localStorage.length; i++) {
        const key = localStorage.key(i);
        if (/^credentials_/.test(key)) cred = localStorage.getItem(key);
    }
    return {cred, did: localStorage.getItem("swangpan_web_device_id"), device: localStorage.getItem("deviceid")};
})()""" % CLIENT_ID

# what the site answers, as the web app and LinkSwift read it
BAD_PARAMETER, SIGNED_OUT, CHECK_AGAIN, WRONG_CODE, STALE_SHARE = 112, 117, 9, 209, 210
GONE = {200, 201, 202}              # not valid any more, or expired
MEMBER = {205, 206, 207, 254, 504}  # a share to be paid for, or a file too large without membership
NO_SPACE = {157}
CHECK = re.compile(r"captcha|人机|安全验证|滑块", re.I)

_renewing = threading.Lock()


def _when(value):
    """Seconds since 1970 of the time the web app wrote down, 0 if there is none."""
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0


def _refusal(code, said, page, signed, share):
    """The UserError for an answer that is not a success."""
    if code == SIGNED_OUT or (code == 207 and not signed):           # 207: the sharer wants people to sign in
        return UserError("pan_login")
    if code == CHECK_AGAIN or CHECK.search(said):
        return UserError("pan_verify", url=page)
    if code == WRONG_CODE:
        return UserError("pan_code")
    if code in GONE or (share and code == BAD_PARAMETER):
        return UserError("pan_gone")
    if code in MEMBER:
        return UserError("pan_member")
    if code in NO_SPACE:
        return UserError("pan_space")
    return UserError("pan_failed", detail=f"{said} ({code})".strip())


def _renew(session, stale):
    """A new access token for the one `stale`."""
    with _renewing:
        cred = session.cred
        if cred.get("access_token") != stale:       # another thread has done it
            return
        if not cred.get("refresh_token"):
            raise UserError("pan_login")
        r = base.request(ACCOUNT + "/auth/token", method="POST",
                         data={"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": cred["refresh_token"]},
                         headers={"User-Agent": UA, "x-client-id": CLIENT_ID, "x-device-id": cred.get("device", ""),
                                  "Origin": SITE, "Referer": SITE + "/"})
        if r.status >= 500:
            raise UserError("pan_failed", detail=f"HTTP {r.status}")
        answer = r.json()
        if not isinstance(answer, dict) or not answer.get("access_token"):
            if isinstance(answer, dict) and CHECK.search(str(answer.get("error") or "")):
                raise UserError("pan_verify", url=SITE)
            raise UserError("pan_login")
        cred["access_token"] = answer["access_token"]
        cred["refresh_token"] = answer.get("refresh_token") or cred["refresh_token"]
        cred["token_type"] = answer.get("token_type") or cred.get("token_type") or "Bearer"
        cred["expires_at"] = time.time() + float(answer.get("expires_in") or 7200)
        session.save()


def _send(cred, path, body, signed):
    headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*", "dt": "4", "Origin": SITE, "Referer": SITE + "/"}
    if cred.get("did"):
        headers["did"] = cred["did"]
    if cred.get("device"):
        headers["X-Device-Id"] = cred["device"]
    if signed:
        headers["Authorization"] = f"{cred.get('token_type') or 'Bearer'} {cred['access_token']}"
    r = base.request(API + path, method="POST", data=body, headers=headers)
    answer = r.json()
    if not isinstance(answer, dict):
        raise UserError("pan_failed", detail=f"HTTP {r.status}")
    code = answer.get("code")
    if r.status == 401 and not code:
        code = SIGNED_OUT
    if code in (None, 0) and r.status >= 400:
        code = r.status
    return code, answer


def _call(session, path, body, share=None):
    """(code, said, data, signed) of one call. `share`: the call also works without a sign-in."""
    cred = session.cred if session else {}
    signed = bool(cred.get("access_token"))
    if not signed and not share:
        raise UserError("pan_login")
    try:
        if signed and cred.get("expires_at") and cred["expires_at"] < time.time() + 60:
            _renew(session, cred["access_token"])
        token = cred.get("access_token")
        code, answer = _send(cred, path, body, signed)
        if code == SIGNED_OUT and signed:
            _renew(session, token)
            code, answer = _send(cred, path, body, signed)
    except UserError as e:
        if e.key != "pan_login" or not share:
            raise
        code = SIGNED_OUT
    if code == SIGNED_OUT and signed and share:                      # an ended sign-in does not close a public share
        signed = False
        code, answer = _send({k: v for k, v in cred.items() if k in ("did", "device")}, path, body, False)
    return code, str(answer.get("msg") or ""), answer.get("data") or {}, signed


def _data(session, path, body, share=None):
    code, said, data, signed = _call(session, path, body, share)
    if code in (None, 0):
        return data
    raise _refusal(code, said, share.url if share else SITE, signed, bool(share))


class Guangya(base.Provider):
    key = "guangya"
    name_zh, name_en = "光鸭云盘", "Guangya"
    login_url = SITE + "/"
    share_needs_login = False

    def __init__(self):
        self._tokens = {}                                            # (share id, code): token of the share, only in memory

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not HOSTS.search(parts.hostname or ""):
            return None
        found = PATH.match(parts.path)
        if not found:
            return None
        query = urllib.parse.parse_qs(parts.query)
        code = (query.get("code") or query.get("pwd") or [""])[0].strip()
        return base.Share(self.key, url, found[1], code)

    def credential(self, page):
        found = page.js(STORED)
        if not isinstance(found, dict) or not found.get("cred"):
            return None
        try:
            stored = json.loads(found["cred"])
            token = stored["access_token"]
        except (ValueError, KeyError, TypeError):
            return None
        ends = _when(stored.get("expires_at"))
        if not token or "anonymous" in str(stored.get("scope") or "") or (ends and ends < time.time()):
            return None                                              # an ended one the page renews by itself
        device = re.search(r"[A-Za-z0-9]{32}", str(found.get("device") or ""))
        return {"access_token": token, "refresh_token": stored.get("refresh_token") or "",
                "token_type": stored.get("token_type") or "Bearer", "expires_at": ends,
                "did": str(found.get("did") or "").strip('"'), "device": device[0] if device else ""}

    def account(self, session):
        cred = session.cred if session else {}
        if not cred.get("access_token"):
            raise UserError("pan_login")
        if cred.get("expires_at") and cred["expires_at"] < time.time() + 60:
            _renew(session, cred["access_token"])
        for again in (True, False):
            token = cred["access_token"]
            r = base.request(ACCOUNT + "/user/me", headers={"User-Agent": UA, "x-client-id": CLIENT_ID,
                             "x-device-id": cred.get("device", ""), "Origin": SITE,
                             "Authorization": f"{cred.get('token_type') or 'Bearer'} {token}"})
            if r.status != 401:
                break
            if not again:
                raise UserError("pan_login")
            _renew(session, token)
        answer = r.json()
        if r.status >= 400 or not isinstance(answer, dict):
            raise UserError("pan_failed", detail=f"HTTP {r.status}")
        name = str(answer.get("name") or answer.get("username") or "")
        if not name:
            phone = str(answer.get("phone_number") or "")
            name = phone[:-8] + "****" + phone[-4:] if len(phone) > 8 else phone
        return name

    def _share_token(self, session, share):
        key = (share.sid, share.code)
        if key not in self._tokens:
            body = {"shareId": share.sid}
            if share.code:
                body["code"] = share.code
            token = _data(session, "/get_share_access_token", body, share).get("accessToken")
            if not token:
                raise UserError("pan_failed", detail="no share token")
            self._tokens[key] = token
        return self._tokens[key]

    def _shared(self, session, share, path, body):
        """A call that needs the share's token, which is asked for again once it has run out."""
        for again in (True, False):
            code, said, data, signed = _call(session, path, {**body, "accessToken": self._share_token(session, share)}, share)
            if code in (None, 0):
                return data
            if code != STALE_SHARE or not again:
                raise _refusal(code, said, share.url, signed, False)
            self._tokens.pop((share.sid, share.code), None)

    def list(self, session, share, folder=None):
        where = {"pageSize": PAGE, "orderBy": 0, "sortType": 0, "parentId": folder.id if folder else ""}
        found, cursor = [], None
        for page in range(MOST_PAGES):
            if share:
                data = self._shared(session, share, "/get_share_page_files_list",
                                    {**where, "cursor": cursor} if cursor else where)
            else:
                data = _data(session, "/file/get_file_list", {**where, "page": page})
            entries = data.get("list") or []
            found += [base.Item(f["fileId"], f["fileName"], f.get("fileSize"), f.get("resType") == FOLDER) for f in entries]
            if share:
                further = data.get("cursor")
                if not data.get("hasMore") or not further or further == cursor:
                    break
                cursor = further
            else:
                total = data.get("total")
                if not entries or (isinstance(total, int) and page * PAGE + len(entries) >= total):
                    break
        return found

    def link(self, session, share, item):
        if share:
            data = self._shared(session, share, "/get_share_download_url", {"fileId": item.id})
        else:
            data = _data(session, "/get_res_download_url", {"fileId": item.id})
        url = data.get("signedURL") or data.get("downloadUrl") or ""
        if not url.startswith(("http://", "https://")):
            raise UserError("pan_failed", detail="no address")
        return base.Link(url, headers={"User-Agent": DOWNLOAD_UA}, open=True, size=item.size)


provider = Guangya()
