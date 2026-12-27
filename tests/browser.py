"""The browser of the tests: Playwright's own Chromium, always with the same profile, one at a time.

Never the installed Chrome or Edge, and never a new profile for each start: a browser with a new profile tries to sign in to
Windows with an empty password, and after a few of those Windows locks the account. The result of that check is kept in the
profile, so it is asked to close and not killed, to save it. That does not spare the first start with a profile that has no
result yet: the whole Chromium counts there once all the same."""
import base64
import glob
import os
import re
import socket
import subprocess
import time
import unittest

PROFILE = os.path.join(os.path.expanduser("~"), ".cache", "claude-test-browser", "PinDown")


def program():
    """The newest one that is there. Nothing is downloaded."""
    places = (os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright", "chromium_headless_shell-*", "*", "chrome-headless-shell.exe"),
              os.path.expanduser("~/Library/Caches/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell"),
              os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell"))
    found = [p for place in places for p in glob.glob(place)]
    if not found:
        raise unittest.SkipTest("Playwright's Chromium is not installed")
    return max(found, key=lambda p: int(re.search(r"_shell-(\d+)", p)[1]))


def whole():
    """The whole Chromium, for extensions: the shell above cannot load them. Nothing is downloaded."""
    places = (os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright", "chromium-*", "chrome-win*", "chrome.exe"),
              os.path.expanduser("~/Library/Caches/ms-playwright/chromium-*/chrome-mac*/*.app/Contents/MacOS/*"),
              os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome"))
    found = [p for place in places for p in glob.glob(place)]
    if not found:
        raise unittest.SkipTest("Playwright's Chromium is not installed")
    return max(found, key=lambda p: int(re.search(r"chromium-(\d+)", p)[1]))


def _lock(f):
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _ask_to_close(port, path):
    """Browser.close of the debugging protocol, over its WebSocket."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Key: {base64.b64encode(b'0' * 16).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        answer = b""
        while b"\r\n\r\n" not in answer:
            part = s.recv(4096)
            if not part:
                return
            answer += part
        words = b'{"id":1,"method":"Browser.close"}'
        s.sendall(bytes([0x81, 0x80 | len(words)]) + bytes(4) + words)     # a mask of zeros
        while s.recv(4096):                                                 # until the browser lets go
            pass


class Browser:
    """`port` is the one of its debugging protocol, `path` the one of the browser itself there.
    `extensions`: folders to load, which takes the whole Chromium, headless as well."""

    def __init__(self, url, *more, extensions=()):
        exe, end = whole() if extensions else program(), time.time() + 120
        folders = ",".join(extensions)
        add = ["--headless=new", "--window-position=-12000,0", "--disable-features=DisableLoadExtensionCommandLineSwitch",
               f"--load-extension={folders}", f"--disable-extensions-except={folders}"] if extensions else ["--disable-extensions"]
        os.makedirs(PROFILE, exist_ok=True)
        self.turn = open(PROFILE + ".lock", "a+b")          # the system lets go of it when this process ends, however it ends
        while True:
            try:
                _lock(self.turn)
                break
            except OSError:
                if time.time() > end:
                    self.turn.close()
                    raise TimeoutError("another test keeps the browser")
                time.sleep(0.1)
        note, self.process, self.path = os.path.join(PROFILE, "DevToolsActivePort"), None, ""
        try:
            if os.path.exists(note):
                os.remove(note)                             # of the last run
            self.process = subprocess.Popen([exe, "--mute-audio", "--no-first-run", *add, "--disable-gpu",
                                             f"--user-data-dir={PROFILE}", "--remote-debugging-port=0", *more, url],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(200):
                try:
                    with open(note) as f:
                        self.port, self.path = int(f.readline()), f.readline().strip()
                    if not self.path:
                        raise ValueError
                    return
                except (OSError, ValueError):
                    time.sleep(0.1)
            raise TimeoutError("the browser did not start")
        except BaseException:
            self.close()
            raise

    def close(self):
        """Ask it to close, so that it saves its profile; kill it only if it does not."""
        if self.process and self.process.poll() is None:
            if self.path:
                try:
                    _ask_to_close(self.port, self.path)
                except OSError:                             # it is closing already, or hangs
                    pass
            try:
                self.process.wait(15 if self.path else 0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.turn.close()
