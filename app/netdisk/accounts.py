# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sign-in of each netdisk, kept in core.HOME so that nobody has to sign in at every start. It is as good as a password: on
Windows only this user of this computer can read it (DPAPI), on a Mac only this user may open the file. Safe from any thread."""
import ctypes
import json
import os
import re
import secrets
import threading
import time

from .. import core
from .base import Session

_guard = threading.RLock()
_locks, _sessions = {}, {}
_stale = set()                  # the site has said that this sign-in has ended; kept, in case it was mistaken


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def _dpapi(data, protect):
    given = ctypes.create_string_buffer(data, len(data))
    into, out = _Blob(len(data), ctypes.addressof(given)), _Blob()
    work = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not work(ctypes.byref(into), None, None, None, None, 1, ctypes.byref(out)):       # 1: never ask anything on the screen
        raise OSError("DPAPI")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.data))


def _path(key):
    return os.path.join(core.HOME, "netdisk", re.sub(r"\W", "", key) + ".dat")


def _read(key):
    """{"cred", "account", "made"} or None. What was copied from another computer cannot be read, which is meant so."""
    try:
        with open(_path(key), "rb") as f:
            data = f.read()
        found = json.loads(_dpapi(data, False) if core.WINDOWS else data)
        return found if isinstance(found["cred"], dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write(key, kept):
    data = json.dumps(kept).encode("utf-8")
    if core.WINDOWS:
        data = _dpapi(data, True)
    path = _path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with os.fdopen(os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600), "wb") as f:
        f.write(data)
    for tries in range(20, -1, -1):             # a virus scanner may be looking at the old one; a renewed token must not get lost
        try:
            return os.replace(path + ".tmp", path)
        except PermissionError:
            if not tries:
                raise
            time.sleep(0.05)


def put(key, cred, account=""):
    """Somebody has just signed in."""
    with _guard:
        _write(key, {"cred": dict(cred), "account": str(account), "made": secrets.token_hex(8)})
        _stale.discard(key)


def name(key, account):
    with _guard:
        kept = _read(key)
        if kept:
            _write(key, {**kept, "account": str(account)})


def forget(key):
    with _guard:
        _stale.discard(key)
        _sessions.pop(key, None)
        for path in (_path(key), _path(key) + ".tmp"):
            try:
                os.remove(path)
            except OSError:
                pass


def signed(key):
    with _guard:
        return key not in _stale and bool((_read(key) or {}).get("cred"))


def account(key):
    with _guard:
        return (_read(key) or {}).get("account") or ""


def expired(key):
    with _guard:
        _stale.add(key)


def fine(key):
    with _guard:
        _stale.discard(key)


def session(key):
    """The one Session of a netdisk, shared by all threads until the user signs out or in anew. `save` writes at once (a renewed
    token may have made the old one worthless); what an old Session renews after signing out is not kept."""
    with _guard:
        kept = _read(key) or {"cred": {}, "made": None}
        which = _path(key), kept.get("made")
        if key not in _sessions or _sessions[key][0] != which:
            def save(cred):
                with _guard:
                    now = _read(key)
                    if now and (_path(key), now.get("made")) == which:
                        _write(key, {**now, "cred": dict(cred)})
            _sessions[key] = which, Session(kept["cred"], save)
        return _sessions[key][1]


def lock(key):
    """For what must not happen twice at once at a netdisk."""
    with _guard:
        return _locks.setdefault(key, threading.Lock())
