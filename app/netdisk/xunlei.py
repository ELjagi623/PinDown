# SPDX-License-Identifier: AGPL-3.0-or-later
"""Xunlei cloud drive (pan.xunlei.com), after what GeZi-downloader and LinkSwift do; see NOTICE.md in this folder.

Sign-in happens on the site's own page; the tokens the web app keeps are read from it and renewed here. Every call carries a
captcha token, which the official web client gets by signing its client id, device id and the time. If the site answers that a
person has to pass a check, that is passed on as `pan_verify` and nothing else is tried.

A file of a share has no download address of its own: it is first saved into the folder "PinDown" of the user's drive, and it
stays there. Nothing is ever deleted.

PikPak (pikpak.py) has the same kind of API and builds on the class here."""
import base64
import datetime
import hashlib
import json
import os
import re
import threading
import time
import urllib.parse

from ..net import UserError
from . import base
from .base import Item, Link, Provider, Share

FOLDER = "PinDown"                  # where files of shares are saved to
PAGE = 100
MOST_PAGES = 200
SPARE = 120                         # seconds before its end at which a token counts as ended
TASK_WAITS = 60                     # seconds to wait for the site to finish saving a file

# What is read from the signed-in page. Only the sign-in itself and the device id.
_READ = ("(function(){var r={};[window.sessionStorage,window.localStorage].forEach(function(s){if(!s)return;"
         "for(var i=0;i<s.length;i++){var k=s.key(i);"
         "if(k.indexOf('credentials_')===0||k==='current_sub'||k==='deviceid')r[k]=s.getItem(k)}});return r})()")

_GONE_STATES = {"NOT_FOUND", "DELETED", "EXPIRED", "CANCELED", "CANCELLED", "FORBIDDEN", "PROHIBITED"}
_CAPTCHA = {"captcha_required", "captcha_invalid", "captcha_token_invalid", "captcha_token_expired"}


def _plain(value):
    """What the web app keeps is JSON, sometimes JSON in a string."""
    for _ in range(3):
        if not isinstance(value, str) or value.strip()[:1] not in ('"', "{", "["):
            break
        try:
            value = json.loads(value)
        except ValueError:
            break
    return value


def _ends(data):
    """When the access token ends, as seconds since 1970; 0 if nothing says so."""
    text = data.get("expires_at")
    if isinstance(text, (int, float)):
        return int(text / 1000 if text > 1e11 else text)
    if isinstance(text, str):
        found = re.match(r"(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:?\d\d)?$", text.strip())
        if found:
            zone = (found[2] or "Z").replace("Z", "+00:00")
            if ":" not in zone:
                zone = zone[:3] + ":" + zone[3:]
            return int(datetime.datetime.fromisoformat(found[1] + zone).timestamp())
    try:
        part = data["access_token"].split(".")[1]
        return int(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
    except (KeyError, IndexError, ValueError, TypeError, AttributeError):
        return 0


def _number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _md(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


class Xunlei(Provider):
    key = "xunlei"
    name_zh = "迅雷云盘"
    name_en = "Xunlei Drive"
    login_url = "https://pan.xunlei.com/"
    connections = 8                 # more of them and Xunlei answers some with 503
    share_needs_login = True

    api = "https://api-pan.xunlei.com/drive/v1"
    auth = "https://xluser-ssl.xunlei.com/v1"
    web = "https://pan.xunlei.com"
    login_hosts = ("pan.xunlei.com",)
    share_hosts = ("pan.xunlei.com",)
    user_agent = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Safari/537.36")
    client_id = "Xqp0kJBXWhwaTpB6"
    any_client = True               # the page may keep its sign-in under another client id
    client_version = "1.92.62"
    package = "pan.xunlei.com"
    salts = ("o6b11ImBwJA1KSNMTALjL0xMkMjTP", "oVHCQaox9N6+R91GY63sbxci9K9ymFl", "XReS2zbwYB/+vUnYDwZ",
             "O56ssQHYiK5enUTKaV", "sGKNxaX7aUzpjJ2n+/2f1I0", "1oyQWde2s4zvz", "ziq13Yyc6HUXr3477c20PJfwBjg7ux",
             "xKMXTJmlEqamEpkWfp6WeP1qZezdCA", "rUA", "XVIzRTbY7MGdUXn0+qLjw", "aGrpbD3EUDGo0wmvaKPDGxVRaNVN6", "ieQk/")

    def __init__(self):
        self._renewing, self._saving = threading.RLock(), threading.Lock()
        self._captchas = {}         # (client, device, user, action): (token, end)
        self._renewed = {}          # old refresh token: what came in its place
        self._passes = {}           # (share id, code): pass_code_token
        self._device = os.urandom(16).hex()     # for calls while nobody is signed in
        self._now, self._sleep = time.time, time.sleep

    # ------------------------------------------------------------ links

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or (parts.hostname or "") not in self.share_hosts:
            return None
        found = re.match(r"/s/([A-Za-z0-9_-]{6,})(?:/|$)", parts.path)
        if not found:
            return None
        query = urllib.parse.parse_qs(parts.query)
        code = (query.get("pwd") or query.get("password") or query.get("passcode") or [""])[0].strip()
        return Share(self.key, url.strip(), found[1], code if re.fullmatch(r"[A-Za-z0-9]{1,16}", code) else "")

    def _top(self, share):
        """The folders that the address of a share points into: Xunlei has none."""
        return []

    # ------------------------------------------------------------ signing in

    def credential(self, page):
        if (urllib.parse.urlsplit(page.url or "").hostname or "") not in self.login_hosts:
            return None
        try:
            stored = page.js(_READ)
        except Exception:           # the page is on its way somewhere else
            return None
        if not isinstance(stored, dict):
            return None
        user = str(_plain(stored.get("current_sub")) or "")
        first = "credentials_" + self.client_id
        keys = [k for k in (f"{first}@{user}", first) if k in stored]
        keys += sorted(k for k in stored if k.startswith("credentials_") and k not in keys
                       and (self.any_client or k.split("@")[0] == first))
        for key in keys:
            data = _plain(stored[key])
            if not isinstance(data, dict):
                continue
            access, refresh = data.get("access_token"), data.get("refresh_token")
            if not isinstance(access, str) or not isinstance(refresh, str) or not access or not refresh:
                continue
            end = _ends(data)
            if end and end <= self._now() + 60:     # left over from before; the page renews it or asks to sign in
                continue
            device, signed = self._device_of(page, stored)
            return {"access_token": access, "refresh_token": refresh, "expires": end,
                    "user_id": str(data.get("user_id") or data.get("sub") or user),
                    "client_id": key[len("credentials_"):].split("@")[0], "device_id": device, "device_sign": signed}
        return None

    def _device_of(self, page, stored):
        """The id and the signature of this "browser", as the web app keeps them."""
        values = [_plain(stored.get("deviceid"))]
        try:
            values += [c.get("value") for c in page.cookies() if c.get("name") == "deviceid"]
        except Exception:
            pass
        for value in values:
            text = str(value or "").split(",")[0].strip()
            found = re.search(r"[0-9a-f]{32}", text)
            if found:
                return found[0], text if text.startswith("wdi10.") else ""
        return os.urandom(16).hex(), ""

    def _token(self, session, stale=None):
        """The access token, renewed if it has ended or if the site has just refused `stale`."""
        with self._renewing:
            cred = session.cred
            while cred.get("refresh_token") in self._renewed:       # renewed meanwhile through another Session
                cred.update(self._renewed[cred["refresh_token"]])
                session.save()
            access = cred.get("access_token")
            if access and access != stale and _number(cred.get("expires")) > self._now() + SPARE:
                return access
            old = cred.get("refresh_token")
            if not old:
                raise UserError("pan_login")
            answer = base.request(self.auth + "/auth/token", headers=self._headers(cred), data={
                "client_id": self._client(cred), "grant_type": "refresh_token", "refresh_token": old})
            body = answer.json()
            if not isinstance(body, dict) or not body.get("access_token"):
                raise self._problem(body, answer.status, session.cred, signing=True)
            new = {"access_token": body["access_token"], "refresh_token": body.get("refresh_token") or old,
                   "expires": int(self._now()) + (_number(body.get("expires_in")) or 3600),
                   "user_id": str(body.get("sub") or body.get("user_id") or cred.get("user_id") or "")}
            if new["refresh_token"] != old:
                self._renewed[old] = new
            cred.update(new)
            session.save()          # at once: the old refresh token is worth nothing any more
            return new["access_token"]

    def account(self, session):
        stale = None
        for _ in range(2):
            token = self._token(session, stale)
            headers = self._headers(session.cred)
            headers["Authorization"] = "Bearer " + token
            answer = base.request(self.auth + "/user/me", headers=headers)
            if answer.status == 401:
                stale = token
                continue
            body = answer.json()
            if answer.status >= 400 or not isinstance(body, dict):
                raise self._problem(body, answer.status, session.cred)
            return str(body.get("name") or body.get("sub") or "")
        raise UserError("pan_login")

    # ------------------------------------------------------------ calls

    def _client(self, cred):
        return cred.get("client_id") or self.client_id

    def _headers(self, cred):
        headers = {"User-Agent": self.user_agent, "Accept": "application/json", "Origin": self.web,
                   "Referer": self.web + "/", "X-Client-Id": self._client(cred),
                   "X-Device-Id": cred.get("device_id") or self._device}
        if cred.get("device_sign"):
            headers["X-Device-Sign"] = cred["device_sign"]
        return headers

    def captcha_sign(self, client_id, device_id, timestamp):
        """As the web client makes it: md5 over and over, with one salt after the other."""
        value = client_id + self.client_version + self.package + device_id + timestamp
        for salt in self.salts:
            value = _md(value + salt)
        return "1." + value

    def _action(self, method, url):
        return method + ":" + urllib.parse.urlsplit(url).path

    def _captcha(self, cred, action):
        client, device = self._client(cred), cred.get("device_id") or self._device
        user = str(cred.get("user_id") or "")
        key = (client, device, user, action)
        token, end = self._captchas.get(key, ("", 0))
        if token and end > self._now() + 30:
            return token
        stamp = str(int(self._now() * 1000))
        answer = base.request(self.auth + "/shield/captcha/init", headers=self._headers(cred), data={
            "client_id": client, "device_id": device, "action": action,
            "meta": {"captcha_sign": self.captcha_sign(client, device, stamp), "timestamp": stamp,
                     "package_name": self.package, "client_version": self.client_version, "user_id": user,
                     "username": "", "phone_number": "", "email": ""}})
        body = answer.json()
        if not isinstance(body, dict):
            raise UserError("pan_failed", detail=f"HTTP {answer.status}")
        if body.get("url"):         # a person has to pass a check; that is theirs to do
            raise UserError("pan_verify", url=self._page(body["url"]))
        if not body.get("captcha_token"):
            raise self._problem(body, answer.status, cred)
        self._captchas[key] = (body["captcha_token"], self._now() + (_number(body.get("expires_in")) or 300))
        return body["captcha_token"]

    def _page(self, url):
        return url if isinstance(url, str) and url.startswith("https://") else self.login_url

    def _problem(self, body, status, cred, signing=False):
        """The UserError for an answer that is none. Its `error` is the name the site gave the problem."""
        body = body if isinstance(body, dict) else {}
        name = str(body.get("error") or "")
        low = name.lower()
        said = str(body.get("error_description") or body.get("message") or name or f"HTTP {status}")[:200]
        for secret in ("access_token", "refresh_token"):    # never shown, even if the site repeats it
            if cred.get(secret):
                said = said.replace(cred[secret], "…")
        if low in _CAPTCHA:
            error = UserError("pan_verify", url=self.login_url)
        elif low in ("unauthenticated", "invalid_grant", "unauthorized") or status == 401 or (signing and status == 403):
            error = UserError("pan_login")
        elif "space_not_enough" in low or "not_enough_space" in low or "quota" in low:
            error = UserError("pan_space")
        elif "vip" in low or "member" in low or "daily" in low or "traffic" in low:
            error = UserError("pan_member")
        elif "pass_code" in low or "passcode" in low:
            error = UserError("pan_code")
        elif low in ("not_found", "file_not_found", "file_deleted", "file_in_recycle_bin", "share_not_found") or status == 404:
            error = UserError("pan_gone")
        else:
            error = UserError("pan_failed", detail=said)
        error.error = low
        return error

    def _call(self, session, url, params=None, data=None, anonymous=False):
        """One call of the drive API, as JSON. `anonymous`: it also works while nobody is signed in."""
        method = "GET" if data is None else "POST"
        action = self._action(method, url)
        stale, checked = None, False
        for _ in range(3):
            token = None
            if session.cred.get("refresh_token") or not anonymous:
                try:
                    token = self._token(session, stale)
                except UserError as e:
                    if not anonymous or e.key != "pan_login":
                        raise
            cred = session.cred if token else {}
            headers = self._headers(cred)
            if token:
                headers["Authorization"] = "Bearer " + token
            headers["X-Captcha-Token"] = self._captcha(cred, action)
            answer = base.request(url, method=method, params=params, data=data, headers=headers)
            body = answer.json()
            if not isinstance(body, dict):
                raise UserError("pan_failed", detail=f"HTTP {answer.status}")
            name = body.get("error") if isinstance(body.get("error"), str) else ""
            if answer.status < 400 and not name:
                return body
            if name in _CAPTCHA and not checked:            # it has ended early: one new one
                checked = True
                self._captchas.clear()
                continue
            if (answer.status == 401 or name == "unauthenticated") and token and not stale:
                stale = token
                continue
            raise self._problem(body, answer.status, session.cred)
        raise UserError("pan_failed", detail=f"HTTP {answer.status}")

    # ------------------------------------------------------------ listing

    def _pages(self, fetch):
        """All files of all pages; `fetch(page_token)` gives one answer."""
        files, mark = [], ""
        for _ in range(MOST_PAGES):
            body = fetch(mark)
            files += [f for f in body.get("files") or [] if isinstance(f, dict) and f.get("id")]
            next_mark = body.get("next_page_token") or ""
            if not next_mark or next_mark == mark:
                break
            mark = next_mark
        return files

    def _own(self, session, folder):
        return self._pages(lambda mark: self._call(session, self.api + "/files", params={
            "parent_id": folder, "limit": PAGE, "page_token": mark, "with_audit": "true",
            "thumbnail_size": "SIZE_SMALL", "filters": '{"trashed":{"eq":false}}'}))

    def _state(self, body):
        state = str(body.get("share_status") or "OK").upper()
        if state == "OK":
            return
        if state.startswith("PASS_CODE"):
            raise UserError("pan_code")
        if state in _GONE_STATES:
            raise UserError("pan_gone")
        raise UserError("pan_failed", detail=str(body.get("share_status_text") or state)[:200])

    def _share_page(self, session, share, extra, path=""):
        params = {"share_id": share.sid, "limit": PAGE, "thumbnail_size": "SIZE_SMALL", **extra}
        body = self._call(session, self.api + "/share" + path, params=params, anonymous=not self.share_needs_login)
        self._state(body)
        return body

    def _pass(self, session, share, fresh=False):
        """The ticket that the extraction code buys, needed for folders and for saving."""
        key = (share.sid, share.code)
        if fresh or key not in self._passes:
            body = self._share_page(session, share, {"pass_code": share.code, "limit": 1})
            self._passes[key] = body.get("pass_code_token") or ""
        return self._passes[key]

    def list(self, session, share, folder=None):
        if share is None:
            return self._items(self._own(session, "" if folder is None else getattr(folder, "id", folder)), [])
        if folder is None:
            above = self._top(share)
        else:
            above = list(getattr(folder, "extra", {}).get("a") or []) + [str(getattr(folder, "id", folder))]
        if not above:
            def root(mark):
                body = self._share_page(session, share, {"pass_code": share.code, "page_token": mark})
                if body.get("pass_code_token"):
                    self._passes[share.sid, share.code] = body["pass_code_token"]
                return body
            return self._items(self._pages(root), [])

        def inside(ticket):
            return self._pages(lambda mark: self._share_page(session, share, {
                "parent_id": above[-1], "pass_code_token": ticket, "page_token": mark}, "/detail"))

        kept = (share.sid, share.code) in self._passes
        try:
            files = inside(self._pass(session, share))
        except UserError as e:
            if not kept or e.key not in ("pan_code", "pan_failed"):
                raise
            files = inside(self._pass(session, share, fresh=True))     # the ticket has ended
        return self._items(files, above)

    def _items(self, files, above):
        items = []
        for f in files:
            if f.get("trashed"):
                continue
            extra = {}
            if f.get("hash"):
                extra["h"] = f["hash"]
            if above:
                extra["a"] = list(above)
            items.append(Item(f["id"], f.get("name") or str(f["id"]), _number(f.get("size")),
                              f.get("kind") == "drive#folder", extra))
        return items

    # ------------------------------------------------------------ fetching

    def link(self, session, share, item):
        if share is None:
            return self._address(session, item.id, item)
        if not session.cred.get("refresh_token"):
            raise UserError("pan_login")
        with self._saving:          # one at a time, so that the folder and the copies are made once
            file_id = self._save_copy(session, share, item)
        return self._address(session, file_id, item)

    def _folder(self, session):
        """The id of the folder "PinDown" at the top of the user's drive."""
        for f in self._own(session, ""):
            if f.get("kind") == "drive#folder" and f.get("name") == FOLDER and not f.get("trashed"):
                return f["id"]
        body = self._call(session, self.api + "/files", data={"kind": "drive#folder", "name": FOLDER, "parent_id": ""})
        made = body.get("file") if isinstance(body.get("file"), dict) else body
        if not made.get("id"):
            raise UserError("pan_failed", detail=FOLDER)
        return made["id"]

    def _same(self, f, item):
        theirs, ours = f.get("hash"), item.extra.get("h")
        return (f.get("kind") != "drive#folder" and not f.get("trashed") and _number(f.get("size")) == item.size
                and not (theirs and ours and theirs != ours))

    def _save_copy(self, session, share, item):
        """The id, in the user's drive, of a copy of this file of a share."""
        folder = self._folder(session)
        before = self._own(session, folder)
        ours = item.extra.get("h")  # saved before, perhaps under another name: nothing is saved twice
        for f in sorted(before, key=lambda f: f.get("name") != item.name):
            if self._same(f, item) and (f.get("name") == item.name or (ours and f.get("hash") == ours)):
                return f["id"]
        ticket = self._pass(session, share, fresh=True)
        try:
            body = self._call(session, self.api + "/share/restore", data={
                "share_id": share.sid, "pass_code": share.code, "pass_code_token": ticket, "file_ids": [item.id],
                "ancestor_ids": item.extra.get("a") or [], "parent_id": folder, "specify_parent_id": True})
        except UserError as e:
            if getattr(e, "error", "") == "file_restore_own":       # the user's own share: the file is there already
                return item.id
            raise
        self._state(body)
        found = self._traced(body, item)
        task = body.get("restore_task_id")
        for _ in range(TASK_WAITS if task and not found else 0):
            done = self._call(session, self.api + "/tasks/" + urllib.parse.quote(str(task), safe=""))
            phase = done.get("phase")
            if phase == "PHASE_TYPE_COMPLETE":
                found = self._traced(done, item)
                break
            if phase == "PHASE_TYPE_ERROR":
                said = str(done.get("message") or phase)
                if "space" in said.lower():
                    raise UserError("pan_space")
                raise UserError("pan_failed", detail=said[:200])
            self._sleep(1)
        if found:
            return found
        old = {f["id"] for f in before}
        for _ in range(10):         # the answer did not name the copy: it is the new file in the folder
            new = [f for f in self._own(session, folder) if f["id"] not in old and self._same(f, item)]
            if new:
                return next((f for f in new if f.get("name") == item.name), new[0])["id"]
            self._sleep(1)
        raise UserError("pan_failed", detail=f"{FOLDER}: {item.name}"[:200])

    def _traced(self, body, item):
        params = body.get("params")
        traced = _plain(params.get("trace_file_ids")) if isinstance(params, dict) else None
        return traced.get(item.id) if isinstance(traced, dict) else None

    def _address(self, session, file_id, item):
        for attempt in range(4):    # a file that has just been saved may not have its address yet
            body = self._call(session, self.api + "/files/" + urllib.parse.quote(str(file_id), safe=""),
                              params={"_magic": "2021", "thumbnail_size": "SIZE_SMALL"})
            if body.get("trashed"):
                raise UserError("pan_gone")
            links = body.get("links") if isinstance(body.get("links"), dict) else {}
            url = (links.get("application/octet-stream") or {}).get("url") or body.get("web_content_link")
            if url:
                break
            if attempt < 3:
                self._sleep(1)
        else:
            raise UserError("pan_failed", detail=str(body.get("phase") or "web_content_link")[:200])
        secrets = [session.cred.get("access_token"), session.cred.get("refresh_token")]
        return Link(url, headers={"User-Agent": self.user_agent, "Referer": self.web + "/"},
                    open=not any(s and s in url for s in secrets), connections=self.connections,
                    size=_number(body.get("size")) or item.size or -1)


provider = Xunlei()
