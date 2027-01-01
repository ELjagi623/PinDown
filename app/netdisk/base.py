# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every netdisk offers (`Provider`), and what it may use from outside. Nothing here opens a window or knows the engine.

The netdisk modules follow the work of GeZi-downloader and LinkSwift, both AGPL-3.0; see NOTICE.md in this folder."""
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

from .. import core
from ..net import UserError

TIMEOUT = 30
LARGEST = 16 * 1024 * 1024          # the most that is read of an answer

# The problems a provider may raise, as UserError(key). The words are in app/strings.json.
#   pan_login     nobody is signed in, or the sign-in has ended
#   pan_code      the extraction code is missing or wrong
#   pan_gone      the share or the file is not there any more
#   pan_verify    the site wants to see that a person is there: url=the page where to do it
#   pan_space     there is not enough room in the netdisk to save the file first
#   pan_member    only for members, or the member's allowance is used up
#   pan_failed    anything else: detail=what the site said
#   no_connection the site could not be reached (raised by `request`)


class Share:
    """A link to something somebody shared. `sid` is what names the share on that site."""

    def __init__(self, provider, url, sid="", code=""):
        self.provider, self.url, self.sid, self.code = provider, url, sid, code


class Item:
    """One file or folder. `extra` holds what the provider needs to fetch it later: JSON values only, nothing secret."""

    def __init__(self, id, name, size=0, folder=False, extra=None):
        self.id, self.name, self.size, self.folder, self.extra = str(id), name, int(size or 0), bool(folder), extra or {}


class Link:
    """Where a file can be fetched right now.

    `headers`: User-Agent and perhaps Referer. Cookies never go in here but in `cookies`, as dicts with name, value, domain and
    path; the engine only sends them from this computer. `open`: True only if the address holds no token of the account and works
    without its cookies, so that other devices may fetch parts of it. `connections`: the most per device, 0 if the site does not
    mind. `size` in bytes, -1 if not known. `hash`: ("sha1" or "md5", hex) of the content, if the netdisk says it here."""

    def __init__(self, url, headers=None, cookies=(), open=False, connections=0, size=-1, hash=None):
        self.url, self.headers, self.cookies = url, dict(headers or {}), list(cookies)
        self.open, self.connections, self.size, self.hash = bool(open), connections, size, hash


class Session:
    """The sign-in of one netdisk. `cred` is a dict of JSON values that the provider fills and may renew; `save` keeps it."""

    def __init__(self, cred=None, save=None):
        self.cred, self._save = dict(cred or {}), save

    def save(self):
        if self._save:
            self._save(self.cred)


class Provider:
    """One netdisk. A module in this folder defines a subclass and sets `provider` to an instance of it."""

    key = ""                        # "baidu"; also the name of the module
    name_zh = name_en = ""
    login_url = ""                  # the site's own sign-in page, which the login window opens; "" if there is no sign-in
    connections = 0                 # as Link.connections
    share_needs_login = True        # False if the files of a share can be listed without signing in

    def recognize(self, url):
        """Share for a link of this netdisk, with the code if the address itself holds one; otherwise None. No network."""
        return None

    def credential(self, page):
        """Called about once a second while the login window is open. `page.url` is where it is, `page.cookies()` gives
        [{"name", "value", "domain", "path", "secure"}], `page.js(code)` the JSON value of an expression, `page.goto(url)`
        opens another page. Return the dict to keep as Session.cred once the user is signed in, before that None. Never fill
        in or click anything for the user."""
        return None

    def account(self, session):
        """The name to show for who is signed in."""
        return ""

    def list(self, session, share, folder=None):
        """[Item, ...] of a folder. `share` is None for the user's own files, `folder` is None for the top."""
        raise NotImplementedError

    def link(self, session, share, item):
        """Link for a file that `list` has given."""
        raise NotImplementedError

    def browser_cookies(self, session):
        """[{"name", "value", "domain", "path"}] for the window in which the user passes a check of the site, so that the site
        knows there who is asking. [] if the sign-in is not made of cookies."""
        return []

    def keep_cookies(self, session, cookies):
        """Take over what the browser holds after that check, as `page.cookies()` gives it."""


def jar_cookies(session, domain):
    """`browser_cookies` of a sign-in that is kept as session.cred["cookies"] = {name: value}."""
    return [{"name": n, "value": v, "domain": "." + domain, "path": "/", "secure": True}
            for n, v in (session.cred.get("cookies") or {}).items()]


def of_domain(cookies, domain):
    """{name: value} of the cookies of this domain and below, without empty ones."""
    return {c["name"]: c["value"] for c in cookies
            if c.get("value") and ("." + (c.get("domain") or "").lstrip(".").lower()).endswith("." + domain)}


def keep_jar(session, cookies):
    """Adds {name: value} to session.cred["cookies"]. Nothing is taken out."""
    old = session.cred.get("cookies") or {}
    if any(old.get(n) != v for n, v in cookies.items()):
        session.cred["cookies"] = {**old, **cookies}
        session.save()


class Response:
    def __init__(self, status, headers, body, url):
        self.status, self.headers, self.body, self.url = status, headers, body, url

    def header(self, name):
        return (self.headers.get(name) if self.headers else None) or ""

    def cookies(self):
        """{name: value} of what the site set with this answer."""
        found = {}
        for line in (self.headers.get_all("Set-Cookie") or [] if hasattr(self.headers, "get_all") else []):
            name, sign, value = line.split(";", 1)[0].partition("=")
            if sign:
                found[name.strip()] = value.strip()
        return found

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise UserError("pan_failed", detail=f"HTTP {self.status}")


def request(url, method=None, params=None, data=None, form=None, headers=None, cookies=None):
    """One request, without following redirects. `data`: sent as JSON (or as it is, if bytes); `form`: sent as a form;
    `cookies`: a dict or the list of `page.cookies()`. Any status is an answer; only no answer raises."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    head = {"User-Agent": core.UA, "Accept-Encoding": "identity", **(headers or {})}
    if form is not None:
        data = urllib.parse.urlencode(form).encode("ascii")
        head.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif data is not None and not isinstance(data, bytes):
        data = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        head.setdefault("Content-Type", "application/json")
    if cookies:
        pairs = cookies.items() if isinstance(cookies, dict) else [(c["name"], c["value"]) for c in cookies]
        head["Cookie"] = "; ".join(f"{k}={v}" for k, v in pairs)
    head = {k: str(v).encode("utf-8", "replace").decode("latin-1") for k, v in head.items()}
    asked = urllib.request.Request(url, data=data, headers=head, method=method or ("GET" if data is None else "POST"))
    try:
        try:
            r = core._opener.open(asked, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            return Response(r.status, r.headers, r.read(LARGEST), url)
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        raise UserError("no_connection")
