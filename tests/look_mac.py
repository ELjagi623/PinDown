"""Drives the real window on a Mac with private settings and takes pictures. Run on a Mac: python tests/look_mac.py <folder for pictures>"""
import faulthandler
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import core

OUT, HOME = os.path.abspath(sys.argv[1]), tempfile.mkdtemp()
os.makedirs(OUT, exist_ok=True)
core.HOME = os.path.join(HOME, ".pindown")
core.downloads_folder = lambda: HOME
from app import mac, peers as P, web, window as W

# Only within this Mac: for the real network macOS asks the user first.
Real = P.Peers


class Peers(Real):
    def __init__(self, path=None, ports=P.PORTS):
        super().__init__(path, places={"127.0.0.1": "127.0.0.1"}, ports=ports)


P.Peers = Peers


def loud(f, *a):
    """macOS swallows what goes wrong on the main thread."""
    def run():
        try:
            f(*a)
        except Exception:
            traceback.print_exc()
            bad.append("error on the main thread")
            raise
    later(run)


later, mac.AppHelper.callAfter = mac.AppHelper.callAfter, loud
W.SETTINGS = os.path.join(core.HOME, "settings.json")
bad = []


def check(what, good):
    print("ok  " if good else "BAD ", what, flush=True)
    if not good:
        bad.append(what)


def until(f, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        try:
            r = f()
        except Exception:
            r = None
        if r:
            return r
        time.sleep(0.2)


def shot(name):
    time.sleep(0.8)
    subprocess.run(["screencapture", "-x", os.path.join(OUT, name + ".png")])


def drive(api, hidden):
    main = api._main
    js = main.evaluate_js
    seen = lambda: bool(main.native.isVisible())
    check("the page has loaded", until(lambda: js("typeof settings") == "object" and js("settings.language")))
    check("the icon is in the menu bar", until(lambda: api._tray))
    check("window " + ("stays hidden" if hidden else "is shown"), seen() != hidden)
    if hidden:
        api._show()
        check("it opens from the menu bar", until(seen))
        return
    print("networks", web.networks(), "cost", repr(P.cost("")), "low", P._battery_low())
    check("a network was found", bool(web.networks()))
    check("words for the Mac", js("t('trash')") == "Move to Trash")
    shot("1-window")
    js("$('#open-settings').click()")
    shot("2-settings")
    js("$('[name=page][value=devices]').click()")
    b = P.Peers(os.path.join(HOME, "b.json"), ports=range(47361, 47364))
    b.name = "Windows PC"
    b.nearby()
    js("$('#add-device').click()")
    check("another computer is found", until(lambda: b.nearby() and "Windows PC" in js("$('#nearby').textContent")))
    shot("3-nearby")
    js("$('#nearby button').click()")
    check("both show digits", until(lambda: b.pairing["state"] == "code" and js("$('#digits').textContent").replace(" ", "") == b.pairing["code"]))
    shot("4-digits")
    b.answer(True)
    js("$('#pair-yes').click()")
    check("paired", until(lambda: b.pairing["state"] == "done" and b.id in api._ways["lan"].peers))
    check("they are connected", until(lambda: api._ways["lan"].status(b.id) == "phone_ready"))
    js("closeSheet($('#pair'))")
    time.sleep(1)
    shot("5-devices")
    js("closeSheet($('#settings'))")
    subprocess.run(["pbcopy"], input=b"hello from the test")
    check("the clipboard can be read", until(lambda: W._clipboard() == "hello from the test"))
    mark = W._clipboard_mark()
    subprocess.run(["pbcopy"], input=b"again")
    check("a change is noticed", until(lambda: W._clipboard_mark() != mark))
    path = os.path.join(HOME, "PinDown test.txt")
    open(path, "w").close()
    check("the Trash works", W._to_recycle_bin([path]) and not os.path.exists(path))
    api._closing()
    check("closing hides the window", until(lambda: not seen()))
    check("and a card says so", until(lambda: api._corner.native.isVisible()))
    f, s = api._corner.native.frame(), mac.NSScreen.mainScreen().frame()
    check("the card is on the screen", 0 <= f.origin.x and f.origin.x + f.size.width <= s.size.width and f.origin.y > s.size.height / 2)
    shot("6-card")
    api.card_close()
    check("the card leaves", until(lambda: not api._corner.native.isVisible()))
    api._pop("browser", 30, title="PinDown test.zip", count=1, size=1000, others=[], copy=True)
    high = lambda: api._corner.native.frame().size.height
    check("the card with other programs is higher", until(lambda: api._corner.native.isVisible() and high() == W.CARD_MORE[1]))
    check("and has its row", until(lambda: api._corner.evaluate_js("!document.querySelector('#others').hidden")))
    shot("7-card-others")
    api.card_close()
    check("that card leaves", until(lambda: not api._corner.native.isVisible()))
    api._show()
    check("the window comes back", until(seen))
    b.close()


ref, A = [], W.Api


class Api(A):
    def __init__(self):
        super().__init__()
        ref.append(self)


W.Api = Api


def body():
    began = time.time()
    api = until(lambda: ref and ref[0]._corner and ref[0], 30)
    print(f"started after {time.time() - began:.1f} s", flush=True)
    if not api:                             # say as much as possible about what it waits for
        import webview
        for w in webview.windows:
            print("window", w.title, w.real_url, {e: getattr(w.events, e).is_set() for e in ("before_show", "shown", "before_load", "loaded")}, w.native)
        sys.stdout.flush()
        faulthandler.dump_traceback(all_threads=True)
        shot("stuck")
        print("FAILED: does not start", flush=True)
        os._exit(2)
    try:
        drive(api, "--background" in sys.argv)
    except Exception:
        traceback.print_exc()
        bad.append("error")
    time.sleep(2)                           # what still asks a page something must be done before the pages go
    print("OK" if not bad else f"FAILED {bad}", flush=True)
    api.quit()


threading.Thread(target=body, daemon=True).start()
threading.Timer(100, lambda: (print("FAILED: does not end", flush=True), os._exit(3))).start()
W.main()
os._exit(1 if bad else 0)
