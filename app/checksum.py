"""Checking a file against a checksum that the user pastes: reading what was pasted, hashing, and the sheet for a finished
download. A value is kept as "sha256:…" in `task["checksum"]`; how the file compared is `task["check"]`: "ok", "mismatch" or ""."""
import ctypes
import hashlib
import os
import re
import threading

KINDS = {32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}
CHUNK = 4 * 1024 * 1024
_TAG = r"(sha-?(?:1|256|512)|md5)(?:sum)?"
_BSD = re.compile(_TAG + r"\s*\((.*)\)\s*=\s*([0-9a-f]+)", re.I)                      # SHA256 (name) = hash
_LINE = re.compile(r"(?:" + _TAG + r"(?:\s*[:=]\s*|\s+))?([0-9a-f]+)(?:\s+\*?(.+))?", re.I)      # hash  name, sha256:hash


class Unreadable(Exception):
    """What was pasted cannot be used; the text is the key of what to say."""


def _found(line):
    if m := _BSD.fullmatch(line):
        tag, name, value = m.groups()
    elif m := _LINE.fullmatch(line):
        tag, value, name = m.groups()
    else:
        return None
    kind = KINDS.get(len(value))
    if not kind or tag and tag.lower().replace("-", "") != kind:
        return None
    return kind, value.lower(), os.path.basename(name.strip().replace("\\", "/")).casefold() if name else ""


def read(text, names=()):
    """"sha256:…" from what was pasted: a checksum, or lines of a list of them, of which the one for this file counts.
    "" for nothing. Raises Unreadable."""
    lines = [s for line in str(text or "").splitlines() if (s := line.strip().strip("﻿"))]
    if not lines:
        return ""
    found = [f for f in map(_found, lines) if f]
    if not found:
        raise Unreadable("checksum_bad")
    if len(found) > 1:
        wanted = {os.path.basename(str(n).replace("\\", "/")).casefold() for n in names if n}
        mine = [f for f in found if f[2] in wanted] or [f for f in found if not f[2]]
        if not mine and len({f[:2] for f in found}) == 1:
            mine = found
        longest = max((len(f[1]) for f in mine), default=0)
        found = list({f[:2]: f for f in mine if len(f[1]) == longest}.values())
        if len(found) != 1:
            raise Unreadable("checksum_no_line")
    return f"{found[0][0]}:{found[0][1]}"


def split(value):
    """("sha256", "…") of a value that `read` gave, or ("", "")."""
    kind, _, digits = str(value or "").partition(":")
    return (kind, digits) if digits else ("", "")


def _open(path):
    """For reading, in a way that lets others move or delete the file meanwhile."""
    if os.name != "nt":
        return open(path, "rb")
    import msvcrt
    full = os.path.abspath(path)
    if len(full) > 240 and not full.startswith("\\\\"):
        full = "\\\\?\\" + full
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p
    handle = k.CreateFileW(full, 0x80000000, 7, None, 3, 0x08000080, None)      # read; others may read, write, delete
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY), "rb")


def feed(path, hashers, stopped=lambda: False, progress=lambda done: None):
    """Read the file into these hashes (None among them is left out). False if it was stopped."""
    hashers, done = [h for h in hashers if h], 0
    with _open(path) as f:
        while data := f.read(CHUNK):
            if stopped():
                return False
            for h in hashers:
                h.update(data)
            done += len(data)
            progress(done)
    return True


# ---------------------------------------------------------------- the list of downloads

def ended(task, run):
    """A download of the list is finished: what its value said. `run.stale`: the value was for an older version."""
    if getattr(run, "stale", False):
        task["checksum"] = ""
    match = getattr(run.job, "match", None)
    task["check"] = "" if match is None or not task["checksum"] else "ok" if match else "mismatch"


def told(task):
    """A download that does not match is announced like one that failed: nothing offers to open it."""
    if task.get("check") == "mismatch" and task["status"] == "finished":
        return {**task, "status": "error", "error": {"key": "checksum_differs", "values": {}}}
    return task


# ---------------------------------------------------------------- the sheet "Verify file"

class _Check:
    """One file that is being hashed, in the background."""

    def __init__(self, manager, id, path, value):
        self.manager, self.id, self.path, self.value = manager, id, path, value
        self.done, self.total, self.said = 0, 0, None
        self.halt = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _progress(self, done):
        self.done = done

    def _run(self):
        kind, wanted = split(self.value)
        sha = hashlib.sha256()
        other = hashlib.new(kind) if kind and kind != "sha256" else None
        try:
            before = os.stat(self.path)
            self.total = before.st_size
            if not feed(self.path, [sha, other], lambda: self.halt.is_set() or not self.manager._task(self.id), self._progress):
                return
            after = os.stat(self.path)                          # moved, deleted or written meanwhile: no word about it
            if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise OSError
        except OSError:
            self.said = {"error": {"key": "file_gone", "values": {}}}
            return
        match = (other or sha).hexdigest() == wanted if kind else None
        if kind:
            self.manager.compared(self.id, self.value, match)
        self.said = {"sha256": sha.hexdigest(), "match": match, "kind": kind}


class Checks:
    """For the Api of the window."""

    _checks = None                  # (number, the check that runs or has run last)

    def checksum_read(self, text, names):
        try:
            return {"value": read(text, names)}
        except Unreadable as e:
            return {"error": {"key": str(e), "values": {}}}

    def checksum_info(self, id):
        t = self._list._task(id)
        if not t or t["status"] != "finished" or len(t["names"]) != 1 or not t["paths"]:          # beside a video may be subtitles
            return {"error": {"key": "file_gone", "values": {}}}
        return {"name": os.path.basename(t["paths"][0]), "value": split(t["checksum"])[1], "check": t["check"],
                "again": bool(t["link"]) and not t["torrent"] and not t["place"]}

    def checksum_start(self, id, text):
        t = self._list._task(id)
        if not t or t["status"] != "finished" or len(t["names"]) != 1 or not t["paths"] or not os.path.isfile(t["paths"][0]):
            return {"error": {"key": "file_gone", "values": {}}}
        r = self.checksum_read(text, [os.path.basename(t["paths"][0]), t["names"][0]])
        if "error" in r:
            return r
        number = self._checks[0] + 1 if self._checks else 1
        self.checksum_stop()
        self._checks = number, _Check(self._list, id, t["paths"][0], r["value"])
        return {"ask": number}

    def checksum_state(self, ask):
        if not self._checks or self._checks[0] != ask:
            return {}
        c = self._checks[1]
        return c.said or {"done": c.done, "total": c.total}

    def checksum_stop(self):
        if self._checks:
            self._checks[1].halt.set()
