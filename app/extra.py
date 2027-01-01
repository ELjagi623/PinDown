"""What the window can ask for besides downloading: queues, types, settings of single sites, lists, walks through a website, other
places and names, and orders from the command line. The work itself is done in queues.py, kinds.py, book.py, lists.py, grab.py,
peek.py and orders.py."""
import ctypes
import json
import os
import subprocess
import sys
import threading
import time

import webview

from . import after, book, core, gone, grab, kinds, lists, manager, net, orders, peek, trackers

NEW = {"again": "number", "allowance": "0", "connections": "0", "server_time": "off", "sound": "off", "scan": "off", "scan_program": "",
       "scan_arguments": "[File]", "proxy_without": "", "browser_dialog": "off", "browser_leave": "",
       "trackers": "on", "trackers_update": "on", "trackers_own": "", "model_place": "", "subtitles": ""}       # settings since 1.5
GOOD = {"again": r"number|replace", "allowance": r"0|[1-9]\d{0,6}/[1-9]\d{0,2}", "connections": r"0|[1-9]|[12]\d|3[0-2]", "server_time": r"on|off",
        "scan": r"off|defender|own", "browser_dialog": r"on|off", "trackers": r"on|off", "trackers_update": r"on|off", "model_place": r"|lmstudio|hf", "subtitles": r"|\*|[\w.-]{1,50}", "limit": r"0|\d{1,4}(\.\d{1,2})?"}
AT_ONCE = 200                   # files of a walk that are looked up in one go


def good(key, value):
    return key not in GOOD or bool(core.re.fullmatch(GOOD[key], value))


class Extra:
    """A part of window.Api."""

    _grab, _grab_files, _saver = None, [], None

    def _begin_extra(self):
        core.sites = book.Book(os.path.join(core.HOME, "sites.json"))
        core.most = int(self._settings["connections"])
        self._changed("trackers")
        self._grabs = grab.Projects(os.path.join(core.HOME, "grabs.json"))
        self._list.on_queue, self._list.on_start = self._queue_over, self._queue_began
        self._list.gathers = lambda id: any(p["queue"] == id for p in self._grabs.all)

    def _changed(self, key):
        if key == "connections":
            core.most = int(self._settings[key])
        elif key.startswith("trackers"):
            s = self._settings
            trackers.on, trackers.update, trackers.own = s["trackers"] == "on", s["trackers_update"] == "on", s["trackers_own"]

    def trackers(self, text=None):
        """The list of public trackers; `text` becomes the user's own one, unless it is what is used anyway. "": the usual list."""
        if text is not None:
            found = trackers.clean(text)[:trackers.MOST]
            if not found or found != trackers.listed():
                self.set("trackers_own", "\n".join(found))
        return {"list": trackers.listed(), "own": bool(self._settings["trackers_own"])}

    def _error_of(self, work, *a, **k):
        try:
            work(*a, **k)
            return {}
        except core.UserError as e:
            return {"error": {"key": e.key, "values": e.values}}

    # ---- the sheets of queues, types and sites

    def lists(self):
        """Everything these sheets show."""
        return {"queues": [dict(q) for q in self._list.queues.all], "types": [dict(k) for k in kinds.usual.all], "sites": core.sites.listed(),
                "grabs": [dict(p) for p in self._grabs.all], "usual": list(kinds.FOLDERS), "defender": bool(after.defender())}

    def queue_put(self, id, values):
        return self._list.queues.put(str(id), dict(values))

    def queue_do(self, id, what):
        {"start": self._list.queue_start, "stop": self._list.queue_stop, "remove": self._list.queue_remove}[what](id)
        if what == "remove":
            for p in [p for p in self._grabs.all if p["queue"] == id]:
                self._grabs.put({**p, "queue": ""})

    def enqueue(self, ids, queue):
        self._list.enqueue(ids, queue)

    def types_set(self, all):
        kinds.usual.set(all)
        return self.lists()

    def site_put(self, entry, password, old):
        """`password` None: as it is."""
        return core.sites.put(dict(entry), None if password is None else str(password), str(old or ""))

    def site_remove(self, site):
        core.sites.remove(site)

    def sign_in(self, link, name, password, keep):
        """The name and password for a link, until PinDown ends or, encrypted by Windows, for this site."""
        try:
            url = core.links.split(str(link))[0]
        except ValueError:
            return
        if keep:
            place = core.urllib.parse.urlsplit(url).netloc
            before = next((e for e in core.sites.listed() if e["site"] == book.form(place)), {})
            core.sites.put({**before, "site": place, "user": name}, password)
            self._list.visitors.pop(self._list.address(link), None)
            return
        old = self._list.visitors.get(self._list.address(link))
        self._list.visitors[self._list.address(link)] = core.signed(url, (name, password), old)[1]

    # ---- queues at work

    def _queue_began(self, queue):
        """The walks that belong to this queue look for new files first."""
        mine = [dict(p) for p in self._grabs.all if p["queue"] == queue["id"]]
        if not mine:
            return
        self._list.gathering.add(queue["id"])

        def work():
            try:
                for p in mine:
                    walk = grab.Grab(p)
                    while not walk.done:
                        if self._over.wait(0.3) or not self._list.queues.active(queue["id"]):
                            walk.stop()
                            return
                    if p["copy"] == "on":
                        self._keep(walk, p, queue["id"])
                    else:
                        self._take_files(walk, list(walk.files.values()), p, queue["id"])
            finally:
                self._list.gathering.discard(queue["id"])
        threading.Thread(target=work, daemon=True).start()

    def _queue_over(self, queue):
        mismatch = any(t["queue"] == queue["id"] and t["check"] == "mismatch" and t["ended"] >= queue["since"] for t in list(self._list.tasks))
        if queue["program"] and not mismatch:       # it may well work on what has come
            try:
                self._open_program(queue["program"])
            except OSError:
                pass
        if queue["then"] != "nothing":
            self._then, self._came_to_end = queue["then"], True

    @staticmethod
    def _open_program(path):
        if core.WINDOWS:
            os.startfile(path)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])

    def _sound(self, task):
        which = self._settings["sound"]
        if which != "off" and task["status"] in ("finished", "error", "threat") and not self._list.moving():
            after.sound(which)

    # ---- files and programs of the user

    def pick_file(self, what):
        """The path of a program or a sound, or None."""
        kinds_ = {"program": ("*.exe;*.bat;*.cmd",), "sound": ("*.wav",)}[what] if core.WINDOWS else ("*.*",)
        picked = self._main.create_file_dialog(webview.FileDialog.OPEN, file_types=tuple(f"{self._t('files_of_' + what)} ({k})" for k in kinds_))
        return os.path.normpath(picked[0]) if picked else None

    def try_sound(self):
        if self._settings["sound"] != "off":
            after.sound(self._settings["sound"])

    def export_list(self, ids):
        """Write links into a file. `ids` None: all of them."""
        some = [t for t in self._list.state()["tasks"] if t["link"] and not t["torrent"] and (ids is None or t["id"] in ids)]
        if not some:
            return {"error": {"key": "nothing_to_export", "values": {}}}
        picked = self._main.create_file_dialog(webview.FileDialog.SAVE, save_filename="PinDown.ef2",
                                               file_types=("Internet Download Manager (*.ef2)", f"{self._t('files_of_text')} (*.txt)"))
        if not picked:
            return {}
        try:
            return {"count": lists.write(some, picked if isinstance(picked, str) else picked[0])}
        except OSError as e:
            return {"error": {"key": "file_error", "values": {"detail": e.strerror or ""}}}

    def import_list(self):
        """The links in a file that the user picks, one in each line."""
        picked = self._main.create_file_dialog(webview.FileDialog.OPEN, file_types=(f"{self._t('files_of_list')} (*.ef2;*.txt)",))
        return self._import(picked[0]) if picked else {}

    def import_text(self, name, text):
        """A list was dropped on the page, which does not know where it lies."""
        path = os.path.join(core.HOME, "list" + (".ef2" if str(name).lower().endswith(".ef2") else ".txt"))
        os.makedirs(core.HOME, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(text)[:lists.LARGEST])
        try:
            return self._import(path)
        finally:
            os.remove(path)

    def _import(self, path):
        try:
            found = lists.read(path)
        except OSError as e:
            return {"error": {"key": "file_error", "values": {"detail": e.strerror or ""}}}
        for link, page in found[:core.LINKS]:
            if page:
                self._list.visitors.setdefault(self._list.address(link), core.Visitor(referer=page))
        return {"links": [link for link, _ in found[:core.LINKS]], "count": len(found)} if found else {"error": {"key": "nothing_to_import", "values": {}}}

    # ---- single downloads

    def zip_contents(self, link):
        """What is in an archive that was looked up but not downloaded."""
        files = self._list.found.get(link, ("", ()))[1]
        if len(files) != 1 or not peek.possible(files[0]):
            return {"error": {"key": "zip_unreadable", "values": {}}}
        try:
            return peek.contents(files[0])
        except core.UserError as e:
            why = net.explain(e, link)
            return {"error": {"key": why.key, "values": why.values}}
        except (OSError, ValueError):
            return {"error": {"key": "zip_unreadable", "values": {}}}

    def move_to(self, ids):
        """Into a folder that the user picks."""
        some = [t for t in map(self._list._task, ids) if t]
        folder = self.pick_folder(some[0]["folder"]) if some else None
        for t in some if folder else ():
            r = self._error_of(self._list.place, t["id"], folder)
            if r:
                return r
        return {"folder": folder} if folder else {}

    def rename(self, id, name):
        return self._error_of(self._list.place, id, None, str(name)) if str(name).strip() else {}

    def note(self, id, words):
        self._list.say(id, words)

    def scan(self, ids):
        """Let the virus scanner look at finished downloads now."""
        settings = self._settings if self._settings["scan"] != "off" else {"scan": "defender"}
        for t in map(self._list._task, ids):
            if t and t["status"] == "finished" and t["scan"] != "scanning" and self._paths(t["id"]):
                threading.Thread(target=self._scan_now, args=(t, settings), daemon=True).start()

    def _scan_now(self, t, settings):
        self._list.scanned(t, "scanning")
        self._list.scanned(t, after.scan(self._paths(t["id"]), settings, self._over.is_set))

    def copy_files(self, ids):
        """Onto the clipboard, as the Explorer does it."""
        paths = [p for i in ids for p in self._paths(i)]
        return {} if paths and _copy_files(paths) else {"error": {"key": "file_gone" if not paths else "file_error", "values": {"detail": ""}}}

    def open_with(self, id):
        paths, t = self._paths(id), self._list._task(id)
        if not paths or gone.headless(t):
            return {"error": {"key": "file_gone", "values": {}}}
        subprocess.Popen(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", paths[0]])

    def trash_all(self, ids):
        for i in ids:
            r = self.trash(i)
            if r:
                return r

    # ---- a walk through a website

    def grab_start(self, project):
        self.grab_stop()
        project = {k: str(v) for k, v in dict(project).items()}
        visitor = self._list.visitors.get(self._list.address(project.get("start", "")))
        try:
            self._grab, self._grab_files, self._saver = grab.Grab(project, visitor), [], None
        except (ValueError, core.UserError):
            return {"error": {"key": "bad_link", "values": {}}}
        return {}

    def grab_state(self, known=0):
        """How it goes, and the files that were found after the first `known` ones."""
        g = self._grab
        if not g:
            return None
        with g.lock:
            files = list(g.files.values()) if g.done else list(g.files.values())[int(known):]
        return {**g.state(), "files": files, "saver": self._saver}

    def grab_stop(self):
        if self._grab:
            self._grab.stop()

    def grab_take(self, urls, project):
        """Download files that were found."""
        g, wanted = self._grab, set(urls)
        some = [f for f in g.files.values() if f["url"] in wanted] if g else []
        threading.Thread(target=self._take_files, args=(g, some, dict(project), str(project.get("queue") or "")), daemon=True).start()
        return len(some)

    def grab_keep(self, project):
        """Write the copy of the pages. `grab_state` tells how far it is."""
        threading.Thread(target=self._keep, args=(self._grab, dict(project), str(project.get("queue") or "")), daemon=True).start()

    def grab_open(self):
        if self._saver and self._saver.get("page"):
            self._open_program(self._saver["page"])

    def grab_put(self, project):
        self._grabs.put(dict(project))

    def grab_remove(self, name):
        self._grabs.remove(name)

    def _place_of(self, project):
        return project.get("folder") or self._settings["folder"]

    def _take_files(self, g, some, project, queue):
        """Look the files up, a few at a time, and put them on the list. What was downloaded before and is still there is left out,
        unless its queue is a synchronisation, which looks after it anyway."""
        have = {t["link"] for t in self._list.tasks if t["link"] and (t["status"] != "finished" or t["paths"] and all(os.path.exists(after._long(p)) for p in t["paths"]))}
        some, bad = [f for f in some if core.links.hidden(f["url"]) not in have], []

        def read(f):
            visitor = core.Visitor(referer=f["page"], agent=g.visitor.agent)
            visitor.cookies, visitor.login, visitor.knock, visitor.private = g.visitor.cookies, g.visitor.login, g.visitor.knock, g.visitor.private
            try:
                return f, net.patiently(lambda: self._list.look_up(f["url"], visitor), f["url"], self._over.is_set)
            except core.UserError as e:
                return f, e
            except Exception as e:
                return f, core.UserError("unexpected", detail=type(e).__name__)
        with core.concurrent.futures.ThreadPoolExecutor(4) as pool:
            for i in range(0, len(some), AT_ONCE):
                for f, found in pool.map(read, some[i:i + AT_ONCE]):
                    if self._leaving:
                        return
                    if isinstance(found, core.UserError):
                        bad.append((f, found))
                        continue
                    folder = project.get("folder") or None
                    if project.get("tree") == "on":
                        folder = os.path.join(self._place_of(project), os.path.dirname(grab.Grab.place(f["url"])))
                    self._list.add(f["url"], folder=folder, found=found, queue=queue)
        if bad and not self._leaving:
            self._pop("failed", 10, title=bad[0][0]["name"] if len(bad) == 1 else self._t("files").format(n=len(bad)),
                      error={"key": bad[0][1].key, "values": bad[0][1].values})

    def _keep(self, g, project, queue):
        """`large`: files that are better downloaded like any other one."""
        self._saver, large = {"page": "", "done": False}, []
        try:
            page = g.save(self._place_of(project), lambda f, path: large.append((f, path)))
            for f, path in large:
                try:
                    visitor = core.Visitor(referer=f["page"], agent=g.visitor.agent)
                    visitor.private = g.visitor.private
                    found = self._list.look_up(f["url"], visitor, os.path.basename(path))
                    self._list.add(f["url"], folder=os.path.dirname(path), found=found, queue=queue, replace=True)
                except core.UserError:
                    g.failed += 1
            self._saver = {"page": page, "done": True}
        except OSError as e:
            self._saver = {"page": "", "done": True, "error": {"key": "file_error", "values": {"detail": e.strerror or ""}}}

    # ---- orders from the command line

    def _orders(self):
        for order in orders.take():
            self._obeying += 1
            threading.Thread(target=self._obey_and_count, args=(order,), daemon=True).start()

    def _obey_and_count(self, order):
        try:
            self._obey(order)
        finally:
            if order.get("quit"):
                self._leave_after = True
            self._obeying -= 1

    def _leave_when_done(self):
        """After /q: end PinDown without a question, but never while its window is in use."""
        if self._leave_after and not self._obeying and not self._busy() and not self._leaving and not (hasattr(self, "_guests") and self._guests("busy")):
            self._leave_after = False
            if self._away:
                threading.Thread(target=self.quit, daemon=True).start()

    def _obey(self, order):
        if order.get("start"):
            for q in list(self._list.queues.all):
                self._list.queue_start(q["id"])
        link = str(order.get("link") or "").strip()
        if not link:
            if not order.get("start") and not order.get("quit"):
                self._show()
            return
        folder, name = order.get("folder") or None, order.get("name") or None
        if not (order.get("quiet") or order.get("wait")):
            self._open_new(link, {"folder": folder or "", "name": name or ""})
            return
        while "wait" in (r := self.look_up(link)) and not self._over.wait(5):
            pass                            # the order stands until the network is back
        if "pan" in r:                      # a netdisk share: the user chooses the files
            self._open_pan(r["pan"])
            return
        if "error" in r or "wait" in r:
            self._pop("failed", 10, title=link.rsplit("/", 1)[-1] or link, error=r.get("error") or r["wait"])
            return
        added = self.add(link, None, name, None, folder)
        if order.get("wait") and "id" in added:
            self.pause([added["id"]])


def _copy_files(paths):
    if sys.platform == "darwin":
        script = "set the clipboard to {" + ", ".join("POSIX file " + json.dumps(p, ensure_ascii=False) for p in paths[:1]) + "}"
        return subprocess.run(["osascript", "-e", script if len(paths) > 1 else script.replace("{", "").replace("}", "")], capture_output=True).returncode == 0
    return core.WINDOWS and _put(15, _drop_list(paths))     # CF_HDROP


def _copy_text(text):
    """Put a text on the clipboard. Returns whether that worked."""
    if sys.platform == "darwin":
        return subprocess.run(["pbcopy"], input=text.encode("utf-8"), env={**os.environ, "LC_CTYPE": "UTF-8"}).returncode == 0
    return core.WINDOWS and _put(13, (text + "\0").encode("utf-16-le"))      # CF_UNICODETEXT


def _put(kind, data):
    u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    k.GlobalAlloc.restype = k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k.GlobalLock.argtypes = k.GlobalUnlock.argtypes = k.GlobalFree.argtypes = [ctypes.c_void_p]
    u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    u.SetClipboardData.restype = ctypes.c_void_p
    place = k.GlobalAlloc(2, len(data))
    ctypes.memmove(k.GlobalLock(place), data, len(data))
    k.GlobalUnlock(place)
    for _ in range(10):
        if u.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        k.GlobalFree(place)
        return False
    try:
        u.EmptyClipboard()
        if u.SetClipboardData(kind, place):     # from now on it belongs to Windows
            return True
        k.GlobalFree(place)
        return False
    finally:
        u.CloseClipboard()


def _drop_list(paths):
    """DROPFILES: the head, then the names, each with a zero, and one more at the end."""
    return ctypes.string_at((ctypes.c_uint32 * 5)(20, 0, 0, 0, 1), 20) + ("\0".join(paths) + "\0\0").encode("utf-16-le")
