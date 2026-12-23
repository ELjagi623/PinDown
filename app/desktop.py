"""What PinDown shows on the desktop besides its window: the floating ball and the sliding card.

The drawing and the movement are done by native/Ball.cs, BallScene.cs and Card.cs. Every function here returns at
once, may be called from any thread, and does nothing where there is no ball (not Windows, or no DLL).
"""
import atexit
import ctypes
import json
import os
import sys
import threading

from . import core

WINDOWS = os.name == "nt"
HERE = getattr(sys, "_MEIPASS", None)
HERE = os.path.join(HERE, "app") if HERE else os.path.dirname(os.path.abspath(__file__))
DLL = os.path.join(HERE, "native", "PinDown.Native.dll")
AWAY = 0                    # tests move everything this far to the side, out of the user's sight

_lock = threading.Lock()
_parts, _tried = None, False
_callback, _listener = None, None
_words, _language = {}, None


def _native():
    """(Ball, Card) or None."""
    global _parts, _tried
    with _lock:
        if not _tried:
            _tried = True
            try:
                if WINDOWS and os.path.exists(DLL):
                    core.load_dotnet().AddReference(DLL)
                    from PinDown import Ball, Card
                    Ball.Away = Card.Away = AWAY
                    _parts = Ball, Card
                    atexit.register(Ball.Close)
            except Exception:           # .NET is missing or blocked: PinDown works without the extras
                _parts = None
        return _parts


def _say(language):
    """The menu of the ball in the language of the program."""
    global _language
    if language == _language:
        return
    if not _words:
        with open(os.path.join(HERE, "strings.json"), encoding="utf-8") as f:
            _words.update(json.load(f))
    t = _words.get(language) or _words["en"]
    from System import Array, String
    _parts[0].Words = Array[String]([t["ball_open"], t["pause_all"], t["ball_hide"]])
    _language = language


# ---------------------------------------------------------------- the ball

def ball_update(data):
    """Show the ball, or bring it up to date. Call it about once a second while something downloads.

    speed: bytes/s; fraction: 0..1 or None; left: seconds or None; language: "en" or "zh"; paused: True greys the water.
    devices: [{"name", "color": "#RRGGBB", "speed"}], the computer first, then only the devices that help right now.
    When no call comes for 25 seconds the ball disappears.
    """
    parts = _native()
    if not parts:
        return
    try:
        language = "zh" if data.get("language") == "zh" else "en"
        _say(language)
        number = lambda v: "-1" if v is None else repr(float(v))
        plain = lambda s: str(s or "").replace("\t", " ").replace("\n", " ")
        lines = ["\t".join((repr(float(data.get("speed") or 0)), number(data.get("fraction")), number(data.get("left")),
                            "1" if data.get("paused") else "0", language))]
        lines += ["\t".join((plain(d.get("color")), repr(float(d.get("speed") or 0)), plain(d.get("name"))))
                  for d in data.get("devices") or ()]
        parts[0].Update("\n".join(lines))
    except Exception:                   # an ornament must never disturb a download
        pass


def ball_finish():
    """Everything is done: fill up, turn green, tick, disappear. Nothing happens when no ball is on the screen."""
    if _native():
        _parts[0].Finish()


def ball_hide():
    """Disappear without the tick (stopped, failed, switched off). Does not cut a finish short."""
    if _native():
        _parts[0].Hide()


def dark(on):
    """The ball and its menu suit the look of the program. `on`: is it dark?"""
    if WINDOWS:
        try:                            # what Windows' own programs use for their menus; it has no name, only numbers
            theme = ctypes.WinDLL("uxtheme")
            if sys.getwindowsversion().build >= 18362:
                theme[135](2 if on else 3)
                theme[136]()
        except (AttributeError, OSError):
            pass
    try:
        if _native():
            _parts[0].Dark = bool(on)
    except Exception:                   # an older DLL
        pass


def ball_place(place):
    """Put the ball where the user left it: the setting `ball_place`, "x,y" or ""."""
    try:
        x, y = (int(v) for v in place.split(","))
    except (ValueError, AttributeError):
        return
    if _native():
        _parts[0].Place(x, y)


def ball_events(callback):
    """`callback` gets "open", "pause", "hide" or ("moved", x, y), on a thread of its own."""
    global _callback, _listener
    _callback = callback
    if not _native() or _listener:
        return
    from System import Action, Int32, String

    def tell(what, x, y):
        if _callback:
            _callback(("moved", x, y) if what == "moved" else str(what))
    _listener = Action[String, Int32, Int32](tell)
    _parts[0].Event = _listener


# ---------------------------------------------------------------- the card

def _handle(window):
    return window.native.Handle.ToInt64()


def card_in(window):
    """Slide the card in from the right, without taking the keyboard. A card on its way out turns round."""
    try:
        if _native():
            _parts[1].In(_handle(window))
        elif WINDOWS:
            _stand(window)
        else:
            window.show()
    except Exception:                   # the window is closing
        pass


def card_out(window):
    """Slide it out again and hide it."""
    try:
        if _native():
            _parts[1].Out(_handle(window))
        elif WINDOWS:
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(_handle(window)), 0)
        else:
            window.hide()
    except Exception:
        pass


def _stand(window):
    """Without the DLL: simply appear in the corner."""
    u, h = ctypes.windll.user32, ctypes.c_void_p(_handle(window))
    area, r = (ctypes.c_long * 4)(), (ctypes.c_long * 4)()
    u.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)
    u.GetWindowRect(h, ctypes.byref(r))
    gap = 16 * u.GetDpiForWindow(h) // 96
    u.SetWindowPos(h, ctypes.c_void_p(-1), area[2] - (r[2] - r[0]) - gap + AWAY, area[3] - (r[3] - r[1]) - gap, 0, 0, 0x51)
