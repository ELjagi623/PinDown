"""PinDown core: download files with this computer and any phones and tablets together.

The files are cut into pieces. Every device takes the next free piece from one shared list,
so a faster device simply ends up doing more. A phone on the cable runs its own built-in curl through adb
and streams the bytes straight over the cable: nothing is installed or stored on the phone.
Other ways to reach a device (without a cable, through a web page) are plugged in as `helpers`.
"""
import base64
import binascii
import concurrent.futures
import ctypes
import email.utils
import errno
import hashlib
import http.client
import itertools
import json
import os
import random
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import deque

from . import book, checksum, ftp, links, near, net
from .net import UserError

PIECE_MIN, PIECE_MAX = 256 * 1024, 16 * 1024 * 1024    # small files get small pieces
GRAIN = 64 * 1024                 # pieces are cut smaller at the end, but not smaller than this
PIECES = 20000                    # and not into more than this
WORKERS = 8                       # connections per device
WORKERS_MAX = 32                  # for the computer, on sites that limit each connection
GROW_WAIT = 3                     # seconds of measuring before and after adding connections
SMALL = 8                         # small files of a repository at a time
NET_PATIENCE = 15 * 60            # seconds without any success before giving up on a server; a network that is gone has forever
SITE_PATIENCE = 60
AGAIN = 5                         # attempts for a file that can only be fetched as a whole
GAIN = 1                          # seconds that must be won before work is taken off a connection
ENDING = 4                        # in the last seconds, first see whether the others get faster by themselves
SOON = 1024 * 1024                # the length of a piece while a file is played
STUCK = 20                        # seconds without data before another device's connection is dropped
SAVE_EVERY = 2                    # seconds between notes of what has arrived, for the case of a crash
LINKS, TEXT = 500, 1_000_000      # the most links taken from one text; how much of it is read
LINK_LIFETIME = 40 * 60           # Hugging Face links live one hour; renew earlier
UA = "PinDown/1.0"
HF_HOSTS = ("huggingface.co", "www.huggingface.co", "hf.co")
HF_MIRRORS = ("hf-mirror.com", "www.hf-mirror.com")          # the same pages and answers; never gets the token
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0)          # no console at all: CREATE_NO_WINDOW makes a hidden one each


HOME = os.path.join(os.path.expanduser("~"), ".pindown")       # settings and Google's phone tools
WINDOWS = os.name == "nt"
sites = book.Book()               # what the user has set for single sites; the program puts the saved one here
most = 0                          # connections of this computer for one download, 0: as many as make it faster


def connections(url):
    """How many the user allows for a download from this address, or 0."""
    return sites.value(url, "connections") or most


def introduced(url, visitor=None):
    """The visitor for a link that does not come from the browser, with what is set for its site."""
    agent, referer = sites.value(url, "agent"), sites.value(url, "referer")
    if visitor and visitor.agent == UA and agent:
        visitor.agent = agent
    return visitor or (Visitor(referer=referer, agent=agent) if agent or referer else None)


# ---------------------------------------------------------------- web

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = net.opener(_NoRedirect)     # through the proxy that is set at that moment


def hf_token():
    """The user's Hugging Face token if they have one. It is only ever sent to huggingface.co."""
    if os.environ.get("HF_TOKEN"):
        return os.environ["HF_TOKEN"].strip()
    home = os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface")
    try:
        with open(os.path.join(home, "token"), encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def is_hf(url):
    p = urllib.parse.urlsplit(url)
    return p.scheme == "https" and (p.hostname or "").lower() in HF_HOSTS


def is_hub(url):
    """Hugging Face, or a site that shows the same."""
    return is_hf(url) or (urllib.parse.urlsplit(url).hostname or "").lower() in HF_MIRRORS


class Visitor:
    """How the user's browser would ask for a file: with its cookies, the page it came from, and its name.
    Cookies go only where the browser would send them. They are never saved and never given to a phone.
    The same holds for the name and password of an address like https://name:password@host/."""

    def __init__(self, cookies=(), referer="", agent=""):
        clean = lambda v: v if isinstance(v, str) and len(v) < 8000 and not re.search(r"[\x00-\x1f\x7f]", v) else ""
        self.login = None                       # (scheme, host and port, what to send, "name:password")
        self.private = False                    # from a private window of the browser: other devices do not hear its name
        self.knock = False                      # the site wants the password in another way than Basic: Digest or Kerberos
        try:
            self.referer = clean(links.split(str(referer))[0])
        except ValueError:
            self.referer = ""
        self.agent = clean(agent) or UA
        self.cookies = []
        for c in list(cookies)[:500]:
            name, value, domain = clean(c.get("name")), clean(c.get("value")), clean(c.get("domain")).lower()
            if domain and (name or value) and ";" not in name + value:
                self.cookies.append((name, value, domain.lstrip("."), bool(c.get("hostOnly")),
                                     clean(c.get("path")) or "/", bool(c.get("secure"))))

    def cookie(self, url):
        p = urllib.parse.urlsplit(url)
        host, path, found = (p.hostname or "").lower(), p.path or "/", []
        for name, value, domain, exact, below, secure in self.cookies:
            if (host == domain or not exact and host.endswith("." + domain)) and (p.scheme == "https" or not secure) \
                    and (path == below or path.startswith(below.rstrip("/") + "/")):
                found.append(f"{name}={value}" if name else value)
        return "; ".join(found)

    def sign_in(self, url, login):
        """Use this (name, password) for the site of `url`, and only there."""
        p = urllib.parse.urlsplit(url)
        word = base64.b64encode(":".join(login).encode("utf-8")).decode("ascii")
        self.login = p.scheme, p.netloc.lower(), "Basic " + word, ":".join(login)
        self.knock = False

    def password(self, url):
        p = urllib.parse.urlsplit(url)
        return self.login[2] if self.login and self.login[:2] == (p.scheme, p.netloc.lower()) else ""

    def knocks(self, url):
        """"name:password" if curl has to work out with the site how the password is shown."""
        return self.login[3] if self.knock and self.password(url) else ""

    def secret(self, url):
        """Does this address get something that only the user has?"""
        return bool(self.cookie(url) or self.password(url))

    def headers(self, url, cookies=True):
        cookie, password = (self.cookie(url), self.password(url)) if cookies else ("", "")
        # As browsers do: never tell a http site about a https page, and only the site name to others.
        a, b = urllib.parse.urlsplit(self.referer), urllib.parse.urlsplit(url)
        referer = "" if a.scheme == "https" and b.scheme != "https" else \
            self.referer if a.netloc == b.netloc else f"{a.scheme}://{a.netloc}/" if a.netloc else ""
        return {"User-Agent": self.agent, **({"Referer": referer} if referer else {}),
                **({"Cookie": cookie} if cookie else {}), **({"Authorization": password} if password and not self.knock else {})}


def web_open(url, headers=None):
    """GET without following redirects. Returns the response for any status code."""
    h = {"User-Agent": UA, "Accept-Encoding": "identity", **(headers or {})}
    if is_hf(url) and hf_token():
        h["Authorization"] = "Bearer " + hf_token()
    h = {k: v.encode("utf-8", "replace").decode("latin-1") for k, v in h.items()}        # as browsers send other letters
    try:
        return _opener.open(urllib.request.Request(url, headers=h), timeout=30)
    except urllib.error.HTTPError as e:
        return e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UserError("no_connection")


class _Curled:
    """The answer to a request that curl makes, because it knows how to show a password by Digest or Kerberos."""

    def __init__(self, url, headers, visitor):
        extra = {**visitor.headers(url), **(headers or {})}
        way, secret = net.curl(url)
        lines = [*secret, *(f'header = "{k}: {_quoted(v)}"' for k, v in extra.items()), f'user = "{_quoted(visitor.knocks(url))}"']
        self.process = subprocess.Popen([CURL, "-q", "-s", "-N", "-g", "-i", "--anyauth", "--connect-timeout", "10", "--speed-limit", "1", "--speed-time", "30",
                                         *way, "-K", "-", url], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        try:
            self.process.stdin.write("\n".join([*lines, ""]).encode("utf-8"))
            self.process.stdin.close()
        except OSError:
            pass
        self.status, found = _read_head(self.process.stdout)
        self.headers = http.client.HTTPMessage()
        for k, v in found.items():
            self.headers[k] = v
        if not self.status:
            self.close()
            raise UserError("no_connection")

    def read(self, n=-1):
        return self.process.stdout.read(n)

    def read1(self, n=-1):
        return self.process.stdout.read1(n)

    def close(self):
        _end(self.process)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _quoted(text):
    return text.replace("\\", "\\\\").replace('"', '\\"')


def follow(url, headers=None, visitor=None):
    """GET and follow redirects by hand, so that the token and cookies only go where they belong."""
    for _ in range(10):
        r = _Curled(url, headers, visitor) if visitor and visitor.knocks(url) else web_open(url, {**(visitor.headers(url) if visitor else {}), **(headers or {})})
        if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            r.close()
            try:
                url = links.redirect(url, r.headers["Location"])
            except ValueError:
                raise UserError("bad_link")
            continue
        return url, r
    raise UserError("bad_link")


def status_error(code, hf):
    if hf and code in (401, 403):
        return UserError("hf_denied")
    if code in (401, 403):
        return UserError("denied")
    if code in (404, 410):
        return UserError("not_found")
    if code == 429:
        return UserError("too_many")
    return UserError("site_error", code=code)


# ---------------------------------------------------------------- what to download

_BAD = re.compile(r'[<>:"|?*\x00-\x1f]')
_UNSEEN = re.compile("[\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")      # can make "exe.pdf" out of "fdp.exe"
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)


def same_name(path):
    """Equal for two paths that are one file to Windows or a Mac, which both ignore capitals."""
    return unicodedata.normalize("NFC", os.path.normcase(path)).casefold()


def safe_path(name):
    """Turn a name from the internet into a harmless relative path."""
    parts = []
    for s in _UNSEEN.sub("", name).replace("\\", "/").split("/"):
        s = _BAD.sub("_", s).strip().rstrip(". ")
        if not s:
            continue
        if _RESERVED.match(s):
            s = "_" + s
        stem, ext = os.path.splitext(s)
        parts.append(s if len(s) <= 180 else stem[:180 - len(ext)].rstrip() + ext if len(ext) < 20 else s[:180])
    if not parts:
        parts = ["download.bin"]
    return os.path.join(*parts)


class RemoteFile:
    netdisk, mine, connections = "", False, 0     # see netdisk/engine.py: which netdisk; always its cookies; the most per device
    pan_hash = None                             # ("sha1" or "md5", hex) of the content, where a netdisk tells it

    def __init__(self, page_url, path, size, sha256=None, git_sha1=None, etag=None, ranges=True,
                 visitor=None, private=False):
        self.visitor, self.private = visitor, private       # private: only works with the browser's cookies
        self.page_url, self.path, self.size = page_url, path, size
        self.sha256, self.git_sha1, self.etag, self.ranges = sha256, git_sha1, etag, ranges
        self.release, self.mark = False, None               # one of many files to choose from; what it is known by
        self.live, self.replace, self.modified = False, False, None           # takes the place of a file of the same name; when the site changed it last
        self._link, self._when, self._lock = None, 0.0, threading.Lock()

    def prime(self):
        """Find out before the connections begin what only a link tells: how many there may be, and who may take part."""

    @property
    def identity(self):
        return self.mark or self.sha256 or self.git_sha1 or self.etag or self.page_url

    def link(self, bad=None):
        """A direct link usable without login. Pass the link that failed to get a new one."""
        if ftp.is_ftp(self.page_url):
            return self.page_url                # nothing to find out before the part itself is asked for
        with self._lock:
            if self._link and self._link != bad and time.time() - self._when < LINK_LIFETIME:
                return self._link
            url, r = follow(self.page_url, {"Range": "bytes=0-0"}, self.visitor)
            code, page = r.status, _is_page(r)
            r.close()
            if code not in (200, 206):
                raise status_error(code, is_hf(self.page_url))
            if page and code == 200:                    # the login page of a site or of the network
                raise UserError("network_login" if net.login_page(self.page_url, url) else "web_page")
            self._link, self._when = url, time.time()
            return url


def _is_page(r):
    """Is this answer something to read in a browser, not a file?"""
    return "text/html" in (r.headers.get("Content-Type") or "").lower() and "attachment" not in (r.headers.get("Content-Disposition") or "").lower()


def _hf_parse(url):
    p = urllib.parse.urlsplit(url)
    seg = [urllib.parse.unquote(s) for s in p.path.split("/") if s]
    kind, prefix = "models", ""
    if seg and seg[0] in ("datasets", "spaces"):
        kind, prefix = seg[0], seg[0] + "/"
        seg = seg[1:]
    if len(seg) < 2:
        raise UserError("hf_no_model")
    repo, rest = "/".join(seg[:2]), seg[2:]
    rev, sub, single = "main", "", False
    if len(rest) >= 2 and rest[0] in ("blob", "resolve", "tree"):
        rev, sub, single = rest[1], "/".join(rest[2:]), rest[0] != "tree"
    return kind, prefix, repo, rev, sub, single and bool(sub)


def _hf_list(url):
    kind, prefix, repo, rev, sub, single = _hf_parse(url)
    q = urllib.parse.quote
    site = "https://huggingface.co" if is_hf(url) else "https://hf-mirror.com"
    base = os.path.dirname(sub) if single else sub
    api = f"{site}/api/{kind}/{q(repo)}/tree/{q(rev, safe='')}"
    api += ("/" + q(base) if base else "") + "?recursive=true"
    items = []
    while api:
        _, r = follow(api)
        with r:
            if r.status != 200:
                raise status_error(r.status, True)
            items += json.load(r)
            m = re.search(r'<([^>]+)>;\s*rel="next"', r.headers.get("Link") or "")
            api = m.group(1) if m else None
        if api and not is_hub(api):
            break
        if api:                                 # a mirror passes on the address of the original
            api = site + "/" + api.split("/", 3)[3]
    files = []
    for it in items:
        if it.get("type") != "file" or (single and it["path"] != sub):
            continue
        lfs = it.get("lfs") or {}
        page = f"{site}/{prefix}{q(repo)}/resolve/{q(rev, safe='')}/{q(it['path'])}"
        files.append(RemoteFile(page, safe_path(os.path.basename(sub) if single else it["path"]),
                                lfs.get("size", it["size"]), sha256=lfs.get("oid"),
                                git_sha1=None if lfs else it["oid"],
                                # Small text files may need the token, so only the PC fetches them.
                                ranges=bool(lfs)))
    if not files:
        raise UserError("not_found")
    return ("" if single else safe_path(repo.replace("/", "_"))), files


_asked = threading.local()


def _stream(url, visitor, final, kind):
    """What `stream` makes of a link that leads to a list of video parts, or None."""
    try:
        from . import stream
    except ImportError:
        return None
    if getattr(_asked, "now", False) or not stream.is_stream(final, kind):      # it may ask back
        return None
    _asked.now = True
    try:
        return stream.look_up(url, visitor)
    finally:
        _asked.now = False


def _torrents():
    """The module for BitTorrent. What it needs is loaded only when there is a torrent."""
    from . import torrent
    return torrent


def _direct(url, visitor=None):
    final, r = follow(url, {"Range": "bytes=0-0"}, visitor)
    with r:
        ways = ", ".join(r.headers.get_all("WWW-Authenticate") or ()) if r.status == 401 else ""
        if re.search(r"(^|,)\s*(basic|digest|negotiate)\b", ways, re.I):
            r.close()
            known = visitor and visitor.password(final)
            if known and visitor.knock or known and not re.search(r"(^|,)\s*(digest|negotiate)\b", ways, re.I):
                raise UserError("password_wrong")
            if not known:
                login = sites.login(final)
                if not login:
                    raise UserError("password_missing")
                visitor = signed(final, login, visitor)[1]
            visitor.knock = not re.search(r"(^|,)\s*basic\b", ways, re.I)
            return _direct(url, visitor)
        if r.status not in (200, 206):
            raise status_error(r.status, False)
        h = r.headers
        if _torrents().is_torrent(final, h.get("Content-Type") or ""):
            r.close()
            return _torrents().look_up(final, visitor)
        video = _stream(url, visitor, final, h.get("Content-Type") or "")
        if video:
            return video
        m = re.match(r"bytes 0-0/(\d+)$", h.get("Content-Range") or "")
        ranges = r.status == 206 and bool(m)
        size = int(m.group(1)) if ranges else int(h.get("Content-Length") or -1)
        if r.status == 200 and size == 1:           # ModelScope sends the one byte asked for and calls it everything
            with follow(url, None, visitor)[1] as whole:
                size = int(whole.headers.get("Content-Length") or -1) if whole.status == 200 else -1
        disp = h.get("Content-Disposition") or ""
        if _is_page(r):
            raise UserError("network_login" if net.login_page(url, final) else "web_page")
        name = links.header_name(disp) if disp else None
        if not name:
            for u in (final, url):
                name = links.path_name(u)
                if "." in name:
                    break
            if "." not in name or _SCRIPT.search(name):         # /download.php?file=lecture.pdf
                values = [v for _, v in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)]
                name = next((re.split(r"[/\\]", v)[-1] for v in values if _FILE.search(v)), name)
        f = RemoteFile(url, os.path.basename(safe_path(name or "")), size, etag=h.get("ETag"), ranges=ranges,
                       visitor=visitor, private=bool(visitor and visitor.secret(final) and not _open_to_all(final, visitor, size)))
        f._link, f._when = final, time.time()
        when = email.utils.parsedate_tz(h.get("Last-Modified") or "")
        f.modified = email.utils.mktime_tz(when) if when and when[0] > 1970 else None
        told = re.search(r"#sha256=([0-9a-f]{64})$", url, re.I)         # as Python's package index writes it
        if told:
            f.mark, f.sha256 = f.identity, told[1].lower()
        return "", [f]


def _open_to_all(url, visitor, size):
    """Does a direct link also work without the user's cookies? Then a phone may help."""
    try:
        r = web_open(url, {**visitor.headers(url, cookies=False), "Range": "bytes=0-0"})
        with r:
            return r.status == 206 and (r.headers.get("Content-Range") or "").endswith(f"/{size}")
    except (UserError, OSError, http.client.HTTPException):
        return False


def look_up(url, visitor=None):
    """Return (sub-folder name, [RemoteFile, ...]) for a link. `visitor` is set for links from the browser."""
    return locate(url, visitor)[1:]


def locate(link, visitor=None):
    """(address, sub-folder name, [RemoteFile, ...]) for a link as people paste it. The address is what to remember: complete, in a
    form that can be sent, and without name and password. Those are kept in the `visitor` of the files."""
    link = links.unwrap(link.strip().strip('"<>'))
    if link.lower().startswith("netdisk://"):       # a file or folder of a netdisk, see netdisk/__init__.py
        from .netdisk import engine
        return link, *engine.look_up(link)
    if re.match(r"^ed2k:", link, re.I):
        raise UserError("not_web")
    if not re.match(r"^https?:", link, re.I) and not ftp.is_ftp(link) and _torrents().is_torrent(link):
        return link, *_torrents().look_up(link, visitor)
    try:
        ways = links.candidates(link)
    except ValueError:
        raise UserError("bad_link")
    for n, (url, login) in enumerate(ways, 1):
        try:
            return _locate(*signed(url, login, visitor))
        except UserError as e:
            if n == len(ways) or e.key != "no_connection":
                raise


def signed(url, login, visitor):
    """(url, visitor), where the visitor knows this (name, password) if there is one."""
    if login:
        old, visitor = visitor, Visitor(referer=visitor.referer, agent=visitor.agent) if visitor else Visitor()
        visitor.cookies, visitor.private = (old.cookies, old.private) if old else ([], False)
        visitor.sign_in(url, login)
    return url, visitor


def _locate(url, visitor):
    from . import sites
    if ftp.is_ftp(url):
        return ftp.look_up(url, visitor)
    if _torrents().is_torrent(url):
        return url, *_torrents().look_up(url, visitor)
    if is_hub(url):
        try:
            return url, *_hf_list(url)
        except UserError as e:
            if visitor and e.key == "hf_denied":        # not logged in on this computer, but in the browser
                return url, *_direct(url, visitor)
            raise
    given, url = url, sites.better(url)
    try:
        try:
            found = sites.look_up(url, visitor)
        except UserError as e:                          # the browser may be allowed to, or the list is out of order
            try:
                return url, *_direct(url, visitor)
            except UserError:
                raise e
        return found or (url, *_direct(url, visitor))
    except UserError as e:
        page = not visitor and sites.page(url)      # from the browser it was no page, so something else is the matter
        if page and (e.key in ("web_page", "denied") or url == given and e.key in ("not_found", "site_error", "bad_link")):
            raise UserError(page)
        raise


_FILE = re.compile(r"\.(zip|7z|rar|gz|tgz|xz|bz2|zst|tar|exe|msi|msix|appx|dmg|pkg|deb|rpm|appimage|apk|xapk|iso|img|"
                   r"vhdx?|vmdk|ova|qcow2|bin|gguf|ggml|safetensors|pth?|ckpt|onnx|h5|npz|parquet|arrow|jar|whl|"
                   r"pdf|epub|mp4|mkv|mov|avi|webm|mp3|flac|wav|m4a|ttf|otf|csv|jsonl|sql|psd|blend|torrent)$", re.I)
_SCRIPT = re.compile(r"\.(php\d?|aspx?|ashx|jsp|do|action|cgi|pl)$", re.I)
_HF_PAGES = {"docs", "blog", "papers", "collections", "settings", "join", "login", "pricing", "tasks", "learn",
             "posts", "organizations", "chat", "api", "new", "enterprise", "models", "spaces", "inference"}


_LINK = re.compile(r"(?:https?://|ftps?://|thunder://|flashget://|qqdl://|magnet:\?|\b(?:huggingface\.co|hf\.co|hf-mirror\.com)/)[^\s<>\"'\u3000-\u303f\uff00-\uffef]+", re.I)
_LINE = re.compile(r"(?:[a-z][a-z0-9+.-]*:|(?:www\.)?(?:huggingface\.co|hf\.co|hf-mirror\.com)/)\S+", re.I)
_WORDS = re.compile(r"((?:https?|ftps?)://\S+?" + _FILE.pattern[:-1] + r")[\u3400-\u9fff][^./]*$", re.I)       # "https://x.com/a.zip下载后解压"


def find_link(text):
    """The first link in a copied text that looks like a download, or None."""
    return next(_downloads(text), None)


def find_links(text):
    """All of them, each once."""
    return list(dict.fromkeys(_downloads(text)))[:LINKS]


def links_in(text):
    """What the user wants when pasting this: every line if all are links, else what looks like a download,
    else the first link of any kind. One more than LINKS means that there are too many."""
    lines = list(dict.fromkeys(filter(None, (x.strip().strip('"') for x in text[:TEXT].splitlines()))))
    if lines and all(os.path.isabs(x) and x.lower().endswith(".torrent") or _LINE.fullmatch(x) or links.bare(x) or _spaced(x) for x in lines):
        return list(dict.fromkeys(y for x in lines for y in links.expand(_spaced(x) or _bare_end(links.unwrap(x)), LINKS)))[:LINKS + 1]
    return list(dict.fromkeys(_downloads(text)))[:LINKS + 1] or [links.unwrap(x) for x in _LINK.findall(text[:TEXT])[:1]]


def _spaced(line):
    """An address with blanks in its file name, made whole: "https://x.com/my file.zip"."""
    return re.sub(r"\s", "%20", line) if re.match(r"(?:https?|ftps?)://[^/\s]+/", line, re.I) and re.search(r"\s", line) and "://" not in line[8:] \
        and _FILE.search(line) and not any(_FILE.search(w) for w in line.split()[:-1]) \
        and not re.search(r"[.,;:!?\u3000-\u303f\uff00-\uff0f\uff1a-\uff1f]\s", line) else ""


def _bare_end(url):
    """Without the words that follow the file name directly, as in Chinese text."""
    m = _WORDS.match(url)
    return m[1] if m else url


def _downloads(text):
    """Only such links are opened without being asked: opening any copied link could trigger something,
    like using up a one-time link."""
    from . import sites
    whole = []                                  # a line that is one address may hold signs that end it in other text
    for line in text[:TEXT].splitlines():
        line = line.strip()
        whole += [line] if re.fullmatch(r"(?:https?|ftps?)://\S+", line, re.I) and "://" not in line[8:] and _FILE.search(line) else _LINK.findall(line)
    for url in whole:
        url = _bare_end(url).rstrip(".,;:!)]}")
        if links.WRAPPED.match(url) or url.lower().startswith("magnet:"):
            yield links.unwrap(url)                 # so that the user sees what it is
            continue
        full = url if url.lower().startswith(("http", "ftp:", "ftps:")) else "https://" + url
        try:
            p = urllib.parse.urlsplit(full)
            hub, known = is_hub(full), sites.known(full)
        except ValueError:
            continue
        seg = [s for s in urllib.parse.unquote(p.path).split("/") if s]
        if hub:
            if len(seg) >= 2 and seg[0] not in _HF_PAGES and \
                    (seg[0] != "datasets" or len(seg) >= 3):
                yield full
        elif known:
            yield full
        elif seg and p.hostname and not re.search(r"/(blob|tree)/", p.path):
            values = [v for _, v in urllib.parse.parse_qsl(p.query)]
            if _FILE.search(seg[-1]) or any(_FILE.search(v) for v in values) or \
                    (p.hostname.lower() == "github.com" and len(seg) > 3 and seg[2] == "archive"):
                yield full


# ---------------------------------------------------------------- devices

def _curl_path():
    system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    return system if WINDOWS and os.path.exists(system) else shutil.which("curl")


def adb_path():
    """Find Google's adb: on PATH, in the usual Android SDK folders, or the copy PinDown installed."""
    exe = "adb.exe" if WINDOWS else "adb"
    home = os.path.expanduser("~")
    roots = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
             os.path.join(os.environ.get("LOCALAPPDATA", home), "Android", "Sdk"),
             os.path.join(home, "Library", "Android", "sdk"), os.path.join(home, "Android", "Sdk"), HOME]
    for p in [shutil.which("adb"), *(os.path.join(r, "platform-tools", exe) for r in roots if r)]:
        if p and os.path.isfile(p):
            return p
    return None


def install_adb():
    """Download Google's official platform tools into the PinDown folder."""
    name = "windows" if WINDOWS else "darwin" if sys.platform == "darwin" else "linux"
    os.makedirs(HOME, exist_ok=True)
    archive = os.path.join(HOME, "platform-tools.zip")
    try:
        _, r = follow(f"https://dl.google.com/android/repository/platform-tools-latest-{name}.zip")
        with r, open(archive, "wb") as f:
            if r.status != 200:
                raise status_error(r.status, False)
            shutil.copyfileobj(r, f)
        with zipfile.ZipFile(archive) as z:
            z.extractall(HOME)
        if not WINDOWS:
            for n in ("adb", "fastboot"):
                p = os.path.join(HOME, "platform-tools", n)
                if os.path.exists(p):
                    os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
    except (OSError, zipfile.BadZipFile, http.client.HTTPException):
        raise UserError("no_connection")
    finally:
        _remove(archive)


CURL = _curl_path()
helpers = []                      # other ways to reach devices, filled by the program; see find_devices()
plugged = {}                      # phones on the cable: serial -> "phone_ready" or what is wrong
_wifi = {}                        # phone serial -> name of its Wi-Fi interface
_names = {}                       # phone serial -> what its owner calls it
_ids = {}                         # phone serial -> (id of the PinDown app on it or "", when we asked)
_owner = {}                       # device -> its helper
_room = {}                        # device -> connections it can take, if not the usual number
_known = {"pc": {"name": "", "kind": "pc", "color": 0}}      # every device seen since the start
_colors = {}                      # phone id or device -> number of its colour


def adb(*args, timeout=20):
    try:
        return subprocess.run([adb_path() or "adb", *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, creationflags=NO_WINDOW,
                              stdin=subprocess.DEVNULL).stdout
    except (subprocess.TimeoutExpired, OSError):
        return ""


def find_phones():
    """Return ([usable serial, ...], status key)."""
    global plugged
    if not adb_path():
        plugged = {}
        return [], "adb_missing"
    good, note, seen = [], "phone_none", {}
    for line in adb("devices").splitlines()[1:]:
        f = line.split()
        if len(f) < 2 or f[0].startswith("emulator-") or ":" in f[0]:
            continue
        if f[1] == "unauthorized":
            note = seen[f[0]] = "phone_unauthorized"
        elif f[1] == "device":
            ask = "command -v curl; ip route get 1.1.1.1 2>&1"
            if f[0] not in _names:
                ask += "; echo name:$(settings get global device_name); echo name:$(getprop ro.product.model)"
            out = adb("-s", f[0], "shell", ask, timeout=8)
            names = [n.strip() for n in re.findall(r"^name:(.*)$", out, re.M)]
            if names:
                _names[f[0]] = next((n[:40] for n in names if n and n != "null"), "")
            # Only Wi-Fi counts. Mobile data must never be used.
            m = re.search(r" dev (wlan\d+|swlan\d+)\b", out)
            if not m:
                note = seen[f[0]] = "phone_no_wifi"
            elif "/curl" not in out:
                note = seen[f[0]] = "phone_no_curl"
            else:
                _wifi[f[0]], seen[f[0]] = m.group(1), "phone_ready"
                good.append(f[0])
    plugged = seen
    return good, "phone_ready" if good else note


def phone_name(serial):
    return _names.get(serial, "")


def phone_id(serial):
    """What we know without asking the phone."""
    return _ids.get(serial, ("", 0))[0]


def _phone_id(serial):
    """The id of the PinDown app on a phone at the cable, or "" if that is not known."""
    id, when = _ids.get(serial, ("", 0))
    if not id and time.time() - when > 600:
        m = re.search(r'data="id:(\w+)', adb("-s", serial, "shell", "am broadcast -n app.pindown/.Pair", timeout=8))
        id = m.group(1) if m else ""
        _ids[serial] = id, time.time()
    return id


def forget_phone(serial):
    """The app was just put on this phone: ask for its id again."""
    _ids.pop(serial, None)


def _meet(device, name, kind, phone_id=""):
    """Remember a device. It keeps its colour while the program runs, also when it moves from cable to air."""
    color = _colors.get(phone_id or device) or _colors.get(device) or max(_colors.values(), default=0) + 1
    _colors[device] = color
    if phone_id:
        _colors[phone_id] = color
    _known[device] = {"name": name, "kind": kind, "color": color}


def about(device):
    """{"name", "kind", "color"} of a device that was seen."""
    return dict(_known.get(device) or {"name": "", "kind": "usb", "color": 1})


# A device that was never set up is no trouble worth telling: the sheet "Add a device" has these words.
QUIET = ("peer_away", "web_none", "ios_none", "ios_open_app", "ios_trust", "ios_inspector", "ios_page", "ios_again")


def find_devices(want=False):
    """Everybody who can help now: ([device, ...], status key). With `want`, sleeping helpers are called.

    A helper has want(), look(), info(device), fits(device, link, remote) and open(device, url, lo, hi, headers),
    which returns something that behaves like a running `curl -i`."""
    good, note = find_phones()
    cable, ids, others = list(good), {}, []
    paired = {i for h in helpers for i in getattr(h, "names", None) or ()}
    if good and paired:
        ids = {s: _phone_id(s) for s in cable}
        for s, i in ids.items():                # it keeps its colour when the app takes over
            if i and s in _colors:
                _colors.setdefault(i, _colors[s])
        # The app is better than the phone's curl: it wakes the phone and refuses hotspots. Where it is paired, it decides alone.
        good = cable = [s for s in cable if ids[s] not in paired]
        note = "phone_ready" if good else "phone_none"
    for h in list(helpers):
        try:                                # trouble with a helper must never reach the download
            # Nobody is paired, or everybody is at the cable, which is better: leave the radio alone.
            if want and set(getattr(h, "names", ("?",))) - set(ids.values()):
                h.want()
            devices, why = h.look()
            others += [(d, h, h.info(d)) for d in devices]
            if note in ("phone_none", "adb_missing") and why not in (None, "", "phone_none", *QUIET):
                note = why
        except Exception:
            continue
    if any(d.startswith("air:") for d, _, _ in others):
        ids = {s: _phone_id(s) for s in cable}
    for s in cable:
        _meet(s, _names.get(s, ""), "usb", ids.get(s, ""))
    taken = {i for i in ids.values() if i}
    for d, h, info in others:
        id = str(info.get("phone_id") or "")
        if id and id in taken:              # the same phone, already here another way
            continue
        taken.add(id)
        _owner[d], _room[d] = h, info.get("connections") or WORKERS
        _meet(d, str(info.get("name") or ""), info.get("kind") or d[:3], id)
        good.append(d)
    return good, "phone_ready" if good else note


def call_helpers():
    """Wake up the helpers early: connecting takes a while. Without a paired phone the radio stays off."""
    for h in list(helpers):
        try:
            if getattr(h, "names", True):
                h.want()
        except Exception:
            pass


together = False                    # other devices are helping: downloads that begin now use them from the start
started = "Download started"        # in the user's language, for phones without the app


def tell(device, title):
    """Show on the phone that it begins to download."""
    def run():
        try:
            if device in _owner:
                if hasattr(_owner[device], "begin"):
                    _owner[device].begin(device, title)
            elif _phone_id(device):
                adb("-s", device, "shell", "am broadcast -n app.pindown/.Pair --es begin " + shlex.quote(title), timeout=8)
            else:
                adb("-s", device, "shell", f"cmd notification post -t {shlex.quote(started)} pindown {shlex.quote(title)}", timeout=8)
        except Exception:                   # only a message
            pass
    threading.Thread(target=run, daemon=True).start()


def _fits(device, link, remote):
    """Can this device fetch this link? A web page only can where the site allows it."""
    if ftp.is_ftp(link) and device != "pc":
        return False
    if device != "pc" and getattr(remote, "netdisk", ""):
        # A netdisk wants to see the name it gave, which a page in a browser (web, iPhone at the cable) cannot send.
        if not remote.shareable(link) or device.startswith(("web:", "ios:")):
            return False
    if device not in _owner:
        return True
    try:
        return bool(_owner[device].fits(device, link, remote))
    except Exception:
        return False


def road(device):
    """For torrents: a function open(host, port) that returns a socket whose connection leaves through this device, or None
    if it cannot do that (iPhones and web pages)."""
    try:
        if device in _owner:
            return _owner[device].road(device) if hasattr(_owner[device], "road") else None
        from . import roads
        return roads.phone(device)
    except Exception:
        return None


_woken = {}


def wake(serial, asleep=False):
    """Light up the phone's screen (it stays locked). Idle phones put Wi-Fi into a deep sleep that can
    block new connections for up to a minute; once data is flowing the screen may go off again."""
    if serial not in _owner and (asleep or time.time() - _woken.get(serial, 0) > 600):
        _woken[serial] = time.time()
        adb("-s", serial, "shell", "input keyevent KEYCODE_WAKEUP", timeout=8)


def range_command(device, url, lo, hi, headers=None):
    headers = headers or {}
    args = ["-s", "-N", "-g", "-i", "-A", headers.get("User-Agent", UA), "--connect-timeout", "6",
            "--speed-limit", "2000", "--speed-time", "15", "-r", f"{lo}-{hi}"]
    if headers.get("Referer"):
        args += ["-e", headers["Referer"]]
    if device == "pc":                  # open_range adds the way it goes and, over stdin, what other programs must not see
        return [CURL, *args, url]
    # Bound to the Wi-Fi address: if Wi-Fi drops, the transfer fails instead of moving to mobile data. While Wi-Fi has no
    # internet, Android may send new connections over mobile data even so. Hence the look at the way before each of them.
    wifi = _wifi.get(device, "wlan0")
    args = ["curl", *args, "--interface", wifi, "--no-styled-output", "-o", "-", url]
    look = f"ip route get 1.1.1.1 2>/dev/null | grep -q {shlex.quote(f' dev {wifi} ')} && "
    # "| cat": without it curl thinks it is writing to a screen and refuses to send binary data.
    return [adb_path() or "adb", "-s", device, "exec-out", look + " ".join(shlex.quote(a) for a in args) + " | cat"]


# ---------------------------------------------------------------- the speed limit

class Limiter:
    """The most that may come in per second, all downloads and devices together. Everybody who has received something
    says so with `take` and waits there until it was allowed; the sender then slows down by itself. The clock is one that
    nobody sets: with the other one, everything would stand still for an hour when it is put back by an hour.
    A single download has one of its own, `above` which is the one for all."""

    def __init__(self, above=None):
        self.above = above
        self.rate = 0                   # bytes per second, 0: no limit
        self.lock, self.next, self.held = threading.Lock(), 0.0, -9.0

    def set(self, rate):
        with self.lock:
            self.rate, self.next, self.held = max(0, int(rate)), 0.0, -9.0

    def room(self, most):
        """How much to read at once: little when it is slow, so that every connection keeps moving."""
        most = self.above.room(most) if self.above else most
        return min(most, max(8192, self.rate // 32)) if self.rate else most

    def take(self, count, halt=None):
        if self.above:
            self.above.take(count, halt)
        with self.lock:
            rate, now = self.rate, time.perf_counter()
            if not rate:
                return
            self.next = due = max(self.next, now - 0.1) + count / rate
            if due > now + 0.02:
                self.held = now
        while (wait := due - time.perf_counter()) > 0 and self.rate == rate:
            if halt is None:
                time.sleep(min(wait, 0.2))
            elif halt.wait(min(wait, 0.2)):
                return

    def charge(self, count):
        """This much came in another way (torrents have a limit of their own), so the others have to wait for it."""
        with self.lock:
            if self.rate:
                self.next = max(self.next, time.perf_counter() - 0.1) + count / self.rate

    def holding(self):
        """Is it the limit that decides the speed now? Then more connections or devices would change nothing."""
        return bool(self.rate) and time.perf_counter() - self.held < 3 or bool(self.above) and self.above.holding()


limit = Limiter()


# ---------------------------------------------------------------- the download

def open_range(device, remote, link, lo, hi, patient=False):
    """Start curl for a part of a file. Its output is the reply with headers.
    `patient`: one of hundreds of connections to a netdisk. Each is then slow and none may be given up for that, and on
    Windows none gets a hidden console of its own."""
    if near.is_near(device):
        return near.open_range(device, remote, lo, hi)
    if ftp.is_ftp(link):
        if device != "pc":
            raise UserError("no_connection")
        return ftp.open_range(remote, link, lo, hi)
    if device != "pc" and getattr(remote, "netdisk", "") and not remote.shareable(link):       # it may hold a token of the account
        raise UserError("no_connection")
    extra = remote.visitor.headers(link, cookies=device == "pc" and (remote.private or getattr(remote, "mine", False))) if remote.visitor else None
    if device in _owner:
        try:
            return _owner[device].open(device, link, lo, hi, extra or {"User-Agent": UA})
        except Exception:
            raise UserError("no_connection")
    command = range_command(device, link, lo, hi, extra) if extra else range_command(device, link, lo, hi)
    way, secret = net.curl(link) if device == "pc" else ([], [])
    for name, value in (extra or {}).items():
        if value and name not in ("User-Agent", "Referer"):     # Cookie, Authorization and what a netdisk wants besides
            secret.append(f'header = "{name}: {_quoted(value)}"')
    if device == "pc" and remote.visitor and remote.visitor.knocks(link):
        way, secret = [*way, "--anyauth"], [*secret, f'user = "{_quoted(remote.visitor.knocks(link))}"']
    if way or secret:
        command = [command[0], *way, *(["-K", "-"] if secret else []), *command[1:]]
    if patient and device == "pc":
        for option, value in (("--speed-limit", "1"), ("--speed-time", "15"), ("--connect-timeout", "15")):
            if option in command:
                command[command.index(option) + 1] = value
    p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         stdin=subprocess.PIPE if secret else subprocess.DEVNULL,
                         creationflags=DETACHED if patient and device == "pc" else NO_WINDOW)
    if secret:
        try:
            p.stdin.write("\n".join([*secret, ""]).encode("utf-8"))
            p.stdin.close()
        except OSError:
            pass
    return p


class _Entry:
    """One file on disk plus the list of pieces that are finished."""

    def __init__(self, remote, folder):
        self.remote = remote
        self.target = os.path.join(folder, remote.path)
        self.part = self.target + ".part"
        self.state = self.target + ".part.json"
        self.done, self.finished = set(), False
        self.by = {}                      # device -> bytes it brought, also before a restart
        self.digest, self.asking = None, None       # a checksum the site publishes elsewhere
        self.spread = True                # may write anywhere in the file without delay
        self.doubt, self.was = False, ""  # there is progress, but from an address or version that may be another file
        self.have = {}                    # unfinished piece -> bytes already on disk from its start
        self.near, self.far, self.good = near.Spans(), False, False       # what came from a computer that has the file; none is asked any more; checked
        usual = min(max(-(-remote.size // 256 // GRAIN) * GRAIN, PIECE_MIN), PIECE_MAX)
        if remote.netdisk and remote.connections > WORKERS:         # enough pieces for all of its connections
            from .netdisk import strategy
            usual = strategy.piece(remote.size, remote.connections, usual)
        self._cut(usual)

    def _cut(self, piece):
        self.piece, self.count = piece, max(1, (self.remote.size + piece - 1) // piece)

    def bounds(self, n):
        return n * self.piece, min((n + 1) * self.piece, self.remote.size) - 1

    def prepare(self):
        """Pick the final name and load earlier progress."""
        os.makedirs(os.path.dirname(self.target), exist_ok=True)
        r = self.remote
        if os.path.exists(self.target) and not r.replace:
            if r.size >= 0 and os.path.getsize(self.target) == r.size and (r.sha256 or r.git_sha1):
                self.finished = True      # checked again at the end
                self.done = set(range(self.count))
                return
            stem, ext = os.path.splitext(self.target)
            k = 1
            while os.path.exists(f"{stem} ({k}){ext}"):
                k += 1
            self.target = f"{stem} ({k}){ext}"
            self.part, self.state = self.target + ".part", self.target + ".part.json"
        try:
            with open(self.state, encoding="utf-8") as f:
                s = json.load(f)
            if s["size"] == r.size and 16384 <= s["piece"] <= 4 * PIECE_MAX and os.path.getsize(self.part) == r.size:
                self._cut(s["piece"])
                self.doubt, self.was = s["id"] != r.identity or not r.identity, str(s["id"])
                self.done = {n for n in s["done"] if 0 <= n < self.count}
                self.by = {str(d): int(n) for d, n in s.get("by", {}).items()}
                self.near, self.far = near.Spans(s.get("near") or ()), bool(s.get("far"))
                for n, got in s["have"]:
                    lo, hi = self.bounds(n)
                    if 0 <= n < self.count and n not in self.done and 0 < got <= hi - lo + 1:
                        if got > hi - lo:           # complete, but noted a moment before it was called done
                            self.done.add(n)
                        else:
                            self.have[n] = got
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.done, self.have, self.by = set(), {}, {}
        if not r.ranges and (r.git_sha1 or r.sha256):
            return                          # a small one of many, which is fetched as a whole and made then
        if not self.done and not self.have:
            self.begin()
        else:
            self.spread = _sparse(self.part, True)

    def begin(self):
        """Nothing is there yet, or nothing that can be used."""
        self.done, self.have, self.by, self.doubt, self.near = set(), {}, {}, False, near.Spans()
        open(self.part, "wb").close()
        self.spread = _sparse(self.part, True)
        with open(self.part, "r+b") as f:
            f.truncate(max(self.remote.size, 0))

    def samples(self, count=4, size=65536):
        """[(first byte, last byte), ...] of what is there, spread over the file, to compare with what the site has now."""
        there = sorted([(self.bounds(n)[0], self.bounds(n)[1] + 1) for n in self.done] +
                       [(self.bounds(n)[0], self.bounds(n)[0] + got) for n, got in self.have.items()])
        picks = sorted({round(i * (len(there) - 1) / max(count - 1, 1)) for i in range(count)})
        return [(max(lo, end - size), end - 1) for lo, end in (there[i] for i in picks)]

    def note(self, moving=None):
        """What to remember. `moving` holds the pieces that are arriving right now, like `have`."""
        return {"size": self.remote.size, "id": self.remote.identity, "piece": self.piece, "done": sorted(self.done),
                "have": sorted({**self.have, **(moving or {})}.items()), "by": dict(self.by),
                **({"near": self.near.listed()} if self.near else {}), **({"far": True} if self.far else {})}

    def save(self, note=None):
        text = json.dumps(note or self.note())
        tmp = self.state + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, self.state)

    def bytes_done(self):
        """Bytes in finished pieces."""
        return sum(hi - lo + 1 for lo, hi in map(self.bounds, self.done)) if self.remote.size > 0 else 0


class _Job:
    """One connection's work: pieces n to last. n moves forward as pieces are finished."""

    def __init__(self, id, entry, n, last, device="pc"):
        self.id, self.entry, self.n, self.last, self.device = id, entry, n, last, device
        self.got, self.over, self.began = 0, False, time.time()
        self.leave = self.brief = False                 # it is needed elsewhere; it only takes what a player needs next: see Download.steer
        self.moved, self.file = time.time(), None       # when data last came; the open file
        self.marks = deque([(time.time(), 0)], 4)       # (time, bytes) now and then, for the recent speed

    def received(self, count):
        self.moved = time.time()
        if not self.got:                                # the wait for the first bytes says nothing about the speed
            self.marks = deque([(self.moved, 0)], 4)
        self.got += count
        if self.moved - self.marks[-1][0] > 0.5:
            self.marks.append((self.moved, self.got))

    def seconds_for(self, size):
        """How long this connection needs for that many more bytes, going by the last few seconds."""
        when, got = self.marks[0]
        return size * max(time.time() - when, 0.5) / max(self.got - got, 1)


class Advisor:
    """Decides once whether other devices are worth calling: when the computer alone would still need long.
    Whoever was called stays until the download is finished; nobody is sent home and called back again."""

    LONG = 60                       # seconds the rest may take before help is called
    START, ALONE = 1.5, 5           # seconds until connections run, then of measuring the computer
    LATER = 20                      # after the first decision only a speed that stays low for so long counts

    def __init__(self):
        self.samples = deque()          # (time, bytes of everybody)
        self.word = "alone"             # what to say while nobody helps
        self.helping = self.decided = False
        self.since = None               # what was before does not count for the measurement

    def update(self, now, got, left, settled=True):
        """`got`: device -> bytes received; `left`: bytes missing; `settled`: the computer has found its number of
        connections. Returns "alone", "soon" (help will probably be called) or "help"."""
        if self.helping:
            return "help"
        self.samples.append((now, sum(got.values())))
        while now - self.samples[0][0] > self.LATER + 10:
            self.samples.popleft()
        if self.since is None:
            self.since = now + self.START
        speed = self._speed(self.LATER if self.decided else self.ALONE)
        if speed is not None:
            long = left > speed * self.LONG
            if long and settled:
                self.helping = True
                return "help"
            self.word, self.decided = "soon" if long else "alone", self.decided or settled
        return self.word

    def rest(self):
        """The speed limit holds the computer back, so its speed says nothing. Measure anew afterwards."""
        self.samples.clear()
        self.since = None
        return "help" if self.helping else "alone"

    def _speed(self, span):
        """Bytes per second over the last `span` seconds, or None if it is too early to say."""
        now, last = self.samples[-1]
        first = next((s for s in reversed(self.samples) if now - s[0] >= span), None)
        return (last - first[1]) / (now - first[0]) if first and first[0] >= self.since else None


# What only the user can put right, at a netdisk (see netdisk/base.py)
_ASK_THE_USER = ("pan_login", "pan_code", "pan_gone", "pan_verify", "pan_space", "pan_member")


class Download:
    """Runs in its own threads. Read `snapshot()` for progress; call `stop()` to pause.
    `mode` says when other devices help: "auto", "always" or "off". It may be changed at any time."""

    def __init__(self, files, folder, mode="always"):
        self.mode, self.advisor, self.plan = mode, Advisor(), "alone"
        self.cap = Limiter(limit)           # what this download alone may take per second
        self.entries = [_Entry(f, folder) for f in files]
        self.ftp = any(ftp.is_ftp(f.page_url) for f in files)      # only the computer can fetch those
        self.total = sum(max(f.size, 0) for f in files)
        self.lock = threading.RLock()
        self.saving, self.noted = threading.Lock(), {}      # entry -> what was written last
        self.halt = threading.Event()       # user paused, or fatal error
        self.arrived = threading.Event()    # nothing is left to fetch
        self.free = {}                      # entry -> pieces nobody works on
        self.active = {}                    # (entry, piece) -> {job id: bytes on disk from the piece start}
        self.jobs = {}                      # job id -> _Job
        self.procs = {}                     # job id -> process
        self.bytes = {"pc": 0}              # bytes received per device, this session
        self.useful = {"pc": 0}             # bytes that ended up in the file, per device
        self.phones = []                    # the other devices that help now
        self.phone_note = "searching" if mode == "always" else "standby"
        self.looking = mode == "always"     # is this download looking for devices?
        self.settled = False                # the number of connections of the computer is found
        self.fixed = 0                      # connections the user has set, 0: none
        self.most = 0                       # connections per device that the site puts up with, 0: any number
        self.starting = 0                   # connections that begin together and share the work out evenly
        self.strategy = None                # for a netdisk, see netdisk/strategy.py
        self.busy = set()                   # the computer's jobs that a netdisk counts
        self.nothing, self.memo = 0.0, {}   # when a netdisk's connection last found no work; sums kept for a moment
        self.pace = {}                      # device -> bytes per second of one connection, when it ended last
        self.delay = {}                     # device -> seconds until a new connection brings something
        self.moved = 0.0                    # when any connection last brought something
        self.idle_since = None              # since when somebody finds nothing to do
        self.unfit = set()                  # (device, entry): it can't fetch that file
        self.refused = False
        self.turned_away = {}               # phone -> how often the site said no
        self.sleepy = set()                 # phones whose connections just failed
        self.stage, self.error = "downloading", None
        self.fail_since, self.last_fail, self.failed = None, None, 0.0
        self.offline, self.awake = None, True       # since when the network is gone; is the computer kept from sleeping?
        self.aims, self.ready, self.steered = [], False, 0.0         # what is played, see play.py; is it known what is on the disk?
        self.relinked = False               # the user gave a new address: it has to lead to the same file
        self.base, self.next_id = 0, 0
        self.started = time.time()
        self.checked = 0
        self.near, self.anew = near.Finder(self), False         # computers that have the file; the check has found something to fetch once more
        self.checksum, self.match, self.hashed = "", None, None      # the user's value and whether it holds; see checksum.py
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.halt.set()
        with self.lock:
            procs = list(self.procs.values())
        for p in procs:
            _kill(p)

    def snapshot(self):
        with self.lock:
            now = self.base + sum(max(a.values(), default=0) for a in self.active.values())
            now += sum(got for e in self.entries for n, got in e.have.items() if (e, n) not in self.active)
            by = {}
            for e in self.entries:
                for d, n in e.by.items():
                    by[d] = by.get(d, 0) + n
            return {"stage": self.stage, "error": self.error, "total": self.total, "done": now,
                    "bytes": dict(self.bytes), "useful": dict(self.useful), "by": by, "phones": list(self.phones),
                    "looking": self.looking, "note": self.phone_note, "checked": self.checked, "last_fail": self.last_fail, "hashed": self.hashed}

    # ---- main thread

    def _run(self):
        _keep_awake(True)
        guard = None
        try:
            first = self.entries[0]
            os.makedirs(os.path.dirname(first.target), exist_ok=True)
            guard = _lock(first.part + ".lock")
            for e in self.entries:
                e.prepare()
                self.base += e.bytes_done()     # so that the progress is seen while some of it is compared
                if e.doubt and not self._same(e):
                    if self.halt.is_set():
                        self.stage = "paused"
                        return
                    if self.relinked:
                        raise UserError("other_file")
                    e.begin()
            self.base = sum(e.bytes_done() for e in self.entries)
            self.ready = True
            for e in self.entries:
                if not e.finished and not e.remote.sha256 and _GITHUB_FILE.match(e.remote.page_url):
                    e.asking = threading.Thread(target=self._ask_digest, args=(e,), daemon=True)
                    e.asking.start()
            folder = os.path.dirname(self.entries[0].target)
            need = self.total - self.base - sum(sum(e.have.values()) for e in self.entries)
            if shutil.disk_usage(folder).free < need + 200 * 1024 * 1024:
                raise UserError("disk_full", size=f"{need / 1e9:.1f} GB")
            whole = [e for e in self.entries if not e.remote.ranges and len(e.done) < e.count]
            small = deque(e for e in whole if e.remote.git_sha1 or e.remote.sha256)
            helpers = [threading.Thread(target=self._small, args=(small,), daemon=True) for _ in range(min(SMALL, len(small)))]
            for t in helpers:                   # next to the large files: they mostly wait for answers
                t.start()
            for e in whole:
                if not (e.remote.git_sha1 or e.remote.sha256) and not self.halt.is_set():
                    self._whole(e)
            self.anew = True
            while self.anew:                    # once more if what another computer had was not the same file
                self._pull()
                for t in helpers:
                    while t.is_alive():
                        t.join(5)
                        doze(self)
                if self.error:
                    self._save_all()
                    raise self.error
                if self.halt.is_set():
                    self._save_all()
                    self.stage = "paused"
                    return
                self.anew = False
                self._verify()
            self.stage = "paused" if self.halt.is_set() else "finished"
        except UserError as e:
            self.error, self.stage = e, "error"
        except OSError as e:
            self.error, self.stage = UserError("file_error", detail=e.strerror or str(e)), "error"
        except Exception as e:  # never leave the window waiting for a dead thread
            self.error, self.stage = UserError("unexpected", detail=f"{type(e).__name__}: {e}"), "error"
        finally:
            self.halt.set()
            self._kill_all()
            if guard:
                guard.close()
                try:
                    _remove(guard.name)
                except OSError:
                    pass
            _keep_awake(False)

    def _pull(self):
        """Fetch all pieces that are missing, with everybody who can help."""
        self.free = {e: {n for n in range(e.count) if n not in e.done} for e in self.entries
                     if e.remote.ranges and e.remote.size > 0}
        if not any(self.free.values()):
            return
        self.stage = "downloading"
        self.arrived.clear()
        first = next(e for e, free in self.free.items() if free).remote
        if first.netdisk:
            try:
                self._unless_halted(first.prime)
            except Exception:               # the connections run into it as well, and deal with it
                pass
            if self.halt.is_set():
                return
        self.most = min((e.remote.connections for e in self.entries if e.remote.connections), default=0)
        self.fixed = min((n for e in self.entries if (n := connections(e.remote.page_url))), default=0)
        self.fixed = min(self.fixed, self.most or self.fixed)
        count = min(self.fixed or 99, ftp.CONNECTIONS) if self.ftp else self.fixed or min(WORKERS, self.most or WORKERS)
        if first.netdisk and not self.ftp and (self.fixed or self.most):        # its own number, as GeZi does it
            from .netdisk import strategy
            wanted = self.fixed or self.most
            if not self.strategy:
                full = strategy.useful(strategy.room(wanted), [(e.remote.size, e.remote.size - e.bytes_done())
                                       for e, free in self.free.items() if free], min(WORKERS, wanted))
                self.strategy = strategy.Strategy(full, time.monotonic())
            count = self.strategy.full
        self.starting = count
        threads = [self._spawn("pc", index=i) for i in range(count)]
        grower = threading.Thread(target=self._tend) if self.strategy else threading.Thread(target=self._grow, args=(threads,))
        grower.daemon = True
        grower.start()
        watcher = threading.Thread(target=self._watch, daemon=True)
        watcher.start()
        keeper = threading.Thread(target=self._keep, daemon=True)
        keeper.start()
        for t in threads:                       # the list may still grow while this runs
            while t.is_alive():
                t.join(5)
                doze(self)
        self.arrived.set()
        self.stage = "stopping" if self.halt.is_set() else self.stage
        self._kill_all()
        watcher.join()
        grower.join()
        keeper.join()

    def _unless_halted(self, work):
        """work(), which a pause does not wait for: a netdisk may take minutes for a link."""
        found = []

        def run():
            try:
                found.append((work(), None))
            except Exception as e:
                found.append((None, e))
        t = threading.Thread(target=run, daemon=True)
        t.start()
        while t.is_alive() and not self.halt.is_set():
            t.join(0.1)
        if not found:
            raise UserError("no_connection")
        if found[0][1]:
            raise found[0][1]
        return found[0][0]

    def _same(self, entry):
        """Does the site still have what we have? Compares some of it. Another address, or a mark that a site gives anew
        for every server it has, is no reason to throw everything away."""
        if not entry.remote.ranges or entry.remote.sha256 and re.fullmatch(r"[0-9a-f]{64}", entry.was):       # two checksums
            return False
        for lo, hi in entry.samples():
            with open(entry.part, "rb") as f:
                f.seek(lo)
                mine = f.read(hi - lo + 1)
            try:
                theirs = self._patiently(lambda: self._sample(entry.remote, lo, hi), entry.remote.page_url)
            except UserError:
                if self.halt.is_set():
                    return False
                raise
            if mine != theirs:
                return False
        entry.doubt = False
        return True

    @staticmethod
    def _sample(remote, lo, hi):
        p = open_range("pc", remote, remote.link(), lo, hi)
        try:
            code, headers = _read_head(p.stdout)
            data = p.stdout.read(hi - lo + 1) if code == 206 else b""
        finally:
            _end(p)
        if code != 206:
            raise UserError("changed") if code == 200 else status_error(code, False) if code else UserError("no_connection")
        if headers.get("content-range") != f"bytes {lo}-{hi}/{remote.size}":
            raise UserError("changed")
        if len(data) != hi - lo + 1:
            raise UserError("no_connection")
        return data

    # ---- the network is gone

    def _patiently(self, work, link):
        """Do something that needs the network, and wait while that is away."""
        try:
            return net.patiently(work, link, self.halt.is_set, self._gone, SITE_PATIENCE)
        finally:
            self._gone(None)

    def _gone(self, why):
        with self.lock:
            self.last_fail = why
            self.offline = (self.offline or time.time()) if why and why.key in net.WAIT else None
            if self.offline:
                self.fail_since = None

    def _wait_for_network(self, why, over=None):
        """Not an error, however long it takes. Another device may go on meanwhile. `over`: when nobody waits any more."""
        self._gone(why)
        if net.wait(over or (lambda: self.halt.is_set() or self._finished_all()), 3, self._gone):
            with self.lock:
                if self.offline:
                    self._gone(None)

    def _save_all(self):
        """Nobody has to wait for the disk meanwhile: with a virus scanner this can take half a second."""
        with self.saving:
            notes = []
            with self.lock:
                for e in self.entries:
                    if not e.finished and not e.doubt and e.remote.ranges and (e.done or e.have or e.by):
                        moving = {n: max(a.values()) for (x, n), a in self.active.items() if x is e and any(a.values())}
                        notes.append((e, e.note({n: max(got, e.have.get(n, 0)) for n, got in moving.items()})))
            for e, note in notes:
                if note != self.noted.get(e):
                    e.save(note)
                    self.noted[e] = note

    def _keep(self):
        """Notes what has arrived every few seconds, for the case of a crash."""
        while not self.halt.is_set() and not self.arrived.wait(SAVE_EVERY):
            try:
                self._save_all()
            except OSError:                 # perhaps a virus scanner is looking at the file; next time
                pass

    def _ask_digest(self, entry):
        entry.digest = github_digest(entry.remote.page_url, entry.remote.size)

    def _grow(self, threads):
        """Some sites limit every single connection. Add more while that makes the computer clearly faster. Those that
        bring nothing leave when their work is done, and shortly before the end it is not tried any more."""
        def rate():
            before = self.bytes["pc"]
            over = self.arrived.wait(GROW_WAIT) or self.halt.is_set() or self._finished_all()
            return 0 if over else (self.bytes["pc"] - before) / GROW_WAIT
        if self.ftp or self.fixed:          # more connections are more likely refused than faster, or not wanted
            self.settled = True
            return
        self.arrived.wait(1.5)
        while self.cap.holding() and not self.halt.is_set() and not self.arrived.wait(1):
            pass
        speed = rate()
        most = min(WORKERS_MAX, self.most or WORKERS_MAX)
        while speed and not self.refused and not self.cap.holding() and len(threads) < most:
            s = self.snapshot()
            if s["total"] - s["done"] < sum(s["bytes"].values()) / max(self.bytes["pc"], 1) * speed * (ENDING + 2 * self.delay.get("pc", 0)):
                break
            enough = threading.Event()
            threads.extend(self._spawn("pc", enough) for _ in range(min(WORKERS, most - len(threads))))
            self.arrived.wait(1.5)
            now = rate()
            if now < speed * 1.2:
                enough.set()
                break
            speed = now
        self.settled = True

    def _spawn(self, device, extra=None, index=0):
        t = threading.Thread(target=self._worker, args=(device, extra, index), daemon=True)
        t.start()
        return t

    def _tend(self):
        """In place of `_grow` for a netdisk: let the connections begin step by step, halve and restore their number, and
        replace those that are far slower than the others."""
        s, began = self.strategy, time.monotonic()
        with self.lock:
            if sum(map(len, self.free.values())) <= s.SMALL:
                s.gate = s.full
        while not self.halt.is_set() and not self.arrived.wait(0.05):
            now, slow = time.monotonic(), []
            with self.lock:
                s.open(now)
                self.settled = s.gate >= s.full and now - began > 3
                if self.cap.holding():          # the speed says nothing, and neither does a slow connection
                    s.ticked = None
                    continue
                s.tick(now, self.bytes["pc"], len(self.busy))
                if now - s.looked >= 2:
                    old = [j for i in self.procs if (j := self.jobs[i]).device == "pc" and j.got and time.time() - j.began > 4]
                    slow = [self.procs[i] for i in s.slow(now, [(j.id, 1 / j.seconds_for(1), (j.last - j.n) * j.entry.piece
                                                                  + self._rest(j), (j.entry, j.last)) for j in old])]
            for p in slow:
                _kill(p)

    def _allowed(self):
        """How many connections of the computer a netdisk download may have at this moment."""
        most = self.strategy.cap
        rates = [r for r in (self.cap.rate, limit.rate) if r]
        if rates:                               # hundreds of connections would each get next to nothing
            most = min(most, max(WORKERS, min(rates) // self.strategy.PER_LIMITED))
        return min(most, WORKERS_MAX) if self.aims else most        # a player wants short stretches, one after the other

    def _receiving(self):
        """Connections of the computer that bring something: so many the site does serve."""
        return sum(1 for i in self.procs if (j := self.jobs[i]).got and j.device == "pc")

    def _memo(self, key, work):
        """With hundreds of connections, adding up for each of them every time would keep the computer busy for nothing."""
        if not self.strategy or len(self.busy) <= self.strategy.MANY:
            return work()
        kept = self.memo.get(key)
        if not kept or time.monotonic() - kept[0] > 0.1:
            kept = self.memo[key] = time.monotonic(), work()
        return kept[1]

    def _kill_all(self):
        with self.lock:
            procs = list(self.procs.values())
        for p in procs:
            _kill(p)

    def _finished_all(self):
        with self.lock:
            return not any(self.free.values()) and not self.active

    def _watch(self):
        """Decides if other devices are needed, and lets everybody help who is there."""
        global together
        crew, woken = {}, {}
        asked, looked, forgave = 0.0, 0.0, time.time()
        lonely = None                       # since when we call and nobody comes
        while not self.halt.is_set() and not self._finished_all():
            now = time.time()
            private = any(e.remote.private for e in self.entries)       # a netdisk says so only with its first link
            if self.mode == "auto" and not private and not self.ftp and now - asked >= min(1, Advisor.ALONE / 5):
                asked, s = now, self.snapshot()
                self.advisor.helping = self.advisor.helping or together
                self.plan = self.advisor.rest() if self.cap.holding() or self.offline else \
                    self.advisor.update(now, s["bytes"], s["total"] - s["done"], self.settled)
            plan = "ftp_alone" if self.ftp else "needs_login" if private else "help" if self.mode == "always" else \
                self.plan if self.mode == "auto" else "alone"
            if plan != "help":
                self._only(set(), plan if plan in ("needs_login", "ftp_alone") else "standby", False)
                if plan == "soon" and now - looked > 4:         # connecting takes a while, so begin early
                    looked = now
                    call_helpers()
                lonely = None
            elif now - looked > 4 or not self.looking:
                looked = now
                # Calling a phone keeps the radio busy, so rest a while when nobody answers for a minute.
                good, note = find_devices(want=lonely is None or (now - lonely) % 240 < 60)
                lonely = None if good else lonely or now
                good = [d for d in good if not self.near.covers(d)]
                usable = [s for s in good if not self._useless(s)]
                if now - forgave > 60:          # a site or a page may think differently after a while
                    forgave = now
                    self.unfit.clear()
                self._only(usable, note if usable or not good else "no_ranges", True)
                if usable:                      # from now on they stay
                    self.advisor.helping = together = True
                with self.lock:
                    sleepy, self.sleepy = self.sleepy, set()
                for s in usable:
                    if s not in woken:
                        tell(s, self._title())
                    # While the network is gone, its screen would light up all night for nothing.
                    if s not in woken or (s in sleepy and time.time() - woken[s] > 60 and not self.offline):
                        wake(s, s in woken)
                        woken[s] = time.time()
                    crew[s] = [t for t in crew.get(s, []) if t.is_alive()]
                    while len(crew[s]) < min(_room.get(s, WORKERS), self.fixed or 99, self.most or 99) and not self._finished_all() and not self.halt.is_set():
                        crew[s].append(self._spawn(s))
            self.near.step(crew)
            self._drop_stuck()
            self.arrived.wait(0.2)          # notice the end at once
        # A device that hangs must not hold up the end: wait a moment, then take the file away from it.
        self._kill_all()
        end = time.time() + 5
        for ts in crew.values():
            for t in ts:
                t.join(max(0, end - time.time()))
        with self.lock:
            files = [j.file for j in self.jobs.values() if j.file and j.device != "pc"]
        for f in files:
            f.close()

    nameless = False                        # from a private window of the browser: the devices that help are not told its name

    def _title(self):
        if self.nameless:
            return "PinDown"
        names = [os.path.basename(e.remote.path) for e in self.entries]
        return names[0] + (f" (+{len(names) - 1})" if len(names) > 1 else "")

    def _useless(self, device):
        """The site refuses this device, or it can't fetch any of the files that are left."""
        with self.lock:
            left = [e for e, free in self.free.items() if free]
            return self.turned_away.get(device, 0) >= 12 and not self.bytes.get(device) \
                or bool(left) and all((device, e) in self.unfit for e in left)

    def _only(self, stay, note, looking):
        """From now on only these other devices work on this download."""
        with self.lock:
            stay = {*stay, *filter(near.is_near, self.phones)}          # `near` decides about those itself
            self.phones, self.phone_note, self.looking = list(stay), note, looking
            gone = [p for p in self.procs.values() if p.device != "pc" and p.device not in stay]
        for p in gone:
            _kill(p)

    def _drop_stuck(self):
        """curl gives up by itself when nothing comes any more; a helper may not notice."""
        with self.lock:
            stuck = [p for i, p in self.procs.items() if p.device in _owner and time.time() - self.jobs[i].moved > STUCK]
        for p in stuck:
            _kill(p)

    # ---- one worker

    # A connection is expensive to open and slow at first, so each one keeps going from piece to piece
    # until it reaches work that is done or taken. Then it closes and takes over half of the largest gap.

    def _gaps(self, device):
        """Runs of free pieces: (entry, first, last). A run ends where the connection that is heading there will stop."""
        stops = {(j.entry, j.last) for a in self.active.values() for i in a if (j := self.jobs[i])}
        files = self.free.items()
        if self.strategy and len(self.free) > self.strategy.FILES:      # a few files of a folder at a time
            few = dict.fromkeys(e for e, _ in self.active)
            for e, free in files:
                if len(few) >= self.strategy.FILES:
                    break
                if free and (device, e) not in self.unfit:
                    few[e] = None
            files = [(e, self.free[e]) for e in few]
        for e, free in files:
            if (device, e) in self.unfit:
                continue
            run = None
            for n in sorted(free):
                # A piece with a saved beginning starts a new run: its bytes must not be fetched again.
                if run and n == run[1] + 1 and n not in e.have and (e, run[1]) not in stops:
                    run[1] = n
                else:
                    if run:
                        yield e, run[0], run[1]
                    run = [n, n]
            if run:
                yield e, run[0], run[1]

    def _take(self, device, first=False):
        """The next stretch of work, or a slow piece someone else is still working on, or None.
        `first`: this connection is one of several that begin at the same time."""
        with self.lock:
            s = self.strategy if device == "pc" else None
            if s and (len(self.busy) >= self._allowed() or time.monotonic() - self.nothing < 0.1):
                return None
            share, self.starting = (self.starting, self.starting - 1) if first and self.starting else (1, self.starting)
            ahead = self._ahead(device) if self.aims else None
            found = ahead or self._gap(device, share)
            if not found and not self.cap.holding():       # doing something twice would waste what is allowed
                self.idle_since = self.idle_since or time.time()
                last = {k: self.jobs[next(iter(a))] for k, a in self.active.items() if len(a) == 1 and (device, k[0]) not in self.unfit}
                last = {k: j for k, j in last.items() if self._slow(device, j, self._rest(j))}
                if last:
                    e, n = max(last, key=lambda k: self._seconds(last[k], self._rest(last[k])))
                    if e.spread and self._refine(e, self._rest(last[e, n]) // 8):
                        found = self._gap(device)       # take over a part of what is left
                    else:                               # too little to share: both fetch it, and the faster one wins
                        found = e, n, n
            if not found:
                if s:
                    self.nothing = time.monotonic()
                return None
            self.idle_since = None
            e, n, last = found
            self.free[e].discard(n)
            # Start where the bytes already on disk end, also when helping with someone's slow piece.
            start = max([e.have.get(n, 0), *self.active.get((e, n), {}).values()])
            self.next_id += 1
            self.active.setdefault((e, n), {})[self.next_id] = start
            job = self.jobs[self.next_id] = _Job(self.next_id, e, n, last, device)
            job.brief = bool(ahead)
            if s:
                self.busy.add(job.id)
            return job

    def _gap(self, device, share=1):
        """The stretch that would otherwise be fetched last, or None. With `share`, only that part of everything free."""
        best, most, open_ = None, (0, 0), 0
        for e, a, b in self._gaps(device):
            coming = [self.jobs[i] for i in self.active.get((e, a - 1), ()) if self.jobs[i].last >= a]
            size = (b - a + 1) * e.piece
            if not coming or a in e.have:                    # nobody is heading here
                open_ += size
                if (1, size) > most:
                    best, most = (e, a, b), (1, size)
                continue
            job, whole = coming[0], self._rest(coming[0]) + size
            needs = self._seconds(job, whole)
            if (0, needs) <= most or not self._slow(device, job, whole):
                continue
            first = a
            if e.spread:                                     # both should be done at the same time
                keep = whole / needs * self._together(device, whole, needs) - self._rest(job)
                first = min(b, a + max(0, round(keep / e.piece)))
            best, most = (e, first, b), (0, needs)
        if best and most[0] and best[0].spread and share > 1:       # so that nobody has to be cut short later
            e, a, b = best
            best = e, a, min(b, a + max(1, -(-open_ // share // e.piece)) - 1)
        return best

    # ---- a file that is played meanwhile: what the player needs next goes first

    def there(self, file, at):
        """How many bytes of this file lie on the disk from `at` on, without a gap."""
        with self.lock:
            e = self.entries[file]
            if e.finished or self.stage in ("checking", "finished") and not self.error:
                return e.remote.size - at
            if not self.ready:
                return 0
            if not e.remote.ranges:                         # it comes from its beginning to its end
                try:
                    return min(e.by.get("pc", 0), os.path.getsize(e.part)) - at
                except OSError:
                    return 0
            n, end = at // e.piece, at
            while n < e.count and end - at < 16 * SOON:
                lo, hi = e.bounds(n)
                if n not in e.done:
                    end = max(end, lo + max([e.have.get(n, 0), *self.active.get((e, n), {}).values()]))
                    break
                n, end = n + 1, hi + 1
            return end - at

    def read(self, file, at, count):
        e = self.entries[file]
        return peep(e.target if e.finished else e.part, at, count)

    def steer(self):
        """Connections that work far from where a player reads come over; what they have brought is kept."""
        with self.lock:
            now = time.time()
            if now - self.steered < 1:
                return
            self.steered = now
            jobs = [self.jobs[i] for a in self.active.values() for i in a]
            speed = sum(1 / j.seconds_for(1) for j in jobs if j.got)
            for aim in self.aims:
                e, places = self.entries[aim.file], aim.now()
                if not places or e not in self.free:
                    continue
                if e.piece > SOON and e.spread:
                    self._refine(e, SOON)
                for j in jobs:                              # what one has begun before is not meant to be kept from the others
                    if j.entry is e and not j.brief:
                        far = min((d for at in places if (d := j.n * e.piece - at) > 0), default=0)
                        j.brief, j.last = True, min(j.last, j.n + self._stretch(j.device, far, speed) // e.piece)
                kept, open_ = self._reserved(e, jobs, places, speed), []
                for at in places:                           # what nobody is heading for, the next first
                    free = (n for n in range(at // e.piece, e.count) if n in self.free[e] and (n not in kept or n == at // e.piece))
                    open_ += [n * e.piece - at for n in itertools.islice(free, len(jobs))]
                away = lambda j: min((d for at in places if (d := j.n * e.piece - at) > -e.piece), default=1 << 60) if j.entry is e else 1 << 60
                far = sorted((j for j in jobs if not j.leave), key=lambda j: (-away(j), j.device != "pc"))
                for j, d in zip(far, sorted(open_)):
                    if away(j) > d + max(4 * SOON, speed * 4):
                        j.leave = True

    def _reserved(self, e, jobs, places, speed):
        """The pieces that somebody will reach by himself before a player could need them."""
        out = set()
        for j in jobs:
            if j.entry is e and j.brief and not j.leave:
                pace, rest = self._pace(j.device), self._rest(j)
                for n in range(j.n + 1, j.last + 1):
                    ahead = min((d for at in places if (d := n * e.piece - at) > 0), default=1 << 60)
                    if pace and speed and (rest + (n - j.n) * e.piece) / pace > 1 + ahead / speed:
                        break
                    out.add(n)
        return out

    def _stretch(self, device, far, speed):
        """How much one connection takes at a time, so many bytes ahead of the player: little where it reads next, so that many
        bring it together, but enough to be worth a new connection."""
        seconds = max(1, 3 * self.delay.get(device, 0)) + (far / speed / 4 if speed else 0)
        return int(self._pace(device) * min(seconds, 30)) or SOON

    def _ahead(self, device):
        """The stretch that a player needs next, or None if everything from there on is taken. Each one is short, so that the file
        grows without gaps, but long enough for the connection to pay off; the farther ahead of the player, the longer."""
        jobs, best = None, None
        for aim in self.aims:
            e, places = self.entries[aim.file], aim.now()
            if e not in self.free or not places or (device, e) in self.unfit:
                continue
            if jobs is None:
                jobs = [self.jobs[i] for a in self.active.values() for i in a]
                speed = sum(1 / j.seconds_for(1) for j in jobs if j.got)
            kept = self._reserved(e, jobs, places, speed)
            for at in places:
                n = at // e.piece
                slow = [self.jobs[i] for i in self.active.get((e, n), ())]
                if len(slow) == 1 and not self.cap.holding():
                    rest = self._rest(slow[0])
                    needs = self._seconds(slow[0], rest)
                    if needs > 3 and (slow[0].device != device or needs > rest * 1e6) and self._together(device, rest, needs) < needs / 2:
                        return e, n, n                      # everybody waits for this one: the faster of the two wins
                while n < e.count and (n not in self.free[e] or n in kept and n > at // e.piece):
                    n += 1
                if n < e.count and (not best or n * e.piece - at < best[0]):
                    best = n * e.piece - at, e, n, kept
        if not best:
            return None
        far, e, n, kept = best
        last, most = n, max(1, round(self._stretch(device, far, speed) / e.piece))
        while last + 1 < n + most and last + 1 in self.free[e] and last + 1 not in e.have and last + 1 not in kept:
            last += 1
        return e, n, last

    def _pace(self, device):
        """Bytes per second of one connection of this device, as far as known, else 0."""
        now = self._memo(device, lambda: sorted(1 / j.seconds_for(1) for a in self.active.values() for i in a
                                                if (j := self.jobs[i]).device == device and j.got))
        return now[len(now) // 2] if now else self.pace.get(device, 0)

    def _seconds(self, job, size):
        """How long this connection will need for that many bytes."""
        now, delay = time.time(), self.delay.get(job.device, 1)
        if job.got:
            # It has stopped, and that is not because nobody gets anything at the moment.
            if now - job.moved > (3 if now - self.moved < 1 else 6):
                return size * 1e9
            return job.seconds_for(size)
        waited = now - job.moved                            # not begun yet: taken for as fast as the others
        if waited > max(3, 2 * delay):
            return size * 1e9
        pace = self._pace(job.device) or max(map(self._pace, self.delay), default=0)
        return max(delay - waited, 0) + size / pace if pace else 0

    def _together(self, device, size, needs):
        """Seconds if a new connection of this device shares the work with the one that needs so long for it alone."""
        old = size / needs
        new = self._pace(device) or max(old, 1e5)
        return (size + self.delay.get(device, 0) * new) / (old + new)

    def _slow(self, device, job, size):
        """Is it worth taking work off this connection? A new one takes a while until it brings anything. And where the whole
        line is limited, the last ones get faster when the others are done, so that helping would only cost: in the last
        seconds this is watched for a moment first."""
        needs, delay = self._seconds(job, size), self.delay.get(device, 0)
        if not needs or needs - self._together(device, size, needs) < max(GAIN, delay / 2):
            return False
        if needs > size * 1e6 or self.idle_since and time.time() - self.idle_since > max(1, delay / 2):
            return True                                     # one that has stopped gets no faster
        def sums():
            jobs = [self.jobs[i] for a in self.active.values() for i in a]
            return (sum(1 / j.seconds_for(1) for j in jobs if j.got),
                    sum(map(self._rest, jobs)) + sum(len(f) * e.piece for e, f in self.free.items()))
        speed, left = self._memo("sums", sums)
        if speed and left / speed > ENDING + 2 * delay:
            return True
        self.idle_since = self.idle_since or time.time()
        return False

    def _refine(self, e, size):
        """Cut the pieces of a file into smaller ones, at most `size` long, so that the last of them can be shared out
        instead of being fetched twice. Returns False if they are as small as they should be."""
        least = max(GRAIN, e.remote.size // PIECES)
        k = next((k for k in range(e.piece // least, 1, -1) if e.piece % k == 0 and e.piece // k >= max(size, least)), 0)
        k = next((n for n in range(2, e.piece // least + 1) if e.piece % n == 0 and e.piece // n <= size), k)
        if not k:
            return False
        parts = lambda n: range(n * k, min((n + 1) * k, e.count))
        done, have, free, was = e.done, e.have, self.free[e], {n: a for (x, n), a in self.active.items() if x is e}
        e._cut(e.piece // k)
        e.done, e.have = {m for n in done for m in parts(n)}, {}
        self.free[e] = {m for n in free for m in parts(n)}
        for n in was:
            del self.active[(e, n)]
        for n in {*have, *was}:
            tries = was.get(n, {})
            got = max([have.get(n, 0), *tries.values()])                # so much is on disk from the start of the old piece
            full, more = divmod(got, e.piece)
            for m in parts(n)[:full]:
                lo, hi = e.bounds(m)
                e.done.add(m)
                self.base += hi - lo + 1
            self.free[e] -= set(parts(n)[:full])
            if n in was:
                self.free[e] |= set(parts(n)[full:])
            if more and max(tries.values(), default=0) < got:
                e.have[n * k + full] = more
            for i, reached in tries.items():
                job = self.jobs[i]
                job.n, job.last = n * k + reached // e.piece, min(job.last * k + k, e.count) - 1
                if job.n not in e.done:
                    self.active.setdefault((e, job.n), {})[i] = reached % e.piece
                    self.free[e].discard(job.n)
        return True

    def _rest(self, job):
        """Bytes still missing in the piece this connection is working on."""
        lo, hi = job.entry.bounds(job.n)
        return hi - lo + 1 - self.active.get((job.entry, job.n), {}).get(job.id, 0)

    def _complete(self, job):
        """A piece is on disk. Returns True if this connection may go on with the next one."""
        e, n = job.entry, job.n                     # the caller holds the lock
        tries = self.active.get((e, n), {})
        tries.pop(job.id, None)
        if n not in e.done:
            lo, hi = e.bounds(n)
            e.done.add(n)
            e.have.pop(n, None)
            self.base += hi - lo + 1
            for i in tries:
                if i in self.procs:
                    _kill(self.procs[i])
            self.active.pop((e, n), None)
        elif not tries:
            self.active.pop((e, n), None)
        if n + 1 > job.last or n + 1 not in self.free[e] or n + 1 in e.have or self.halt.is_set():
            job.over = True
            return False
        job.n = n + 1
        self.free[e].discard(job.n)
        self.active[(e, job.n)] = {job.id: 0}
        return True

    def _advance(self, job, count):
        """So many more bytes of this connection are in the file. Returns True if it may go on."""
        e, device = job.entry, job.device
        with self.lock:
            job.received(count)
            self.moved = job.moved
            if device == "pc" or not self.offline:          # what comes in means the site has not failed
                self.fail_since, self.last_fail, self.offline = None, None, None
            self.bytes[device] = self.bytes.get(device, 0) + count
            while count:                    # the pieces may have been cut smaller in the meantime
                tries = self.active.get((e, job.n))
                if job.n in e.done or not tries or job.id not in tries:
                    return False            # another device was faster
                lo, hi = e.bounds(job.n)
                step = min(count, hi - lo + 1 - tries[job.id])
                new = max(0, min(tries[job.id] + step - max(tries.values()), step))
                tries[job.id] += step
                count -= step
                self.useful[device] = self.useful.get(device, 0) + new
                e.by[device] = e.by.get(device, 0) + new
                if tries[job.id] == hi - lo + 1 and not self._complete(job):
                    return False
            return not job.leave

    def _give_back(self, job):
        """The connection ended early: keep what arrived and free the piece."""
        e, n = job.entry, job.n
        with self.lock:
            tries = self.active.get((e, n), {})
            reached = tries.pop(job.id, 0)
            if n not in e.done:
                if reached > e.have.get(n, 0):
                    e.have[n] = reached
                if not tries:
                    self.free[e].add(n)
            if not tries:
                self.active.pop((e, n), None)
            return n in e.done

    def _let_in(self, index):
        """A netdisk's connections begin a few at a time, and the first ones not in the same instant."""
        s = self.strategy
        while index >= s.gate:
            if self.halt.wait(0.03) or self._finished_all():
                return False
        return not self.halt.wait(min(index, s.STAGGERED - 1) * s.STAGGER)

    def _worker(self, device, extra=None, index=0):
        bad, first = None, device == "pc" and not extra
        s, idle, counted = self.strategy if device == "pc" else None, 0.1, False
        if s and not self._let_in(index):
            return
        while not self.halt.is_set():
            if device != "pc" and device not in self.phones or extra and extra.is_set():
                return
            job, first = self._take(device, first), False
            if not job:
                if self._finished_all():
                    return
                self.halt.wait(idle)
                if s:                       # hundreds that have nothing to do look less and less often
                    idle = min(idle * 2, 0.4)
                continue
            idle = 0.1
            if s and not counted:
                counted = True
                with self.lock:
                    s.started += 1
            link, why = None, None
            try:
                if near.is_near(device):
                    link = ""
                elif job.entry.remote.netdisk:
                    link = self._unless_halted(lambda: job.entry.remote.link(bad))
                else:
                    link = job.entry.remote.link(bad)
                if not _fits(device, link, job.entry.remote):
                    with self.lock:
                        self.unfit.add((device, job.entry))
                    self._give_back(job)
                    self.busy.discard(job.id)
                    continue
                why = self._fetch(device, job, link)
            except UserError as e:
                why = e
            except OSError as e:
                why = UserError("file_error", detail=e.strerror or str(e))
                if e.errno == errno.ENOSPC:
                    self._fatal(UserError("disk_full_now"))
            except Exception as e:          # a connection that disappears without a word would leave the download standing
                why = UserError("unexpected", detail=type(e).__name__)
            if not job.over and self._give_back(job):
                why = None                  # another device finished this piece first
            self.busy.discard(job.id)
            if why and not self.halt.is_set():
                if why.key in _ASK_THE_USER:        # trying again changes nothing
                    self._fatal(why)
                    return
                bad = link if not job.got else None
                # Asking a netdisk for a new address may write into it: only when this one has ended.
                if job.entry.remote.netdisk and why.key not in ("denied", "not_found", "changed") and why.values.get("code") != 412:
                    bad = None
                if job.got:                 # it worked for a while, so just connect again
                    self._rest_a_moment(0.5)
                    continue
                if near.is_near(device):
                    bad = None
                    self.near.failed(device, job.entry, why)
                    self._rest_a_moment(1)
                    continue
                if device == "pc":
                    why = net.explain(why, link or job.entry.remote.page_url, self.halt.is_set)
                    if why.key in net.WAIT:
                        bad = None          # there is nothing wrong with the link
                        self._wait_for_network(why)
                        continue
                if s and link:              # a netdisk: fewer connections when the site refuses, see netdisk/strategy.py
                    code = why.values.get("code", 0)
                    with self.lock:
                        if why.key == "too_many" or why.key == "site_error" and (code == 408 or code >= 500):
                            s.refused(time.monotonic(), self._receiving())
                        elif why.key in net.LOST:
                            s.failed(time.monotonic(), self._receiving())
                if self.ftp and why.key in ("too_many", "no_connection") and time.time() - self.moved < 10:
                    self._rest_a_moment(10)     # the server allows fewer connections; the others go on
                    continue
                if why.key in ("denied", "too_many", "site_error"):
                    self.refused = True     # perhaps too many connections for this site
                    if extra:
                        return
                if device != "pc":
                    if why.key in ("denied", "not_found", "site_error", "changed"):
                        self.turned_away[device] = self.turned_away.get(device, 0) + 1
                        bad = None          # the link is fine for the computer
                    if device in _owner:
                        bad = None
                    self.sleepy.add(device)
                else:                       # phone trouble must never end the download
                    now = time.time()
                    with self.lock:
                        if not self.fail_since or now - self.failed > 2 * 60:       # the computer was asleep in between
                            self.fail_since = now
                        self.last_fail, self.failed = why, now
                        lasted = now - self.fail_since
                    # A server that is silent often comes back, so wait longer for it than after a refusal.
                    if lasted > (NET_PATIENCE if why.key in net.LOST else SITE_PATIENCE):
                        self._fatal(why)
                self._rest_a_moment(15 if self.offline else 3)
            else:
                bad = None

    def _rest_a_moment(self, seconds):
        end, step = time.time() + seconds, 0.5 if self.strategy else 0.1       # hundreds may be resting
        while time.time() < end and not self.halt.wait(step) and not self._finished_all():
            pass

    def _fatal(self, error):
        with self.lock:
            self.error = self.error or error
        self.halt.set()

    def _fetch(self, device, job, link):
        """Download pieces over one connection. Returns None when it did its work, else the UserError."""
        entry, size, began = job.entry, job.entry.remote.size, time.time()
        with self.lock:
            tries = self.active.get((entry, job.n), {})
            if job.id not in tries:
                return None                 # done by another one before it began
            end = job.n
            while end < job.last and end + 1 in self.free[entry] and end + 1 not in entry.have:
                end += 1
            job.last = end                  # a part of the work may be somebody else's by now
            lo, hi = entry.bounds(job.n)[0] + tries[job.id], entry.bounds(end)[1]
        p = open_range(device, entry.remote, link, lo, hi, patient=bool(self.strategy))
        p.device = device
        with self.lock:
            self.procs[job.id] = p
        try:
            if self.halt.is_set():
                return UserError("no_connection")
            try:
                code, headers = _read_head(p.stdout)
            except (OSError, ValueError):       # a helper that vanished
                code = 0
            if code == 200:
                return UserError("changed")
            if code != 206:
                return status_error(code, is_hf(entry.remote.page_url)) if code else UserError("no_connection")
            if headers.get("content-range") != f"bytes {lo}-{hi}/{size}":
                return UserError("changed")
            tag = entry.remote.etag
            if tag and headers.get("etag", tag) != tag:
                return UserError("changed")
            with open(entry.part, "r+b", buffering=0) as f:
                job.file = f
                f.seek(lo)
                while True:
                    try:
                        data = p.stdout.read1(self.cap.room(262144))
                    except (OSError, ValueError):
                        data = b""
                    if not data:
                        return UserError("no_connection")
                    with self.lock:
                        if job.n in entry.done or f.closed:
                            return None     # another device was faster
                        if near.is_near(device):        # noted before it is written: it may reach beyond the pieces that count
                            entry.near.add(f.tell(), f.tell() + len(data))
                    if f.write(data) != len(data):
                        raise OSError(errno.ENOSPC, "short write")
                    if not job.got:
                        took = time.time() - began
                        self.delay[device] = (self.delay.get(device, took) + took) / 2
                    more = self._advance(job, len(data))        # counted only once they are in the file
                    self.cap.take(len(data), self.halt)
                    if not more:
                        return None
        finally:
            job.file = None
            _end(p)
            with self.lock:
                if job.got:
                    self.pace[device] = 1 / job.seconds_for(1)
                self.procs.pop(job.id, None)

    def _small(self, entries):
        """Fetches the small files of a repository, together with others who do the same."""
        while not self.halt.is_set():
            try:
                self._whole(entries.popleft())
            except IndexError:
                return
            except UserError as e:
                self._fatal(e)
            except OSError as e:
                self._fatal(UserError("file_error", detail=e.strerror or str(e)))
            except Exception as e:
                self._fatal(UserError("unexpected", detail=f"{type(e).__name__}: {e}"))

    def _whole(self, entry):
        """Plain single download on the PC, for small files and for sites that cannot send parts."""
        small = bool(entry.remote.git_sha1 or entry.remote.sha256)
        if not small:
            self.phone_note = "no_ranges"
        attempt = 0
        while True:
            try:
                self._whole_once(entry)
                break
            except (UserError, OSError, http.client.HTTPException) as e:
                if getattr(e, "errno", None) == errno.ENOSPC:
                    raise UserError("disk_full_now")
                came = entry.by.get("pc", 0)
                if self.halt.is_set():
                    return
                if isinstance(e, OSError) and e.filename:       # the disk, not the network
                    raise
                why = net.explain(e if isinstance(e, UserError) else UserError("no_connection"), entry.remote.page_url, self.halt.is_set)
                if why.key in net.WAIT:
                    main = threading.current_thread() is self.thread        # the one that keeps the computer awake
                    self._wait_for_network(why, lambda: main and doze(self) or self.halt.is_set())
                    continue
                attempt += 1
                if attempt >= AGAIN or not small and why.key not in net.LOST:
                    raise why
                # What came is lost, because this site always begins at the start. That must not look like a fault of ours.
                self.last_fail = UserError("starts_over") if came and not small else why
                self.halt.wait(2 * attempt)
        self._gone(None)
        if not self.halt.is_set():
            entry.done = set(range(entry.count))
            if entry.remote.size > 0:
                entry.save()

    def _whole_once(self, entry):
        got, entry.by, good = 0, {}, False
        try:
            url = self._unless_halted(entry.remote.link) if entry.remote.netdisk else entry.remote.page_url
            final, r = (url, ftp.Whole(entry.remote)) if ftp.is_ftp(url) else follow(url, visitor=entry.remote.visitor)
            if entry.remote.netdisk and r.status in (401, 403, 412):        # it has ended
                r.close()
                final, r = follow(self._unless_halted(lambda: entry.remote.link(url)), visitor=entry.remote.visitor)
            with r:                     # what comes is looked at before a byte of it is written
                if r.status != 200:
                    raise status_error(r.status, is_hf(entry.remote.page_url))
                if _is_page(r) and not entry.remote.git_sha1 and not entry.remote.sha256 and not entry.remote.netdisk:
                    raise UserError("network_login" if net.login_page(entry.remote.page_url, final) else "web_page")
                if entry.remote.size >= 0 and int(r.headers.get("Content-Length") or entry.remote.size) != entry.remote.size:
                    raise UserError("changed")
                with open(entry.part, "wb") as f:
                    while not self.halt.is_set():
                        data = r.read1(self.cap.room(262144))
                        if not data:
                            break
                        self.cap.take(len(data), self.halt)
                        f.write(data)
                        got += len(data)
                        with self.lock:
                            self.base += len(data)
                            self.bytes["pc"] += len(data)
                            self.useful["pc"] += len(data)
                            entry.by["pc"] = got
            if not self.halt.is_set() and entry.remote.size >= 0 and got != entry.remote.size:
                raise UserError("no_connection")
            good = True
        finally:
            if not good:
                with self.lock:
                    self.base -= got

    # ---- finish

    def _verify(self):
        self.stage = "checking"
        self._save_all()                    # hashing takes a while, and a pause during it must not lose pieces
        own = self.checksum if len(self.entries) == 1 else ""         # what the user pasted, see checksum.py
        for e in self.entries:
            if e.good:
                continue
            path = e.target if e.finished else e.part
            if e.asking:
                e.asking.join(3)            # it had the whole download to answer
            sha256, pan = e.remote.sha256 or e.digest, e.remote.pan_hash
            if sha256 or e.remote.git_sha1 or own or pan:
                official = sha256 or e.remote.git_sha1
                h = (hashlib.sha256() if sha256 else hashlib.sha1(b"blob %d\0" % e.remote.size)) if official else None
                kind, value = checksum.split(own)
                mine = hashlib.new(kind) if kind else None
                theirs = hashlib.new(pan[0]) if pan else None
                size = max(os.path.getsize(path), 1)
                if not checksum.feed(path, [h, mine, theirs], self.halt.is_set, lambda done: setattr(self, "hashed", done / size)):
                    return
                if theirs and theirs.hexdigest() != pan[1]:        # what the netdisk says of the content
                    if self.near.undo(e):
                        self.anew, self.hashed = True, None
                        continue
                    self._keep_aside(e)
                if h and h.hexdigest() != official:
                    if e.finished:
                        raise UserError("existing_differs", name=e.remote.path)
                    if self.near.undo(e):
                        self.anew, self.hashed = True, None
                        continue
                    _remove(e.state)
                    raise UserError("bad_checksum", name=e.remote.path)
                self.checked += bool(h or theirs)
                if mine:
                    self.match = mine.hexdigest() == value      # a mismatch may be a typing error: the file is kept
            if e.near and not (sha256 or e.remote.git_sha1 or pan) and not (self.match if own else self.near.agrees(e)):
                if self.halt.is_set():
                    return
                self.near.undo(e)           # is it the value, or what another computer had? The site's own file will tell
                self.anew, self.match, self.hashed = True, None, None
                continue
            e.good = True
            if not e.finished:
                self._settle(e)

    def _keep_aside(self, entry):
        """A file is not what the netdisk says it should be. It is not thrown away: it stays, under a name that says so,
        and a new attempt begins at the start."""
        stem, ext = os.path.splitext(entry.target)
        kept, k = f"{stem} (unverified){ext}", 1
        while os.path.exists(kept):
            k += 1
            kept = f"{stem} (unverified {k}){ext}"
        _sparse(entry.part, False)
        os.replace(entry.part, kept)
        _remove(entry.state)
        raise UserError("pan_bad_checksum", name=os.path.basename(entry.remote.path), kept=os.path.basename(kept))

    def _settle(self, entry):
        """A file is complete and checked: give it its name."""
        _sparse(entry.part, False)
        os.replace(entry.part, entry.target)
        _remove(entry.state)
        entry.finished = True


class SpeedTest:
    """Computer alone, then together with every device that can help, then alone again. Nothing is saved. Read
    `snapshot()` while it runs; `result` is {"alone", "pc", "phone", "devices": {device: speed}} in bytes per second."""

    SITES = ("https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q8_0.gguf",
             "https://dl.google.com/android/repository/android-ndk-r27c-windows.zip")
    WARM, MEASURE = 2, 4.5
    CALL = 20                       # seconds for devices without a cable to answer

    def __init__(self, remote=None):
        self.remote = remote if remote and remote.ranges and remote.size > 50e6 and not ftp.is_ftp(remote.page_url) \
            and not getattr(remote, "netdisk", "") else None
        self.lock, self.halt = threading.Lock(), threading.Event()
        self.bytes, self.procs, self.phones = {"pc": 0}, set(), []
        self.stage, self.step, self.error, self.result = "testing", "alone", None, None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.halt.set()
        self._kill_all()

    def snapshot(self):
        with self.lock:
            return {"stage": self.stage, "step": self.step, "bytes": dict(self.bytes), "error": self.error,
                    "result": self.result, "phones": list(self.phones), "done": 0, "total": 0}

    def _kill_all(self):
        with self.lock:
            procs = list(self.procs)
        for p in procs:
            _kill(p)

    def _run(self):
        try:
            end = time.time() + self.CALL
            found, _ = find_devices(want=True)
            while not found and any(getattr(h, "names", None) or getattr(h, "known", None) for h in helpers) and time.time() < end \
                    and not self.halt.wait(1):
                found, _ = find_devices(want=True)
            if self.halt.is_set():
                self.stage = "stopped"
                return
            if not found:
                raise UserError("no_phone")
            for s in found:
                wake(s)
            self._choose()
            before = self._phase(["pc"])["pc"]
            self.phones = [d for d in find_devices(want=True)[0] if _fits(d, self.remote.link(), self.remote)]
            if not self.phones:
                raise UserError("no_phone")
            self.step = "together"
            speeds = self._phase(["pc", *self.phones])
            pc, phone = speeds["pc"], sum(v for d, v in speeds.items() if d != "pc")
            self.step = "alone"
            after = self._phase(["pc"])["pc"]
            if self.halt.is_set():
                self.stage = "stopped"
                return
            # A phone never makes the computer itself faster, so alone it can do at least this much.
            alone = max((before + after) / 2, pc)
            if not alone and not pc:
                raise UserError("no_connection")
            self.result = {"alone": alone, "pc": pc, "phone": phone, "devices": speeds}
            self.stage = "tested"
        except UserError as e:
            self.error, self.stage = e, "test_failed"
        except Exception as e:  # never leave the window waiting for a dead thread
            self.error, self.stage = UserError("unexpected", detail=f"{type(e).__name__}: {e}"), "test_failed"
        finally:
            self.halt.set()
            self._kill_all()

    def _choose(self):
        """The file the user wants, else the first well-known one that can be reached."""
        problem = None
        for remote in [self.remote] if self.remote else [None] * len(self.SITES):
            try:
                if not remote:
                    remote = _direct(self.SITES[0] if problem is None else self.SITES[1])[1][0]
                remote.link()
                self.remote = remote
                return
            except UserError as e:
                problem = e
        raise problem

    def _phase(self, devices):
        """Download with these devices for a few seconds. Returns bytes per second of each."""
        over = threading.Event()
        threads = [threading.Thread(target=self._pull, args=(d, over), daemon=True)
                   for d in devices for _ in range(_room.get(d, WORKERS))]
        base = dict(self.bytes)
        for t in threads:
            t.start()
        for _ in range(80):             # an idle phone may need a moment until its first bytes
            if self.halt.wait(0.1) or all(self.bytes.get(d, 0) > base.get(d, 0) for d in devices):
                break
        self.halt.wait(self.WARM)
        first, began = dict(self.bytes), time.time()
        self.halt.wait(self.MEASURE)
        took, last = max(time.time() - began, 0.1), dict(self.bytes)
        over.set()
        self._kill_all()
        for t in threads:
            t.join(5)
        return {d: (last.get(d, 0) - first.get(d, 0)) / took for d in devices}

    def _pull(self, device, over):
        bad = None
        while not over.is_set() and not self.halt.is_set():
            p = None
            try:
                link = self.remote.link(bad)
                lo = random.randrange(max(self.remote.size - 30_000_000, 1))
                p = open_range(device, self.remote, link, lo, self.remote.size - 1)
                with self.lock:
                    self.procs.add(p)
                bad = None if _read_head(p.stdout)[0] == 206 else link
                while not bad and not over.is_set() and not self.halt.is_set():
                    data = p.stdout.read1(262144)
                    if not data:
                        break
                    with self.lock:
                        self.bytes[device] = self.bytes.get(device, 0) + len(data)
            except (UserError, OSError, ValueError):
                pass
            finally:
                if p:
                    _end(p)
                    with self.lock:
                        self.procs.discard(p)
            over.wait(0.5)


_GITHUB_FILE = re.compile(
    r"https://github\.com/([\w.-]+)/([\w.-]+)/releases/(?:download/([^/?#]+)|latest/download)/([^/?#]+)", re.I)
GITHUB_API = "https://api.github.com"


def github_digest(url, size):
    """The SHA-256 that GitHub publishes for a release file, or None. Asked while the file is downloading."""
    m = _GITHUB_FILE.match(url)
    if not m:
        return None
    owner, repo, tag, name = m.groups()
    try:
        _, r = follow(f"{GITHUB_API}/repos/{owner}/{repo}/releases/" + (f"tags/{tag}" if tag else "latest"))
        with r:
            assets = json.loads(r.read(8_000_000))["assets"] if r.status == 200 else []
        for a in assets:
            found = re.fullmatch(r"sha256:([0-9a-f]{64})", a.get("digest") or "")
            if found and a.get("name") == urllib.parse.unquote(name) and a.get("size") == size:
                return found.group(1)
    except (UserError, OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        pass
    return None


def discard(files, folder):
    """Delete what an unfinished download left on disk. Finished files are never touched."""
    for f in files:
        e = _Entry(f, folder)
        for path in (e.part, e.state, e.part + ".lock"):
            try:
                _remove(path)
            except OSError:
                pass


def downloads_folder():
    """The user's Downloads folder, also when it was moved to another drive."""
    if WINDOWS:
        try:
            guid = (ctypes.c_ubyte * 16).from_buffer_copy(bytes.fromhex("90e24d373f126545916439c4925e467b"))
            path = ctypes.c_wchar_p()
            shell = ctypes.windll.shell32
            if shell.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path)) == 0 and path.value:
                return path.value
        except OSError:
            pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


def _read_head(stream):
    """Read HTTP headers from `curl -i` output, skipping interim 1xx replies."""
    while True:
        first = stream.readline(65536).decode("latin-1").split()
        if len(first) < 2 or not first[0].startswith("HTTP/"):
            return 0, {}
        headers = {}
        while True:
            line = stream.readline(65536)
            if not line.strip():
                break
            k, _, v = line.decode("latin-1").partition(":")
            headers[k.strip().lower()] = v.strip()
        code = int(first[1]) if first[1].isdigit() else 0
        if code == 401 and hasattr(stream, "peek") and stream.peek(5)[:5] == b"HTTP/":      # curl shows the password now
            continue
        if code >= 200 or not code:
            return code, headers


def _sparse(path, on):
    """On Windows, writing far into a new file first fills everything before it with zeros, which can take
    minutes. Sparse files don't. Returns False on disks that can't do it (such as FAT USB sticks)."""
    if not WINDOWS:
        return True
    import msvcrt
    try:
        with open(path, "r+b") as f:
            got, flag = ctypes.c_ulong(), ctypes.c_ubyte(on)
            return bool(ctypes.windll.kernel32.DeviceIoControl(
                ctypes.c_void_p(msvcrt.get_osfhandle(f.fileno())), 0x900C4, ctypes.byref(flag), 1, None, 0,
                ctypes.byref(got), None))
    except OSError:
        return False


def peep(path, at, count):
    """Read a part of a file that others write, rename or delete at the same time, without being in their way."""
    with quietly(path) as f:
        f.seek(at)
        return f.read(count)


def quietly(path, others=7):
    """Open a file for reading that others may read (1), write (2), rename and delete (4) meanwhile. Only Windows can forbid it."""
    if len(path) >= 240 and WINDOWS and not path.startswith("\\\\"):
        path = "\\\\?\\" + os.path.abspath(path)
    if not WINDOWS:
        return open(path, "rb", buffering=0)
    import msvcrt
    create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create.restype, create.argtypes = ctypes.c_void_p, [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    handle = create(path, 0x80000000, others, None, 3, 0x80, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb", buffering=0)


def _kill(p):
    try:
        if p.poll() is None:
            p.kill()
    except Exception:           # helpers bring their own objects
        pass


def _end(p):
    """Close a connection for good."""
    _kill(p)
    try:
        p.stdout.close()
        p.wait()
    except Exception:
        pass


def _remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def _lock(path):
    """Hold a file open and locked, so two PinDowns never write the same download."""
    f = open(path, "a+b")
    try:
        if WINDOWS:
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        raise UserError("already_running")


_dotnet = threading.Lock()


def load_dotnet():
    """Python's module for .NET. Every `import clr` of ours goes through here, and the window calls it before it starts any
    other thread: "clr" can be imported long before it is ready, and whoever uses it in that moment ends the whole program."""
    with _dotnet:
        import clr
        return clr


_awake = threading.local()


def _keep_awake(on):
    """Stop the computer from going to sleep while the calling thread works."""
    try:
        if WINDOWS:
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
        elif on:
            # -w: it ends with this program, also when that is killed. Otherwise the Mac would never sleep again.
            cmd = ["caffeinate", "-i", "-w", str(os.getpid())] if sys.platform == "darwin" else \
                ["systemd-inhibit", "--what=idle:sleep", "--who=PinDown", "--why=Downloading", "sleep", "infinity"]
            _awake.job = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif getattr(_awake, "job", None):
            _kill(_awake.job)
            _awake.job.wait()
            _awake.job = None
    except OSError:
        pass


def doze(job):
    """Called now and then by the thread that keeps the computer awake: while `job` only waits for the network, the
    computer may go to sleep after a while."""
    awake = not job.offline or net.worth_staying_awake(job.offline)
    if awake != job.awake:
        job.awake = awake
        _keep_awake(awake)


class Meter:
    """Turns snapshots into current speeds (bytes per second), averaged over a few seconds."""

    def __init__(self, window=6):
        self.window, self.samples = window, deque()
        self.devices = {}               # device -> its speed

    def update(self, snap):
        now = time.time()
        bytes = near.shown(snap["bytes"])
        self.samples.append((now, bytes, snap["done"]))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.window:
            self.samples.popleft()
        t0, b0, d0 = self.samples[0]
        dt = max(now - t0, 0.5)
        self.devices = {k: (v - b0.get(k, 0)) / dt for k, v in bytes.items()}
        pc = self.devices.get("pc", 0)
        phone = sum(v for k, v in self.devices.items() if k != "pc")
        rate = (snap["done"] - d0) / dt
        left = (snap["total"] - snap["done"]) / rate if rate > 1e4 and snap["total"] > 0 else None
        return pc, phone, left
