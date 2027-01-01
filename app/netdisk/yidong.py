# SPDX-License-Identifier: AGPL-3.0-or-later
"""China Mobile Cloud (yun.139.com, caiyun.139.com). Follows GeZi.Providers/C139 of GeZi-downloader and the 139 part of LinkSwift.

A shared file is asked for directly. Only if the site refuses that is it saved into the folder "PinDown" of the user's own
netdisk and fetched from there; nothing is ever deleted. A missing extraction code is asked of the user, never of the site."""
import base64
import binascii
import datetime
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.parse
import zlib

from ..net import UserError
from . import _aes, base
from .base import Item, Link, Provider, Share

PERSONAL = "https://personal-kd-njs.yun.139.com/hcy"                                # the user's own files
SHARE = "https://share-kd-njs.yun.139.com/yun-share/richlifeApp/devapp"             # shares; bodies are encrypted
SHARE_KEY = b"PVGDwmcvfs1uV3d1"                     # the same for every user of the web page
PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/120.0.0.0 Safari/537.36")
PHONE_UA = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/150.0.0.0 Mobile Safari/537.36")            # the share interface refuses other clients
REFERER, ORIGIN = "https://yun.139.com/", "https://yun.139.com"
FOLDER = "PinDown"
PAGES = 500                         # the most pages of one folder
POLLS, POLL_WAIT = 30, 0.8          # for the task that saves a share

_DEVICE = "||9|7.17.9|chrome|116.0.0.0|2cdaf7ada9e353c70eba99092e177991||windows 10|zh-CN|||"
# without these the gateway answers 04000005
PERSONAL_HEADERS = {
    "User-Agent": PC_UA, "Content-Type": "application/json", "Origin": ORIGIN, "Referer": REFERER, "caller": "web",
    "x-yun-channel-source": "10000034", "x-yun-app-channel": "10000034", "x-huawei-channelSrc": "10000034",
    "mcloud-version": "7.17.9", "mcloud-client": "10701", "mcloud-channel": "1000101", "mcloud-route": "001",
    "x-yun-module-type": "100", "x-yun-api-version": "v1", "x-yun-svc-type": "1", "x-SvcType": "1", "x-inner-ntwk": "2",
    "CMS-DEVICE": "default", "x-m4c-src": "10002", "x-m4c-caller": "PC", "X-Deviceinfo": _DEVICE,
    "x-yun-client-info": _DEVICE + "dW5kZWZpbmVk||", "INNER-HCY-ROUTER-HTTPS": "1"}
# without these the answer is 9530
SHARE_HEADERS = {
    "User-Agent": PHONE_UA, "Content-Type": "application/json", "Origin": ORIGIN, "Referer": REFERER, "hcy-cool-flag": "1",
    "x-deviceinfo": "||3|12.27.0|||||chrome 150.0.0.0|360X444|zh-cn|||", "x-huawei-channelsrc": "10245500",
    "x-mm-source": "0002"}

SUCCESS = ("0", "0000", "200")
EXPIRED = ("401", "403", "1809111401", "200000401", "200000413", "1909011501", "200050432", "1010010002",
           "200000415", "01000003", "01000002", "04510001")
_LINK_ID = (r"[?&]link(?:ID|Id|id)=([A-Za-z0-9_-]+)", r"/w/i/([A-Za-z0-9_-]+)", r"/m/i\?([A-Za-z0-9_-]+)(?![A-Za-z0-9_=-])",
            r"/w/(?!login\b|shareweb\b)([A-Za-z0-9_-]{10,})")
_PHONE = re.compile(r"\+?\d{6,20}")


class _Refused(UserError):
    """The site said no, for a reason that has no name of its own. Saving the share first may still work."""

    def __init__(self, detail):
        super().__init__("pan_failed", detail=detail)


def sign(body, stamp, random):
    """The signature in `mcloud-sign`: over the characters of the URL-encoded body, sorted, with the time and a random word."""
    ordered = "".join(sorted(urllib.parse.quote(body, safe="!~*'()")))       # as JavaScript's encodeURIComponent

    def md5(text):
        return hashlib.md5(text.encode("utf-8")).hexdigest()

    return md5(md5(base64.b64encode(ordered.encode("utf-8")).decode("ascii")) + md5(f"{stamp}:{random}")).upper()


def _sign_header(body):
    stamp = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    random = secrets.token_hex(8)
    return f"{stamp},{random},{sign(body, stamp, random)}"


def seal(plain, iv=None):
    """The body of a share request: base64 of a fresh IV and the AES-CBC cipher."""
    iv = iv or secrets.token_bytes(16)
    return base64.b64encode(iv + _aes.cbc_encrypt(SHARE_KEY, iv, plain.encode("utf-8"))).decode("ascii")


def unseal(text):
    """The text of a share answer, or None if it is not encrypted."""
    try:
        raw = base64.b64decode(text.strip(), validate=True)
        plain = _aes.cbc_decrypt(SHARE_KEY, raw[:16], raw[16:])
        if plain[:2] == b"\x1f\x8b":
            plain = zlib.decompressobj(31).decompress(plain, base.LARGEST)
        return plain.decode("utf-8-sig")
    except (ValueError, binascii.Error, zlib.error):
        return None


def _decoded(text):
    try:
        return base64.b64decode(text).decode("utf-8")
    except (ValueError, binascii.Error):
        return ""


def _number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _account_of(authorization):
    parts = _decoded(authorization[6:].strip()).split(":")
    return parts[1] if len(parts) > 2 else ""


def _masked(name):
    return name[:3] + "****" + name[-4:] if _PHONE.fullmatch(name) and len(name) > 7 else name


def _fail(code, said, url):
    """Raise what a refusal of the site means."""
    if code in EXPIRED:
        raise UserError("pan_login")
    if code == "9188" or re.search("提取码|访问码|提取密码|访问密码", said):
        raise UserError("pan_code")
    if re.search("验证码|滑块|人机验证|安全验证", said):
        raise UserError("pan_verify", url=url or REFERER)
    if re.search("空间不足|容量不足|空间已满", said):
        raise UserError("pan_space")
    if re.search("会员|权益", said):
        raise UserError("pan_member")
    if code == "200000727" or re.search("外链不存在|文件不存在|目录不存在|分享.{0,6}(取消|过期|失效|删除)|链接.{0,6}(过期|失效)", said):
        raise UserError("pan_gone")
    raise _Refused(f"{said} ({code})".strip())


def _answer(r, obj, url):
    """`obj` if the site did what was asked. The share interface says success=true also when it refuses, so a code goes first."""
    if not isinstance(obj, dict):
        raise UserError("pan_failed", detail=f"HTTP {r.status}")
    code = obj.get("resultCode")
    if code is None:
        code = obj.get("code")
    if code is None and obj.get("success") is True:
        return obj
    code = "" if code is None else str(code)
    if code not in SUCCESS:
        _fail(code, str(obj.get("desc") or obj.get("message") or ""), url)
    return obj


def _status(r, signed=True):
    if signed and r.status in (401, 403):
        raise UserError("pan_login")
    if r.status != 200:
        raise UserError("pan_failed", detail=f"HTTP {r.status}")


def _signed_in(session):
    auth = session.cred.get("authorization") if session else None
    if not auth:
        raise UserError("pan_login")
    return auth


def _common(session):
    return {"account": session.cred.get("account", ""), "accountType": 1}


class Yidong(Provider):
    key = "yidong"
    name_zh, name_en = "移动云盘", "China Mobile Cloud"
    login_url = "https://yun.139.com/w/"
    connections = 64                    # GeZi's default for this site
    share_needs_login = False

    def __init__(self):
        self._rejected = ""             # a sign-in left over in the login window that the site no longer takes
        self._saving = threading.Lock()

    # ---------------------------------------------------------------- links

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url.strip())
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not re.fullmatch(r"(?:[\w-]+\.)*(?:yun|caiyun)\.139\.com", host):
            return None
        rest = parts.path + ("?" + parts.query if parts.query else "") + ("#" + parts.fragment if parts.fragment else "")
        for pattern in _LINK_ID:
            found = re.search(pattern, rest)
            if found:
                code = re.search(r"[?&](?:pwd|passwd)=([A-Za-z0-9]+)", rest)
                return Share(self.key, url, found[1], code[1] if code else "")
        return None

    # ---------------------------------------------------------------- signing in

    def credential(self, page):
        cookies = {}
        for c in page.cookies():
            domain = c.get("domain", "").lstrip(".").lower()
            if domain == "139.com" or domain.endswith(".139.com"):
                value = urllib.parse.unquote(c.get("value", ""))
                cookies.setdefault(c["name"].lower(), "".join(ch for ch in value if " " <= ch != "\x7f"))
        token, encrypted = cookies.get("auth_token", ""), cookies.get("orches-i-account-encrypt", "")
        auth = cookies.get("authorization", "")
        if not auth.lower().startswith("basic "):
            account = _decoded(encrypted).strip()
            if not token or not _PHONE.fullmatch(account):
                return None
            auth = "Basic " + base64.b64encode(f"pc:{account}:{token}".encode("utf-8")).decode("ascii")
        if auth == self._rejected:
            return None
        account = _account_of(auth)
        nick = cookies.get("orches-i-account-simplify") or cookies.get("login_usernumber") or account
        cred = {"authorization": auth, "account": account, "nick": _masked(nick), "skey": cookies.get("skey", ""),
                "token": token, "encrypted": encrypted}
        try:
            self._own_page(base.Session(cred), "/", None, 1)
        except UserError as e:
            if e.key == "pan_login":
                self._rejected = auth
            if e.key in ("pan_login", "no_connection"):
                return None
        return cred

    def account(self, session):
        return session.cred.get("nick", "")

    # ---------------------------------------------------------------- requests

    def _personal(self, session, path, body):
        auth = _signed_in(session)
        plain = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        headers = {**PERSONAL_HEADERS, "Authorization": auth, "mcloud-sign": _sign_header(plain)}
        r = base.request(PERSONAL + path, data=plain.encode("utf-8"), headers=headers)
        _status(r)
        return _answer(r, r.json(), REFERER).get("data") or {}

    def _share(self, path, body, url, session=None):
        sealed = seal(json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        headers = dict(SHARE_HEADERS)
        if session:
            headers["Authorization"] = _signed_in(session)
            headers["mcloud-sign"] = _sign_header(sealed)          # over what is sent, not over the plain text
            for name, key in (("mcloud-skey", "skey"), ("x-m4c-token", "token"), ("x-m4c-account", "encrypted")):
                if session.cred.get(key):
                    headers[name] = session.cred[key]
        r = base.request(SHARE + path, data=sealed.encode("ascii"), headers=headers)
        _status(r, bool(session))
        plain = unseal(r.body.decode("latin-1"))
        if plain is None:
            obj = r.json()
        else:
            try:
                obj = json.loads(plain)
            except ValueError:
                raise UserError("pan_failed", detail=f"HTTP {r.status}")
        data = _answer(r, obj, url).get("data")
        return obj if data is None else data

    # ---------------------------------------------------------------- listing

    def list(self, session, share, folder=None):
        where = getattr(folder, "id", folder)
        return self._share_list(share, where) if share else self._own_list(session, where)

    def _share_list(self, share, where):
        items, seen = [], set()
        for page in range(PAGES):
            ask = {"account": "", "linkID": share.sid, "passwd": share.code, "caSrt": 1, "coSrt": 1, "srtDr": 0,
                   "pCaID": where or "root", "bNum": page * 200 + 1, "eNum": page * 200 + 200}
            data = self._share("/IOutLink/getOutLinkInfoV6", {"getOutLinkInfoReq": ask}, share.url)
            data = data.get("getOutLinkInfoResp") or data
            found = [Item(c["caID"], c.get("caName") or "", folder=True) for c in data.get("caLst") or [] if c.get("caID")]
            for c in data.get("coLst") or []:
                size = _number(c.get("coSize"))
                inner = c.get("isdir") in (True, 1, "1", "true") or (_number(c.get("coType")) == 2 and not size)
                if c.get("coID"):
                    found.append(Item(c["coID"], c.get("coName") or "", 0 if inner else size, inner))
            new = [item for item in found if item.id not in seen]
            if not new:
                break
            seen.update(item.id for item in new)
            items += new
        return items

    def _own_page(self, session, parent, cursor, size=100):
        return self._personal(session, "/file/list", {
            "pageInfo": {"pageSize": size, "pageCursor": cursor}, "orderBy": "updated_at", "orderDirection": "DESC",
            "parentFileId": parent, "imageThumbnailStyleList": ["Small", "Large"]})

    def _own_list(self, session, where):
        parent, cursor, items, seen = where or "/", None, [], set()
        for page in range(PAGES):
            try:
                data = self._own_page(session, parent, cursor)
            except _Refused:
                if page or parent != "/":
                    raise
                parent = "root"             # the top folder goes by either name
                data = self._own_page(session, parent, cursor)
            for o in data.get("items") or []:
                if o.get("fileId") and o["fileId"] not in seen:
                    seen.add(o["fileId"])
                    inner = str(o.get("type", "")).lower() == "folder" or o.get("isFolder") is True
                    items.append(Item(o["fileId"], o.get("name") or "", 0 if inner else _number(o.get("size")), inner))
            following = data.get("nextPageCursor")
            if not following or str(following).lower() == "null" or following == cursor:
                break
            cursor = following
        return items

    # ---------------------------------------------------------------- download addresses

    def link(self, session, share, item):
        _signed_in(session)
        if not share:
            return self._own_link(session, item.id, item.size)
        account = session.cred.get("account", "")
        ask = {"account": account, "linkID": share.sid, "coIDLst": {"item": [item.id]}, "commonAccountInfo": _common(session)}
        try:
            data = self._share("/IOutLink/dlFromOutLinkV3", {"dlFromOutLinkReqV3": ask}, share.url, session)
            if not data.get("redrUrl"):
                raise _Refused("no address")
        except _Refused:
            return self._own_link(session, self._saved(session, share, item), item.size)
        return self._address(session, data["redrUrl"], item.size)

    def _own_link(self, session, file_id, size):
        data = self._personal(session, "/file/getDownloadUrl", {"fileId": file_id})
        url = data.get("url") or data.get("downloadUrl")
        if not url:
            raise UserError("pan_failed", detail="no address")
        return self._address(session, url, size or _number(data.get("size")))

    def _address(self, session, url, size):
        packed = _signed_in(session)[6:]
        secret = [s for s in (packed, _decoded(packed).split(":", 2)[-1], session.cred.get("token")) if s]
        plain = urllib.parse.unquote(url)
        return Link(url, headers={"User-Agent": PC_UA, "Referer": REFERER}, open=not any(s in plain for s in secret),
                    connections=self.connections, size=size or -1)

    # ---------------------------------------------------------------- saving a share first

    def _folder(self, session):
        for item in self._own_list(session, None):
            if item.folder and item.name == FOLDER:
                return item.id
        body = {"parentFileId": "/", "name": FOLDER, "description": "", "type": "folder", "fileRenameMode": "force_rename"}
        try:
            made = self._personal(session, "/file/create", body)
        except _Refused:
            made = self._personal(session, "/file/create", {**body, "parentFileId": "root"})
        if not made.get("fileId"):
            raise UserError("pan_failed", detail=FOLDER)
        return made["fileId"]

    def _saved(self, session, share, item):
        """The id of this shared file in the folder "PinDown", saving it there unless it is already."""
        with self._saving:
            folder = self._folder(session)
            for have in self._own_list(session, folder):        # so that renewing an address does not save again
                if not have.folder and have.name == item.name and have.size == item.size:
                    return have.id
            account, common = session.cred.get("account", ""), _common(session)
            task = {"msisdn": account, "ownerAccount": "", "taskType": 1, "linkID": share.sid, "needPassword": True,
                    "taskInfo": {"contentInfoList": ["/" + item.id], "catalogInfoList": [], "newCatalogID": folder,
                                 "linkID": share.sid, "newCatalogName": FOLDER, "needPassword": True}}
            made = self._share("/IBatchOprTask/createOuterLinkBatchOprTask",
                               {"createOuterLinkBatchOprTaskReq": task, "commonAccountInfo": common}, share.url, session)
            task_id = made.get("taskID") or (made.get("data") or {}).get("taskID")
            if not task_id:
                raise UserError("pan_failed", detail="no task")
            ask = {"queryBatchOprTaskDetailReq": {"taskID": task_id, "msisdn": account, "commonAccountInfo": common},
                   "commonAccountInfo": common}
            for _ in range(POLLS):
                data = self._share("/IBatchOprTask/queryBatchOprTaskDetail", ask, share.url, session)
                data = data if "batchOprTask" in data else data.get("data") or {}
                state = data.get("batchOprTask") or {}
                status = str(state.get("taskStatus", "")).lower()
                if status in ("3", "4", "5", "failed", "error"):
                    raise UserError("pan_failed", detail=f"task {status}")
                if (status == "2" and _number(state.get("progress")) >= 100) or status in ("succeed", "success"):
                    for entry in (data.get("contentList") or {}).get("idRspInfo") or []:
                        if str(entry.get("reason", "")) not in ("0", "0000"):
                            raise UserError("pan_failed", detail=f"reason {entry.get('reason')}")
                        if entry.get("rstId"):
                            return entry["rstId"]
                    break
                time.sleep(POLL_WAIT)
            raise UserError("pan_failed", detail="task")


provider = Yidong()
