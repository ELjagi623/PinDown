"""The PinDown program: main window, small card in the corner, floating ball, tray icon, clipboard watcher."""
import atexit
import base64
import concurrent.futures
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

import webview

from . import __version__, after, bridge, checksum, core, extra, gone, guide, kinds, manager, net, orders, others, pages, places, scheme, sending, startup, taskbar, torrent, update
from .netdisk import window as pan

if sys.platform == "darwin":
    from . import mac

HERE = getattr(sys, "_MEIPASS", None)
HERE = os.path.join(HERE, "app") if HERE else os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(core.HOME, "settings.json")
WINDOWS, MAC = core.WINDOWS, sys.platform == "darwin"
EXTENSION = os.path.join(HERE, "extension") if hasattr(sys, "_MEIPASS") else os.path.join(os.path.dirname(HERE), "extension")
CARD = (372, 136)
CARD_MORE = (372, 172)                       # with a row for other download programs
ASK, REPLY = 12, 14                         # seconds: browsers wait 15 and then download by themselves
PROGRESS, FINISHED, OFFER, FAILED, OFFER_UPDATE = 4, 4, 8, 10, 15     # seconds a card stays
GRACE = 60                                  # seconds to change one's mind before the computer sleeps or shuts down
REST = 8                                    # seconds the ball stays, in grey, when everything was paused
QUICK = 10                                  # seconds: a file that was faster is not worth a card while others follow
FULL = 1.4                                  # seconds the ball needs to show that everything is done
LET_GO, LET_GO_FIRST = 600, 60                # seconds without a window until its page is let go; the second: PinDown came with the computer
SIZE, LEAST = (1000, 720), (760, 560)       # of the main window
UNDO = 12                                   # seconds until a download that was taken off the list is really gone
LOOKS = {False: ("#FFFFFF", "#1D1D1F"), True: ("#1C1C1E", "#F5F5F7")}       # dark? (page, words), as in style.css
COLORS = ("#0071E3", "#34C759", "#FF9500", "#AF52DE", "#FF2D55", "#30B0C7")      # --d0 to --d5 of the pages, for the ball
CHOICES = {"at_once": ("1", "2", "3", "4", "5", "8"), "helpers": ("auto", "always", "off"),
           "limit": ("0", "0.5", "1", "2", "5", "10", "20", "50"), "proxy": ("system", "none", "own"),
           "look": ("system", "light", "dark"),
           "zoom": ("0.8", "0.9", "1", "1.1", "1.25", "1.5", "1.75", "2")}
OFFER_WAIT = 10 * 60                        # seconds a copied link waits for the network
ONE_ONLY = "Local\\PinDown.Show"            # signals the running PinDown when it is started again


def _optional(name):
    """Parts that may be missing: PinDown works without them."""
    try:
        if name == "desktop":
            from . import desktop as part
        elif name == "wireless":
            from . import wireless as part
        elif name == "web":
            from . import web as part
        elif name == "peers":
            from . import peers as part
        elif name == "adapters":
            from . import adapters as part
        elif name == "steam":
            from . import steam as part
        elif name == "source":
            from . import source as part
        else:
            from . import ios as part
        return part
    except Exception:
        return None


def _helper(module):
    """The class of a module that can find devices and download with them, ready to use."""
    kind = next(c for c in vars(module).values() if isinstance(c, type) and all(hasattr(c, n) for n in ("want", "look", "open")))
    return kind()


def color(number):
    """The colour of a device; the first belongs to the computer."""
    return COLORS[number if number < len(COLORS) else 1 + (number - 1) % (len(COLORS) - 1)]


def _error(e):
    return {"key": e.key, "values": e.values}


def _next(clock):
    """The next moment at which a clock shows "HH:MM", or None."""
    if not core.re.fullmatch(r"[0-2]?\d:[0-5]\d", clock or ""):
        return None
    now = time.localtime()
    hour, minute = map(int, clock.split(":"))
    at = [time.mktime((now.tm_year, now.tm_mon, now.tm_mday + d, hour, minute, 0, 0, 0, -1)) for d in (0, 1)]
    return at[0] if at[0] > time.time() else at[1]


def _visitor(data, page=None):
    """The browser, as the extension describes it. `page`: instead of the one it came from."""
    v = core.Visitor(data.get("cookies") or (), str(data.get("referrer") or "") if page is None else page, str(data.get("agent") or ""))
    v.private = data.get("private") is True
    return v


def _load():
    s = {"language": guide.language(), "folder": core.downloads_folder(), "sort": "on", "at_once": "3", "limit": "0",
         "clipboard": "on", "popups": "on", "background": "on", "told": "off",
         "ask_browser": "on", "browser_seen": "off", "helpers": "auto", "ball": "on", "ball_place": "", "unpack": "off",
         "updates": "on", "update_told": "", "version_seen": "", "startup": "on", "share": "on", "near": "off", "receive": "on", "phone_see": "on",
         "guide": "off", "browsers": "", "proxy": "system", "proxy_address": "",
         "look": "system", "zoom": "1", "place": "", "startup_told": "off", "browser_folder": "",
         "steam": "off", "steam_refused": "", "source": "off", "other_program": "", **extra.NEW}
    usual = dict(s)
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            s.update({k: v for k, v in json.load(f).items() if k in s and isinstance(v, str)})
    except (OSError, ValueError, AttributeError):
        pass
    for key, values in CHOICES.items():
        if s[key] not in values and key not in extra.GOOD:
            s[key] = usual[key]
    s.update({k: usual[k] for k in extra.GOOD if not extra.good(k, s[k])})
    return s


class Api(guide.Guide, sending.Sending, extra.Extra, gone.Gone, checksum.Checks, pan.Pan):
    """Everything the pages can ask for. Names starting with _ are not visible to them."""

    def __init__(self):
        self._settings, self._saving = _load(), threading.Lock()
        net.use(self._settings["proxy"], self._settings["proxy_address"], self._settings["proxy_without"])
        self._main = self._corner = self._tray = None
        self._note, self._around, self._looked = "searching", [], 0.0       # devices that could help
        self._desktop, self._ways = _optional("desktop"), {}       # helpers, by the beginning of their devices' names
        self._ball_on = self._ball_off = False      # it is on the screen; the user does not want it for now
        self._ball_data, self._rest = {}, 0.0       # what it shows; when everything was paused
        self._icon, self._progress, self._badge = taskbar.Shape(), None, ""     # progress on the icon, see taskbar.py
        self._then, self._ending, self._came_to_end = "nothing", None, False     # when everything is finished
        self._obeying, self._leave_after = 0, False     # orders from the command line
        self._perform = after.perform
        self._quiet = []                            # finished without a card
        self._locked_out = False                    # the network wants a login, and the user was told
        self._test, self._meter = None, None
        self._copied, self._own, self._offer = None, None, None
        self._card, self._serial = {}, 0
        self._question, self._asking = None, threading.Lock()
        self._leaving, self._over = False, threading.Event()
        self._pages, self._hidden, self._patience = pages.Pages(), 0.0, LET_GO     # since when nobody sees the main window
        self._away = False                          # the main window is in the background
        self._card_at = 0.0                         # when the card was needed last
        self._looking = time.time()                 # when a page asked last how things are
        self._looks, self._stood = None, ""         # what the windows wear; where the main one was a second ago
        with open(os.path.join(HERE, "strings.json"), encoding="utf-8") as f:
            self._text = json.load(f)
        self._list = manager.Manager(self._settings, self._ended)
        self._list.player.tell = self._player_says
        self._begin_extra()
        self._begin_pan()
        self._update = update.Updater(self._updated, lambda: self._settings["updates"] == "on")
        self._extension = _extension_version()
        self._source, self._page = EXTENSION, os.path.join(HERE, "ui", "guide.html")
        self._lay_out(only_if_there=True)       # after an update of PinDown the browsers get the new extension from there
        self._find_helpers()
        self._begin_steam()
        self._begin_others()

    _board = None                               # the downloads on the phones, see board.py

    def _find_helpers(self):
        """Other ways to reach devices: the Android app, a page in any browser, an iPhone at the cable, other PinDowns, and the
        other connections of this computer.

        The app helps over the cable and in the same network; by Bluetooth and a private network only when the user has
        switched that on (`set_air`)."""
        core.helpers.clear()
        for name, prefix in (("wireless", "air"), ("web", "web"), ("ios", "ios"), ("peers", "lan"), ("adapters", "nic")):
            try:
                self._ways[prefix] = _helper(_optional(name))
                core.helpers.append(self._ways[prefix])
            except Exception:                   # not there, or not working here
                continue
        self._tell_iphone()
        if hasattr(self._ways.get("air"), "on_link"):
            self._ways["air"].on_link(self._from_phone)
        if "lan" in self._ways:
            self._ways["lan"].share = self._settings["share"] == "on"
            if hasattr(self._ways["lan"], "more"):
                self._list.shelf.serve(self._ways["lan"], lambda: self._settings["near"] == "on")
            self._ways["lan"].start()
        self._begin_sending()
        if hasattr(self._ways.get("air"), "boards"):
            from . import board
            self._board = board.Boards(self._list, self._ways["air"], self._phone_words, lambda: self._settings["phone_see"] == "on", self.pause)

    def _phone_words(self, lang, error):
        """What an error means, in the language of a phone."""
        text = self._text.get(lang) or self._text[self._settings["language"]]
        return core.re.sub(r"\{(\w+)\}", lambda m: str(error["values"].get(m[1], "")), text.get(error["key"] + ("_windows" if core.WINDOWS else "_mac")) or text.get(error["key"], ""))

    def _busy(self):
        """Would something be cut off if PinDown ended now?"""
        return self._list.busy() or bool(self._moves and self._moves.busy())

    def _tell_iphone(self):
        """The words that others show, such as the page on an iPhone at the cable, in the user's language."""
        core.started = self._t("started")
        if "ios" in self._ways:
            self._ways["ios"].words = self._t("ios_here"), self._t("ios_here_note")
        if "nic" in self._ways:
            self._ways["nic"].words = self._t("nic_wifi"), self._t("nic_cable")

    def _t(self, key):
        return self._text[self._settings["language"]][key]

    def _save(self):
        with self._saving:              # by way of a second file: a power failure must not cost the user their settings
            try:
                os.makedirs(core.HOME, exist_ok=True)
                with open(SETTINGS + ".new", "w", encoding="utf-8") as f:
                    json.dump(self._settings, f, ensure_ascii=False, indent=1)
                torrent._move(SETTINGS + ".new", SETTINGS, 1)
            except OSError:
                pass

    # ---- in the background

    def _watch(self):
        while not self._over.wait(1):
            for part in (self._look_around, self._finish_up, self._tell_login, self._follow_system, self._keep_place, self._doze, self._orders):
                try:
                    part()
                except Exception:               # the clipboard and the tray must go on in any case
                    pass
            if self._settings["clipboard"] == "on":
                mark = _clipboard_mark()
                if mark != self._copied:
                    self._copied = mark
                    text = "" if _clipboard_private() else _clipboard()
                    link = "" if text and self._pan_copied(text) else "\n".join(core.find_links(text or ""))
                    if link and link != self._own and not (self._others and self._others.ours(link)) and not self._list.same(link):
                        threading.Thread(target=self._check, args=(link,), daemon=True).start()
            if self._tray:
                self._tray.tip(self._summary())

    def _tell_login(self):
        """The network wants a login: say so once, with the way to it."""
        now = self._list.locked_out()
        if now and not self._locked_out and self._settings["popups"] == "on" and not _full_screen():
            self._pop("login", OFFER_UPDATE)
        elif not now and self._card.get("mode") == "login":
            self.card_close()
        self._locked_out = now

    def _look_around(self):
        """Which devices could help? Downloads that need help look for themselves."""
        told = self._list.helpers()
        if told and told[2]:
            self._around, self._note = sorted(told[0], key=lambda d: core.about(d)["color"]), told[1]
        elif not self._test and time.time() - self._looked > (3 if time.time() - self._looking < 5 else 30):
            self._around, self._note = core.find_devices()
            self._looked = time.time()

    # Steam, see steam.py

    _steam = None

    def _begin_steam(self):
        part = _optional("steam")
        if not part or not part.possible():
            return
        near = lambda: any(core.road(d) for d in list(self._around))
        self._steam = part.Steam(lambda: self._settings["steam"] == "on" and self._settings["helpers"], near,
                                 lambda words, more: self._pop("steam", FAILED, words=words, more=more), self._settings["steam_refused"],
                                 lambda version: self.set("steam_refused", version),
                                 count=lambda pc, other: self._list.totals.guest(pc, other))
        self._list.guest = lambda: self._steam.speeds
        self._steam.start()

    # pip, npm and others that download through this computer, see source.py

    _others = None

    def _begin_others(self):
        part = _optional("source")
        if part:
            self._others = part.Others(lambda: self._settings["source"] == "on" and self._settings["helpers"],
                                       count=lambda pc, other: self._list.totals.guest(pc, other))
            self._list.guest = self._guest_speeds
            self._others.start()

    def _guests(self, what):
        """Is one of those other programs "active", "busy" or in need of PinDown ("needed")?"""
        return any(getattr(g, what)() for g in (self._steam, self._others) if g)

    def _guest_speeds(self):
        all = {}
        for g in (self._steam, self._others):
            for d, v in (g.speeds if g else {}).items():
                all[d] = all.get(d, 0) + v
        return all

    def _with_guests(self):
        """device -> bytes per second, PinDown's own downloads and those of Steam and others together"""
        all = self._list.speeds()
        for d, v in self._guest_speeds().items():
            all[d] = all.get(d, 0) + v
        return all

    def _devices(self, speeds=None):
        """The computer and everybody who helps or could, for the pages and the extension."""
        told, guests = self._list.helpers(), [g for g in (self._steam, self._others) if g and g.active()]
        helping = (told[0] if told else set()).union(*(g.ways for g in guests))
        busy, speeds = bool(told or guests), self._with_guests() if speeds is None else speeds
        found = [{"id": "pc", **core.about("pc"), "speed": speeds.get("pc", 0), "state": "helping" if busy else "ready"}]
        moving = [d for d, v in speeds.items() if d != "pc" and v > 1000]
        for d in dict.fromkeys([*self._around, *helping, *moving]) if self._settings["helpers"] != "off" else ():
            v = speeds.get(d, 0)
            found.append({"id": d, **core.about(d), "speed": v,
                          "state": "helping" if d in helping or v > 1000 else "standby" if busy else "ready"})
        return sorted(found, key=lambda d: d["color"])          # the same order in the list, the dial, the ball and the cards

    def _why(self):
        """In one key: what is the matter with the other devices?"""
        told = self._list.helpers()
        return told[1] if told and (told[2] or self._around) and self._settings["helpers"] != "off" else self._note

    def _summary(self):
        running, others, guests = self._list.running(), self._serving(), self._guests("active")
        if running or guests or not others:
            return f"PinDown  {(sum(r['speed'] for r in running) + sum(self._guest_speeds().values())) / 1e6:.1f} MB/s" if running or guests else "PinDown"
        return f"PinDown  {self._t('serving').format(name=others[0]['name'])[:36]}  {sum(o['speed'] for o in others) / 1e6:.1f} MB/s"

    def _serving(self):
        """The devices that download through this computer right now."""
        return self._ways["lan"].helping() if "lan" in self._ways else []

    def _check(self, link):
        """A download link was copied: find out what it is and offer it."""
        self._ready_card()
        link = core.links.unwrap(link)
        if "\n" in link:                    # several: they are read when the user wants them
            links = link.split("\n")
            self._offer = {"link": link, "state": "ok", "title": self._t("links").format(n=len(links)), "count": len(links), "size": 0,
                           "variants": True, "note": core.urllib.parse.unquote(links[0].split("?")[0].rstrip("/").rsplit("/", 1)[-1])}
            self._pop("offer", OFFER, **self._offer)
            return
        if link.lower().startswith("magnet:"):      # asking what is in it means talking to strangers: only when wanted
            named = core.urllib.parse.parse_qs(link.partition("?")[2]).get("dn")
            self._offer = {"link": link, "state": "ok", "title": named[0] if named else self._t("magnet"), "count": 1, "size": 0,
                           "variants": True, "note": self._t("magnet") if named else "", "address": link, "others": self._offers(link)}
            self._pop("offer", OFFER, **self._offer)
            return
        mine = self._offer = {"link": link, "state": "busy"}
        end, r = time.time() + OFFER_WAIT, self.look_up(link)
        while self._offer is mine and "wait" in r and time.time() < end and not self._over.wait(3):
            mine["error"], r = r["wait"], self.look_up(link)
        if self._offer is not mine:
            return
        if "wait" in r:
            r = {"error": r["wait"]}
        if "pan" in r:                      # a netdisk share in a form the clipboard watcher did not see, such as thunder://
            self._pan_offer(r["pan"])
            return
        if "error" in r:
            # Links that lead nowhere are only worth a line in the window, never a pop-up.
            self._offer = {"link": core.links.hidden(link), "state": "bad", "error": r["error"]}
            return
        self._offer = {"link": link, "state": "ok", "title": r["title"], "count": len(r["files"]),
                       "size": sum(max(f["size"], 0) for f in r["files"]), "variants": r["variants"]}
        address = link if r["torrent"] else ""
        if not address and len(r["files"]) == 1 and not (r["variants"] or r["stream"] or r["live"]):
            address = getattr(self._list.found.get(link, ("", [None]))[1][0], "page_url", link)
        if address:
            self._offer.update(address=address, others=self._offers(address, r["title"]))
        self._pop("offer", OFFER, **self._offer)

    def _ended(self, task):
        task = checksum.told(task)
        if self._board:
            self._board.ended(task)
        self._came_to_end = True
        done, wait = task["status"] == "finished", 0
        self._sound(task)
        more = self._list.moving()
        if done and self._ball_on and not more and self._desktop:
            self._ball_on, wait = False, FULL       # first the ball fills up, then the card comes
            self._desktop.ball_finish()
        if self._card.get("mode") == "offer":
            return                          # the user is looking at something newer
        if done and more and task["took"] < QUICK:
            self._quiet.append(task)        # many small files get one card at the end, not one each
            return
        if done:
            all, self._quiet = [*self._quiet, task], []
            title = task["title"] if len(all) == 1 else self._t("files").format(n=len(all))
            # Downloads that ran at the same time also saved the same minutes, so only one of its own has a figure.
            card = lambda: self._pop("finished", FINISHED, id=task["id"], title=title, size=sum(t["size"] for t in all),
                                     saved=task["saved"] if len(all) == 1 else 0,
                                     count=max(len(task["names"]), len(all)))
        else:
            self._quiet = []
            card = lambda: self._pop("failed", FAILED, id=task["id"], title=task["title"],
                                     error=task["error"] if task["status"] != "threat" else {"key": "scan_threat", "values": {}})
        threading.Timer(wait, card).start() if wait else card()

    # ---- new versions of PinDown

    def _updated(self, state):
        """The updater has something to say. A new version is offered once a day, not at every start."""
        if state == "available":
            told = f"{self._update.version} {time.strftime('%Y-%m-%d')}"
            if self._settings["update_told"] == told or self._settings["popups"] != "on":
                return
            if self._pop("update", OFFER_UPDATE):
                self.set("update_told", told)
        elif state == "ready":
            self._pop("update", 0)
        elif state == "failed" and self._card.get("mode") == "update":
            self._pop("update", FAILED)

    def update_check(self):
        threading.Thread(target=self._update.check, daemon=True).start()

    def update_get(self):
        """Download the new version, or show its page where PinDown cannot replace itself."""
        if update.place():
            threading.Thread(target=self._update.download, daemon=True).start()
        else:
            _open(update.PAGE + "/latest")

    def update_install(self):
        """Close PinDown, install the new version and open it again. Downloads carry on afterwards."""
        if self._update.install(self._settings["language"]):
            threading.Thread(target=self.quit, daemon=True).start()
        else:
            _open(update.PAGE + "/latest")

    def _update_state(self):
        u = self._update
        return {"state": u.state, "version": u.version, "now": __version__, "fraction": u.fraction, "busy": self._list.busy()}

    def _greet(self):
        """After an update: say that it worked."""
        seen = self._settings["version_seen"]
        if seen != __version__:
            self.set("version_seen", __version__)
            if seen and update.number(seen) and update.number(seen) < update.number(__version__):
                self._pop("updated", FAILED)

    # ---- the floating ball

    def _float(self):
        """Keep the ball up to date. It is only there while something downloads."""
        d = self._desktop
        try:
            d and (d.ball_place(self._settings["ball_place"]), d.ball_events(self._ball_event))
        except Exception:
            pass
        if WINDOWS:
            self._progress = taskbar.Button(lambda: self._main.native.Handle.ToInt64())
        while not self._over.wait(0.5):
            for draw in (lambda: d and self._draw_ball(d), self._draw_progress):
                try:
                    draw()
                except Exception:               # an ornament must never disturb anything
                    pass
        d and d.ball_hide()

    def _draw_progress(self):
        """Progress on the icon in the taskbar or in the Dock."""
        if not self._main or not (WINDOWS and self._main.native or MAC):
            return
        with self._list.lock:
            rest = {t["id"]: (t["status"], t["done"], t["size"]) for t in self._list.tasks if t["status"] in ("paused", "error")}
        seen = bool(rest) and (_in_front(self._main) if WINDOWS else mac.in_front(self._main))
        shape = self._icon.look(self._list.running(), self._list.moving(), rest, seen)
        if WINDOWS:
            self._progress.show(shape)
        elif taskbar.badge(shape) != self._badge:
            self._badge = taskbar.badge(shape)
            mac.badge(self._badge)

    def _draw_ball(self, d):
        running = self._list.running()
        # Not for a file that is there within a second.
        show = self._settings["ball"] == "on" and not self._ball_off and self._list.moving() \
            and (self._ball_on or any(r["took"] > 1 and r["done"] for r in running)) \
            and not self._leaving and not _full_screen()
        size, done, speed = (sum(max(r[k] or 0, 0) for r in running) for k in ("size", "done", "speed"))
        fraction = min(done / size, 1) if size and all(r["size"] for r in running) else None
        left = (size - done) / speed if fraction is not None and speed > 1e4 else None
        if show:
            if not running:                     # between two files
                return
            devices = [x for x in self._devices(self._list.speeds()) if x["kind"] == "pc" or x["state"] == "helping"]
            self._ball_data = {"speed": speed, "fraction": fraction, "left": left, "count": len(running), "title": running[0]["title"],
                               "devices": [{"name": x["name"] or self._t("computer" if x["kind"] == "pc" else "phone"),
                                            "color": color(x["color"]), "speed": x["speed"]} for x in devices],
                               "language": self._settings["language"]}
            self._ball_on, self._rest = True, 0.0
            d.ball_update(self._ball_data)
        elif self._ball_on:
            self._rest = self._rest or time.time()
            if running or not self._list.paused() or self._ball_off or time.time() - self._rest > REST:
                self._ball_on = False
                d.ball_hide()
            else:                               # paused: it turns grey for a moment and then leaves
                d.ball_update({**self._ball_data, "speed": 0, "left": None, "devices": self._ball_data["devices"][:1], "paused": True})
        web = self._ways.get("web")
        if running and hasattr(web, "tell"):
            web.tell(fraction, left)

    def _ball_event(self, what):
        if what == "open":
            self._show()
        elif what == "pause":
            self.pause(None)
        elif what == "hide":
            self._ball_off = True               # until PinDown is started again, or switched on in the settings
        elif isinstance(what, (tuple, list)) and what[0] == "moved":
            self.set("ball_place", f"{int(what[1])},{int(what[2])}")

    # ---- when everything is finished

    def _finish_up(self):
        """Put the computer to sleep or shut it down, after a warning, if the user wanted that."""
        self._leave_when_done()
        if self._then == "nothing" or self._busy() or self._leaving or self._guests("busy"):
            if self._ending:
                self._ending = None             # cancelled, or there is something new to download
                if self._card.get("mode") == "ending":
                    self.card_close()
            self._came_to_end = self._came_to_end and (self._busy() or self._guests("busy"))
            return
        if not self._ending:
            if self._came_to_end:               # not when the user has only paused everything
                self._ending = {"what": self._then, "until": time.time() + GRACE}
                self._pop("ending", 0, what=self._then)
        elif time.time() >= self._ending["until"]:
            what, self._then, self._ending, self._came_to_end = self._then, "nothing", None, False
            self.card_close()
            if what == "quit":
                threading.Thread(target=self.quit, daemon=True).start()
                return
            if what in ("off", "force"):
                self._list.close()              # everything is on the disk before Windows ends
            self._perform(what)

    def when_done(self, what):
        """What to do when everything is finished: "nothing", "sleep", "hibernate", "off", "force" or "quit". Never remembered."""
        if what in ("nothing", "sleep", "hibernate", "off", "force", "quit"):
            self._then = what
            if what == "nothing" and self._ending:
                self._ending = None
                if self._card.get("mode") == "ending":
                    self.card_close()

    # ---- links from a phone

    def _from_phone(self, link, name):
        threading.Thread(target=self._fetch_for_phone, args=(str(link), str(name)[:40]), daemon=True).start()

    def _fetch_for_phone(self, link, name):
        """Somebody shared a link to PinDown on a phone: that is a clear order, so begin."""
        share = self._pan_shares(link)
        if share:                               # the user chooses the files here
            self._open_pan(self._pan_share(share[0]))
            return
        link = core.find_link(link) or link.strip()
        while "wait" in (r := self.look_up(link)) and not self._over.wait(5):
            pass                                # the order stands until the network is back
        if "wait" in r:
            return
        if "pan" in r:
            self._open_pan(r["pan"])
        elif "error" in r:
            self._pop("failed", FAILED, title=self._t("from_device").format(name=name), error=r["error"])
        elif r["variants"] or r["torrent"] and r["count"] > 1:
            self._open_new(link)
        else:
            added = self.add(link, None, None, None, None)
            if "id" in added:
                self._pop("progress", PROGRESS, id=added["id"], title=r["title"], source=name)

    def _open_new(self, link, more=None):
        """Many versions or files behind one link: let the user choose. `more`: {"name", "folder"} that were given with it."""
        self._in_main(f"openNew({json.dumps(link)}, null, {json.dumps(more)})")

    def _open_pan(self, share):
        """The files of a netdisk share, {"key", "url", "code"}, for the user to choose from (pan.js)."""
        self._pan_offered(share["url"])
        self._in_main(f"openPan({json.dumps(share)})")

    def _in_main(self, code):
        """Bring up the main window and run this in it."""
        def show():
            end = time.time() + 20              # a browser or a phone may be faster than our own page
            self._show()
            self._main.events.loaded.wait(20)
            while self._main.evaluate_js("typeof settings") != "object" and time.time() < end:
                time.sleep(0.1)
            self._main.evaluate_js(code)
        threading.Thread(target=show, daemon=True).start()

    # ---- downloads from the browser

    def _from_browser(self, action, data):
        """Answers the extension. {"take": True} means PinDown has the file and the browser may stop."""
        if self._settings["browser_seen"] != "on":
            self.set("browser_seen", "on")
        self._browser_called(data.get("browser"))
        if self._leaving:
            return {"app": "PinDown", "take": False}
        id = data.get("id") if isinstance(data.get("id"), str) else None
        if action == "ping":
            self._looking = time.time()
            running = [{k: r[k] for k in ("id", "title", "fraction", "speed", "left")} for r in self._list.running()]
            return {"app": "PinDown", "extension": self._extension, "language": self._settings["language"], "helpers": self._settings["helpers"], "note": self._why(), "running": running,
                    "devices": [{"name": d["name"] or self._t("computer" if d["kind"] == "pc" else "phone"), "kind": d["kind"],
                                 "state": d["state"]} for d in self._devices()],
                    "speed": sum(r["speed"] for r in running), "take": False}
        if action == "show":
            threading.Thread(target=self._reveal, args=(id,), daemon=True).start()
            return {"app": "PinDown"}
        if action in ("pause", "resume"):
            (self.pause if action == "pause" else self.resume)(id)
            return {"app": "PinDown"}
        if action == "wanted":                  # which downloads miss the browser's cookies, and may others miss them later?
            return {"app": "PinDown", "wanted": self._list.wanted(), "signed": self._list.signed()}
        if action == "visit":
            visitor = _visitor(data, "")
            return {"app": "PinDown", "taken": bool(id) and self._list.visit(id, visitor)}
        if action == "batch":
            return {"taken": self._take_batch(data)}
        if action == "links":                   # links of a page: the user chooses among them here
            links = [core.links.unwrap(str(i.get("url"))) for i in data.get("items") or () if isinstance(i, dict) and
                     core.re.match(r"(https?|ftps?)://[^/\s]+|magnet:\?|ed2k://|(thunder|flashget|qqdl)://", str(i.get("url") or ""), core.re.I)][:core.LINKS]
            for link in links:
                self._list.visitors[self._list.address(link)] = _visitor(data)
            if links:
                self._open_new("\n".join(links))
            return {"app": "PinDown", "take": bool(links)}
        if action == "grab":                    # the user wants to see what is on this website
            start = str(data.get("url") or "")
            self._list.visitors[self._list.address(start)] = _visitor(data, "")
            threading.Thread(target=self._reveal_grab, args=(start,), daemon=True).start()
            return {"app": "PinDown", "take": True}
        if action != "download":
            return {"app": "PinDown", "take": False}
        self._ready_card()
        media, height = data.get("media") is True, data["height"] if isinstance(data.get("height"), int) else 0
        link, final = (core.links.unwrap(str(data.get(k) or "")) for k in ("url", "finalUrl"))
        if link.lower().startswith("ed2k:"):    # another program may know what to do with it
            return {"take": False}
        share = not media and self._pan_of(link)
        if share:                               # a netdisk share: the user chooses the files
            self._open_pan(share)
            return {"take": True}
        if link.lower().startswith("magnet:"):
            if data.get("private") is True:
                self._list.visitors[self._list.address(link)] = _visitor(data)
            self._open_new(link)
            return {"take": True}
        name = os.path.basename(str(data.get("name") or "").replace("\\", "/"))
        size = data["size"] if isinstance(data.get("size"), int) and data["size"] > 0 else 0
        visitor = _visitor(data)
        if not data.get("chosen") and name.rpartition(".")[2].lower() in core.re.findall(r"[^\s,;.*]+", self._settings["browser_leave"].lower()):
            return {"take": False}
        chosen = bool(data.get("chosen")) or media      # picked by hand: no need to ask
        began, found, ready = time.time(), {}, threading.Event()

        def check():
            """PinDown must get the very same file, or the browser keeps it."""
            for url in dict.fromkeys(u for u in (link, final) if u):
                try:
                    sub, files = self._list.look_up(url, visitor, name or None, media)
                    if sub or media or not size or getattr(files[0], "torrent", "") or files[0].size in (size, -1):
                        found["link"] = self._list.choose_height(url, height)
                        break
                    found["error"] = core.UserError("other_file")
                except core.UserError as e:
                    found["error"] = net.explain(e, url)
                except Exception as e:
                    found["error"] = core.UserError("unexpected", detail=type(e).__name__)
            ready.set()
        threading.Thread(target=check, daemon=True).start()
        title = name or core.urllib.parse.urlsplit(link).path.rsplit("/", 1)[-1] or link
        if not chosen and self._settings["ask_browser"] == "on":
            answer = self._ask(title, size, began, link, name)
            if answer == "copy":            # for a program of the user's choice: the browser stops if the link is there
                return {"take": self._copy_link(link)}
            if isinstance(answer, str):
                return {"take": self._give(answer, link, name, title)}
            if not answer:
                return {"take": False}
        in_time = ready.wait(max(0.5, REPLY - (time.time() - began))) or chosen and ready.wait(12)
        if not in_time or "link" not in found:
            error = found.get("error")
            if chosen:
                self._pop("failed", FAILED, title=title, error=_error(error or core.UserError("no_connection")))
            else:
                self._pop("browser_keeps", PROGRESS, title=title)
            return {"take": False}
        sub, files = self._list.found[found["link"]]
        if sub and (getattr(files[0], "torrent", "") or getattr(files[0], "release", False) or sum(f.path.lower().endswith(".gguf") for f in files) > 1):
            self._open_new(found["link"])
            return {"take": True}
        if self._settings["browser_dialog"] == "on" and not media:
            self._open_new(found["link"], {"name": files[0].path if len(files) == 1 and not sub else "", "folder": ""})
            return {"take": True}
        old = self._list.continues(files)
        try:
            if old:                             # the user went to its page to begin it once more: go on instead
                self._list.relink(old, found["link"])
        except core.UserError:                  # it does not fit after all
            old = None
        task = self._list._task(old) if old else self._list.add(found["link"], media=media)
        if not _in_front(self._main):
            self._pop("progress", PROGRESS, id=task["id"], title=task["title"])
        elif self._card.get("mode") == "wait":
            self.card_close()
        return {"take": True}

    def _reveal(self, id):
        self._show()
        if id:
            self._run(f"reveal({json.dumps(id)})")

    def _reveal_grab(self, start):
        self._show()
        self._run(f"openGrab({json.dumps(start)})")

    def _take_batch(self, data):
        """Many files chosen on a page. They were chosen by hand, so nothing is asked."""
        items = [i for i in data.get("items") or () if isinstance(i, dict) and
                 core.re.match(r"https?://[^/\s]+", str(i.get("url") or ""), core.re.I)][:500]
        visitor = _visitor(data)

        def read(item):
            name = os.path.basename(str(item.get("name") or "").replace("\\", "/")) or None
            try:
                # The browser has let go of it already, so it waits for the network as long as that takes.
                url = str(item["url"])
                return url, net.patiently(lambda: self._list.look_up(url, visitor, name, item.get("media") is True), url, self._over.is_set)
            except core.UserError as e:
                return str(item["url"]), e
            except Exception as e:
                return str(item["url"]), core.UserError("unexpected", detail=type(e).__name__)

        def work():
            bad, added = [], []
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                for link, found in pool.map(read, items):       # in the order of the page
                    if self._leaving:
                        return
                    if isinstance(found, core.UserError):
                        bad.append((link, found))
                        continue
                    added.append(self._list.add(link, found=found))
                    if len(added) == 1 and not _in_front(self._main):
                        self._pop("progress", PROGRESS, id=added[0]["id"], title=added[0]["title"] if len(items) == 1
                                  else self._t("files").format(n=len(items)))
            if bad:
                self._pop("failed", FAILED, title=bad[0][0].rsplit("/", 1)[-1] if len(bad) == 1 else
                          self._t("files").format(n=len(bad)), error=_error(bad[0][1]))
        if items:
            threading.Thread(target=work, daemon=True).start()
        return len(items)

    def _ask(self, title, size, began, link, name):
        """Show the question. Several downloads started together get one answer. Returns whether PinDown takes it, or the id
        of the other program that gets it, or "copy"."""
        with self._asking:
            q = self._question
            if q and not q["done"].is_set():
                q["count"], q["size"] = q["count"] + 1, q["size"] + size
            else:
                q = self._question = {"done": threading.Event(), "take": False, "count": 1, "size": size}
            self._pop("browser", ASK, title=title, count=q["count"], size=q["size"],
                      others=self._offers(link, name), copy=q["count"] == 1 and bool(others.kinds(link)))
        if not q["done"].wait(max(0, ASK + 1 - (time.time() - began))):
            q["done"].set()
            if self._card.get("mode") == "browser":
                self.card_close()
        return q["take"]

    def _answer(self, take):
        if self._question and not self._question["done"].is_set():
            self._question["take"] = take
            self._question["done"].set()

    # ---- other download programs, see others.py

    def _offers(self, address, name=""):
        return others.offers(address, self._settings["other_program"], self._t("thunder"), name)

    def _give(self, program, address, name="", title=""):
        """Hand a new download to another program. If that does not start, say so; the browser then keeps the file."""
        if others.give(program, address, self._settings["other_program"], name):
            return True
        self._pop("failed", FAILED, title=title, error={"key": "other_failed", "values": {}})
        return False

    def _copy_link(self, link):
        self._own = link                    # do not offer it again
        return extra._copy_text(link)

    def _address_for(self, id):
        """(task, the address that another program can take, or "")."""
        t = self._list._task(str(id))
        if not t or t["status"] == "finished":
            return t, ""

        def look_up(link):
            known = places.link(link, t["place"])
            return self._list.found.get(known) or self._list.look_up(known, self._list.visitors.get(link))
        kept = os.path.join(core.HOME, "torrents", core.re.sub(r"\W", "", t["torrent"]) + ".torrent") if t["torrent"] else ""
        try:
            return t, others.address_of(t, look_up, kept)
        except Exception:                   # nothing more is known about it
            return t, ""

    def others_for(self, id):
        """For the menu of a download: {"can": may it go elsewhere, "tools": [{"id", "name"}], "own": has one been chosen}."""
        t = self._list._task(str(id))
        can = bool(t) and t["status"] != "finished" and bool(t["torrent"] or others.kinds(t["link"]) and not t["stream"] and len(t["names"]) == 1)
        what = t["link"] if can and others.kinds(t["link"]) else "magnet:?" if can else ""
        return {"can": can, "tools": self._offers(what, t["names"][0]) if can else [], "own": others.usable(self._settings["other_program"])}

    def hand_over(self, id, program):
        """Give a download on the list to another program. PinDown pauses it and keeps what it has."""
        t, address = self._address_for(id)
        if not address or not others.give(program, address, self._settings["other_program"], t["names"][0]):
            return {"error": {"key": "other_failed", "values": {}}}
        self.pause([t["id"]])
        name = next((o["name"] for o in self._offers(address, t["names"][0]) if o["id"] == program), "")
        return {"name": name, "signed": bool(t["signed"])}

    def other_tools(self):
        """For the settings: what was found, and the program that the user has chosen."""
        own = self._settings["other_program"]
        return {"found": [others.title(k, v, self._t("thunder")) for k, v in others.found(own).items() if k != "own"],
                "own": others.name_of(own) if others.usable(own) else ""}

    def pick_program(self):
        """Let the user choose a download program of their own. Returns as other_tools, or None if nothing was chosen."""
        start = "/Applications" if MAC else os.environ.get("ProgramFiles", "")
        picked = self._main.create_file_dialog(webview.FileDialog.OPEN, directory=start,
                                               file_types=("Applications (*.app)" if MAC else "Programs (*.exe)",))
        if not picked:
            return None
        program = os.path.normpath(picked[0] if isinstance(picked, (list, tuple)) else picked)
        if not others.usable(program):
            return None
        self._settings["other_program"] = program
        self._save()
        return self.other_tools()

    def forget_program(self):
        self._settings["other_program"] = ""
        self._save()
        return self.other_tools()

    # ---- the card

    def _pop(self, mode, seconds, **more):
        """Show the card, unless the main window is in front, a full-screen program runs, or it is switched off."""
        if not self._corner or mode in ("offer", "finished", "failed", "received", "sent", "steam") and (
                self._settings["popups"] != "on" or _in_front(self._main) or _full_screen()):
            return
        if not self._corner or mode in ("update", "updated") and _full_screen():
            return
        if mode != "browser" and self._card.get("mode") == "browser" and not self._question["done"].is_set():
            return                          # a question waits for its answer
        if self._ending and mode not in ("ending", "browser"):
            return                          # the warning must stay
        self._serial += 1
        mine, self._card_at = self._serial, time.time()
        self._card = {"mode": mode, "serial": mine, "seconds": seconds, **more}

        def show():
            self._size_card(bool(more.get("others") or more.get("copy")))
            new = self._corner in self._pages.gone or not self._corner.events.loaded.is_set()
            self._pages.wake(self._corner)
            if new:
                end = time.time() + 2
                while time.time() < end and not self._pages.ask(self._corner, "typeof card === 'object' && !!card.mode"):
                    time.sleep(0.03)
            threading.Thread(target=self._corner.evaluate_js, args=("window.wake && wake()",), daemon=True).start()
            time.sleep(0.12)                # so that it does not appear with the words of the last card
            if self._card.get("serial") == mine:
                (self._desktop.card_in if self._desktop and not MAC else _place_in_corner)(self._corner)
        threading.Thread(target=show, daemon=True).start()
        return True

    def _size_card(self, more):
        """The card is higher while it has the row of other programs. Its lower right corner stays; on a Mac the upper one."""
        width, height = CARD_MORE if more else CARD
        try:
            if MAC:
                self._corner.resize(width, height)
            elif WINDOWS:
                u, h = ctypes.windll.user32, _handle(self._corner)
                r, scale = (ctypes.c_long * 4)(), u.GetDpiForWindow(h) / 96
                u.GetWindowRect(h, ctypes.byref(r))
                w, high = int(width * scale), int(height * scale)
                if (w, high) != (r[2] - r[0], r[3] - r[1]):     # without showing it or taking the keyboard
                    u.SetWindowPos(h, None, r[2] - w, r[3] - high, w, high, 0x14)
        except Exception:                   # the window is closing
            pass

    def card(self):
        c = dict(self._card)
        if c.get("mode") in ("update", "updated"):
            c["update"] = self._update_state()
        if c.get("mode") == "progress":
            c["live"] = self._list.state()["live"].get(c["id"])
            c["devices"] = [d for d in self._devices(self._list.speeds()) if d["state"] == "helping"]
            t = self._list._task(c["id"])
            if not t or t["status"] == "paused":
                self.card_close()
                return {}
        if c.get("mode") == "ending":
            if not self._ending:
                return {}
            c["left"] = max(0, round(self._ending["until"] - time.time()))
        return {**c, "language": self._settings["language"]} if c else {}

    def card_close(self):
        if self._card.get("mode") == "browser":
            self._answer(False)             # closed without an answer: the browser goes on
        self._card = {}
        if self._corner:
            (self._desktop.card_out if self._desktop and not MAC else _hide)(self._corner)

    def card_press(self, button):
        c, first = self._card, button == "first"
        mode = c.get("mode")
        other = button[6:] if button.startswith("other:") else ""
        if mode == "browser" and (other or button == "copy"):
            self._answer(other or "copy")
        elif mode == "offer" and other:
            self._offer = None
            self.card_close()
            self._give(other, c["address"], c["title"], c["title"])
            return
        elif mode == "browser":
            self._answer(first)
            self._card = {**c, "mode": "wait", "others": [], "copy": False} if first else c
            if first:                       # the next card follows as soon as the file was checked
                self._size_card(False)
                return
        elif mode == "offer" and c.get("state") == "netdisk":
            self._offer = None
            if first:
                self._open_pan({"key": c["key"], "url": c["link"], "code": c["code"]})
        elif mode == "offer":
            if first and not c["variants"]:
                self._offer = None
                r = self.add(c["link"], None, None, None, None)
                if "id" in r:
                    self._pop("progress", PROGRESS, id=r["id"], title=c["title"])
                    return
                self._open_new(c["link"])          # the window says what is wrong, and it can be tried again there
            else:
                self._offer = None
                self._open_new(c["link"])
        elif mode == "progress" and not first:
            self.pause(c["id"])
        elif mode == "ending":
            self.when_done("nothing")
        elif mode == "update":
            state = self._update.state
            if first and state == "available" and update.place():
                self.update_get()           # the card stays and shows the progress
                self._card = {**c, "seconds": 0, "serial": self._serial + 1}
                self._serial += 1
                return
            if first and state in ("available", "ready"):
                (self.update_get if state == "available" else self.update_install)()
        elif mode in ("updated", "sent", "steam"):
            pass
        elif mode == "login":
            if first:
                self.open_login()
        elif mode == "received":            # never opened from here: it came from elsewhere
            self._open_done(c["id"], "show")
        elif mode == "finished":
            self._open_done(c["id"], "open" if first and c["count"] == 1 else "show")
        elif mode == "background":
            if not first:
                self.card_close()
                self._ask_to_quit()
                return
        elif mode:
            self._show()
        self.card_close()

    def _open_done(self, id, action):
        """The buttons of the card for a finished file. If it is gone by now, the main window asks what to do."""
        if self.gone([id], action):
            self._show()
            self._run(f"ifThere({json.dumps([id])}, {json.dumps(action)})")
        else:
            (self.open_file if action == "open" else self.show_file)(id)

    # ---- called from the main window

    def totals(self):
        return self._list.totals.view()

    def totals_reset(self):
        self._list.totals.reset()
        return self.totals()

    def boot(self):
        return {"text": self._text, "settings": self._settings, "adb": bool(core.adb_path()), "windows": WINDOWS, "types": [k["id"] for k in kinds.usual.all],
                "system": "windows" if WINDOWS else "mac" if MAC else "linux", "startup": startup.possible()}

    def state(self, rev):
        self._looking = time.time()
        s, test = self._list.state(rev), self._test_state()
        devices = self._devices(test.pop("speeds") if test and test["stage"] == "testing" else None)
        if test and test["stage"] == "testing":
            for d in devices:
                d["state"] = "helping" if d["id"] == "pc" or test["step"] == "together" else "standby"
        if hasattr(self._ways.get("air"), "watched"):
            self._ways["air"].watched = time.time()         # somebody is looking: keep the list of devices fresh
        shown = {d["id"] for d in devices}
        s.update(absent=[{k: d[k] for k in ("id", "name", "kind", "note", "network", "title") if k in d} for d in self._known()
                         if (d["note"] == "network_confirm" or d["own"] and d["kind"] != "net" and not d["here"]) and d["id"] not in shown]
                 if self._settings["helpers"] != "off" else [])
        s.update(devices=devices, note=self._why(), serving=self._serving(), offer=self._offer, test=test, then=self._then,
                 ending=self._ending and {"what": self._ending["what"], "left": max(0, round(self._ending["until"] - time.time()))},
                 update=self._update_state(), zoom=self._settings["zoom"], away=self._away,
                 sending=self._sending_state(), steam=self._steam.state() if self._steam else None, source=self._others.state() if self._others else None, said=self._said)
        return s

    def set(self, key, value):
        if key in self._settings and key != "other_program" and isinstance(value, str):      # see pick_program
            if not extra.good(key, value) or key not in extra.GOOD and value not in CHOICES.get(key, (value,)):
                return
            self._settings[key] = value
            self._save()
            self._changed(key)
            if key == "helpers":
                self._list.set_mode(value)
                self._looked = 0.0
            elif key == "limit":
                self._list.set_limit(value)
            elif key in ("proxy", "proxy_address", "proxy_without"):
                net.use(self._settings["proxy"], self._settings["proxy_address"], self._settings["proxy_without"])
            elif key == "ball":
                self._ball_off = False
            elif key == "language":
                self._tell_iphone()
            elif key == "share" and "lan" in self._ways:
                self._ways["lan"].share = value == "on"
            elif key == "steam" and value == "on" and self._steam:
                self._steam.again()
            elif key == "look":
                self._wear()
            elif key == "zoom":
                self._zoom()
            elif key in ("startup", "startup_told") and startup.possible():
                startup.switch(self._settings["startup"] == "on")

    def paste(self):
        text = _clipboard()
        self._pan_shares(text)              # the code of a netdisk share stands beside its link
        return "\n".join(core.links_in(text)) or text[:2000]

    def links(self, text):
        """The links in a text that was pasted or dropped."""
        self._pan_shares(text)
        return core.links_in(str(text))

    def own_copy(self, link):
        self._own = link                    # do not offer a link that was copied from the list

    def dismiss_offer(self):
        self._offer = None

    def set_proxy(self, address):
        """The user's own proxy. Returns how it was understood."""
        found = net.form(address)
        if not found:
            return {"error": {"key": "proxy_bad", "values": {}}}
        self.set("proxy_address", found)
        return {"address": found}

    def open_page(self, id):
        """The page a download came from, to sign in there or to begin it once more: PinDown then goes on with what it has."""
        page = self._list.expect(id)
        if page.lower().startswith(("http://", "https://")):
            # The browser whose extension hands over the cookies, if the user has set up another one for pages.
            known, there = self._connected(), guide.browsers()
            program = next((there[b] for b in known if b in there), None) if known and guide._usual() not in known else None
            if not program or not guide.start(program, page):
                _open(page)

    def open_login(self):
        """The login page of the network shows up when the browser opens any plain http address."""
        _open(net.page)

    def pick_folder(self, start):
        while start and not os.path.isdir(start):
            start = os.path.dirname(start) if os.path.dirname(start) != start else ""
        picked = self._main.create_file_dialog(webview.FileDialog.FOLDER, directory=start or "")
        return os.path.normpath(picked[0] if isinstance(picked, (list, tuple)) else picked) if picked else None

    def folder_for(self, category, link):
        sub, files = self._list.found.get(link, ("", ()))
        return os.path.normpath(os.path.join(self._list.folder_for(category), "" if files and getattr(files[0], "release", False) else sub))

    def look_up(self, link):
        """What is behind a link; for a netdisk share {"pan": {"key", "url", "code"}}, and the netdisk's sheet takes over."""
        share = self._pan_of(link)
        if share:
            return {"pan": share}
        try:
            sub, files = self._list.look_up(link)
        except core.UserError as e:
            why = net.explain(e, link)
            return {"wait" if why.key in net.WAIT else "error": _error(why)}        # "wait": ask again in a moment
        except Exception as e:
            return {"error": {"key": "unexpected", "values": {"detail": f"{type(e).__name__}: {e}"}}}
        names = [f.path.replace(os.sep, "/") for f in files]
        kind = self._list.category(link, files, sub)
        bt, release = bool(getattr(files[0], "torrent", "")), getattr(files[0], "release", False)
        as_named = bt or release or getattr(files[0], "netdisk", "")
        return {"title": (sub if as_named else sub.replace("_", "/", 1)) or names[0], "torrent": bt, "category": kind, "folder": self.folder_for(kind, link),
                "files": [{"name": n, "size": f.size} for n, f in zip(names, files)], "count": len(files),
                "stream": self._qualities(files[0]) if getattr(files[0], "stream", False) else None,
                "size": sum(max(f.size, 0) for f in files), "variants": release or not bt and sum(n.lower().endswith(".gguf") for n in names) > 1,
                "listed": self._list.listed(link), "zip": len(files) == 1 and extra.peek.possible(files[0]), "live": files[0].live}

    def places(self, link, picks):
        """Where else the chosen files of a model can go: [{"id", "folder"}]"""
        return places.offers(self._list.address(link), self._list.found.get(link, ("", ()))[1], picks)

    def look_up_end(self, link):
        """Nobody waits for the contents of this magnet link any more."""
        torrent.cancel(core.links.unwrap(link))

    def pick_torrents(self):
        """Let the user choose .torrent files on this computer."""
        picked = self._main.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True, file_types=("BitTorrent (*.torrent)",))
        return "\n".join(os.path.normpath(p) for p in picked or ())

    def keep_torrent(self, name, data):
        """A .torrent file was dropped on the page, which does not know where it lies. Returns the path of our copy."""
        stem, ext = os.path.splitext(os.path.basename(core.safe_path(str(name))))
        try:
            data = base64.b64decode(data)
            if ext.lower() != ".torrent" or len(data) > torrent.TORRENT_MAX:
                return ""
            # Many sites call all of theirs the same, so the name alone would mix them up.
            path = os.path.join(core.HOME, "torrents", f"{stem[:80]} {hashlib.sha256(data).hexdigest()[:8]}{ext}")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        except (OSError, ValueError):
            return ""
        return path

    @staticmethod
    def _qualities(f):
        """What can be chosen for a video."""
        return {"qualities": f.qualities, "quality": f.quality, "languages": f.languages, "language": f.language, "subtitles": f.subtitles}

    def add(self, link, picks, name, category, folder, quality=None, language=None, start=None, queue="", place="", checksum="", subtitle=None):
        """`start`: "HH:MM", the next time it is that late; None: now. `queue`: when that one is started; `place`: see places.py."""
        try:
            if link not in self._list.found:
                self._list.look_up(link)
            if quality or language or subtitle:
                link = self._list.choose(link, quality, language, subtitle)
            if self._offer and self._offer["link"] == link:
                self._offer = None
            return {"id": self._list.add(link, picks, name, category, folder, start=_next(start), queue=queue or "", place=place or None,
                                        checksum=checksum or "")["id"]}
        except core.UserError as e:
            return {"error": _error(e)}

    def add_all(self, links, folder, start=None, queue=""):
        """Several links that were looked up. The first one begins first."""
        if self._offer and "\n" in self._offer["link"]:
            self._offer = None
        added, bad = None, None
        for link in links:
            r = self.add(link, None, None, None, folder, start=start, queue=queue)
            added, bad = added or r.get("id"), bad or r.get("error")
        if not added:
            return {"error": bad}
        return {"id": added, "failed": bad} if bad else {"id": added}          # some came, and the rest is said

    def relink(self, id, link):
        try:
            self._list.relink(id, link)
        except core.UserError as e:
            return {"error": _error(e)}

    # `ids`: one, several, or None for all

    def pause(self, ids):
        self._came_to_end = False           # stopped by hand is not finished
        self._list.pause(ids)

    def resume(self, ids):
        self._list.resume(ids)

    def remove(self, ids):
        """True: for a while `undo` brings them back."""
        return self._list.remove(ids, UNDO)

    def undo(self, ids):
        self._list.undo(ids)

    def move(self, ids, other, after):
        self._list.move(ids, other, bool(after))

    def first(self, ids):
        self._list.first(ids)

    def limit(self, ids, megabytes):
        """The speed limit of single downloads."""
        if extra.good("limit", megabytes):
            self._list.limit(ids, megabytes)

    def _paths(self, id):
        t = self._list._task(id)
        return [p for p in (t["paths"] if t else []) if os.path.exists(after._long(p))]

    def open_file(self, id):
        paths, t = self._paths(id), self._list._task(id)
        unpacked = t and gone.unpacked(t)           # also when the archive itself was deleted
        if not paths and not unpacked or t and gone.headless(t):
            return {"error": {"key": "file_gone", "values": {}}}
        try:
            _open(unpacked or paths[0])
        except OSError:                     # no program for this type: show it instead
            self.show_file(id)

    # ---- playing during the download

    _said = None                        # the newest words about it: {n, key, values}

    def _player_says(self, key, values):
        self._said = {"n": (self._said or {"n": 0})["n"] + 1, "key": key, "values": values}

    def play(self, id, file=0):
        """Open a file that is still coming in the player, as soon as enough is there."""
        return self._error_of(self._list.player.play, id, int(file))

    def play_stop(self, id):
        self._list.player.stop(id)

    def show_file(self, id):
        paths, t = self._paths(id), self._list._task(id)
        if not paths:
            if t and gone.unpacked(t):
                _open(t["unpacked"])
                return
            return {"error": {"key": "file_gone", "values": {}}}
        if len(t["names"]) > 1:
            _open(t["folder"])
        elif WINDOWS:
            subprocess.Popen(f'explorer /select,"{paths[0]}"')
        else:
            subprocess.Popen(["open", "-R", paths[0]] if sys.platform == "darwin" else ["xdg-open", os.path.dirname(paths[0])])

    def trash(self, id):
        paths, t = self._paths(id), self._list._task(id)
        if t and t["place"]:
            kept = [p for o in list(self._list.tasks) if o["id"] != id and o["status"] == "finished" for p in o["paths"]]
            good = places.delete(t["place"], paths, kept, _to_recycle_bin)
        else:
            good = not paths or _to_recycle_bin(paths)
        if not good:
            return {"error": {"key": "file_error", "values": {"detail": ""}}}
        self._list.remove(id)

    _fetching, _fetch_error = False, None       # Google's adb, which Android phones on the cable need

    def install_adb(self):
        """In the background: the guide goes on meanwhile and shows how it is, see `pairing`."""
        if self._fetching or core.adb_path():
            return

        def work():
            try:
                core.install_adb()
            except core.UserError as e:
                self._fetch_error = _error(e)
            finally:
                self._fetching = False
        self._fetching, self._fetch_error = True, None
        threading.Thread(target=work, daemon=True).start()

    # ---- the sheet "Add a device"

    def _known(self):
        """The devices that were added, and those that just are here: [{"id", "kind", "name", "here", "own", "color", "note"}]"""
        here, known = set(self._around), {}
        for prefix, way in self._ways.items():      # the ones that are remembered can also be forgotten
            for i, d in list((getattr(way, "names", None) or getattr(way, "known", None) or {}).items()):
                known[f"{prefix}:{i}"] = d["name"] if isinstance(d, dict) else d
        found = [{"id": i, "kind": i[:3], "name": n, "here": i in here, "own": True, "color": core.about(i)["color"]} for i, n in known.items()]
        by_id = {core.phone_id(s): s for s in here if s in core.plugged and core.phone_id(s)}
        for f in found:                             # a paired phone that is at the cable now
            f["here"] = f["here"] or f["id"][4:] in by_id
            way = self._ways.get(f["kind"])
            if hasattr(way, "status") and not (f["id"][4:] in by_id and f["kind"] == "air"):       # these can say why they don't help
                f["note"] = way.status(f["id"][4:])
                f["here"] = f["note"] == "phone_ready"
            else:
                f["note"] = "phone_ready" if f["here"] else "web_away" if f["kind"] == "web" else "phone_away"
        found += [{"id": i, **core.about(i), "here": True, "own": False, "note": "phone_ready"} for i in sorted(here)
                  if i not in known and "air:" + (core.phone_id(i) or "?") not in known]
        nic = self._ways.get("nic")                 # other connections of this computer, and what the user said about their networks
        if nic:
            found += [{**w, "kind": "nic", "color": -1, "here": False, "own": False, "note": "network_confirm"} for w in nic.waiting()]
            found += [{"id": "net:" + i, "kind": "net", "name": n["name"], "color": 99, "here": False, "own": True, "note": "network_confirmed"}
                      for i, n in list(nic.confirmed.items())]
        found.sort(key=lambda f: (not f["here"], f["color"]))
        return found

    def confirm_network(self, network):
        """The user states that this network of another adapter is not a mobile network."""
        good = "nic" in self._ways and self._ways["nic"].confirm(str(network))
        self._looked = 0.0
        return good

    def pairing(self, way=""):
        """Asked every second while the sheet is open. `way`: the page that is shown, such as "web" or "cable"."""
        self._looking = time.time()
        air, web, ios = (self._ways.get(k) for k in ("air", "web", "ios"))
        if ios and way == "cable":
            ios.want()
        return {"adb": bool(core.adb_path()), "fetching": self._fetching, "fetch_error": self._fetch_error,
                "air": bool(getattr(air, "on", False)) if air else None, "known": self._known(), "ways": list(self._ways),
                "cable": [{"serial": s, "name": core.phone_name(s), "note": note, "app": not air or core.phone_id(s) in air.names}
                          for s, note in core.plugged.items()],
                "ios": self._at_cable(ios) if ios else None, "joining": web.joining() if web and self._joining else None}

    # other computers ("lan"), Android phones in the same network ("air"), and iPhones with the app

    def nearby(self, way="lan"):
        """Asked every second while the sheet shows this page: which devices are there, and how does the pairing go?"""
        if hasattr(self._ways.get(way), "nearby"):
            return self._ways[way].nearby()
        return {"found": [], "note": "unavailable", "pairing": None, "name": "", "address": ""}

    def nearby_end(self, but=""):
        """The sheet no longer shows such a page, or only that of `but`."""
        for name in ("lan", "air"):
            if name != but and hasattr(self._ways.get(name), "nearby_end"):
                self._ways[name].nearby_end()

    def pair_ask(self, address, way="lan"):
        return hasattr(self._ways.get(way), "ask") and self._ways[way].ask(address)

    def pair_answer(self, yes, way="lan"):
        """The digits are the same on both devices, or not."""
        if hasattr(self._ways.get(way), "answer"):
            self._ways[way].answer(bool(yes))

    def phone_app(self):
        """The QR code with which an Android phone downloads the app, straight from the published files."""
        from . import qr
        return qr.svg(update.FILES.format(version=update.__version__, name=f"PinDown-{update.__version__}-android.apk"))

    def open_store(self):
        """"Apple Devices" in the Microsoft Store, for an iPhone on the cable."""
        _open("ms-windows-store://pdp/?productid=9NP83LWLPZ9K")

    def app_code(self):
        """The QR code for the PinDown app on an iPhone."""
        return self._ways["lan"].code() if "lan" in self._ways else ""

    _joining = False

    @staticmethod
    def _at_cable(ios):
        """{"name", "note", "done"} of an iPhone or iPad at the cable; `done`: the steps that are behind the user."""
        try:
            devices, note = ios.look()
            return {"name": ios.info(devices[0])["name"] if devices else "", "note": "phone_ready" if devices else note,
                    "done": ios.done()}
        except Exception:
            return {"name": "", "note": "ios_again", "done": []}

    def cable_code(self):
        """The QR code of the page that an iPhone at the cable opens."""
        from . import qr
        try:
            return qr.svg(self._ways["ios"].address)
        except Exception:
            return ""

    def join(self, way=0):
        """The QR code for iPhone and iPad."""
        self._joining = True
        return self._ways["web"].join(way) if "web" in self._ways else {}

    def join_end(self):
        if self._joining and "web" in self._ways:
            self._ways["web"].join_end()
        self._joining = False

    def set_air(self, on):
        """The user's choice: may Android phones be reached by Bluetooth and a private network of this computer?"""
        if "air" in self._ways:
            self._ways["air"].switch(bool(on))

    def put_app(self, serial):
        """Install PinDown on the Android phone at the cable and pair it."""
        try:
            self._ways["air"].install(serial)
            core.forget_phone(serial)
            return {"ok": True}
        except core.UserError as e:
            return {"error": _error(e)}

    def forget(self, device):
        if device.startswith("net:"):
            self._ways["nic"].withdraw(device[4:])
            self._looked = 0.0
            return
        way = self._ways[device[:3]]
        if self._moves:                     # the devices are looked for in the background, after the window is there
            self._moves.forget(device)
        try:
            way.forget(device)
        except TypeError:                   # all Android phones share one code
            way.forget()

    def test(self):
        """Measure what the other devices add."""
        if not self._test and not self._list.busy() and not self._guests("active"):
            self._meter, self._test = core.Meter(2), core.SpeedTest()
            self._test.start()

    def stop_test(self):
        if self._test:
            self._test.stop()

    def _test_state(self):
        if not self._test:
            return None
        s = self._test.snapshot()
        pc, phone, _ = self._meter.update(s)
        speeds = dict(self._meter.devices)
        if s["stage"] != "testing":
            self._test = None
        elif self._list.busy():
            self._test.stop()               # a download is more important
        return {"stage": s["stage"], "step": s["step"], "pc": pc, "phone": phone, "speeds": speeds, "result": s["result"],
                "error": _error(s["error"]) if s["error"] else None}

    # ---- windows

    def _show(self):
        if MAC:
            mac.in_dock(True)
        if not WINDOWS:
            self._away = False
            threading.Thread(target=self._tell, args=("window.seen && seen()",), daemon=True).start()
            self._main.show()
            self._main.restore()
            return
        self._away, self._patience = False, LET_GO
        self._pages.wake(self._main, wait=0)
        if self._main.events.loaded.is_set():   # it brings itself up to date while the window appears
            threading.Thread(target=self._tell, args=("window.seen && seen()",), daemon=True).start()
        user, window = ctypes.windll.user32, _handle(self._main)
        self._main.show()
        if user.IsIconic(window):               # back to what it was before: that may have been the whole screen
            user.ShowWindow(window, 9)
        user.SetForegroundWindow(window)
        if self._progress:
            self._progress.again()          # the button in the taskbar is a new one

    def _closing(self):
        """The main window's close button."""
        if self._leaving:
            return True
        if self._tray and self._settings["background"] == "on":
            threading.Thread(target=self._to_background, daemon=True).start()
            return False
        if self._busy() or self._guests("needed"):
            # Ask in the page. It must not be called from inside this event, or both sides wait for ever.
            threading.Thread(target=self._run, args=("askToQuit()",), daemon=True).start()
            return False
        threading.Thread(target=self.quit, daemon=True).start()
        return False

    # what the windows look like

    def _dark(self):
        look = self._settings["look"]
        return look == "dark" or look == "system" and _system_dark()

    def _prepare(self, window):
        """A page was just made, in the thread of the windows. It gets its colours and its size before anything is seen of it."""
        try:
            view = window.native.browser.webview
        except AttributeError:                  # another kind of browser
            return

        def failed(sender, e):                  # 0: the browser itself, 1: what draws this page. The others come back alone
            try:
                if int(e.ProcessFailedKind) in (0, 1) and not self._leaving:
                    threading.Thread(target=self._pages.renew, args=(window,), daemon=True).start()
            except Exception:
                pass

        def ready(sender, e):
            if not e.IsSuccess:                 # on a very busy computer the browser may not start
                threading.Thread(target=missing, daemon=True).start()
                return
            try:
                view.CoreWebView2.ProcessFailed += failed
                if window is self._main:
                    view.ZoomFactor = float(self._settings["zoom"])
                    before, now = self._settings["browser_folder"], self._pages.folder()
                    if now != before:           # left behind by a crash, or by a browser that ended slowly
                        self._settings["browser_folder"] = now
                        self._save()
                        threading.Thread(target=pages.tidy, args=(before,), daemon=True).start()
            except Exception:                   # an old WebView2: it follows the system by itself
                pass

        def missing():
            """Is there still no browser behind the page?"""
            none = []
            try:
                self._pages._on_ui(window, lambda: none.append(window.native.browser.webview is view and view.CoreWebView2 is None))
            except Exception:                   # the window or the page is gone
                return
            if none[0] and not self._leaving:
                self._pages.renew(window)
        view.CoreWebView2InitializationCompleted += ready
        late = threading.Timer(45, missing)     # it may also fail without a word
        late.daemon = True
        late.start()

    @staticmethod
    def _tint(window):
        """What is seen before the page is there, and at the edges. In the thread of the windows."""
        from System.Drawing import ColorTranslator
        color = ColorTranslator.FromHtml(window.background_color)
        window.native.BackColor = window.native.browser.webview.DefaultBackgroundColor = color

    def _wear(self):
        """The look was changed, here or in the system."""
        self._looks = self._settings["look"], self._dark()
        if self._desktop and hasattr(self._desktop, "dark"):
            self._desktop.dark(self._dark())
        if MAC:
            mac.look(self._settings["look"])
        dark = self._dark()
        for w in (self._main, self._corner, self._small):
            if not w or not w.native:
                continue
            w.background_color = LOOKS[dark][0]
            w.real_url = _look_in(w.real_url.partition("#")[0], dark)       # for a new page
            _dress(w, small=w is self._corner, dark=dark)
            if w not in self._pages.gone:
                threading.Thread(target=self._wear_page, args=(w,), daemon=True).start()
                try:
                    if WINDOWS:
                        self._pages._on_ui(w, lambda: self._tint(w))
                except Exception:
                    pass

    def _wear_page(self, window):
        """Until the page has the look of now: a busy computer answers late, and two changes may overtake each other."""
        for _ in range(10):
            dark = self._dark()
            done = self._pages.ask(window, f"document.documentElement.dataset.look = '{'dark' if dark else 'light'}'")
            if done and dark == self._dark() or window in self._pages.gone or self._leaving:
                return

    def _follow_system(self):
        if self._corner and self._looks != (self._settings["look"], self._dark()):
            self._wear()

    def _zoom(self):
        def change():
            self._main.native.browser.webview.ZoomFactor = float(self._settings["zoom"])
        if WINDOWS and self._main not in self._pages.gone:
            try:
                self._pages._on_ui(self._main, change)
            except Exception:
                pass
        elif MAC:
            mac.zoom(self._main, float(self._settings["zoom"]))

    def _keep_place(self):
        """Remember where the window is, once it has come to rest."""
        now = _place(self._main, self._settings["place"]) if WINDOWS and self._main.native else ""
        if now and now == self._stood and now != self._settings["place"]:
            self.set("place", now)
        self._stood = now

    # nobody looks

    def _doze(self):
        """Without a window its page is let go after a while, and the card's as well when nothing is on its way."""
        if not WINDOWS or self._leaving or not self._corner or self._pan_signing():     # a new page would take the cookies
            return
        moving = self._list.moving() or bool(self._list.unpacking)
        self._hidden = (self._hidden or time.time()) if self._away else 0.0
        if moving:
            self._ready_card()
        if self._hidden and time.time() - self._hidden > self._patience and not self._small:
            if self._main not in self._pages.gone and self._pages.ask(self._main, "!window.mayRest || mayRest()") is not False:
                self._pages.rest(self._main)
            if not (moving or self._card or self._ending) and time.time() - self._card_at > self._patience:
                self._pages.rest(self._corner)

    def _ready_card(self):
        """There may be something to say soon: the card needs its page."""
        self._card_at = time.time()
        if self._corner in self._pages.gone:
            threading.Thread(target=self._pages.wake, args=(self._corner,), daemon=True).start()

    def _run(self, code):
        """Something for the main page that needs its list and words. It may have to be made first."""
        self._pages.wake(self._main)
        end = time.time() + 10
        while not self._pages.ask(self._main, "window.ready === true") and time.time() < end:
            time.sleep(0.05)
        self._main.evaluate_js(code)

    def _tell(self, code):
        """Something for the main page, if there is one. A new one asks for everything itself."""
        if self._main not in self._pages.gone:
            self._main.evaluate_js(code)

    def _to_background(self):
        self._away = True
        self._main.hide()
        if MAC:
            mac.in_dock(False)
        if self._settings["told"] != "on":
            self.set("told", "on")
            self._pop("background", FAILED)

    def _ask_to_quit(self):
        if self._busy() or self._guests("needed"):
            self._show()
            self._run("askToQuit()")
        else:
            self.quit()

    def quit(self):
        if self._leaving:
            return
        self._leaving = True
        self._over.set()
        self.stop_test()
        self._update.close()
        if self._pan_signing():
            self._login.close()
        self._main.hide()                   # looks instant; saving may take a moment
        self.card_close()
        for g in (self._steam, self._others):
            if g:
                g.close()
        self._list.close()
        if self._moves:
            self._moves.close()
        if self._board:
            self._board.close()
        for h in core.helpers:
            try:
                h.close()
            except Exception:
                pass
        if self._tray:
            self._tray.remove()
        for w in (self._small, self._corner, self._main):
            if w:
                w.destroy()


# ---------------------------------------------------------------- system

def _extension_version():
    """Of the extension that came with this program. One that is older loads itself again."""
    try:
        with open(os.path.join(EXTENSION, "manifest.json"), encoding="utf-8") as f:
            return json.load(f)["version"]
    except (OSError, ValueError, KeyError):
        return ""


def _say_running():
    """Lets the installer know that PinDown is open. The handle lives as long as the program."""
    if WINDOWS:
        k = ctypes.windll.kernel32
        k.CreateMutexW.restype = ctypes.c_void_p
        return k.CreateMutexW(None, False, update.RUNNING)


def _look_in(page, dark):
    """The address of a page that knows from the first moment what it looks like."""
    return page + ("#dark" if dark else "")


def _system_dark():
    """Does the system want programs to be dark?"""
    if MAC:
        return mac.dark()
    if not WINDOWS:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def _screens():
    """(left, top, right, bottom) of what is free on each screen, the main one first."""
    class Info(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint), ("all", ctypes.c_long * 4), ("free", ctypes.c_long * 4), ("flags", ctypes.c_uint)]
    found, user = [], ctypes.windll.user32

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    def one(screen, *_):
        i = Info(ctypes.sizeof(Info))
        if user.GetMonitorInfoW(ctypes.c_void_p(screen), ctypes.byref(i)):
            found.append((not i.flags & 1, tuple(i.free)))
        return 1
    user.EnumDisplayMonitors(None, None, one, None)
    return [free for _, free in sorted(found)] or [(0, 0, 1280, 720)]


def _fit(place, screens, scale):
    """For `create_window`: where the window was last if that is still on a screen, and never larger than the screen."""
    width, height, more, area = SIZE[0] * scale, SIZE[1] * scale, {}, screens[0]
    numbers = [int(n) for n in place.split(",")] if core.re.fullmatch(r"(-?\d+,){4}[01]", place) else None
    if numbers:
        x, y, width, height, whole = numbers
        # The bar at the top must be within reach, or nobody can move the window.
        reach = lambda s: min(x + width, s[2]) - max(x, s[0]) if s[1] - 20 <= y <= s[3] - 40 else 0
        best = max(screens, key=reach)
        if reach(best) >= 120:
            area = best
            edge = int(8 * scale)               # windows have invisible borders that may stand out
            width, height = min(width, area[2] - area[0] + 2 * edge), min(height, area[3] - area[1] + edge)
            more = {"x": max(area[0] - edge, min(x, area[2] + edge - width)), "y": max(area[1], min(y, area[3] + edge - height))}
        if whole:
            more["maximized"] = True
    width, height = min(width, area[2] - area[0]) if "x" not in more else width, min(height, area[3] - area[1]) if "x" not in more else height
    # Whole pixels again after pywebview has multiplied them with the scale.
    more = {k: v if v is True else (v + (0.01 if v >= 0 else -0.01)) / scale for k, v in more.items()}
    small = [min(LEAST[i], *((s[i + 2] - s[i]) / scale for s in screens)) for i in (0, 1)]
    return {"width": (width + 0.01) / scale, "height": (height + 0.01) / scale, "min_size": tuple(small), **more}


def _place(window, before):
    """"x,y,width,height,maximized" of the window, or "" while it is not to be seen."""
    user, handle, r = ctypes.windll.user32, _handle(window), (ctypes.c_long * 4)()
    if not user.IsWindowVisible(handle) or user.IsIconic(handle) or not user.GetWindowRect(handle, ctypes.byref(r)):
        return ""
    if user.IsZoomed(handle):                   # the size it goes back to is the one from before
        return (before.rsplit(",", 1)[0] if before else f"{r[0]},{r[1]},{SIZE[0]},{SIZE[1]}") + ",1"
    return f"{r[0]},{r[1]},{r[2] - r[0]},{r[3] - r[1]},0"


def _handle(window):
    return ctypes.c_void_p(window.native.Handle.ToInt64())


def _in_front(window):
    if MAC and window:
        return mac.in_front(window)
    if not WINDOWS or not window or not window.native:       # a browser may ask before the window is there
        return False
    front = ctypes.windll.user32.GetForegroundWindow
    front.restype = ctypes.c_void_p
    return front() == _handle(window).value


def _full_screen():
    """A game, video or presentation fills the screen: do not disturb."""
    if not WINDOWS:
        return False
    state = ctypes.c_int()
    ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    return state.value in (2, 3, 4)


def _place_in_corner(window):
    if MAC:
        return mac.card_in(window)
    if not WINDOWS:
        window.show()
        return
    u, h = ctypes.windll.user32, _handle(window)
    area, r = (ctypes.c_long * 4)(), (ctypes.c_long * 4)()
    u.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)
    u.GetWindowRect(h, ctypes.byref(r))
    gap = 16 * u.GetDpiForWindow(h) // 96
    # On top, but without taking the keyboard away from what the user is doing.
    u.SetWindowPos(h, ctypes.c_void_p(-1), area[2] - (r[2] - r[0]) - gap, area[3] - (r[3] - r[1]) - gap, 0, 0, 0x51)


def _hide(window):
    if MAC:
        mac.card_out(window)
    elif WINDOWS:
        ctypes.windll.user32.ShowWindow(_handle(window), 0)
    else:
        window.hide()


def _open(path):
    if WINDOWS:
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def _to_recycle_bin(paths):
    if MAC:
        return mac.trash(paths)
    if not WINDOWS:
        return False

    class Operation(ctypes.Structure):
        _fields_ = [("window", ctypes.c_void_p), ("what", ctypes.c_uint), ("source", ctypes.c_wchar_p),
                    ("target", ctypes.c_wchar_p), ("flags", ctypes.c_ushort), ("aborted", ctypes.c_int),
                    ("names", ctypes.c_void_p), ("title", ctypes.c_wchar_p)]
    source = ctypes.create_unicode_buffer("\0".join(paths) + "\0")
    op = Operation(None, 3, ctypes.cast(source, ctypes.c_wchar_p), None, 0x40 | 0x10 | 0x4 | 0x400, 0, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not op.aborted


def _clipboard_mark():
    """Changes whenever something new is copied. On Windows this does not read the clipboard."""
    return ctypes.windll.user32.GetClipboardSequenceNumber() if WINDOWS else mac.clipboard_mark() if MAC else hash(_clipboard())


def _clipboard_private():
    """Password managers mark what they copy, asking other programs not to look."""
    if MAC:
        return mac.clipboard_private()
    u = ctypes.windll.user32 if WINDOWS else None
    return bool(u and u.IsClipboardFormatAvailable(
        u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")))


def _clipboard():
    if MAC:
        return mac.clipboard()
    if WINDOWS:
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        u.GetClipboardData.restype = k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalLock.argtypes = k.GlobalUnlock.argtypes = [ctypes.c_void_p]
        if not u.OpenClipboard(None):
            return ""
        try:
            h = u.GetClipboardData(13)          # CF_UNICODETEXT
            p = k.GlobalLock(h) if h else None
            if not p:
                return ""
            try:
                return ctypes.wstring_at(p).strip()
            finally:
                k.GlobalUnlock(h)
        finally:
            u.CloseClipboard()
    for cmd in (["wl-paste", "-n"], ["xclip", "-o", "-selection", "clipboard"]):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            continue
    return ""


def _dress(window, small=False, dark=False):
    """Windows: our icon, a title bar in the colour of the page, round corners for the card."""
    if not WINDOWS:
        return
    try:
        hwnd, user = _handle(window), ctypes.windll.user32
        page, words = (int(c[5:7] + c[3:5] + c[1:3], 16) for c in LOOKS[dark])
        looks = [(33, 2), (20, int(dark))] if small else [(20, int(dark)), (35, page), (36, words)]
        for attribute, value in looks:
            v = ctypes.c_int(value)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(v), 4)
        if small:                               # no button on the taskbar, never takes the keyboard
            style = user.GetWindowLongW(hwnd, -20)
            user.SetWindowLongW(hwnd, -20, (style | 0x80 | 0x08000000) & ~0x40000)
            return
        user.LoadImageW.restype = ctypes.c_void_p
        for which, px in ((0, 16), (1, 32)):
            scale = max(user.GetDpiForWindow(hwnd), 96) / 96
            icon = user.LoadImageW(None, os.path.join(HERE, "ui", "icon.ico"), 1, int(px * scale), int(px * scale), 0x10)
            user.SendMessageW(hwnd, 0x80, which, ctypes.c_void_p(icon))
    except (AttributeError, OSError):
        pass


def _entries(api):
    """The menu of the icon next to the clock: (key of the words, what it does). None: a line, or only words."""
    return [("tray_devices", None), (None, None), ("show_window", api._show), ("pause_all", lambda: api.pause(None)),
            ("resume_all", lambda: api.resume(None)), (None, None),
            ("share", lambda: api.set("share", "off" if api._settings["share"] == "on" else "on")), (None, None), ("quit", api._ask_to_quit)]


def _entry(api, key):
    """(words, can it be chosen, is it ticked) right now."""
    if key == "tray_devices":
        n = sum(d["id"] != "pc" for d in api._devices())
        others = api._serving()
        return (api._t("serving").format(name=others[0]["name"]) if others else api._t(key).format(n=n)), False, False
    return api._t(key), True, key == "share" and api._settings["share"] == "on"


class _Tray:
    """The icon next to the clock (Windows)."""

    def __init__(self, api):
        clr = core.load_dotnet()
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        import System.Windows.Forms as Forms
        from System import Action
        from System.Drawing import Icon
        self.api, self.act = api, Action
        self.icon = Forms.NotifyIcon()
        self.icon.Icon = Icon(os.path.join(HERE, "ui", "icon.ico"), Forms.SystemInformation.SmallIconSize)
        self.icon.Text = "PinDown"
        menu = Forms.ContextMenu()              # the one Windows draws itself: it follows the look, see `desktop.dark`
        run = lambda f: lambda *a: threading.Thread(target=f, daemon=True).start()
        self.items = []
        for key, f in _entries(api):
            if not key:
                menu.MenuItems.Add(Forms.MenuItem("-"))
                continue
            item = Forms.MenuItem(api._t(key))
            if f:
                item.Click += run(f)
            menu.MenuItems.Add(item)
            self.items.append((key, item))

        def refresh(*a):                        # words may have changed with the language
            for key, item in self.items:
                item.Text, item.Enabled, item.Checked = _entry(api, key)
        menu.Popup += refresh
        self.menu = self.icon.ContextMenu = menu
        self.icon.MouseClick += lambda s, e: run(api._show)() if e.Button == Forms.MouseButtons.Left else None
        self.icon.Visible = True

    def tip(self, text):
        if self.icon.Text != text:
            self.icon.Text = text

    def remove(self):
        self.icon.Visible = False
        self.icon.Dispose()


def _already_open(show, hidden=False):
    """True if PinDown is running already (it then comes to the front). Otherwise call `show` when it is started again."""
    if not WINDOWS:
        return False
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateEventW.restype = ctypes.c_void_p
    event = ctypes.c_void_p(k.CreateEventW(None, False, False, ONE_ONLY))
    if ctypes.get_last_error() == 183:
        if not hidden:
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
            k.SetEvent(event)
        return True

    def listen():
        while True:
            if k.WaitForSingleObject(event, 0xFFFFFFFF) == 0:
                show()
    threading.Thread(target=listen, daemon=True).start()
    return False


def main():
    ref, hidden = [], startup.HIDDEN in sys.argv
    order = orders.read(sys.argv[1:]) if not hidden and orders.meant(sys.argv[1:], sys.stdout) else None
    if order:                                   # by way of a file, for the window that is open or for this one
        orders.send(order)
        hidden = bool(order.get("quiet") or order.get("wait"))
    if _already_open(lambda: ref and ref[0]._main and ref[0]._show(), hidden):
        return 0
    if WINDOWS:
        try:
            core.load_dotnet()
        except Exception:                       # pywebview tries another .NET, or says what is missing
            pass
        ctypes.windll.user32.SetProcessDPIAware()       # pywebview does it too, but the size of the screen is needed before
    _say_running()
    api = Api()
    ref.append(api)
    page = lambda name: _look_in(os.path.join(HERE, "ui", name), api._dark())
    color = LOOKS[api._dark()][0]
    if WINDOWS:
        size = _fit(api._settings["place"], _screens(), ctypes.windll.user32.GetDpiForSystem() / 96)
    else:
        size = {"width": SIZE[0], "height": min(SIZE[1], mac.room()) if MAC else SIZE[1], "min_size": LEAST}
    if hidden:
        api._away, api._patience = True, LET_GO_FIRST
    main_window = api._main = webview.create_window("PinDown", page("index.html"), js_api=api, background_color=color, hidden=hidden, **size)
    card = webview.create_window("PinDown", page("card.html"), js_api=api, width=CARD[0], height=CARD[1],
                                 x=None if MAC else -12000, y=None if MAC else 0,      # pywebview fails on a Mac if it is on no screen
                                 min_size=CARD, resizable=False, frameless=True, easy_drag=False, focus=False,
                                 on_top=True, background_color=color, hidden=MAC)
    main_window.events.before_show += lambda: api._prepare(main_window)
    card.events.before_show += lambda: api._prepare(card)
    main_window.events.closing += api._closing
    if startup.possible() and api._settings["startup"] == api._settings["startup_told"] == "on":     # not before the user knows
        startup.switch(True)                    # again each time: the program may have been moved
    scheme.register()                           # pindown: links, for the button of the browser extension

    def dress_card():
        if api._corner:                         # its page was made again
            return
        _dress(card, small=True, dark=api._dark())
        _hide(card)
        api._corner = card
        threading.Timer(2, api._greet).start()
        api._update.start()

    dressed = threading.Lock()

    def dress_main():
        if not dressed.acquire(blocking=False):
            return
        _dress(main_window, dark=api._dark())
        if MAC:
            mac.look(api._settings["look"])
            mac.keep_place(main_window)
            mac.zoom(main_window, float(api._settings["zoom"]))
            def menu_bar():
                try:
                    api._tray = mac.Tray(_entries(api), lambda key: _entry(api, key))
                except Exception:               # without the icon, closing the window simply quits
                    api._tray = None
            mac.AppHelper.callAfter(menu_bar)
            if hidden:
                mac.in_dock(False)
        if WINDOWS:
            from System import Action

            def tray():
                try:
                    api._tray = _Tray(api)
                except Exception:               # without the icon, closing the window simply quits
                    api._tray = None
            main_window.native.Invoke(Action(tray))
    main_window.events.shown += dress_main
    if hidden:                                  # the first "shown" does not come everywhere for a window that isn't
        main_window.events.loaded += dress_main
    card.events.loaded += dress_card
    card.events.closing += lambda: api._leaving
    threading.Thread(target=api._watch, daemon=True).start()
    threading.Thread(target=api._float, daemon=True).start()
    bridge.start(api._from_browser)
    if MAC:
        def ready(now):
            if now and not api._leaving:        # the Mac shuts down
                api._list.close()
            return now or api._leaving
        mac.listen(api._show, api._ask_to_quit, ready)
    webview.start()
    api._over.set()
    api._pages.close()
    return 0


def run():
    """`main`, and then the end of the program."""
    code = main()
    if WINDOWS:
        # Python.NET is taken down while threads that still use it are running, and that can end in a crash too. So everything
        # else that wants to tidy up does so, and Windows ends the process with its threads.
        for t in threading.enumerate():
            if t is not threading.current_thread() and not t.daemon:
                t.join(5)
        if "pythonnet" in sys.modules:
            atexit.unregister(sys.modules["pythonnet"].unload)
        atexit._run_exitfuncs()
        for stream in (sys.stdout, sys.stderr):
            if stream:                          # there is none in the packaged program
                stream.flush()
        os._exit(code)
    return code
