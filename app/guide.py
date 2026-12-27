"""Helps the user to connect a browser: which ones are there, the folder of the extension, and the small window with the steps.

Browsers let nobody but their user load an extension that is not from their store, and they do not open their extensions page
for other programs. So PinDown opens the browser, puts what has to be pasted into the clipboard, shows where to click, and
notices by itself when the extension calls."""
import base64
import ctypes
import filecmp
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib

import webview

from . import core

MAC = sys.platform == "darwin"
BROWSERS = {"edge": {"name": "Microsoft Edge", "short": "Edge", "address": "edge://extensions", "exe": "msedge.exe", "app": "Microsoft Edge.app",
                     "link": "MSEdge"},
            "chrome": {"name": "Google Chrome", "short": "Chrome", "address": "chrome://extensions", "exe": "chrome.exe", "app": "Google Chrome.app",
                       "link": "Chrome"}}
SIZE = (400, 582)
GAP = 16
# The page of PinDown's extension in Microsoft Edge Add-ons. While it is empty, Edge loads the folder like Chrome does.
# Set it together with bridge.STORE, the ID at the end of this address.
STORE = ""


# ---------------------------------------------------------------- browsers

def _registry(root, key, name=None):
    import winreg
    try:
        with winreg.OpenKey(getattr(winreg, root), key) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return ""


def _where(browser):
    """The program of a browser, or ""."""
    b = BROWSERS[browser]
    if core.WINDOWS:
        places = [_registry(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{b['exe']}").strip('"')
                  for root in ("HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE")]
    elif MAC:
        places = [os.path.join(folder, b["app"]) for folder in ("/Applications", os.path.expanduser("~/Applications"))]
    else:
        places = [shutil.which(n) or "" for n in {"edge": ("microsoft-edge",), "chrome": ("google-chrome", "chromium")}[browser]]
    return next((p for p in places if p and os.path.exists(p)), "")


def _usual():
    """Which of them opens web pages on this computer, or ""."""
    try:
        if core.WINDOWS:
            program = _registry("HKEY_CURRENT_USER", r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice", "ProgId")
            return next((i for i, b in BROWSERS.items() if program.startswith(b["link"])), "")
        if MAC:
            from AppKit import NSWorkspace
            from Foundation import NSURL
            app = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.URLWithString_("https://example.com"))
            return next((i for i, b in BROWSERS.items() if app and os.path.basename(str(app.path())) == b["app"]), "")
    except Exception:                           # then simply the first one
        pass
    return ""


def browsers():
    """{"edge": program, ...} of those that are installed, the one the user normally uses first."""
    usual = _usual()
    found = {i: _where(i) for i in BROWSERS}
    return {i: found[i] for i in sorted(found, key=lambda i: i != usual) if found[i]}


def _png(handle):
    """A Windows icon as a PNG file. Not with .NET: the tray icon loads parts of it at the same moment in another thread, and
    now and then that ended the program at its first start."""
    class Info(ctypes.Structure):
        _fields_ = [("icon", ctypes.c_int), ("x", ctypes.c_uint), ("y", ctypes.c_uint), ("mask", ctypes.c_void_p), ("color", ctypes.c_void_p)]
    user, gdi, info = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32"), Info()
    user.GetDC.restype = ctypes.c_void_p
    if not user.GetIconInfo(handle, ctypes.byref(info)):
        raise OSError
    screen = ctypes.c_void_p(user.GetDC(None))
    try:
        n = 64
        head = ctypes.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, n, -n, 1, 32, 0, 0, 0, 0, 0, 0), 40)
        dots = ctypes.create_string_buffer(n * n * 4)
        if gdi.GetDIBits(screen, ctypes.c_void_p(info.color), 0, n, dots, head, 0) != n:
            raise OSError
    finally:
        user.ReleaseDC(None, screen)
        for bitmap in (info.mask, info.color):
            gdi.DeleteObject(ctypes.c_void_p(bitmap))
    dots = bytearray(dots.raw)
    dots[0::4], dots[2::4] = dots[2::4], dots[0::4]             # Windows begins with blue
    if not any(dots[3::4]):                                     # an old icon that knows nothing of transparency
        dots[3::4] = b"\xff" * (n * n)
    rows = b"".join(b"\0" + dots[i:i + n * 4] for i in range(0, len(dots), n * 4))
    part = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b"")


def icon(program):
    """The browser's own picture, taken from the installed program, as an address for <img>; "" if that does not work."""
    try:
        if core.WINDOWS:
            handle, number = ctypes.c_void_p(), ctypes.c_uint()
            if ctypes.windll.user32.PrivateExtractIconsW(program, 0, 64, 64, ctypes.byref(handle), ctypes.byref(number), 1, 0) != 1 or not handle:
                return ""
            try:
                data = _png(handle)
            finally:
                ctypes.windll.user32.DestroyIcon(handle)
        elif MAC:
            from AppKit import NSBitmapImageRep, NSWorkspace
            picture = NSWorkspace.sharedWorkspace().iconForFile_(program)
            picture.setSize_((64, 64))
            data = bytes(NSBitmapImageRep.imageRepWithData_(picture.TIFFRepresentation()).representationUsingType_properties_(4, {}))
        else:
            return ""
        return "data:image/png;base64," + base64.b64encode(data).decode()
    except Exception:                           # an ornament
        return ""


def start(program, address=None):
    """Open a new window of the browser. The keyboard is in its address bar then. With an address: open that. Returns whether
    it worked."""
    # The browser lives longer than PinDown and starts other programs: it must not inherit what our bootloader left.
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI_", "_MEIPASS"))}
    try:
        subprocess.Popen(["open", "-na", program, "--args", address or "--new-window"] if MAC else [program, address or "--new-window"], env=clean, close_fds=True)
        return True
    except OSError:
        return False


def _corner():
    """Where the small window belongs: the lower right corner. What has to be clicked lies elsewhere on the extensions pages of
    both browsers."""
    if core.WINDOWS:
        u, area = ctypes.windll.user32, (ctypes.c_long * 4)()
        u.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)         # without the taskbar
        right, bottom = (n * 96 // u.GetDpiForSystem() for n in area[2:])
    else:
        screen = webview.screens[0]
        right, bottom = screen.width, screen.height - 84                # above the Dock
    return max(0, right - SIZE[0] - GAP), max(0, bottom - SIZE[1] - GAP)


# ---------------------------------------------------------------- the folder of the extension

def folder():
    """Browsers load the extension from its folder at every start. This one stays where it is when the program is moved,
    updated or, on a Mac, opened from the disk image."""
    return os.path.join(core.HOME, "extension")


def _files(root):
    return {os.path.relpath(os.path.join(at, f), root) for at, _, names in os.walk(root) for f in names}


def lay_out(source, only_if_there=False):
    """Copy the extension that came with this program to its folder. Changes only what differs. Returns the folder."""
    target = folder()
    if only_if_there and not os.path.isdir(target):
        return target
    new = _files(source)
    # The manifest comes last: it names the version, and the others must be there by then.
    for name in sorted(new, key=lambda n: n == "manifest.json"):
        a, b = os.path.join(source, name), os.path.join(target, name)
        if os.path.isfile(b) and filecmp.cmp(a, b, shallow=False):
            continue
        os.makedirs(os.path.dirname(b), exist_ok=True)
        shutil.copyfile(a, b + ".new")
        os.replace(b + ".new", b)
    for name in _files(target) - new:
        os.remove(os.path.join(target, name))
    return target


# ---------------------------------------------------------------- what the pages can ask for

def language():
    """The language of the system, for the first start."""
    try:
        if core.WINDOWS:
            return "zh" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 4 else "en"
        if MAC:
            from Foundation import NSLocale
            return "zh" if str(NSLocale.preferredLanguages()[0]).startswith("zh") else "en"
    except Exception:
        pass
    return "en"


class Guide:
    """A part of `window.Api`. Settings: "guide" is "on" once the question of the first start was answered,
    "browsers" names those whose extension has called."""

    _source = _page = ""                        # the extension in the program; the page of the small window
    _small = None                               # the small window
    _asked = 0.0                                # when it was opened, or another browser was chosen
    _before = ()                                # who was connected by then
    _calls = {}                                 # browser: when its extension called last

    def _connected(self):
        return [b for b in self._settings["browsers"].split(",") if b in BROWSERS]

    def _lay_out(self, only_if_there=False):
        try:
            return lay_out(self._source, only_if_there)
        except OSError:                         # no room, or a file is in use: the one in the program does as well
            return self._source

    def _browser_called(self, browser):
        """The extension of this browser has just called."""
        if browser not in BROWSERS:
            return
        self._calls = {**self._calls, browser: time.time()}
        known = self._connected()
        if browser not in known:
            self.set("browsers", ",".join([*known, browser]))
            if self._main:                      # not here: the extension waits for its answer
                threading.Thread(target=self._tell, args=("window.browsersChanged && browsersChanged()",), daemon=True).start()

    def guide_first(self):
        """Ask at the start? {"browsers": [icon, ...]}, or None."""
        s = self._settings
        if s["guide"] == "on" or s["browser_seen"] == "on":
            return None
        found = browsers()
        return {"browsers": [icon(p) for p in found.values()]} if found else None

    def guide_answered(self):
        self.set("guide", "on")

    def guide_open(self):
        """Show the small window with the steps. It stays above the browser."""
        self.set("guide", "on")
        self._asked, self._before = time.time(), self._connected()
        if self._small:
            self._small.set_title(self._t("guide"))
            self._small.show()
            self._small.restore()
            self._small.evaluate_js("begin()")
            return
        from .window import LOOKS, _dress, _look_in
        x, y = _corner()
        window = self._small = webview.create_window(self._t("guide"), _look_in(self._page, self._dark()), js_api=self, width=SIZE[0], height=SIZE[1], x=x, y=y,
                                                     resizable=False, on_top=True, background_color=LOOKS[self._dark()][0])
        window.events.before_show += lambda: self._prepare(window)

        def closed():
            self._small = None
        window.events.closed += closed

        window.events.shown.wait(10)            # by now it may have been shown already, so no handler
        _dress(window, dark=self._dark())

    def guide_browsers(self):
        """For the small window: the browsers, the one to begin with first. Without any, both are shown."""
        found = browsers()
        connected = self._connected()
        order = sorted(found or BROWSERS, key=lambda i: i in connected)
        return {"browsers": [{"id": i, "name": BROWSERS[i]["name"], "short": BROWSERS[i]["short"], "address": BROWSERS[i]["address"],
                              "icon": icon(found[i]) if found else "", "here": i in found, "connected": i in connected,
                              "store": STORE if i == "edge" else ""} for i in order],
                "path": self._lay_out(), "ask_browser": self._settings["ask_browser"]}

    def guide_start(self, browser, store=False):
        """Open the browser, with `store` at the page of the extension. False: it is not there or does not start."""
        program = browsers().get(browser)
        return bool(program and start(program, STORE if store and browser == "edge" else None))

    def guide_done(self, browser):
        """Asked every second: whose extension has called since the guide was opened? The chosen browser, or one that is new."""
        new = [b for b, at in self._calls.items() if at > self._asked and (b == browser or b not in self._before)]
        return browser if browser in new else new[0] if new else None

    def guide_again(self):
        """Now for another browser."""
        self._asked, self._before = time.time(), self._connected()

    def guide_folder(self):
        """Show the folder of the extension."""
        path = self._lay_out()
        subprocess.Popen(["open", "-R", path] if MAC else f'explorer /select,"{path}"' if core.WINDOWS else ["xdg-open", os.path.dirname(path)])

    def guide_close(self):
        if self._small:
            self._small.destroy()
