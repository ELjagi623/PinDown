"""Looks for a new version of PinDown on GitHub, downloads it and installs it.

Every release has a small file, update.json, that names the newest version and the check sums of its files.
Nothing about the user is sent; it is an ordinary request for a public file."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from . import __version__, core

PAGE = "https://github.com/ELjagi623/PinDown/releases"
FEED = PAGE + "/latest/download/update.json"
FILES = PAGE + "/download/v{version}/{name}"
FIRST, EVERY, AGAIN = 15, 6 * 3600, 1800        # seconds until the first look, between looks, after a failure
RUNNING = "PinDown.Running"                     # a mutex: the installer waits until it is gone


def number(version):
    """"1.2.3" -> (1, 2, 3), or None if it is not a version."""
    return tuple(map(int, version.split("."))) if isinstance(version, str) and re.fullmatch(r"\d{1,4}(\.\d{1,4}){2}", version) else None


def code(version=__version__):
    """The number that Android compares."""
    a, b, c = number(version)
    return a * 10000 + b * 100 + c


def read_feed():
    """What the newest release says: {"version", "setup": {"name", "size", "sha256"}, "android": {...}}, checked."""
    _, r = core.follow(FEED)
    with r:
        if r.status != 200:
            raise ValueError(f"status {r.status}")
        feed = json.loads(r.read(100_000))
    if not number(feed["version"]):
        raise ValueError("version")
    f = feed["setup"]
    if not (re.fullmatch(r"[\w.-]+\.exe", f["name"]) and re.fullmatch(r"[0-9a-f]{64}", f["sha256"]) and 0 < int(f["size"]) < 1e9):
        raise ValueError("setup")
    return feed


def place():
    """The folder of the installed or unpacked program, or None when it runs from source or cannot be replaced."""
    if not (core.WINDOWS and getattr(sys, "frozen", False)):
        return None
    folder = os.path.dirname(os.path.abspath(sys.executable))
    try:
        test = os.path.join(folder, f"write-{os.getpid()}.tmp")
        with open(test, "w"):
            pass
        os.remove(test)
        return folder
    except OSError:
        return None


class Updater:
    """`state` is one of "" (nothing known yet), "checking", "latest", "available", "loading",
    "ready", "offline" (could not look), "failed" (could not download).
    `changed(state)` is called from a thread of its own."""

    def __init__(self, changed=lambda state: None, wanted=lambda: True):
        self.changed, self.wanted = changed, wanted
        self.state, self.feed, self.fraction = "", None, 0.0
        self.folder = os.path.join(core.HOME, "update")
        self.lock, self.over, self.job = threading.Lock(), threading.Event(), None

    @property
    def version(self):
        return self.feed["version"] if self.feed else None

    @property
    def path(self):
        return os.path.join(self.folder, self.feed["setup"]["name"])

    def start(self):
        threading.Thread(target=self._watch, daemon=True).start()

    def close(self):
        self.over.set()
        if self.job:
            self.job.stop()

    def _watch(self):
        wait = FIRST
        while not self.over.wait(wait):
            wait = EVERY
            if self.wanted() and self.state not in ("loading", "ready"):
                self.check()
                if self.state == "offline":
                    wait = AGAIN

    def _set(self, state):
        self.state = state
        if not self.over.is_set():
            self.changed(state)

    def check(self):
        with self.lock:
            if self.state in ("checking", "loading", "ready"):
                return
            before, self.state = self.state, "checking"
        try:
            feed = read_feed()
        except (core.UserError, OSError, ValueError, KeyError, TypeError, AttributeError):
            self._set("available" if before == "available" else "offline")
            return
        if number(feed["version"]) <= number(__version__):
            shutil.rmtree(self.folder, ignore_errors=True)      # what the last update left
            self._set("latest")
            return
        self.feed = feed
        self._set("ready" if place() and self._whole() else "available")

    def _whole(self):
        """Is the installer on the disk, complete and genuine?"""
        want, h = self.feed["setup"], hashlib.sha256()
        try:
            if os.path.getsize(self.path) != int(want["size"]):
                return False
            with open(self.path, "rb") as f:
                while block := f.read(1 << 20):
                    h.update(block)
        except OSError:
            return False
        return h.hexdigest() == want["sha256"]

    def download(self):
        """Returns when the installer is there, or when it did not work."""
        with self.lock:
            if self.state != "available":
                return
            self.state, self.fraction = "loading", 0.0
        self.changed("loading")
        try:
            os.makedirs(self.folder, exist_ok=True)
            for name in os.listdir(self.folder):                # of an older version, or damaged
                if not name.startswith(self.feed["setup"]["name"] + ".part"):
                    os.remove(os.path.join(self.folder, name))
            _, files = core.look_up(FILES.format(version=self.version, name=self.feed["setup"]["name"]))
            files[0].sha256 = self.feed["setup"]["sha256"]
            self.job = core.Download(files, self.folder, "off")
            self.job.start()
            while self.job.thread.is_alive():
                s = self.job.snapshot()
                self.fraction = min(1, s["done"] / s["total"]) if s["total"] else 0.0
                self.job.thread.join(0.3)
            good = self._whole()
        except (core.UserError, OSError, ValueError, IndexError):
            good = False
        self.job = None
        self._set("ready" if good else "available" if self.over.is_set() else "failed")

    def install(self, language="en"):
        """Start the installer. It waits until PinDown has closed, replaces it and opens it again.
        Returns False if that is not possible."""
        folder = place()
        if self.state != "ready" or not folder or not self._whole():
            return False
        args = [self.path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATE=1", f"/LANG={language}", f"/DIR={folder}",
                "/LOG=" + os.path.join(self.folder, "setup.log")]
        if not os.path.exists(os.path.join(folder, "unins000.exe")):
            args.append("/PORTABLE=1")
        # The new program must not take over what the bootloader of this one has left in the environment.
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI_", "_MEIPASS"))}
        try:
            subprocess.Popen(args, cwd=self.folder, env={**clean, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, close_fds=True)
        except OSError:
            return False
        return True
