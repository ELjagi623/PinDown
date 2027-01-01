# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the engine downloads from a netdisk. A netdisk:// link names a file or folder and holds nothing secret. The address of a
file is asked for only when it is downloaded (that may save a copy in the user's netdisk and take minutes), and again only when
it has failed, together with the headers and cookies that go with it. Unless the netdisk says that an address is open, only this
computer ever hears of it."""
import copy
import os
import re
import threading
import time
import urllib.parse

from .. import core, links, net
from ..net import UserError
from . import accounts, read, write

SOON = 5                        # seconds a failure stands for everybody who asks: many connections fail at the same moment
AGAIN = 30                      # seconds an address is kept even if a connection could not use it
MOST, DEPTH = 10000, 40         # files in one folder, and folders inside each other
# Netdisks whose list gives the hash of the content (115 says it with the address). Not Quark: GeZi found its md5 to differ from
# the file. Not Xunlei, 139, PikPak and the others: what they give, if anything, is not a hash of the content.
HASHES = {"aliyun": "sha1", "tianyi": "md5"}

verify = {}                     # netdisk -> the page where it wants to see that a person is there
_shares, _guard = {}, threading.Lock()


def kept(provider, share):
    """The same Share for the same link every time, so that what a provider notes on it lasts."""
    if not share:
        return None
    with _guard:
        if len(_shares) > 200:
            _shares.clear()
        return _shares.setdefault((provider.key, share.url, share.code), share)


def forget(key):
    """Somebody has signed in or out: what was noted on the shares goes."""
    verify.pop(key, None)
    with _guard:
        for which in [w for w in _shares if w[0] == key]:
            del _shares[which]


def share_of(provider, url, code=""):
    """The Share of an address, or None for "" (the user's own files)."""
    if not url:
        return None
    share = provider.recognize(url)
    if not share:
        raise UserError("bad_link")
    share.code = code or share.code
    return kept(provider, share)


def call(provider, work):
    """work(session). What a provider did not expect becomes a UserError that tells no secrets."""
    session = accounts.session(provider.key)
    try:
        found = work(session)
    except UserError as e:
        if e.key == "pan_login":
            accounts.expired(provider.key)
        elif e.key == "pan_verify" and str(e.values.get("url", "")).startswith("https://"):
            verify[provider.key] = e.values["url"]
        raise
    except OSError:
        raise UserError("no_connection")
    except Exception as e:          # the words of the exception may quote an address with a token in it
        if not session.cred and provider.login_url:
            raise UserError("pan_login")
        raise UserError("pan_failed", detail=type(e).__name__)
    accounts.fine(provider.key)
    return found


def listing(provider, share, folder=None):
    """[Item, ...] of a folder, as `Provider.list` gives them."""
    if provider.login_url and (share is None or provider.share_needs_login) and not accounts.session(provider.key).cred:
        raise UserError("pan_login")
    return call(provider, lambda s: list(provider.list(s, share, folder)))


def _walk(provider, share, top):
    """[(path below the folder, Item), ...] of every file in it. Netdisks allow two of one name; a disk does not, so the second
    gets a number, the same one every time."""
    found, waiting, seen, taken = [], [(top, "")], {top.id}, set()
    while waiting:
        folder, below = waiting.pop(0)
        for item in sorted(listing(provider, share, folder), key=lambda i: (i.name, i.id)):
            path = os.path.join(below, core.safe_path(re.sub(r"[/\\]", "_", item.name)))
            if item.folder and (item.id in seen or path.count(os.sep) >= DEPTH):
                continue
            (stem, ext), k = os.path.splitext(path), 1
            while core.same_name(path) in taken:
                k += 1
                path = f"{stem} ({k}){ext}"
            taken.add(core.same_name(path))
            if item.folder:
                seen.add(item.id)
                waiting.append((item, path))
            else:
                found.append((path, item))
            if len(found) > MOST:
                raise UserError("pan_failed", detail=f"> {MOST} files")
    return found


def look_up(link):
    """(sub-folder name, [NetFile, ...]) of a netdisk:// link, like `core.look_up`. A file is not asked about until it is
    downloaded; a folder is listed."""
    provider, share, item = read(link)
    share = kept(provider, share)
    name = core.safe_path(re.sub(r"[/\\]", "_", item.name))
    opened = [False]                # whether the netdisk gave the last address of this folder as open to all
    if not item.folder:
        return "", [NetFile(link, name, provider, share, item, opened)]
    files = [NetFile(write(provider.key, share, i), path, provider, share, i, opened) for path, i in _walk(provider, share, item)]
    if not files:
        raise UserError("pan_no_files")
    return name, files


class _Given(core.Visitor):
    """How a netdisk wants to be asked: with its headers, and with the account's cookies, which only this computer gets."""

    def __init__(self, got, cookies):
        self.host = urllib.parse.urlsplit(got.url).hostname or ""
        super().__init__([{**c, "domain": c.get("domain") or self.host} for c in cookies])
        usual = {"user-agent": "User-Agent", "referer": "Referer", "cookie": "Cookie", "authorization": "Authorization"}
        self.given = {usual.get(k.lower(), k): str(v) for k, v in got.headers.items() if not re.search(r"[\x00-\x1f\x7f]", f"{k}{v}")}
        self.agent = self.given.get("User-Agent") or core.UA

    def headers(self, url, cookies=True):
        """Without `cookies` for a phone or another computer: the name and the referring page, nothing else. What else the netdisk
        wants sent goes only to the host it was meant for, not along with a redirection."""
        plain = {"User-Agent": self.agent, **({"Referer": self.given["Referer"]} if self.given.get("Referer") else {})}
        if not cookies:
            return plain
        there = urllib.parse.urlsplit(url).hostname == self.host
        more = {k: v for k, v in self.given.items() if there and k not in ("User-Agent", "Referer", "Cookie")}
        cookie = "; ".join(filter(None, (there and self.given.get("Cookie"), self.cookie(url))))
        return {**plain, **more, **({"Cookie": cookie} if cookie else {})}


def _reach(got, visitor):
    """The address behind all redirections, if it gives the file to this visitor."""
    url = got.url if got.url.isascii() and " " not in got.url else links.split(got.url)[0]
    url, r = core.follow(url, {"Range": "bytes=0-0"}, visitor)
    code, page = r.status, core._is_page(r)
    r.close()
    if code not in (200, 206):
        raise core.status_error(code, False)
    if page and code == 200:
        raise UserError("network_login") if net.login_page(got.url, url) else UserError("pan_failed", detail="HTTP 200 text/html")
    return url


def _hash(kind, value):
    """(kind, hex) if `value` looks like such a hash, else None."""
    value = str(value or "").lower()
    return (kind, value) if len(value) == {"sha1": 40, "md5": 32}.get(kind) and re.fullmatch(r"[0-9a-f]+", value) else None


class NetFile(core.RemoteFile):
    """A file on a netdisk. Looks like core.RemoteFile."""
    mine = True                 # the computer sends the account's cookies along, also where others could do without

    def __init__(self, page_url, path, provider, share, item, opened):
        self._open, self._opened, self._shared = None, opened, set()
        # A size of 0 may also mean that the netdisk does not say: then the file comes in one piece from its beginning.
        super().__init__(page_url, path, item.size or -1, ranges=item.size > 0)
        self.netdisk, self.provider, self.share, self.item = provider.key, provider, share, item
        self.mark = f"netdisk {provider.key} {item.id} {item.size}"
        self.connections = max(provider.connections or 0, 0)       # the most per device, 0: any number
        kind = HASHES.get(provider.key)
        self.pan_hash = _hash(kind, item.extra.get(kind)) if kind else None
        self._failed = None

    @property
    def private(self):
        """Is this for this computer alone? So until the netdisk has said otherwise."""
        return not (self._opened[0] if self._open is None else self._open)

    @private.setter
    def private(self, value):
        pass

    def shareable(self, link):
        return link in self._shared

    def named(self, path):
        new = copy.copy(self)
        new.path = path
        return new

    def prime(self):
        self.link()

    def link(self, bad=None):
        with self._lock:
            if self._link and (self._link != bad or time.time() - self._when < AGAIN):
                return self._link
            if self._failed and time.time() - self._failed[1] < SOON:
                raise self._failed[0]
            try:
                self._link = self._ask()
            except UserError as e:
                self._failed = e, time.time()
                raise
            self._when, self._failed = time.time(), None
            return self._link

    def _ask(self):
        with accounts.lock(self.netdisk):           # one address at a time: getting it may write into the netdisk
            got = call(self.provider, lambda s: self.provider.link(s, self.share, self.item))
        if not re.match(r"https?://", got.url or "", re.I):          # it becomes an argument of curl
            raise UserError("pan_failed", detail="address")
        open_, url = got.open, None
        if open_:
            try:
                url = _reach(got, _Given(got, ()))
            except UserError as e:                  # not as open as it was said to be
                if not got.cookies or e.key != "denied":
                    raise
                open_ = False
        visitor = _Given(got, got.cookies)
        url = url or _reach(got, visitor)
        if got.hash:
            self.pan_hash = _hash(*got.hash) or self.pan_hash
        if got.connections:
            self.connections = min(filter(None, (self.connections, got.connections)))
        self.visitor, self._open, self._opened[0] = visitor, open_, open_
        if open_:
            self._shared.add(url)
        return url
