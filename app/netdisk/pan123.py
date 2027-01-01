# SPDX-License-Identifier: AGPL-3.0-or-later
"""123 cloud (123pan.com and its other domains), after the work of LinkSwift (AGPL-3.0, see NOTICE.md in this folder).

The sign-in is the token the web app keeps in the page's storage. A share is listed without signing in; addresses of files come
from the calls the web page makes, and nothing is saved into the user's netdisk."""
import base64
import json
import random
import re
import time
import urllib.parse
import zlib

from ..net import UserError
from . import base

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
# what LinkSwift sends when it asks for an address: the headers of the desktop client
CLIENT = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) 123pan/3.2.3 "
                        "Chrome/108.0.5359.215 Electron/22.3.27 Safari/537.36 WebView/1.0",
          "Platform_os": "123pan/v323(Windows10.0.26200)", "App-Version": "323", "Sec-Ch-Ua": '"Not?A_Brand";v="8", "Chromium";v="108"'}
API = "https://api.123pan.cn/api"
SITE = "https://www.123pan.cn"
LOGIN = "https://user.123pan.cn/centerlogin?redirect_url=" + urllib.parse.quote(SITE + "/", safe="")
WEB_VERSION = "3"                   # the version the web app's signature names
PAGE, MOST_PAGES = 100, 1000

HOSTS = re.compile(r"(?:^|\.)(?:123pan\.(?:com|cn)|123(?:684|865|952|912)\.com)$", re.I)
PATH = re.compile(r"/(?:s|ps|123pan)/([A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*)")
CODE = re.compile(r"(?:提取码|访问码|密码|pwd)\s*[:：=]?\s*([A-Za-z0-9]{4})(?![A-Za-z0-9])", re.I)
STORED = r"""(() => {
    if (!/(^|\.)(123pan\.(com|cn)|123(684|865|952|912)\.com)$/.test(location.hostname)) return null;
    const read = key => localStorage.getItem(key) || sessionStorage.getItem(key);
    return {token: read("authorToken"), uuid: localStorage.getItem("LoginUuid")};
})()"""

SIGNED_OUT = {401, 5112, 20101}
EXPIRED = {5104, 5107}
NO_ALLOWANCE = {5113}
CHECK = re.compile(r"人机|验证码|安全验证|滑块|captcha", re.I)


def _plain(value):
    """A value of the page's storage without the quotes JSON puts around it."""
    value = str(value or "").strip()
    if value.startswith('"'):
        try:
            value = str(json.loads(value))
        except ValueError:
            return ""
    return re.sub(r"^Bearer\s+", "", value, flags=re.I)


def _over(token):
    """True if the token says itself that its time is up."""
    try:
        part = token.split(".")[1]
        ends = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"]
        return float(ends) < time.time()
    except (IndexError, ValueError, KeyError, TypeError):
        return False


def _sign(path):
    """The (name, value) that the web app adds to the address of each of its calls."""
    letters = "adefghlmyijnopkqrstubcvwsz"
    now = int(time.time())
    minute = time.strftime("%Y%m%d%H%M", time.gmtime(now + 8 * 3600))       # China time
    stamp = zlib.crc32("".join(letters[int(d)] for d in minute).encode())
    chance = random.randint(0, 10_000_000)
    check = zlib.crc32(f"{now}|{chance}|{path}|web|{WEB_VERSION}|{stamp}".encode())
    return str(stamp), f"{now}-{chance}-{check}"


def _refusal(code, said, page):
    """The UserError for an answer that is not a success."""
    if code in SIGNED_OUT or re.search(r"未登录|请先登录|登录已|token", said, re.I):
        return UserError("pan_login")
    if CHECK.search(said):
        return UserError("pan_verify", url=page)
    if code in NO_ALLOWANCE or "流量" in said:
        return UserError("pan_member")
    if code in EXPIRED or "不存在" in said or "已失效" in said or "已过期" in said:
        return UserError("pan_gone")
    if code == 5103 or re.search(r"提取码|分享码|访问密码", said):             # the web app takes 5103 as a wrong code
        return UserError("pan_code")
    return UserError("pan_failed", detail=f"{said} ({code})".strip())


def _call(session, path, params=None, data=None, head=None, sign=False, page=SITE):
    """The `data` of one call of the web API."""
    cred = session.cred if session else {}
    headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*", "Platform": "web", "App-Version": WEB_VERSION,
               "Referer": SITE + "/", "Origin": SITE, **(head or {})}
    if cred.get("token"):
        headers["Authorization"] = "Bearer " + cred["token"]
    if cred.get("uuid"):
        headers["LoginUuid"] = cred["uuid"]
    params = dict(params or {})
    if sign:
        name, value = _sign("/api" + path)
        params[name] = value
    r = base.request(API + path, method="GET" if data is None else "POST", params=params or None, data=data, headers=headers)
    if r.status == 401:
        raise UserError("pan_login")
    answer = r.json()
    if not isinstance(answer, dict):
        raise UserError("pan_failed", detail=f"HTTP {r.status}")
    code = answer.get("code")
    if code in (0, 200):
        return answer.get("data") or {}
    raise _refusal(code, str(answer.get("message") or ""), page)


def _items(entries):
    found = []
    for f in entries:
        if f.get("Trashed"):
            continue
        found.append(base.Item(f["FileId"], f["FileName"], f.get("Size"), f.get("Type") == 1,
                               {"etag": f.get("Etag") or "", "s3": f.get("S3KeyFlag") or "", "type": f.get("Type") or 0}))
    return found


def _unwrap(url):
    """Some addresses carry the real one, in base64, as `params`."""
    packed = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("params")
    if not packed:
        return url
    text = packed[0].replace(" ", "+").replace("-", "+").replace("_", "/")
    try:
        inner = base64.b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return url
    return inner if inner.startswith(("http://", "https://")) else url


def _follow(url):
    """(address of the file, Referer for it): the address the API gives often only says where the file is."""
    parts = urllib.parse.urlsplit(url)
    referer = f"{parts.scheme}://{parts.netloc}/"
    r = base.request(url, headers={"User-Agent": UA, "Referer": referer, "Range": "bytes=0-65535"})
    if 300 <= r.status < 400 and r.header("Location"):
        return urllib.parse.urljoin(url, r.header("Location")), referer
    if r.status == 200 and r.body.lstrip()[:1] == b"{":
        try:
            answer = json.loads(r.body.decode("utf-8-sig"))
            further = (answer.get("data") or {}).get("redirect_url")
        except (ValueError, UnicodeDecodeError, AttributeError):
            return url, referer
        if further:
            return further, referer
        if answer.get("code") not in (None, 0, 200):
            raise _refusal(answer.get("code"), str(answer.get("message") or ""), SITE)
    return url, referer


class Pan123(base.Provider):
    key = "pan123"
    name_zh, name_en = "123 云盘", "123 Cloud"
    login_url = LOGIN
    share_needs_login = False

    def recognize(self, url):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not HOSTS.search(parts.hostname or ""):
            return None
        path = urllib.parse.unquote(parts.path)
        found = PATH.match(path)
        if not found:
            return None
        query = urllib.parse.parse_qs(parts.query)
        code = (query.get("pwd") or [""])[0].strip()
        if not code:
            rest = path[found.end():] + "?" + urllib.parse.unquote(parts.query + "#" + parts.fragment)
            written = CODE.search(rest)
            code = written[1] if written else ""
        sid = found[1]
        return base.Share(self.key, url, sid, code)

    def credential(self, page):
        found = page.js(STORED)
        if not isinstance(found, dict):
            return None
        token = _plain(found.get("token"))
        if not token or _over(token):
            return None
        return {"token": token, "uuid": _plain(found.get("uuid"))}

    def _signed_in(self, session):
        if not (session and session.cred.get("token")):
            raise UserError("pan_login")

    def account(self, session):
        self._signed_in(session)
        data = _call(session, "/user/info", sign=True)
        name = str(data.get("Nickname") or "")
        if not name:
            passport = str(data.get("Passport") or "")
            name = passport[:3] + "****" + passport[-4:] if passport.isdigit() and len(passport) > 7 else passport
        return name

    def list(self, session, share, folder=None):
        if not share:
            self._signed_in(session)
        parent = folder.id if folder else "0"
        found, after = [], "0"
        for page in range(1, MOST_PAGES + 1):
            if share:
                params = {"limit": PAGE, "next": after, "orderBy": "file_name", "orderDirection": "asc", "shareKey": share.sid,
                          "SharePwd": share.code, "ParentFileId": parent, "Page": page}
                data = _call(None, "/share/get", params=params, page=share.url)      # listing needs no sign-in
            else:
                params = {"driveId": 0, "limit": PAGE, "next": after, "orderBy": "file_name", "orderDirection": "asc",
                          "parentFileId": parent, "trashed": "false", "SearchData": "", "Page": page, "OnlyLookAbnormalFile": 0}
                data = _call(session, "/file/list/new", params=params, sign=True)
            entries = data.get("InfoList") or []
            found += _items(entries)
            after = str(data.get("Next", "-1"))
            if not entries or after == "-1":
                break
        return found

    def link(self, session, share, item):
        extra = item.extra
        head = {**CLIENT, "Devicename": "", "Mac-Addr": ""}
        if share:
            body = {"ShareKey": share.sid, "FileID": int(item.id), "S3keyFlag": extra.get("s3", ""), "Size": item.size,
                    "Etag": extra.get("etag", "")}
            data = _call(session, "/v2/share/download/info", data=body, head=head, page=share.url)
        else:
            self._signed_in(session)
            body = {"driveId": 0, "etag": extra.get("etag", ""), "fileId": int(item.id), "s3keyFlag": extra.get("s3", ""),
                    "type": extra.get("type", 0), "fileName": item.name, "size": item.size}
            data = _call(session, "/v2/file/download_info", data=body, head=head)
        lines = data.get("dispatchList") or []
        if lines and data.get("downloadPath"):
            url = str(lines[0].get("prefix") or "") + data["downloadPath"]
        else:
            url = data.get("DownloadURL") or data.get("DownloadUrl") or ""
        if not url.startswith(("http://", "https://")):
            raise UserError("pan_failed", detail="no address")
        url, referer = _follow(_unwrap(url))
        return base.Link(url, headers={"User-Agent": UA, "Referer": referer}, open=True, size=item.size)


provider = Pan123()
