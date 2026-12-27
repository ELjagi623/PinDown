"""What PinDown needs from macOS besides its window: the icon in the menu bar, the Dock, the clipboard, the small card.

Everything that touches windows runs on the main thread through `AppHelper.callAfter`."""
import os
import re
import socket
import subprocess
import threading

import objc
from AppKit import NSAppearance, NSApplication, NSImage, NSMenu, NSMenuItem, NSPasteboard, NSScreen, NSStatusBar
from Foundation import NSURL, NSAppleEventManager, NSFileManager, NSMakePoint, NSMakeSize, NSObject, NSUserDefaults
from PyObjCTools import AppHelper

HERE = os.path.dirname(os.path.abspath(__file__))
QUIT_REASON = int.from_bytes(b"why?", "big")        # macOS sets this when the user logs out or shuts down
GAP = 16

# Python's web servers ask the network for the name of this computer before they start. That can take half a minute here,
# and the window, which gets its page from such a server, stayed white.
socket.getfqdn = lambda name="": name or "localhost"


def in_dock(on):
    """A program without a window needs no place in the Dock; its icon in the menu bar stays."""
    def change():
        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(0 if on else 1)
        if on:
            app.activateIgnoringOtherApps_(True)
    AppHelper.callAfter(change)


def badge(words):
    """A few characters on the icon in the Dock: how far the downloads are. "": none."""
    AppHelper.callAfter(lambda: NSApplication.sharedApplication().dockTile().setBadgeLabel_(words or None))


def dark():
    """Does the user want programs to be dark at the moment? Asked from any thread, also before there is a window."""
    return NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle") == "Dark"


def look(name):
    """"system", "light" or "dark", for all windows and their pages."""
    kind = {"light": "NSAppearanceNameAqua", "dark": "NSAppearanceNameDarkAqua"}.get(name)
    AppHelper.callAfter(NSApplication.sharedApplication().setAppearance_, kind and NSAppearance.appearanceNamed_(kind))


def room():
    """The height that is free on the screen."""
    return NSScreen.mainScreen().visibleFrame().size.height


def keep_place(window):
    """macOS remembers where the window was, and puts it on a screen that is there."""
    def keep():
        window.native.setFrameUsingName_("PinDown")
        window.native.setFrameAutosaveName_("PinDown")
    AppHelper.callAfter(keep)


def zoom(window, factor):
    def change():
        view = window.native.contentView()
        for v in (view, *view.subviews()):
            if v.respondsToSelector_("setPageZoom:"):
                v.setPageZoom_(factor)
    AppHelper.callAfter(change)


def in_front(window):
    return bool(NSApplication.sharedApplication().isActive() and window.native.isVisible() and not window.native.isMiniaturized())


def card_in(window):
    """Show the card in the upper right corner, where macOS has its own notifications. The keyboard stays where it is."""
    def show():
        w = window.native
        area, size = NSScreen.mainScreen().visibleFrame(), w.frame().size
        w.setFrameOrigin_(NSMakePoint(area.origin.x + area.size.width - size.width - GAP, area.origin.y + area.size.height - size.height - GAP))
        w.orderFrontRegardless()
    AppHelper.callAfter(show)


def card_out(window):
    AppHelper.callAfter(window.native.orderOut_, None)


def clipboard_mark():
    return NSPasteboard.generalPasteboard().changeCount()


def clipboard_private():
    """Password managers mark what they copy, see nspasteboard.org."""
    return any(t in ("org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType") for t in NSPasteboard.generalPasteboard().types() or ())


def clipboard():
    return str(NSPasteboard.generalPasteboard().stringForType_("public.utf8-plain-text") or "").strip()


def trash(paths):
    move = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_
    return all([move(NSURL.fileURLWithPath_(p), None, None)[0] for p in paths])


def networks():
    """[(address, "address/mask")] of the real network connections: en0, en1, ... No VPN and no bridge."""
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for block in re.split(r"\n(?=\w)", out):
        name, a = block.partition(":")[0], re.search(r"\binet ([\d.]+) netmask 0x([0-9a-f]{8})", block)
        if re.fullmatch(r"en\d+", name) and a and "status: inactive" not in block and not a[1].startswith("169.254."):
            found.append((a[1], f"{a[1]}/{bin(int(a[2], 16)).count('1')}"))
    return found


def listen(show, leave, ready_to_end):
    """Clicks on the icon in the Dock, and the ways to quit. `leave()` asks the user if something is still running;
    `ready_to_end(now)` says whether PinDown may end; `now`: the computer shuts down, so save at once."""
    from webview.platforms.cocoa import BrowserView

    class AppDelegate(objc.Category(BrowserView.AppDelegate)):
        def application_openURLs_(self, app, urls):     # a pindown: link: it only shows PinDown, what it says is not read
            threading.Thread(target=show, daemon=True).start()

        def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
            threading.Thread(target=show, daemon=True).start()
            return True

        def applicationShouldTerminate_(self, app):
            event = NSAppleEventManager.sharedAppleEventManager().currentAppleEvent()
            if ready_to_end(event is not None and event.attributeDescriptorForKeyword_(QUIT_REASON) is not None):
                return 1
            threading.Thread(target=leave, daemon=True).start()
            return 0


class PinDownMenu(NSObject):
    def menuNeedsUpdate_(self, menu):
        for key, item in self.items:
            words, enabled, ticked = self.entry(key)
            item.setTitle_(words)
            item.setEnabled_(enabled)
            item.setState_(1 if ticked else 0)

    def press_(self, item):
        threading.Thread(target=self.acts[item.tag()], daemon=True).start()


class Tray:
    """The icon in the menu bar. Make it on the main thread. `entries`: [(key, action or None)]; `entry(key)`: (words, enabled, ticked)."""

    def __init__(self, entries, entry):
        self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(-1)
        picture = NSImage.alloc().initWithContentsOfFile_(os.path.join(HERE, "ui", "menubar.png"))
        picture.setSize_(NSMakeSize(18, 18))
        picture.setTemplate_(True)              # macOS colours it to suit the bar
        self.item.button().setImage_(picture)
        self.menu, self.owner, self.text = NSMenu.alloc().init(), PinDownMenu.alloc().init(), ""
        self.menu.setAutoenablesItems_(False)
        self.owner.items, self.owner.acts, self.owner.entry = [], [], entry
        for key, f in entries:
            if not key:
                self.menu.addItem_(NSMenuItem.separatorItem())
                continue
            line = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(entry(key)[0], "press:" if f else None, "")
            line.setTarget_(self.owner)
            line.setTag_(len(self.owner.acts))
            self.owner.acts.append(f)
            self.owner.items.append((key, line))
            self.menu.addItem_(line)
        self.menu.setDelegate_(self.owner)
        self.item.setMenu_(self.menu)

    def tip(self, text):
        if text != self.text:
            self.text = text
            AppHelper.callAfter(self.item.button().setToolTip_, text)

    def remove(self):
        AppHelper.callAfter(NSStatusBar.systemStatusBar().removeStatusItem_, self.item)
