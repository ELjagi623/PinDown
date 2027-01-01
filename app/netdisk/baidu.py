# SPDX-License-Identifier: AGPL-3.0-or-later
"""Baidu Netdisk, after the work of LinkSwift (AGPL-3.0, see NOTICE.md in this folder).

The user's own files go through the official xpan API with an access token. A share is read through the web API that
pan.baidu.com itself uses, which also needs the cookies of the web sign-in. When the site does not give the address of a shared
file directly, the file is first saved into the user's netdisk under /PinDown; nothing there is ever deleted."""
import base64
import json
import re
import time
import urllib.parse

from ..net import UserError
from . import base

# This app id belongs to the OpenList app (as in LinkSwift): swap in PinDown's own once it has one.
BAIDU_APP_ID = "omiOnr2tYnN9vSyDErcVFWpPU2mZA7YO"
AUTHORIZE = ("https://openapi.baidu.com/oauth/2.0/authorize?response_type=token&scope=basic,netdisk"
             f"&client_id={BAIDU_APP_ID}&redirect_uri=oob&confirm_login=0")

UA = "pan.baidu.com"                # Baidu answers 403 to large downloads with another User-Agent
PAN = "https://pan.baidu.com"
XPAN = PAN + "/rest/2.0/xpan/"
WEB = {"channel": "chunlei", "web": "1", "app_id": "250528", "clienttype": "0"}
FOLDER = "/PinDown"                 # where shared files are saved if they cannot be fetched from the share
CONNECTIONS = 4                     # Baidu is known to slow down accounts that open many connections; not measured

NOT_SIGNED_IN = {-6, 110, 20016, 20017, 31045}
HUMAN_CHECK = {-19, -20, -62, 9019}             # captcha or "need verify", on the share pages
SHARE_GONE = {-7, -21, 105, 115, 117, 140, 145}
NO_SPACE = {-10, -32, 31112}
MEMBERS_ONLY = {120, 130}                       # too many files for a non-member to save


def _number(value, other=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return other


def _errno(answer):
    return _number(answer.get("errno", answer.get("error_code", 0)), -1)


def _error(answer, where, url=""):
    """The UserError for a refusal. `where`: "own" (xpan), "share" (reading a share) or "save" (saving out of one)."""
    errno = _errno(answer)
    if errno == 12:                 # "some of them failed": the reason is with the file
        for one in answer.get("info") or []:
            if _errno(one):
                errno = _errno(one)
                break
    if where != "own":
        if errno in HUMAN_CHECK:
            return UserError("pan_verify", url=url)
        if errno in SHARE_GONE:
            return UserError("pan_gone")
    if where == "share" and errno in (-9, -12):
        return UserError("pan_code")
    if where == "save":
        if errno in NO_SPACE:
            return UserError("pan_space")
        if errno in MEMBERS_ONLY:
            return UserError("pan_member")
    # 111 and 9019 mean an ended token only for xpan; elsewhere they are a busy task and a human check
    if errno in NOT_SIGNED_IN or (where == "own" and errno in (111, 9019)):
        return UserError("pan_login")
    if errno in (31066, -9):
        return UserError("pan_gone")
    said = answer.get("show_msg") or answer.get("errmsg") or answer.get("err_msg") or answer.get("error_msg")
    return UserError("pan_failed", detail=f"{said} ({errno})" if said else f"errno {errno}")


def _ask(url, where, share_url="", **kw):
    """The JSON answer of a request, if it is not a refusal."""
    answer = base.request(url, **kw).json()
    if not isinstance(answer, dict):
        raise UserError("pan_failed", detail="unexpected answer")
    if _errno(answer):
        raise _error(answer, where, share_url)
    return answer


def _xpan(page, method, token, form=None, **params):
    return _ask(XPAN + page, "own", params={"method": method, "access_token": token, **params}, form=form,
                headers={"User-Agent": UA})


def _token(session):
    token, expires = session.cred.get("token"), session.cred.get("expires") or 0
    if not token or (expires and time.time() >= expires):
        raise UserError("pan_login")
    return token


def _jar(session):
    """{name: value} of the web sign-in's cookies that pan.baidu.com is to get."""
    jar = {}
    kept = [c for c in session.cred.get("cookies") or []
            if c.get("domain", "").lstrip(".") in ("baidu.com", "pan.baidu.com")]
    for c in sorted(kept, key=lambda c: len(c["domain"].lstrip("."))):       # pan.baidu.com's own win
        jar[c["name"]] = c["value"]
    return jar


def _entries(token, path):
    found = []
    while True:
        part = _xpan("file", "list", token, dir=path, start=len(found), limit=1000, order="name").get("list") or []
        found += part
        if len(part) < 1000:
            return found


def _item(entry, **extra):
    path = entry.get("path") or ""
    name = entry.get("server_filename") or entry.get("filename") or path.rsplit("/", 1)[-1]
    return base.Item(entry["fs_id"], name, _number(entry.get("size")), _number(entry.get("isdir")), {"path": path, **extra})


def _resolve(url, token):
    """Follow the redirects of a dlink: (address, whether it is free of the token)."""
    url += ("&" if "?" in url else "?") + urllib.parse.urlencode({"access_token": token})
    for _ in range(6):
        r = base.request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
        if r.status in (301, 302, 303, 307, 308) and r.header("Location"):
            url = urllib.parse.urljoin(url, r.header("Location"))
            continue
        if r.status in (200, 206):
            plain = urllib.parse.unquote(url)
            return url, "access_token" not in plain and token not in plain and "BDUSS" not in plain
        answer = r.json()
        if not isinstance(answer, dict) or not _errno(answer):
            break
        raise _error(answer, "own")
    raise UserError("pan_failed", detail=f"HTTP {r.status}")


def _own_link(token, fs_id, size):
    found = _xpan("multimedia", "filemetas", token, fsids=json.dumps([int(fs_id)]), dlink=1).get("list") or []
    if not found:
        raise UserError("pan_gone")
    if not found[0].get("dlink"):
        raise UserError("pan_failed", detail="no download address")
    url, free = _resolve(found[0]["dlink"], token)
    return base.Link(url, {"User-Agent": UA}, open=free, connections=CONNECTIONS,
                     size=_number(found[0].get("size"), size))


class Baidu(base.Provider):
    key = "baidu"
    name_zh, name_en = "百度网盘", "Baidu Netdisk"
    login_url = PAN + "/"           # the web sign-in first, whose cookies shares need; `credential` goes on from there
    connections = CONNECTIONS
    share_needs_login = False

    def __init__(self):
        self._keys = {}             # surl: (code, BDCLND) of shares whose code has been accepted
        self._window = None         # (id of the login page, its cookies on pan.baidu.com, when it was sent on)

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url.strip())
        if parts.scheme.lower() not in ("http", "https") or (parts.hostname or "") not in ("pan.baidu.com", "yun.baidu.com"):
            return None
        query = urllib.parse.parse_qs(parts.query)
        short = re.fullmatch(r"/s/1([A-Za-z0-9_-]+)/?", parts.path)
        if short:
            surl = short[1]
        elif parts.path.rstrip("/") in ("/share/init", "/wap/init"):
            surl = query.get("surl", [""])[0]
        else:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_-]+", surl):
            return None
        code = query.get("pwd", [""])[0]
        return base.Share(self.key, url.strip(), surl, code if re.fullmatch(r"[A-Za-z0-9]{4}", code) else "")

    # ------------------------------------------------------------ sign-in

    def credential(self, page):
        parts = urllib.parse.urlsplit(page.url)
        host = parts.hostname or ""
        seen = self._window if self._window and self._window[0] == id(page) else None
        if host == "openapi.baidu.com" and parts.path.endswith("/login_success"):
            answer = urllib.parse.parse_qs(parts.fragment or parts.query)
            token = answer.get("access_token", [""])[0]
            if not token:
                return None
            cookies = {(c["name"], c["domain"]): c for c in (seen[1] if seen else []) + self._cookies(page)}
            self._window = None
            return {"token": token, "expires": int(time.time()) + _number(answer.get("expires_in", [""])[0], 2592000),
                    "cookies": list(cookies.values())}
        if host in ("pan.baidu.com", "yun.baidu.com"):
            cookies = self._cookies(page)
            names = {c["name"] for c in cookies}
            if "BDUSS" in names and ("STOKEN" in names or parts.path.startswith("/disk")):
                # signed in: on to the token. Asked again only if the page has not moved for a while.
                if not seen or time.monotonic() - seen[2] > 15:
                    self._window = (id(page), cookies, time.monotonic())
                    page.goto(AUTHORIZE)            # the user agrees there themselves
        return None

    @staticmethod
    def _cookies(page):
        return [{k: c.get(k) for k in ("name", "value", "domain", "path", "secure")}
                for c in page.cookies() if ("." + c.get("domain", "").lstrip(".")).endswith(".baidu.com")]

    def browser_cookies(self, session):
        return [{**c, "path": c.get("path") or "/"} for c in session.cred.get("cookies") or []]

    def keep_cookies(self, session, cookies):
        old = {(c["name"], c["domain"]): c for c in session.cred.get("cookies") or []}
        if not old:
            return
        new = {(c["name"], c["domain"]): {k: c.get(k) for k in ("name", "value", "domain", "path", "secure")}
               for c in cookies if c.get("value") and ("." + (c.get("domain") or "").lstrip(".")).endswith(".baidu.com")}
        if any(old.get(k, {}).get("value") != c["value"] for k, c in new.items()):
            session.cred["cookies"] = list({**old, **new}.values())
            session.save()

    def account(self, session):
        if not session.cred.get("name"):
            answer = _xpan("nas", "uinfo", _token(session))
            session.cred["name"] = answer.get("netdisk_name") or answer.get("baidu_name") or ""
            session.save()
        return session.cred["name"]

    # ------------------------------------------------------------ files

    def list(self, session, share, folder=None):
        if share is None:
            path = folder.extra["path"] if folder else "/"
            return [_item(e) for e in _entries(_token(session), path)]
        jar = _jar(session) or base.request(PAN + "/").cookies()    # a visitor needs the site's visitor cookie
        page_url = self._page(share)
        key = self._key(share, jar)
        where = {"dir": folder.extra["path"]} if folder else {"root": 1}
        found, page = [], 1
        while True:
            try:
                answer = _ask(PAN + "/share/list", "share", page_url, headers={"Referer": page_url},
                              params={**WEB, "shorturl": share.sid, "page": page, "num": 100, "order": "name", **where},
                              cookies={**jar, "BDCLND": key} if key else jar)
            except UserError as e:
                if e.key != "pan_code" or not key or share.sid not in self._keys:
                    raise
                del self._keys[share.sid]               # the kept key has run out: once more with the code
                key = self._key(share, jar)
                continue
            part = answer.get("list") or []
            above = folder.extra if folder else {}
            ids = {"shareid": str(answer.get("share_id") or answer.get("shareid") or above.get("shareid") or ""),
                   "uk": str(answer.get("uk") or above.get("uk") or "")}
            found += [_item(entry, **ids) for entry in part]
            if len(part) < 100:
                return found
            page += 1

    def link(self, session, share, item):
        token = _token(session)
        if share is None:
            return _own_link(token, item.id, item.size)
        jar = _jar(session)
        if "BDUSS" not in jar:
            raise UserError("pan_login")
        page_url = self._page(share)
        key = self._key(share, jar)
        if key:
            jar["BDCLND"] = key
        head = {"Referer": page_url}
        answer = _ask(PAN + "/api/gettemplatevariable", "own", headers=head, cookies=jar,
                      params={**WEB, "fields": '["bdstoken"]'})
        web = {**WEB, "bdstoken": (answer.get("result") or {}).get("bdstoken", ""),
               "logid": base64.b64encode(jar.get("BAIDUID", "").encode()).decode()}
        link = self._direct(token, share, item, jar, web, head)
        if link:
            return link
        return _own_link(token, self._save(token, share, item, jar, web, head), item.size)

    # ------------------------------------------------------------ shares

    @staticmethod
    def _page(share):
        return f"{PAN}/s/1{share.sid}" + (f"?pwd={share.code}" if share.code else "")

    def _key(self, share, jar):
        """The BDCLND cookie that the right extraction code earns; "" for a share without a code."""
        if not share.code:
            return ""
        code, key = self._keys.get(share.sid, ("", ""))
        if code == share.code:
            return key
        page_url = self._page(share)
        answer = _ask(PAN + "/share/verify", "share", page_url, params={**WEB, "surl": share.sid}, cookies=jar,
                      form={"pwd": share.code, "vcode": "", "vcode_str": ""},
                      headers={"Referer": f"{PAN}/share/init?surl={share.sid}"})
        key = answer.get("randsk") or ""
        self._keys[share.sid] = (share.code, key)
        return key

    def _direct(self, token, share, item, jar, web, head):
        """The address as the share page asks for it, or None if the site only gives the file after it is saved."""
        page_url = self._page(share)

        def refused(answer):
            error = _error(answer, "share", page_url)
            # only a human check and an ended sign-in stop here; every other refusal leaves saving the file
            if error.key in ("pan_verify", "pan_login"):
                raise error

        sign = base.request(PAN + "/share/tplconfig", headers=head, cookies=jar,
                            params={**web, "fields": "sign,timestamp", "surl": "1" + share.sid}).json()
        data = sign.get("data") or {}
        if _errno(sign) or not data.get("sign"):
            return refused(sign)
        form = {"encrypt": 0, "product": "share", "uk": item.extra["uk"], "primaryid": item.extra["shareid"],
                "fid_list": json.dumps([int(item.id)])}
        if jar.get("BDCLND"):
            form["extra"] = json.dumps({"sekey": urllib.parse.unquote(jar["BDCLND"])})
        answer = base.request(PAN + "/api/sharedownload", form=form, headers=head, cookies=jar,
                              params={**web, "sign": data["sign"], "timestamp": data.get("timestamp", "")}).json()
        if _errno(answer):
            return refused(answer)
        files = answer.get("list")                  # a string (encrypted) for a file that is too large to give like this
        if not isinstance(files, list) or not files or not files[0].get("dlink"):
            return None
        try:
            url, free = _resolve(files[0]["dlink"], token)
        except UserError as e:
            if e.key in ("no_connection", "pan_login"):
                raise
            return None
        return base.Link(url, {"User-Agent": UA}, open=free, connections=CONNECTIONS, size=item.size)

    def _save(self, token, share, item, jar, web, head):
        """The fs_id of this shared file in the user's own netdisk, saving it there if it is not there yet."""
        folder = f"{FOLDER}/{item.extra['shareid']}"         # one folder per share, so that equal names do not meet

        def there():
            for e in _entries(token, folder):
                found = _item(e)
                if not found.folder and found.name == item.name and found.size == item.size:
                    return found.id

        try:
            saved = there()
        except UserError as e:
            if e.key != "pan_gone":
                raise
            for path in (FOLDER, folder):
                made = base.request(XPAN + "file", params={"method": "create", "access_token": token},
                                    form={"path": path, "isdir": 1, "rtype": 0}, headers={"User-Agent": UA}).json()
                if _errno(made) not in (0, -8):             # -8: it is there already
                    raise _error(made, "own")
            saved = None
        if saved:
            return saved
        answer = _ask(PAN + "/share/transfer", "save", self._page(share), headers=head, cookies=jar,
                      params={**web, "shareid": item.extra["shareid"], "from": item.extra["uk"], "ondup": "newcopy",
                              "sekey": urllib.parse.unquote(jar.get("BDCLND", ""))},
                      form={"fsidlist": json.dumps([int(item.id)]), "path": folder})
        for one in (answer.get("extra") or {}).get("list") or []:
            if one.get("to_fs_id"):
                return one["to_fs_id"]
        saved = there()
        if not saved:
            raise UserError("pan_failed", detail="the file was not saved")
        return saved


provider = Baidu()
