"""Lets Steam download through all devices: tells it about the gate, see gate.py, and watches what it does.

Steam has a setting for a "local content cache", @sForceLocalContentCache. It takes it over while it is running: steam.exe,
started once more, hands its words to the Steam that is there and ends. Nothing is written anywhere, and Steam forgets the setting
when it ends, so it is told again whenever it was started. Steam looks at the setting when it makes its list of servers, which it
does before a download but not for one that is running.

What Steam makes of it is read from the logs it writes for itself. If it does not know the setting any more, or nothing works
here, it downloads as always; the user is told once. Steam is never started, closed or restarted from here, and its files are only
read. Windows only: whether Steam on a Mac takes the setting in the same way is not known, and there a second start might open a
second Steam."""
import ctypes
import glob
import os
import re
import subprocess
import threading
import time
from collections import deque

from . import core

NAME = "@sForceLocalContentCache"
PORTS = (*range(48700, 48710), 0)       # the first that is free; the same again after a crash, when Steam still knows it
STARTED = 60                    # seconds after which a Steam that has not said so counts as ready
ANSWER = 15                     # seconds for Steam to take the setting
AFTER = 5                       # seconds a download has to take before other devices are called, as long as they are "automatic"
SHOWN = 15                      # seconds without a piece until the window says no more that Steam downloads
LINGER = 75                     # seconds without a piece until the gate may close, see `_part`; Steam closes its connections after 61
STAY = 120                      # seconds without a piece until the other devices may rest
APART = 10                      # seconds until a download that does not come here is worth a word
SIGN = 90                       # seconds; a Steam that downloads writes its speed into the log every minute
SPAN = 5                        # seconds over which the speed is measured
TAIL = 1 << 20                  # bytes of an old log that are read


def possible():
    return core.WINDOWS


class Client:
    """The Steam on this computer (Windows): where it is, whether it runs, and how to tell it something."""

    def __init__(self):
        self.exe = self.folder = ""

    def find(self):
        """Is it installed?"""
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                exe = os.path.normpath(str(winreg.QueryValueEx(k, "SteamExe")[0]))
        except OSError:
            exe = ""
        self.exe = exe if exe.lower().endswith(".exe") and os.path.isfile(exe) else ""
        self.folder = os.path.dirname(self.exe)
        return bool(self.exe)

    def alive(self):
        """(process, when it began) of the Steam that belongs to this user, or None."""
        class Entry(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint32), ("usage", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("heap", ctypes.c_size_t),
                        ("module", ctypes.c_uint32), ("threads", ctypes.c_uint32), ("parent", ctypes.c_uint32), ("base", ctypes.c_long),
                        ("flags", ctypes.c_uint32), ("name", ctypes.c_wchar * 260)]
        k = ctypes.WinDLL("kernel32")
        k.CreateToolhelp32Snapshot.restype = k.OpenProcess.restype = ctypes.c_void_p
        all, e, found = ctypes.c_void_p(k.CreateToolhelp32Snapshot(2, 0)), Entry(ctypes.sizeof(Entry)), []
        if all.value in (None, ctypes.c_void_p(-1).value):
            return None
        try:
            more = k.Process32FirstW(all, ctypes.byref(e))
            while more:
                if e.name.lower() == os.path.basename(self.exe).lower():
                    found.append(e.pid)
                more = k.Process32NextW(all, ctypes.byref(e))
        finally:
            k.CloseHandle(all)
        mine, its = ctypes.c_uint32(), ctypes.c_uint32()
        k.ProcessIdToSessionId(os.getpid(), ctypes.byref(mine))
        best = None
        for pid in found:
            p = ctypes.c_void_p(k.OpenProcess(0x1000, False, pid))
            if not p.value:
                continue
            try:
                path, size, times = ctypes.create_unicode_buffer(1024), ctypes.c_uint32(1024), [ctypes.c_uint64() for _ in range(4)]
                k.ProcessIdToSessionId(pid, ctypes.byref(its))
                if its.value == mine.value and k.QueryFullProcessImageNameW(p, 0, path, ctypes.byref(size)) \
                        and os.path.normcase(path.value) == os.path.normcase(self.exe) and k.GetProcessTimes(p, *map(ctypes.byref, times)):
                    one = pid, times[0].value / 1e7 - 11644473600
                    best = min(best or one, one, key=lambda x: x[1])        # one that was started just now only passes something on
            finally:
                k.CloseHandle(p)
        return best

    def command(self, value):
        """The words must be one argument that ends with a space: Steam puts quotes around what has an @ in it, and without the
        space the last one sticks to the value. "-silent": Steam's window stays as it is, or it would come to the front."""
        return f'"{self.exe}" -silent "+{NAME} {value} "'

    def say(self, value):
        subprocess.Popen(self.command(value), cwd=self.folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)


class Log:
    """New lines of a file that somebody else writes: [(time, words)]"""

    def __init__(self, path):
        self.path, self.at, self.rest = path, None, b""

    def new(self):
        try:
            with open(self.path, "rb") as f:
                size = f.seek(0, 2)
                if self.at is None:
                    self.at = max(0, size - TAIL)
                elif size < self.at:                # a new file
                    self.at, self.rest = 0, b""
                f.seek(self.at)
                data = f.read(4 * TAIL)
        except OSError:
            return []
        self.at += len(data)
        *lines, self.rest = (self.rest + data).split(b"\n")
        found = []
        for line in lines:
            m = re.match(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)", line.decode("utf-8", "replace").rstrip())
            if m:
                try:
                    found.append((time.mktime(time.strptime(m[1], "%Y-%m-%d %H:%M:%S")), m[2]))
                except (ValueError, OverflowError):
                    pass
        return found


class Watch:
    """What Steam says in its logs about itself, the setting and its downloads."""

    def __init__(self, folder):
        self.folder = folder
        self.words, self.content = (Log(os.path.join(folder, "logs", n)) for n in ("console_log.txt", "content_log.txt"))
        self.version, self.ready = "", 0.0                  # of the client; when it had started
        self.value, self.since, self.unknown = None, 0.0, 0.0       # what it has for the setting, and since when; when it did not know it
        self.apps, self.app = {}, None                      # id -> what is known about its download; the one that moves
        self.cache, self.sign = "", 0.0                     # the cache Steam uses now; when it was last seen downloading
        self.names = {}
        self.broken, self.lost = False, 0.0                 # it gave the cache up; when it found no server after that

    def look(self, carried=0):
        """`carried`: bytes that went through the gate so far."""
        for when, line in self.words.new():
            if m := re.match(r"Client version: (\d+)", line):
                self.version, self.ready, self.value, self.unknown = m[1], 0.0, None, 0.0
            elif line.startswith("System startup time"):
                self.ready = when
            elif m := re.match(rf'"{NAME}" = "(.*)"$', line):
                self.value, self.since, self.unknown = m[1].strip(), when, 0.0
            elif "command not found" in line and NAME in line:
                self.unknown = when
        for when, line in self.content.new():
            if line.startswith("Client version:"):
                self.apps, self.app, self.cache, self.sign = {}, None, "", 0.0
                self.broken, self.lost = False, 0.0
            elif m := re.match(r"AppID (\d+) update started : download (\d+)/(\d+)", line):
                self.apps[m[1]] = {"done": int(m[2]), "size": int(m[3]), "from": carried, "began": when}
                if int(m[3]) > int(m[2]):                   # else it has everything already
                    self.app, self.sign = m[1], when
            elif m := re.match(r"AppID (\d+) App update changed : (.*)", line):
                if "Downloading" in m[2] and "Stopping" not in m[2]:
                    self.app, self.sign = m[1], when
                elif m[1] == self.app:
                    self.sign = 0.0
            elif m := re.match(r"AppID (\d+) (?:update canceled|finished update)", line):
                if m[1] == self.app:
                    self.sign = 0.0
            elif m := re.match(r"Current download rate: ([\d.]+)", line):
                if float(m[1]) == 0:
                    self.sign = 0.0
                elif self.sign:
                    self.sign = when
            elif m := re.match(rf"Enabling local content cache at '([^']*)' as directed {NAME}", line):
                self.cache = m[1].strip()
            elif (m := re.match(r"Forgetting cache type '\w+' on host '([^']*)'", line)) and m[1].strip() == self.cache:
                self.cache, self.broken = "", self.cache.startswith("127.0.0.1:")
            elif line.startswith("No target sources connected") and self.broken:
                self.lost = when

    def downloading(self):
        """Does Steam download now, by its own words?"""
        return self.sign and time.time() - self.sign < SIGN

    def name(self, app):
        """What the game is called, from the note that Steam keeps about it."""
        if app and app not in self.names:
            self.names[app] = ""
            folders = [self.folder]
            try:
                with open(os.path.join(self.folder, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="replace") as f:
                    folders += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', f.read())]
            except OSError:
                pass
            for at in folders:
                for path in glob.glob(os.path.join(glob.escape(os.path.join(at, "steamapps")), f"appmanifest_{app}.acf")):
                    try:
                        with open(path, encoding="utf-8", errors="replace") as f:
                            m = re.search(r'"name"\s+"([^"]+)"', f.read(65536))
                        self.names[app] = self.names[app] or (m[1].strip()[:120] if m else "")
                    except OSError:
                        pass
        return self.names.get(app, "")


class Steam:
    """`mode()`: "" when the user does not want this, else how the other devices are used: "auto", "always" or "off".
    `near()`: is there a device that could help? `tell(words, more)`: something the user has to know. `refused`: the version of
    Steam that did not know the setting; `remember(version)` keeps it."""

    def __init__(self, mode, near=lambda: True, tell=lambda *a: None, refused="", remember=lambda version: None, client=None,
                 count=lambda pc, other: None):
        self.mode, self.near, self.tell, self.refused, self.remember = mode, near, tell, refused, remember
        self.client, self.gate, self.watch = client or Client(), None, None
        self.lock, self.over = threading.RLock(), threading.Event()
        self.note = ""                              # how it stands, in one key
        self.session, self.said, self.tries = None, 0.0, 0      # the Steam that runs; when it was told, and how often
        self.ways, self.began, self.told = {}, 0.0, None        # who helps; since when Steam downloads; the download the user knows about
        self.marks, self.speeds = deque(), {}
        self.count, self.counted = count, {}        # for the totals, see stats.py; what was counted of each device
        self.asked, self.here = -9e9, False
        self.scout, self.parting = None, False
        self.lost = 0.0                             # the lost download the user knows about
        self.thread = threading.Thread(target=self._run, name="steam", daemon=True)

    def start(self):
        self.thread.start()

    def _run(self):
        while not self.over.wait(1):
            try:
                self.step()
            except Exception:                       # Steam then simply downloads as always
                self.note = "steam_failed"

    # ---------------------------------------------------------------- once a second

    def step(self):
        with self.lock:
            if self.over.is_set():
                return
            mode = self.mode()
            if not mode or mode == "off":
                self._part()
                self.note = "steam_off" if mode else ""
                return
            if self.parting:                        # switched on again in the meantime
                self.parting, self.said, self.tries = False, 0.0, 0
            now = time.monotonic()
            if now - self.asked > (2 if self.here else 10) or not self.note:
                self.asked, self.here = now, self.client.find()
                session = self.client.alive() if self.here else None
                if session != self.session:
                    self.session, self.said, self.tries, self.watch = session, 0.0, 0, None
            if not self.here:
                self.note = "steam_none"
            elif not self.session:
                self.note = "steam_closed"
            else:
                self._attend()
            self._measure(now)

    def _attend(self):
        """Steam is there."""
        w = self.watch = self.watch or Watch(self.client.folder)
        w.look(self.gate.total if self.gate else 0)
        began = self.session[1] - 5                  # what is older was said by the Steam before this one
        if not self.gate:
            from . import gate
            self.gate = gate.Gate(lambda: self.ways, PORTS)
        address = f"127.0.0.1:{self.gate.port}"
        if w.lost > max(began, self.lost) and time.time() - w.lost < SIGN:
            self.lost = w.lost
            self.tell("steam_lost", "steam_lost_note")
        if w.value == address and w.since > began:
            if self.refused:
                self._refuse("")
            self.note = self._compare()
        elif self.refused and self.refused == w.version:
            self.note = "steam_refused"
        elif w.ready < began and time.time() - self.session[1] < STARTED:
            self.note = "steam_joining"
        elif self.said and w.unknown > self.said - 2:
            self._refuse(w.version or "?")
            self.note = "steam_refused"
            self.tell("steam_refused", "steam_usual")
        elif time.time() - self.said > ANSWER:
            if self.tries < 2:
                self.note, self.said, self.tries = "steam_joining", time.time(), self.tries + 1
                if self.client.alive() == self.session:          # or this would start it
                    self.client.say(address)
            elif self.note != "steam_failed":
                self.note = "steam_failed"
                self.tell("steam_failed", "steam_usual")

    def _refuse(self, version):
        self.refused = version
        self.remember(version)

    def _compare(self):
        """Steam downloads, but does it come here? A list of servers from before the setting stays in use for a while."""
        w, now = self.watch, time.time()
        app = w.apps.get(w.app) or {}
        apart = w.downloading() and w.cache != w.value and time.monotonic() - self.gate.came > APART \
            and now - max(app.get("began", 0), self.said) > APART and self.near()
        if apart and self.told != (w.app, app.get("began")):
            self.told = w.app, app.get("began")
            self.tell("steam_apart", "steam_apart_note")
        return "steam_apart" if apart else "steam_ready"

    def _measure(self, now):
        self._tally()
        g = self.gate
        if not g:
            self.marks.clear()
            self.speeds = {}
            return
        self.marks.append((now, g.shares()))
        while len(self.marks) > 2 and now - self.marks[1][0] >= SPAN:
            self.marks.popleft()
        (then, before), (_, last) = self.marks[0], self.marks[-1]
        self.speeds = {d: max(n - before.get(d, 0), 0) / max(now - then, 1) for d, n in last.items()} if now - g.came < SHOWN else {}
        if now - g.came > STAY:
            self.began = 0.0
        elif not self.began:
            self.began = now
        if self.began and not (self.scout and self.scout.is_alive()):
            self.scout = threading.Thread(target=self._scout, name="steam", daemon=True)
            self.scout.start()

    def _tally(self):
        """Hand what has come since the last time to the totals. A device that left and came back begins at nothing."""
        if not self.gate:
            return
        shares = self.gate.shares()
        new = {d: n - self.counted.get(d, 0) if n >= self.counted.get(d, 0) else n for d, n in shares.items()}
        self.counted = shares
        mine = sum(n for d, n in new.items() if d == "pc" or d.startswith("nic:"))
        self.count(mine, sum(new.values()) - mine)

    # ---------------------------------------------------------------- the other devices

    def _scout(self):
        """As long as Steam downloads: who can help? As for torrents, see torrent.py. Whoever has joined stays to the end."""
        lonely, woken, seen = None, {}, {}
        while self.began and not self.over.is_set():
            now = time.monotonic()
            if self.ways or self.mode() == "always" or core.together or now - self.began > AFTER and not core.limit.holding():
                try:
                    good, _ = core.find_devices(want=lonely is None or (now - lonely) % 240 < 60)
                    ways = {d: road for d in good if (road := core.road(d))}
                    lonely = None if ways else lonely or now
                    if not self.began:
                        break
                    self.ways = ways
                    shares = self.gate.shares() if self.gate else {}
                    for d in ways:
                        if d not in seen or shares.get(d, 0) != seen[d][0]:
                            seen[d] = shares.get(d, 0), now
                        known = d in woken
                        if not known or now - woken[d] > 60 and now - seen[d][1] > 30 and self.speeds.get("pc"):
                            woken[d] = now
                            if not known:
                                core.tell(d, self.title())
                            core.wake(d, known)
                except Exception:                   # trouble with a device must never reach the download
                    pass
            self.over.wait(4 if self.ways else 1)
        self.ways = {}

    # ---------------------------------------------------------------- for the window

    def active(self):
        """Does Steam download through this computer's gate right now?"""
        return bool(self.speeds)

    def busy(self):
        """Should the computer stay on for it?"""
        return self.active() or bool(self.session and self.watch and self.watch.downloading() and self.began)

    def title(self):
        return self.watch and self.watch.name(self.watch.app) or "Steam"

    def state(self):
        w, g, speed = self.watch, self.gate, sum(self.speeds.values())
        app = w and w.apps.get(w.app) or {}
        size, done = app.get("size", 0), 0
        if size and g:
            done = min(app["done"] + max(g.total - app["from"], 0), size)
        return {"note": self.note, "active": self.active(), "needed": self.needed(), "title": self.title(), "speed": speed, "done": done, "size": size,
                "left": (size - done) / speed if size and speed > 1e4 else None}

    # ---------------------------------------------------------------- the end

    def again(self):
        """The user has switched it on: ask Steam even if this version did not know the setting."""
        with self.lock:
            if self.refused:
                self._refuse("")
            self.said, self.tries = 0.0, 0

    def needed(self):
        """Does Steam use the gate, so that it should not close now?"""
        return bool(self.gate and time.monotonic() - self.gate.came < LINGER)

    def _part(self):
        """Switched off: take the setting back, but bring what Steam is downloading to its end, over this computer alone. If the
        gate vanished in the middle, Steam would finish this download by itself, but could find no server for the next one until
        it is started again (seen in December 2026)."""
        if not self.gate:
            return
        self._tally()
        if not self.parting:
            self.parting, self.began, self.ways, self.speeds = True, 0.0, {}, {}
            self.marks.clear()
            self._take_back()
        if not self.needed():
            self._leave()

    def _take_back(self):
        """True if Steam was told."""
        g, w = self.gate, self.watch
        if g and w and (self.said and not self.refused or w.value == f"127.0.0.1:{g.port}") and self.session and self.client.alive() == self.session:
            self.client.say("")
            return True

    def _leave(self, wait=0):
        """Take the setting back, then close the gate. A download that is running goes on by itself, straight from the servers."""
        gate, w = self.gate, self.watch
        if not self.parting and self._take_back():
            end = time.monotonic() + wait
            while time.monotonic() < end:
                w.look()
                if w.value == "":
                    break
                time.sleep(0.1)
        self._tally()
        self.gate = self.watch = None
        self.counted = {}
        self.said, self.tries, self.began, self.ways, self.speeds, self.parting = 0.0, 0, 0.0, {}, {}, False
        self.marks.clear()
        if gate:
            gate.close()

    def close(self):
        """PinDown ends."""
        self.over.set()
        with self.lock:
            try:
                self._leave(2)
            except Exception:
                pass
