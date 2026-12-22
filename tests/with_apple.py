"""The real PinDown and the Swift part of the iPhone app, on one Mac: pair with the code, then download together.
Run on a Mac: python tests/with_apple.py partner | simulator <udid> <PinDown.app> <folder for pictures>"""
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_core as T
from app import core, peers as P

IOS = os.path.join(os.path.dirname(HERE), "ios")


def until(what, seconds, words):
    end = time.time() + seconds
    while time.time() < end:
        r = what()
        if r:
            return r
        time.sleep(0.2)
    raise SystemExit(f"FAILED: {words}")


class Phone:
    """The app in a simulator."""

    def __init__(self, udid, app, pictures):
        self.udid, self.pictures = udid, os.path.abspath(pictures)
        os.makedirs(self.pictures, exist_ok=True)
        self.do("install", app)

    def do(self, what, *more):
        subprocess.run(["xcrun", "simctl", what, self.udid, *more], check=True, timeout=300)

    def start(self, *words):
        print("start", *("..." if "k=" in w else w for w in words), flush=True)
        subprocess.run(["xcrun", "simctl", "launch", "--terminate-running-process", self.udid, "app.pindown.ios", *words], check=True, timeout=300)

    def stop(self):
        self.do("terminate", "app.pindown.ios")

    def shot(self, name, after=12):
        time.sleep(after)                               # it is slow there
        self.do("io", "screenshot", os.path.join(self.pictures, name + ".png"))


def main():
    how, home = sys.argv[1], tempfile.mkdtemp()
    P.LOCAL_OK = True
    core.find_phones = lambda: ([], "phone_none")
    core.range_command = T._real_range
    a = P.Peers(os.path.join(home, "peers.json"), places={"127.0.0.1": "127.0.0.1"})
    a.name = "Test Mac"
    a.nearby()
    until(lambda: a.port, 10, "does not listen")
    codes = []
    real, P.qr.svg = P.qr.svg, lambda text: codes.append(text) or "<svg"
    a.code()
    P.qr.svg = real
    link = codes[0]
    print("link", re.sub("k=[^&]+", "k=...", link), flush=True)

    def sheet():
        while not a.peers:
            a.nearby()
            time.sleep(1)
    threading.Thread(target=sheet, daemon=True).start()
    job = phone = None
    if how == "partner":
        job = subprocess.Popen(["swift", "run", "--package-path", IOS, "partner", link, "--local"], stdin=subprocess.PIPE)
    else:
        phone = Phone(*sys.argv[2:5])
        for language in ("en", "zh-Hans"):
            phone.start("--fresh", "-AppleLanguages", f"({language})")
            phone.shot("main-" + language)
        phone.start("--fresh", "--link", link)          # it asks first
        phone.shot("ask")
        phone.start("--local", "--link", link, "--agree")
        phone.shot("agreed", 20)
        print("invitation still good:", a.invite and a.invite in link, a.peers and list(a.names), flush=True)
    try:
        device = until(lambda: next(iter(a.look()[0]), None) or (job and job.poll() and "over"), 240, f"nobody paired; peers {a.peers and list(a.names)}, {a.look()}")
        if device == "over":
            raise SystemExit("FAILED: it ended early")
        print("ready:", a.info(device), flush=True)
        core.helpers[:] = [a]
        T.Site.slow = 0.01
        for n in range(3):
            d = core.Download(core.look_up(T.BASE + "/file.bin")[1], os.path.join(home, str(n)), "always")
            began = time.time()
            d.start()
            if phone and n == 1:
                phone.shot("helping", 1)
            d.thread.join(90)
            with open(d.entries[0].target, "rb") as f:
                same = hashlib.sha256(f.read()).hexdigest() == T.SHA
            print(f"download {n + 1}: {d.stage}, right data {same}, {time.time() - began:.1f} s, bytes {d.bytes}", flush=True)
            if d.stage != "finished" or not same or not d.bytes.get(device):
                raise SystemExit("FAILED")
        if how == "partner":
            a.forget(device)
            time.sleep(2)
        else:
            phone.stop()
            until(lambda: not a.look()[0], 40, "it is still there")
            phone.start("--local")                      # it remembers the computer
            until(lambda: a.look()[0], 90, "it has forgotten the computer")
            phone.shot("paired")
        print("OK")
    finally:
        a.close()
        if how == "partner":
            job.stdin.close()
            job.wait(20)


if __name__ == "__main__":
    main()
