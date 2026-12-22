"""The real PinDown and the Swift part of the iPhone app, on one Mac: pair with the code, then download together.
Run on a Mac: python tests/with_apple.py partner | simulator <udid>"""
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
    if how == "partner":
        job = subprocess.Popen(["swift", "run", "--package-path", IOS, "partner", link, "--local"], stdin=subprocess.PIPE)
    else:
        job = subprocess.Popen(["xcodebuild", "test-without-building", "-project", os.path.join(IOS, "PinDown.xcodeproj"), "-scheme", "PinDown",
                                "-destination", f"id={sys.argv[2]}", "-derivedDataPath", os.path.join(IOS, "build"),
                                "-resultBundlePath", os.path.join(IOS, "build", "pairing.xcresult"),
                                "-only-testing:PinDownUITests/ScreenTests/testPairsWithTheComputer"],
                               env={**os.environ, "TEST_RUNNER_PINDOWN_LINK": link})
    try:
        device = until(lambda: next(iter(a.look()[0]), None) or (job.poll() and "over"), 240, f"nobody paired; peers {a.peers and list(a.names)}, {a.look()}")
        if device == "over":
            raise SystemExit("FAILED: it ended early")
        print("ready:", a.info(device), flush=True)
        core.helpers[:] = [a]
        T.Site.slow = 0.01
        for n in range(3):
            d = core.Download(core.look_up(T.BASE + "/file.bin")[1], os.path.join(home, str(n)), "always")
            began = time.time()
            d.start()
            d.thread.join(90)
            with open(d.entries[0].target, "rb") as f:
                same = hashlib.sha256(f.read()).hexdigest() == T.SHA
            print(f"download {n + 1}: {d.stage}, right data {same}, {time.time() - began:.1f} s, bytes {d.bytes}", flush=True)
            if d.stage != "finished" or not same or not d.bytes.get(device):
                raise SystemExit("FAILED")
        if how == "partner":
            a.forget(device)
            time.sleep(2)
        elif job.wait(200):
            raise SystemExit("FAILED: the app's own test")
        print("OK")
    finally:
        a.close()
        if how == "partner":
            job.stdin.close()
            job.wait(20)


if __name__ == "__main__":
    main()
