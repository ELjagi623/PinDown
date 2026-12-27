"""Progress on the icon of PinDown: on its button in the taskbar (Windows) or on its icon in the Dock (Mac, see mac.badge).

`Shape` says what is to be seen, `Button` shows it on Windows. Nothing here raises into the caller, takes the focus, or does
anything while nothing changes."""
import ctypes
import sys
import time
import uuid

NONE, BUSY, NORMAL, FAILED, PAUSED = 0, 1, 2, 4, 8        # as Windows counts them (TBPF_*)
WHOLE, SLIVER = 1000, 30
SETTLE = 5              # seconds during which everything is said again after the button may have been made anew


class Shape:
    """(state, thousandths) for what the downloads do. Downloads that were paused or had failed already when PinDown was
    started say nothing, and a failure that the user has had in front of them is not shown any more."""

    def __init__(self):
        self.old = None                 # ids that are not worth showing
        self.last = NONE, 0

    def look(self, running, moving, rest, seen):
        """`running`: [{"done", "size"}]; `moving`: is anything about to download?; `rest`: {id: (status, done, size)} of what
        is paused or has failed; `seen`: the user has the window in front."""
        if self.old is None:
            self.old = set(rest)
        self.old &= set(rest)           # resumed or removed: news again next time
        if seen:
            self.old |= {id for id, (status, *_) in rest.items() if status == "error"}
        if running:
            known = all(r["size"] > 0 for r in running)
            self.last = (NORMAL, _part(sum(r["done"] for r in running), sum(r["size"] for r in running))) if known else (BUSY, 0)
        elif not moving:                # else it is between two downloads: as before
            news = [v for id, v in rest.items() if id not in self.old]
            failed = [v for v in news if v[0] == "error"]
            found = failed or news
            if found:
                part = _part(sum(v[1] for v in found), sum(v[2] for v in found)) if all(v[2] > 0 for v in found) else 0
                self.last = (FAILED, part or WHOLE) if failed else (PAUSED, max(part, SLIVER))    # a bar of nothing is not seen
            else:
                self.last = NONE, 0
        return self.last


def _part(done, size):
    return min(max(int(done * WHOLE / size), 0), WHOLE) if size > 0 else 0


def badge(shape):
    """The same as a few characters, for the icon in the Dock."""
    state, part = shape
    return "" if state == NONE else "…" if state == BUSY else "!" if state == FAILED else "‖" if state == PAUSED else f"{part // 10}%"


class Button:
    """The button of one window in the taskbar (ITaskbarList3). `window()` gives its handle. One thread calls `show`.

    Windows makes the button anew when a hidden window is shown and when the Explorer starts again, and a new one knows
    nothing: then it is told everything once more."""

    def __init__(self, window):
        self.window, self.list, self.sent, self.there, self.until = window, None, (NONE, 0), None, 0.0
        self.results = []               # the HRESULTs of the last time, for tests

    def again(self):
        """The window has just been shown."""
        self.until = time.monotonic() + SETTLE

    def show(self, shape):
        try:
            self._show(shape)
        except Exception:               # an ornament must never disturb anything
            self.list = None

    def _show(self, shape):
        if shape == (NONE, 0) == self.sent:
            return
        user = ctypes.windll.user32
        user.FindWindowW.restype = ctypes.c_void_p
        hwnd = self.window()
        there = bool(user.IsWindowVisible(ctypes.c_void_p(hwnd))), user.FindWindowW("Shell_TrayWnd", None)
        if there != self.there:
            if self.there and there[1] != self.there[1]:
                self.list = None        # it talks to the taskbar that is gone
            self.there = there
            self.again()
        if shape == self.sent and time.monotonic() >= self.until:
            return
        self.list = self.list or _TaskbarList()
        state, part = shape
        self.results = [self.list.state(hwnd, state)]
        if state not in (NONE, BUSY):
            self.results.append(self.list.value(hwnd, part, WHOLE))
        self.sent = shape


class _TaskbarList:
    """As much of the COM object TaskbarList as is needed, without further packages."""

    def __init__(self):
        ole = ctypes.OleDLL("ole32") if sys.platform == "win32" else None
        try:
            ole.CoInitializeEx(None, 2)
        except OSError:                 # this thread was set up already, in another way
            pass
        guid = lambda text: (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)
        self.it = ctypes.c_void_p()
        ole.CoCreateInstance(guid("56FDF344-FD6D-11d0-958A-006097C9A090"), None, 1, guid("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF"),
                             ctypes.byref(self.it))
        self._call(3, ())               # HrInit

    def _call(self, number, kinds, *args):
        table = ctypes.cast(self.it, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *kinds)(table[number])(self.it, *args)

    def state(self, hwnd, flags):
        return self._call(10, (ctypes.c_void_p, ctypes.c_int), hwnd, flags)

    def value(self, hwnd, done, whole):
        return self._call(9, (ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint64), hwnd, done, whole)
