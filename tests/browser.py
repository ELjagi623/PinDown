"""The browser of the tests: Playwright's own Chromium, always with the same profile, one at a time.

Never the installed Chrome or Edge, and never a new profile for each start: a browser with a new profile tries to sign in to
Windows with an empty password, and after a few of those Windows locks the account."""
import glob
import os
import re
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


def _lock(f):
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Browser:
    """`port` is the one of its debugging protocol."""

    def __init__(self, url, *more):
        exe, end = program(), time.time() + 120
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
        note, self.process = os.path.join(PROFILE, "DevToolsActivePort"), None
        try:
            if os.path.exists(note):
                os.remove(note)                             # of the last run
            self.process = subprocess.Popen([exe, "--mute-audio", "--no-first-run", "--disable-extensions", "--disable-gpu",
                                             f"--user-data-dir={PROFILE}", "--remote-debugging-port=0", *more, url],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(200):
                try:
                    with open(note) as f:
                        self.port = int(f.readline())
                    return
                except (OSError, ValueError):
                    time.sleep(0.1)
            raise TimeoutError("the browser did not start")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process:
            self.process.kill()
            self.process.wait()
        self.turn.close()
