# SPDX-License-Identifier: AGPL-3.0-or-later
"""115 netdisk (115.com, 115cdn.com). Follows GeZi.Providers/Pan115 of GeZi-downloader.

A shared file is asked for directly. Only if the site refuses that is it saved into the folder "PinDown" of the user's own
netdisk and fetched from there; nothing is ever deleted.

The download address is tied to the User-Agent that asked for it and usually to a cookie that came with it, and it tells how
many connections it allows (`c=` in the address)."""
import json
import re
import threading
import time
import urllib.parse

from ..net import UserError
from . import _m115, base
from .base import Item, Link, Provider, Share

WEB = "https://webapi.115.com"
SNAP = "https://115cdn.com/webapi/share/snap"
APP = "https://proapi.115.com/app"
WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/127.0.0.0 Safari/537.36")
CLIENT_UA = "Mozilla/5.0 115Browser/36.0.1"         # for asking an address and for downloading from it
REFERER = "https://115.com/"
FOLDER = "PinDown"
PAGE, PAGES = 100, 500              # entries asked at a time, and the most pages of one folder
POLLS, POLL_WAIT = 10, 0.5          # until a saved share shows up
ACCOUNT = ("UID", "CID", "SEID", "KID")             # the cookies of the sign-in
_HOSTS = ("115.com", "115cdn.com", "115cdn.net", "115rc.com", "anxia.com")


class _Refused(UserError):
    """The site said no, for a reason that has no name of its own. Saving the share first may still work."""

    def __init__(self, detail, code=0):
        super().__init__("pan_failed", detail=detail)
        self.code = code


def _number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _ours(host, domains=_HOSTS):
    host = (host or "").lstrip(".").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def _referer(share):
    if not share:
        return REFERER
    page = "https://115cdn.com/s/" + share.sid
    return f"{page}?password={urllib.parse.quote(share.code)}&" if share.code else page


def _check(answer, share):
    """`answer` if the site did what was asked."""
    if answer.get("state"):
        return answer
    code = _number(answer.get("errno") or answer.get("errNo") or answer.get("code"))
    said = str(next((answer[k] for k in ("error", "errmsg", "message", "msg") if answer.get(k)), ""))
    page = _referer(share)
    if code in (99, 401, 990001) or "登录" in said:
        raise UserError("pan_login")
    if re.search("提取码|访问码|接收码|密码|口令", said):
        raise UserError("pan_code")
    if re.search("频繁|验证|风控", said):
        raise UserError("pan_verify", url=page)
    if re.search("空间不足|容量不足|空间已满", said):
        raise UserError("pan_space")
    if re.search("会员|VIP", said, re.I):
        raise UserError("pan_member")
    if re.search("分享.{0,8}(取消|过期|失效|删除|不存在)|(文件|目录|链接).{0,8}(不存在|已删除|过期|失效)", said):
        raise UserError("pan_gone")
    raise _Refused(f"{said} ({code})".strip(), code)


def _set_cookies(r):
    """(name, value, path) of each cookie that an answer sets."""
    lines = r.headers.get_all("Set-Cookie") or [] if hasattr(r.headers, "get_all") else []
    found = []
    for line in lines:
        pair, _, rest = line.partition(";")
        name, sign, value = pair.partition("=")
        if sign and name.strip():
            path = re.search(r"(?:^|;)\s*path=([^;]*)", rest, re.I)
            found.append((name.strip(), value.strip(), path[1].strip() if path else "/"))
    return found


def _call(session, url, share=None, params=None, form=None, ua=WEB_UA):
    """(answer, cookies set on the way). Follows redirects between 115's own hosts: asking for an address may take one."""
    headers = {"User-Agent": ua, "Accept": "application/json, text/plain, */*", "X-Requested-With": "XMLHttpRequest",
               "Referer": _referer(share)}
    own = (session.cred.get("cookies") if session else None) or None
    set_on_way = []
    for _ in range(5):
        r = base.request(url, params=params, form=form, headers=headers, cookies=own)
        set_on_way += _set_cookies(r)
        if r.status not in (301, 302, 303, 307, 308):
            break
        url = urllib.parse.urljoin(url, r.header("Location"))
        if urllib.parse.urlsplit(url).scheme != "https" or not _ours(urllib.parse.urlsplit(url).hostname):
            raise UserError("pan_failed", detail=f"HTTP {r.status}")
        params = form = None
    if r.status == 401:
        raise UserError("pan_login")
    if r.status == 405:                     # the firewall's page that asks for a person
        raise UserError("pan_verify", url=_referer(share))
    if r.status != 200:
        raise UserError("pan_failed", detail=f"HTTP {r.status}")
    try:
        answer = json.loads(r.body.decode("utf-8-sig"))
        if not isinstance(answer, dict):
            raise ValueError
    except (UnicodeDecodeError, ValueError):
        raise UserError("pan_verify", url=_referer(share))
    return _check(answer, share), set_on_way


def _signed_in(session):
    if not (session and session.cred.get("cookies")):
        raise UserError("pan_login")


def _address_of(entry):
    url = entry.get("url") if isinstance(entry, dict) else None
    if isinstance(url, dict):
        url = url.get("url")
    return url if isinstance(url, str) and url.startswith(("http://", "https://")) else ""


def _link(url, set_on_way, size, sha1=""):
    parts = urllib.parse.urlsplit(url)
    others = [c for c in set_on_way if c[0] not in ACCOUNT]
    wanted = [c for c in others if c[2] not in ("", "/")] or others
    cookies = [{"name": name, "value": value, "domain": parts.hostname or "",
                "path": path if path and parts.path.startswith(path) else "/"} for name, value, path in wanted]
    limit = _number((urllib.parse.parse_qs(parts.query).get("c") or ["0"])[0])
    return Link(url, headers={"User-Agent": CLIENT_UA, "Referer": REFERER}, cookies=cookies, open=False,
                connections=max(limit, 0), size=size or -1, hash=("sha1", sha1) if sha1 else None)


class Pan115(Provider):
    key = "pan115"
    name_zh, name_en = "115网盘", "115"
    login_url = REFERER
    connections = 32                    # GeZi's default for this site; an address may say fewer (c=)
    share_needs_login = True

    def __init__(self):
        self._rejected = ""             # a sign-in left over in the login window that the site no longer takes
        self._saving = threading.Lock()

    # ---------------------------------------------------------------- links

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or not _ours(parts.hostname, ("115.com", "115cdn.com", "115rc.com", "anxia.com")):
            return None
        code = re.search(r"[?&]password=([A-Za-z0-9]+)", "?" + parts.query + "&" + parts.fragment.replace("?", "&"))
        for place in (parts.path, parts.fragment.split("?")[0]):
            found = re.fullmatch(r"/s/([A-Za-z0-9]+)/?", place)
            if found:
                return Share(self.key, url, found[1], code[1] if code else "")
            spoken = re.fullmatch(r"/(sw[A-Za-z0-9]{8,})-([A-Za-z0-9]{4,8})/?", place)
            if spoken:
                return Share(self.key, url, spoken[1], spoken[2])
        return None

    # ---------------------------------------------------------------- signing in

    def credential(self, page):
        cookies = {}
        for c in page.cookies():
            name = c.get("name", "").upper()
            if name in ACCOUNT and c.get("value") and _ours(c.get("domain"), ("115.com",)):
                cookies.setdefault(name, c["value"])
        if not all(name in cookies for name in ("UID", "CID", "SEID")):
            return None
        if cookies["SEID"] == self._rejected:
            return None
        uid = cookies["UID"].split("_")[0]
        cred = {"cookies": cookies, "uid": uid, "nick": uid}
        try:
            answer = _call(base.Session(cred), "https://my.115.com/", params={"ct": "ajax", "ac": "nav"})[0]
            data = answer.get("data")
            if isinstance(data, dict):
                cred["nick"] = str(data.get("user_name") or uid)
        except UserError as e:
            if e.key == "pan_login":
                self._rejected = cookies["SEID"]
            if e.key in ("pan_login", "no_connection"):
                return None
        return cred

    def browser_cookies(self, session):
        return base.jar_cookies(session, "115.com")

    def keep_cookies(self, session, cookies):
        if not session.cred.get("cookies"):
            return
        found = base.of_domain(cookies, "115.com")
        base.keep_jar(session, {n.upper() if n.upper() in ACCOUNT else n: v for n, v in found.items()})

    def account(self, session):
        return session.cred.get("nick", "")

    # ---------------------------------------------------------------- listing

    def list(self, session, share, folder=None):
        where = str(getattr(folder, "id", folder) or "0")
        return self._share_list(session, share, where) if share else self._own_list(session, where)

    def _share_list(self, session, share, where):
        items, offset = [], 0
        for _ in range(PAGES):
            ask = {"share_code": share.sid, "receive_code": share.code, "offset": offset, "limit": PAGE, "asc": 0,
                   "cid": where, "format": "json"}
            try:
                data = _call(session, SNAP, share, params=ask)[0].get("data") or {}
            except _Refused as e:
                if e.code == 990002:                    # "wrong parameter" is what it says about a share it does not have
                    raise UserError("pan_gone")
                raise
            entries = data.get("list") or []
            for o in entries:
                inner = str(o["fc"]) == "0" if "fc" in o else not o.get("fid")
                number = o.get("cid") if inner else o.get("fid")
                if number:
                    items.append(Item(number, o.get("n") or "", 0 if inner else _number(o.get("s")), inner))
            offset += len(entries)
            count = _number(data.get("count"))
            if not entries or (offset >= count if count else len(entries) < PAGE):
                break
        return items

    def _own_list(self, session, where):
        _signed_in(session)
        items, offset = [], 0
        for _ in range(PAGES):
            answer = _call(session, WEB + "/files", params={
                "aid": 1, "cid": where, "o": "user_ptime", "asc": 0, "offset": offset, "show_dir": 1, "limit": PAGE,
                "snap": 0, "natsort": 1, "record_open_time": 1, "count_folders": 1, "format": "json"})[0]
            if where != "0" and answer.get("cid") is not None and str(answer["cid"]) != where:
                raise UserError("pan_gone")             # for a folder that is not there the site lists the top one
            entries = answer.get("data") or []
            for o in entries:
                inner = not o.get("fid")
                number = o.get("cid") if inner else o.get("fid")
                if number:
                    items.append(Item(number, o.get("n") or "", 0 if inner else _number(o.get("s")), inner,
                                      {} if inner else {"pc": o.get("pc") or ""}))
            offset += len(entries)
            count = _number(answer.get("count"))
            if not entries or (offset >= count if count else len(entries) < PAGE):
                break
        return items

    # ---------------------------------------------------------------- download addresses

    def _ask(self, session, path, payload, share=None):
        """An app interface: (what it answers, unwrapped; cookies set on the way)."""
        key = _m115.new_key()
        data = _m115.encode(json.dumps(payload, separators=(",", ":")), key)
        answer, cookies = _call(session, f"{APP}/{path}?t={int(time.time())}", share, form={"data": data}, ua=CLIENT_UA)
        try:
            found = json.loads(_m115.decode(answer.get("data") or "", key))
            if not isinstance(found, dict):
                raise ValueError
        except (ValueError, TypeError):
            raise _Refused("no address")
        return found, cookies

    def link(self, session, share, item):
        _signed_in(session)
        if not share:
            return self._own_link(session, item.extra.get("pc", ""), item.size)
        try:
            found, cookies = self._ask(session, "share/downurl",
                                       {"share_code": share.sid, "receive_code": share.code, "file_id": item.id}, share)
            url = _address_of(found)
            if not url:
                raise _Refused("no address")
        except _Refused:
            return self._own_link(session, self._saved(session, share, item), item.size)
        return _link(url, cookies, _number(found.get("fs")) or item.size, found.get("sha1"))

    def _own_link(self, session, pick, size):
        if not pick:
            raise UserError("pan_gone")
        found, cookies = self._ask(session, "chrome/downurl", {"pickcode": pick})
        entry = next((v for v in found.values() if _address_of(v)), found)      # {"<file id>": {file_name, url: {url}}}
        url = _address_of(entry)
        if not url:
            raise UserError("pan_failed", detail="no address")
        return _link(url, cookies, _number(entry.get("file_size")) or size, entry.get("sha1"))

    # ---------------------------------------------------------------- saving a share first

    def _folder(self, session):
        for item in self._own_list(session, "0"):
            if item.folder and item.name == FOLDER:
                return item.id
        answer = _call(session, WEB + "/files/add", form={"pid": "0", "cname": FOLDER})[0]
        made = answer.get("cid") or (answer.get("data") or {}).get("cid")
        if not made:
            raise UserError("pan_failed", detail=FOLDER)
        return str(made)

    def _saved(self, session, share, item):
        """The pick code of this shared file in the folder "PinDown", saving it there unless it is already."""
        with self._saving:
            folder = self._folder(session)
            before = self._own_list(session, folder)
            for have in before:                                 # so that renewing an address does not save again
                if not have.folder and have.name == item.name and have.size == item.size:
                    return have.extra["pc"]
            _call(session, WEB + "/share/receive", share, form={
                "share_code": share.sid, "receive_code": share.code, "file_id": item.id, "cid": folder})
            known = {have.id for have in before}
            for turn in range(POLLS):
                if turn:
                    time.sleep(POLL_WAIT)
                new = [h for h in self._own_list(session, folder) if not h.folder and h.id not in known and h.size == item.size]
                if new:                                         # a second file of that name is renamed by the site
                    return next((h for h in new if h.name == item.name), new[0]).extra["pc"]
            raise UserError("pan_failed", detail=FOLDER)


provider = Pan115()
