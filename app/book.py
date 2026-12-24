"""What the user has set for single sites: name and password, number of connections, how PinDown introduces itself, and the page
it says it comes from.

Passwords are encrypted by Windows for this user account (DPAPI) before they are written. Where that does not exist they are
kept in memory until PinDown ends and never written. They are used by this computer only."""
import base64
import ctypes
import fnmatch
import json
import os
import re
import threading
import urllib.parse

from . import core

FIELDS = ("site", "user", "secret", "connections", "agent", "referer")
MOST = 32                                   # connections of one download


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_char))]


def _windows(name, data):
    """CryptProtectData or CryptUnprotectData."""
    def blob(b):
        return _Blob(len(b), ctypes.cast(ctypes.create_string_buffer(b, len(b)), ctypes.POINTER(ctypes.c_char)))
    lib, free = ctypes.WinDLL("crypt32"), ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    given, salt, out = blob(data), blob(b"PinDown sites"), _Blob()
    if not getattr(lib, name)(ctypes.byref(given), None, ctypes.byref(salt), None, None, 1, ctypes.byref(out)):    # 1: ask nothing
        raise OSError(name)
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        free(out.data)


def hide(text):
    """The text as only this user on this computer can read it, or "" where the system offers nothing for that."""
    try:
        return base64.b64encode(_windows("CryptProtectData", text.encode("utf-8"))).decode("ascii") if core.WINDOWS and text else ""
    except OSError:
        return ""


def show(secret):
    """The text again, or None: another user, another computer, or damaged."""
    try:
        return _windows("CryptUnprotectData", base64.b64decode(secret)).decode("utf-8") if core.WINDOWS and secret else None
    except (OSError, ValueError):
        return None


def form(site):
    """An entry as it is remembered: "example.com", "*.example.com" or "example.com/folder", or "" if it is none."""
    text = re.sub(r"^\s*[a-z][a-z0-9+.-]*://", "", str(site or ""), flags=re.I).strip()
    host, slash, path = text.partition("/")
    host = host.rpartition("@")[2].lower()
    if not re.fullmatch(r"[\w.*-]+(:\d{1,5})?|\[[0-9a-f:.]+\](:\d{1,5})?", host) or not re.search(r"\w", host) or re.search(r"\s", path):
        return ""
    path = path.split("?")[0].split("#")[0]
    return host + (slash + path if path.strip("*/") else "")


def _fits(site, url, below):
    """Does an entry mean this address? `below`: it also means the sites below it, as files.example.com for example.com."""
    try:
        p = urllib.parse.urlsplit(url)
        name, port = (p.hostname or "").lower(), p.port
    except ValueError:
        return False
    host, slash, path = site.partition("/")
    m = re.fullmatch(r"(.*?):(\d+)", host)
    if m and "]" not in host:
        host = m[1]
        if int(m[2]) != (port or {"http": 80, "https": 443, "ftp": 21, "ftps": 990}.get(p.scheme)):
            return False
    host = host.strip("[]")
    short = lambda h: h.removeprefix("www.")
    good = fnmatch.fnmatchcase(name, host) or short(name) == short(host) or below and name.endswith("." + short(host)) \
        or host.startswith("*.") and name == host[2:]
    return good and (not path or fnmatch.fnmatchcase(urllib.parse.unquote(p.path), "/" + path.rstrip("*") + "*"))


class Book:
    """All methods are safe to call from any thread."""

    def __init__(self, path=None):
        self.path, self.lock, self.words = path, threading.RLock(), {}     # words: passwords that could not be written
        self.entries = []
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    self.entries = [self._clean(e) for e in json.load(f) if isinstance(e, dict) and form(e.get("site"))]
            except (OSError, ValueError, TypeError):
                pass

    @staticmethod
    def _clean(e):
        text = lambda k: re.sub(r"[\x00-\x1f\x7f]", "", str(e.get(k) or ""))[:4000]
        n = str(e.get("connections") or "0")
        return {**{k: text(k) for k in FIELDS}, "site": form(e.get("site")), "connections": min(int(n), MOST) if n.isdigit() else 0}

    def _save(self):
        if self.path:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".new", "w", encoding="utf-8") as f:
                json.dump(self.entries, f, ensure_ascii=False, indent=1)
            os.replace(self.path + ".new", self.path)

    def listed(self):
        """For the window. The passwords stay here."""
        with self.lock:
            return [{**{k: v for k, v in e.items() if k != "secret"}, "password": bool(e["secret"] or e["site"] in self.words)} for e in self.entries]

    def put(self, entry, password=None, old=""):
        """Add or change an entry; `old`: the site it was for. `password` None: as it is. Returns the site, or "" if it is none."""
        new = self._clean(entry)
        if not new["site"]:
            return ""
        with self.lock:
            before = next((e for e in self.entries if e["site"] == (form(old) or new["site"])), None)
            word = self.words.pop(before["site"], None) if before else None
            new["secret"] = before["secret"] if before and password is None else hide(password or "")
            word = word if password is None else password
            if word and not new["secret"]:
                self.words[new["site"]] = word
            self.entries = sorted([e for e in self.entries if e is not before and e["site"] != new["site"]] + [new], key=lambda e: e["site"])
            self._save()
        return new["site"]

    def remove(self, site):
        with self.lock:
            self.entries = [e for e in self.entries if e["site"] != site]
            self.words.pop(site, None)
            self._save()

    def _find(self, url, field, below=True):
        """The entry for this address that says something about this; the most exact one counts."""
        with self.lock:
            found = [e for e in self.entries if e[field] and _fits(e["site"], url, below)]
        return max(found, key=lambda e: (len(e["site"].partition("/")[2]), "*" not in e["site"], len(e["site"])), default=None)

    def value(self, url, field):
        e = self._find(url, field)
        return e[field] if e else ""

    def login(self, url):
        """(name, password) or None. Only for exactly this site: a password must not reach a neighbour."""
        e = self._find(url, "user", below=False)
        if not e:
            return None
        word = show(e["secret"]) if e["secret"] else self.words.get(e["site"], "")
        return None if word is None else (e["user"], word)
