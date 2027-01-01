# SPDX-License-Identifier: AGPL-3.0-or-later
"""Quark and UC run on the same service ("ucpro"): the same paths and answers under other host names. quark.py and uc.py only
say where that service is and how its own desktop program introduces itself.

Follows GeZi-downloader and LinkSwift (AGPL-3.0); see NOTICE.md in this folder.

Where the service has it (Quark), an address is asked for as LinkSwift asks: with a token of the site's chat service
("social token"), as its newer desktop program. Where that gives none, the way below is taken.

A file of a share is fetched without saving it. Only if the site refuses that for its size, or answers without an address, it
is saved into the folder "PinDown" of the user's netdisk and fetched from there. Nothing is ever deleted."""
import random
import re
import threading
import time
import urllib.parse

from ..net import UserError
from . import base

FOLDER = "/PinDown"
RENEW = 90 * 60                 # __puus lives about three hours
PAGE, PAGES = 50, 200           # files per request, and the most requests for one folder
CONNECTIONS = 32                # the site slows every connection but does not mind many of them; quark and uc have their own
STOKEN_LIFE = 10 * 60
SAVE_PATIENCE = 120             # seconds to wait until the site has saved a file
_ID = re.compile(r"^/(?:s|share)/([A-Za-z0-9_-]{4,64})(?:/([0-9a-fA-F]{32}))?(?:/|$)")
_CODE = re.compile(r"[?&](?:pwd|passcode|password)=([A-Za-z0-9]{4,8})(?![A-Za-z0-9])", re.I)
_START = re.compile(r"/list/share/([0-9a-fA-F]{32})")
# what a page says that asks a person to show that they are there
_CHECK = (b"_____tmd_____", b"FAIL_SYS_USER_VALIDATE", b"/punish?", b"captcha")


def _error(key, number=None, **values):
    e = UserError(key, **values)
    e.number = number           # the site's own error number, if it gave one
    return e


def _has(text, *words):
    return any(w in text for w in words)


class Ucpro(base.Provider):
    api = ""                    # where the service answers
    web = ""                    # where the website is
    pr = ""                     # the product, as the service calls it
    ve = ""                     # the version of its desktop program
    ua = ""                     # that program's User-Agent, for asking and for fetching
    web_ua = ""                 # a browser's, for what only the website answers
    extra_headers = {}
    suffix = ""                 # the domain of the sign-in cookies
    hosts = ()                  # hosts of share links
    connections = CONNECTIONS
    share_needs_login = False
    social_url = ""             # where LinkSwift gets its token; "" if it has no such way for this service
    fast_url = ""               # where it then asks for an address
    fast_ua = ""                # the User-Agent it sends for both, and for fetching

    def __init__(self):
        self._lock = threading.Lock()
        self._one_saving = threading.Lock()     # several files at once must not make the folder or a copy twice
        self._one_token = threading.Lock()      # nor ask for a token each
        self._stokens = {}      # (sid, code) -> (stoken, when)
        self._saved = {}        # (sid, fid of the share) -> fid in the own netdisk
        self._tried = {}        # sign-in that the site did not take -> when
        self.pause = time.sleep

    # ------------------------------------------------------------ links

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or (parts.hostname or "") not in self.hosts:
            return None
        found = _ID.match(parts.path)
        if not found:
            return None
        code = _CODE.search(f"?{parts.query}#{parts.fragment}")
        return base.Share(self.key, url, found[1], code[1] if code else "")

    @staticmethod
    def _start(share):
        """The folder a link points into, "0" for the top of the share."""
        parts = urllib.parse.urlsplit(share.url)
        found = _START.search(parts.fragment)
        if found:
            return found[1]
        path = _ID.match(parts.path)
        return (path and path[2]) or "0"

    # ------------------------------------------------------------ the sign-in

    @staticmethod
    def _cookies(session):
        return session.cred.get("cookies") or {}

    def _signed(self, session):
        return bool(self._cookies(session).get("__pus"))

    def _must_be_signed(self, session):
        if not self._signed(session):
            raise _error("pan_login")

    def _keep(self, session, fresh):
        """Takes over what the site has set anew. An empty value never replaces a good one."""
        if not self._signed(session):
            return
        with self._lock:
            old = self._cookies(session)
            changed = {k: v for k, v in fresh.items() if v and old.get(k) != v}
            if not changed:
                return
            session.cred["cookies"] = {**old, **changed}
            if "__puus" in changed:
                session.cred["at"] = time.time()
        session.save()

    def _renew(self, session):
        """Asks for a new __puus by leaving the old one out. True if one came."""
        cookies = {k: v for k, v in self._cookies(session).items() if k != "__puus"}
        session.cred["at"] = time.time()            # also if it fails: not again with every request
        try:
            r = base.request(self.api + "/1/clouddrive/config", params={"pr": self.pr, "fr": "pc"},
                             headers=self._headers(), cookies=cookies)
        except UserError:
            return False
        fresh = r.cookies()
        if not fresh.get("__puus"):
            return False
        self._keep(session, fresh)
        return True

    def credential(self, page):
        cookies = {}
        for c in page.cookies():
            domain = (c.get("domain") or "").lstrip(".").lower()
            if c.get("value") and (domain == self.suffix or domain.endswith("." + self.suffix)):
                cookies[c["name"]] = c["value"]
        if not (cookies.get("__pus") and cookies.get("__puus")):
            return None
        # the window may still hold a sign-in that has ended, so the site is asked once
        mark = (cookies["__pus"], cookies["__puus"])
        if time.time() - self._tried.get(mark, 0) < 15:
            return None
        try:
            r = base.request(self.api + "/1/clouddrive/file/sort",
                             params={"pr": self.pr, "fr": "pc", **self._mine("0", 1, 1)}, headers=self._headers(),
                             cookies=cookies)
            refused = r.status == 401 or r.json().get("code") == 31001
        except UserError as e:
            refused = e.key == "no_connection"
        if refused:
            self._tried[mark] = time.time()
            return None
        cookies.update({k: v for k, v in r.cookies().items() if v})
        return {"cookies": cookies, "at": time.time()}

    def browser_cookies(self, session):
        return base.jar_cookies(session, self.suffix)

    def keep_cookies(self, session, cookies):
        self._keep(session, base.of_domain(cookies, self.suffix))

    def account(self, session):
        self._must_be_signed(session)
        r = base.request(self.web + "/account/info", params={"fr": "pc", "platform": "pc"},
                         headers={**self._headers(), "User-Agent": self.web_ua}, cookies=self._cookies(session))
        self._keep(session, r.cookies())
        try:
            name = (r.json().get("data") or {}).get("nickname")
        except (UserError, AttributeError):
            name = None
        if name:
            return str(name)
        # no name does not mean signed out; the netdisk itself says whether
        self._ask(session, "/1/clouddrive/file/sort", self._mine("0", 1, 1))
        return ""

    # ------------------------------------------------------------ asking

    def _headers(self):
        return {"User-Agent": self.ua, "Referer": self.web + "/", "Origin": self.web,
                "Accept": "application/json, text/plain, */*", "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                **self.extra_headers}

    def _ask(self, session, path, params=None, data=None, share=None, saving=False, again=True, headers=None):
        """(the answer as a dict, what it set as cookies). `path`: under `api`, or a whole address that is asked as it is."""
        signed = self._signed(session)
        if signed and time.time() - session.cred.get("at", 0) > RENEW:
            self._renew(session)
        url, query = ((path, params) if path.startswith("https://")
                      else (self.api + path, {"pr": self.pr, "fr": "pc", **(params or {})}))
        r = base.request(url, params=query, data=data, headers=headers or self._headers(),
                         cookies=self._cookies(session) or None)
        fresh = r.cookies()
        self._keep(session, fresh)
        where = share.url if share else self.login_url
        try:
            j = r.json()
            number = j.get("code")
        except (UserError, AttributeError):
            if any(mark in r.body for mark in _CHECK):
                raise _error("pan_verify", url=where)
            j, number = {}, None
        if j and number == 0:
            return j, fresh
        if r.status in (401, 412) or number == 31001:
            if signed and again and self._renew(session):
                return self._ask(session, path, params, data, share, saving, False, headers)
            if r.status != 412 or signed:
                raise _error("pan_login", number)
        raise self._problem(r.status, number, str(j.get("message") or ""), where, saving)

    @staticmethod
    def _problem(status, number, said, where, saving):
        low = said.lower()
        if number == 41008 or _has(said, "提取码", "访问密码") or "passcode" in low:
            return _error("pan_code", number)
        if _has(said, "验证码", "安全验证", "人机验证", "滑块") or "captcha" in low:
            return _error("pan_verify", number, url=where)
        if number in (32003, 23017) or _has(said, "容量不足", "空间不足", "空间已满") or "capacity" in low:
            return _error("pan_space", number)
        if number == 23018:                 # too large for who asks; when saving: too large for the netdisk
            return _error("pan_space" if saving else "pan_member", number)
        if number in (41004, 41006, 41010, 41011, 41012) or _has(said, "不存在", "失效", "取消", "删除", "违规"):
            return _error("pan_gone", number)
        if "会员" in said or "vip" in low:
            return _error("pan_member", number)
        return _error("pan_failed", number, detail=said[:200] or f"HTTP {status}")

    # ------------------------------------------------------------ listing

    def _stoken(self, session, share, fresh=False):
        """What the site gives for a link and its code, and wants with every request about that share."""
        key = (share.sid, share.code)
        kept = self._stokens.get(key)
        if kept and not fresh and time.time() - kept[1] < STOKEN_LIFE:
            return kept[0]
        j, _ = self._ask(session, "/1/clouddrive/share/sharepage/token",
                         data={"pwd_id": share.sid, "passcode": share.code}, share=share)
        stoken = (j.get("data") or {}).get("stoken")
        if not stoken:
            raise _error("pan_code")
        self._stokens[key] = (stoken, time.time())
        return stoken

    @staticmethod
    def _mine(pdir, page, size=PAGE):
        return {"uc_param_str": "", "pdir_fid": pdir, "_page": page, "_size": size, "_fetch_total": 1, "_fetch_sub_dirs": 0,
                "_sort": "file_type:asc,updated_at:desc", "_fetch_full_path": 0, "fetch_all_file": 1,
                "fetch_risk_file_name": 1}

    def _entries(self, session, share, pdir, fresh=False):
        """The site's own records of what is in a folder."""
        stoken = self._stoken(session, share, fresh) if share else ""
        found = []
        for page in range(1, PAGES + 1):
            if share:
                params = {"pwd_id": share.sid, "stoken": stoken, "pdir_fid": pdir, "force": "0", "_page": page, "_size": PAGE,
                          "_fetch_banner": "0", "_fetch_share": "0", "_fetch_total": "1",
                          "_sort": "file_type:asc,updated_at:desc", "ver": "2", "fetch_share_full_path": "0"}
                path = "/1/clouddrive/share/sharepage/detail"
            else:
                params, path = self._mine(pdir, page), "/1/clouddrive/file/sort"
            j, _ = self._ask(session, path, params, share=share)
            some = (j.get("data") or {}).get("list") or []
            found += some
            total = (j.get("metadata") or {}).get("_total") or 0
            if not some or (len(found) >= total if total else len(some) < PAGE):
                break
        return found

    def list(self, session, share, folder=None):
        if share is None:
            self._must_be_signed(session)
        pdir = folder.id if folder else self._start(share) if share else "0"
        items = []
        for e in self._entries(session, share, pdir):
            extra = {"t": e.get("share_fid_token") or "", "p": pdir} if share else {}
            items.append(base.Item(e.get("fid") or "", e.get("file_name") or "", e.get("size"), e.get("dir"), extra))
        return items

    # ------------------------------------------------------------ fetching

    def _download(self, session, body, share=None, fast=False):
        """(record with the address or None, cookies set with it)"""
        if fast:
            j, fresh = self._ask(session, self.fast_url, data=body, share=share, headers=self._fast_headers())
        else:
            j, fresh = self._ask(session, "/1/clouddrive/file/download", {"sys": "win32", "ve": self.ve}, body, share=share)
        records = j.get("data") or []
        for record in records if isinstance(records, list) else [records]:
            if record.get("download_url"):
                return record, fresh
        return None, fresh

    def _fast_headers(self):
        return {**self._headers(), "User-Agent": self.fast_ua, "Accept": "*/*,application/json;charset=utf-8"}

    def _social_token(self, session):
        """The kept one until a minute before it runs out, else a new one. It stays with the sign-in."""
        with self._one_token:
            kept = session.cred.get("social") or {}
            if kept.get("token") and float(kept.get("expired_timestamp") or 0) > time.time() * 1000 + 60000:
                return kept["token"]
            now = int(time.time())
            # no such conversation or message has to exist; the script makes these numbers up from the time
            j, _ = self._ask(session, self.social_url, headers=self._fast_headers(),
                             data={"conversation_id": f"300000{now}", "conversation_type": 3, "msg_id": f"{now}000"})
            data = j.get("data")
            if not isinstance(data, dict) or not data.get("token"):
                raise _error("pan_failed", detail="token")
            with self._lock:
                session.cred["social"] = {"token": data["token"], "expired_timestamp": data.get("expired_timestamp") or 0}
            session.save()
            return data["token"]

    def _forget_token(self, session):
        with self._lock:
            kept = session.cred.pop("social", None)
        if kept:
            session.save()

    def _fast(self, session, body, share=None):
        """An address the way LinkSwift asks for it: (record, cookies set with it), or None if that gave none."""
        if not self.social_url:
            return None
        try:
            token = self._social_token(session) if self._signed(session) else ""
        except UserError:
            if not share:
                return None
            token = ""          # the script asks about a share also without one
        try:
            record, fresh = self._download(session, {**body, "speedup_session": "", "token": token}, share, fast=True)
        except UserError as e:
            if e.key == "no_connection":
                raise
            # the script drops the token only after a refusal for an own file, and not for these two reasons
            if not share and getattr(e, "number", None) not in (31001, 23018):
                self._forget_token(session)
            return None
        return (record, fresh) if record else None

    def _own(self, session, fid):
        """(record or None, cookies set with it, "own" if LinkSwift's way gave it) for a file of the own netdisk"""
        found = self._fast(session, {"fids": [fid]})
        if found:
            return (*found, "own")
        return (*self._download(session, {"fids": [fid]}), "")

    def link(self, session, share, item):
        if share is None:
            self._must_be_signed(session)
            record, fresh, way = self._own(session, item.id)
        else:
            record, fresh, way = self._from_share(session, share, item)
        if not record:
            raise _error("pan_failed", detail="download_url")
        cookies = {**self._cookies(session), **{k: v for k, v in fresh.items() if v}}
        headers = {"User-Agent": self.ua, "Referer": self.web + "/"}
        if way:
            headers = {"User-Agent": self.fast_ua}
            if way == "share" and cookies.get("__pugs"):        # all the script hands to a downloader for a share
                cookies = {"__pugs": cookies["__pugs"]}
        size = record.get("size")
        return base.Link(record["download_url"], headers=headers,
                         cookies=[{"name": k, "value": v, "domain": "." + self.suffix, "path": "/"}
                                  for k, v in cookies.items()],
                         open=False, connections=self.connections, size=int(size) if size else item.size or -1)

    def _from_share(self, session, share, item):
        token, pdir = item.extra.get("t") or "", item.extra.get("p") or "0"
        stoken = self._stoken(session, share)

        def body():
            return {"fids": [item.id], "fids_token": [token], "pwd_id": share.sid, "stoken": stoken}

        def ask():
            found = self._fast(session, body(), share)
            if found:
                return (*found, "share")
            return (*self._download(session, body(), share), "")
        try:
            try:
                got = ask()
            except UserError as e:
                if e.key not in ("pan_failed", "pan_gone"):
                    raise
                # the tokens of a share grow old: list its folder again and take the new ones
                again = next((x for x in self._entries(session, share, pdir, fresh=True) if x.get("fid") == item.id), None)
                if not again:
                    raise _error("pan_gone")
                token, stoken = again.get("share_fid_token") or "", self._stoken(session, share)
                got = ask()
        except UserError as e:
            if getattr(e, "number", None) != 23018 or not self._signed(session):
                raise
            got = (None, {}, "")
        if got[0]:
            return got
        self._must_be_signed(session)
        with self._one_saving:
            mine = self._save(session, share, item, token, stoken)
        return self._own(session, mine)

    # ------------------------------------------------------------ saving into the own netdisk

    def _folder(self, session):
        j, _ = self._ask(session, "/1/clouddrive/file/info/path_list", data={"file_path": [FOLDER], "namespace": "0"})
        for e in j.get("data") or []:
            if e.get("file_path") == FOLDER and e.get("fid"):
                return e["fid"]
        j, _ = self._ask(session, "/1/clouddrive/file", {"uc_param_str": ""},
                         {"pdir_fid": "0", "file_name": "", "dir_path": FOLDER, "dir_init_lock": False}, saving=True)
        fid = (j.get("data") or {}).get("fid")
        if not fid:
            raise _error("pan_failed", detail=FOLDER)
        return fid

    def _save(self, session, share, item, token, stoken):
        """The fid of this file of a share in the folder "PinDown", saving it there if it is not there yet."""
        folder = self._folder(session)
        there = [e for e in self._entries(session, None, folder) if not e.get("dir")]
        known = self._saved.get((share.sid, item.id))
        for e in there:         # saved before: an address runs out, the file stays
            if e.get("fid") == known or (e.get("file_name") == item.name and e.get("size") == item.size):
                return e["fid"]
        now = {"uc_param_str": "", "app": "clouddrive", "__dt": random.randint(60000, 300000), "__t": int(time.time() * 1000)}
        j, _ = self._ask(session, "/1/clouddrive/share/sharepage/save", now,
                         {"fid_list": [item.id], "fid_token_list": [token], "to_pdir_fid": folder, "pwd_id": share.sid,
                          "stoken": stoken, "pdir_fid": "0", "scene": "link"}, share=share, saving=True)
        task = (j.get("data") or {}).get("task_id")
        if not task:
            raise _error("pan_failed", detail="task_id")
        waited, wait = 0, 0.25
        for turn in range(1000):
            j, _ = self._ask(session, "/1/clouddrive/task", {"uc_param_str": "", "task_id": task, "retry_index": turn},
                             saving=True)
            data = j.get("data") or {}
            status, failed = data.get("status") or 0, data.get("failed_code") or data.get("code") or 0
            if status == 2:
                fids = (data.get("save_as") or {}).get("save_as_top_fids") or []
                if not fids:
                    break
                self._saved[(share.sid, item.id)] = fids[0]
                return fids[0]
            if failed or status < 0:
                raise self._problem(200, failed, str(data.get("message") or ""), share.url, True)
            if waited >= SAVE_PATIENCE:
                break
            self.pause(wait)
            waited, wait = waited + wait, min(wait * 2, 1.5)
        raise _error("pan_failed", detail="task")
