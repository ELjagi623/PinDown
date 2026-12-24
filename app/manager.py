"""The list of downloads: what is waiting, running and finished, where files go, and what is remembered."""
import json
import os
import threading
import time
from collections import deque

from . import after, core, ftp, net

# Same folder names as Internet Download Manager, so files of both end up together.
FOLDERS = {"models": "Models", "programs": "Programs", "documents": "Documents", "compressed": "Compressed",
           "video": "Video", "music": "Music", "other": ""}
_TYPES = {
    "models": "gguf ggml safetensors pt pth ckpt onnx h5 tflite mlmodel",
    "programs": "exe msi msix msixbundle appx appxbundle dmg pkg deb rpm appimage apk xapk iso img jar",
    "documents": "pdf doc docx ppt pptx xls xlsx txt rtf epub mobi azw3 csv md odt ods odp djvu tex",
    "compressed": "zip rar 7z gz tgz xz bz2 zst tar lz4 lzma cab",
    "video": "mp4 mkv mov avi webm wmv flv m4v ts mpg mpeg",
    "music": "mp3 flac wav m4a aac ogg opus wma ape",
}
_BY_TYPE = {ext: name for name, exts in _TYPES.items() for ext in exts.split()}
BROWSER_PATIENCE = 90             # seconds for the browser to hand over its cookies again; the extension asks once a minute
_SIGNED_OUT = ("web_page", "denied", "hf_denied")       # what a site says to somebody who is not signed in
_KEEP = ("id", "link", "title", "names", "renamed", "folder", "category", "status", "size", "done", "added", "ended",
         "took", "pc", "phone", "error", "paths")


def category_of(files, sub):
    """`sub` is the folder name of a whole repository, empty for a single file."""
    if any(getattr(f, "stream", False) for f in files):
        return "video"
    if sub and not any(getattr(f, "torrent", "") or getattr(f, "release", False) for f in files):
        return "models"
    name = max(files, key=lambda f: f.size).path.lower()
    if after.volume(name) and after.volume(name)[0][2] in ("split", "part", "old"):      # .7z.001 or .r00 as well
        return "compressed"
    return _BY_TYPE.get(name.rsplit(".", 1)[-1], "other") if "." in name else "other"


def later(task):
    """Does it wait for the time the user has set?"""
    return task["status"] == "waiting" and (task.get("start") or 0) > time.time()


def _set(ids):
    """One id, several, or None for all."""
    return None if ids is None else {ids} if isinstance(ids, str) else set(ids)


class Worth:
    """How much time the other devices save: what they and this computer have brought together, against the time this
    computer would have needed for it alone. How fast it is alone was measured on the same download, just before the first
    of them brought something. Without such a measurement nothing is known, and nothing is said."""

    SPAN, STEP = 3, 10              # seconds of measuring the computer alone; of each comparison afterwards
    LEAST, SHARE = 30, 0.1          # less than this many seconds, or this part of the time it took, is not worth a word

    def __init__(self, before=None):
        self.before = before        # what an earlier part of this download has measured: like `alone`
        self.alone = None           # (bytes per second of this download, of all, the others that ran), the computer alone
        self.saved, self.marks, self.mark, self.held = 0.0, deque(), None, False

    def update(self, now, snap, settled, held, others):
        """`settled`: the computer has found its number of connections; `held`: a limit decides the speed, or the network is
        gone, so that nothing can be compared; `others`: {id: bytes per second} of this computer for the other downloads."""
        pc, helped = snap["bytes"].get("pc", 0), sum(n for d, n in snap["bytes"].items() if d != "pc")
        over = snap["stage"] != "downloading"
        if not helped:
            if held or over or not pc:
                self.marks.clear()
                return
            self.marks.append((now, pc))
            while len(self.marks) > 2 and now - self.marks[1][0] >= self.SPAN:
                self.marks.popleft()
            when, had = self.marks[0]
            if settled and now - when >= self.SPAN:         # the best that was seen: rather too little is promised than too much
                speed = (pc - had) / (now - when)
                if not self.alone or speed > self.alone[0]:
                    self.alone = speed, speed + sum(others.values()), set(others)
            return
        if not self.alone and self.before:
            self.alone, self.before = self.before, None
        self.held = self.held or held
        if not self.mark:
            self.mark = (now, snap["done"], pc, helped)
        when, done, mine, theirs = self.mark
        if now - when < self.STEP and not over or now <= when:
            return
        came, took = snap["done"] - done, now - when
        if self.alone and not self.held and came > 0 and helped > theirs:
            speed, all, ran = self.alone
            # When another download has ended in the meantime, this one could have had all of the network.
            alone = max(all if ran - set(others) else speed, (pc - mine) / took)
            self.saved += came / alone - took if alone else 0
        self.mark, self.held = (now, snap["done"], pc, helped), False

    @classmethod
    def word(cls, saved, took):
        """The seconds that can be told, or 0."""
        return int(saved) if saved >= max(cls.LEAST, took * cls.SHARE) else 0


def _mark_from_web(path):
    """What browsers do too: Windows then checks the file before it is run or opened."""
    if core.WINDOWS:
        try:
            with open(after._long(path) + ":Zone.Identifier", "w", encoding="ascii") as f:
                f.write("[ZoneTransfer]\r\nZoneId=3\r\n")
        except OSError:             # not on every disk
            pass


def _streams():
    """The module for video that comes in many small parts, or None."""
    try:
        from . import stream
        return stream
    except ImportError:
        return None


class Manager:
    """All methods are safe to call from any thread. Progress is read with `state()`."""

    def __init__(self, settings, on_end=None):
        self.settings, self.on_end = settings, on_end or (lambda task: None)
        self.path = os.path.join(core.HOME, "downloads.json")
        self.lock = threading.RLock()
        self.over = threading.Event()
        self.visitors = {}              # link -> core.Visitor, for links from the browser; never saved
        self.found = {}                 # link -> (sub-folder, files), from recent look-ups
        self.addresses = {}             # link as it was given -> as it is remembered: complete, without name and password
        self.expected = {}              # task id -> when the user opened its page, to begin it there once more
        self.unpacking = set()          # ids of finished downloads whose archive is being unpacked
        self.jobs = {}                  # task id -> _Running
        self.removed = {}               # id -> (task, status before, ids that came after it): taken off the list, but `undo` is still possible
        self.undoing = None             # the timer that ends this
        self.alone = {}                 # task id -> (when, Worth.alone)
        self.guest = lambda: {}         # {device: bytes per second} of Steam, which shares the network and the limit; see steam.py
        self.rev, self._saved, self._saved_at = 1, 0, 0.0
        self.tasks = self._load()       # newest first
        self.set_limit(settings.get("limit", "0"))
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    # ---- remembered between starts

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                tasks = [t for t in json.load(f) if all(k in t for k in _KEEP)]
        except (OSError, ValueError, TypeError):
            return []
        for t in tasks:
            t.setdefault("devices", {})         # lists of earlier versions
            t.setdefault("media", False)
            t.setdefault("unpacked", None)
            t.setdefault("stream", False)
            t.setdefault("torrent", "")
            t.setdefault("missing", 0)
            t.setdefault("start", None)
            t.setdefault("source", "")
            t.setdefault("page", "")
            t.setdefault("signed", False)
            t.setdefault("relinked", False)
            t.setdefault("limit", "0")
            t.setdefault("saved", 0)
            # What was active when PinDown closed carries on, also what earlier versions gave up for want of a network.
            if t["status"] == "running" or t["status"] == "error" and (t["error"] or {}).get("key") == "no_connection":
                t["status"], t["error"] = "waiting", None
        return tasks

    def _save(self):
        with self.lock:
            data, self._saved, self._saved_at = json.dumps(self.tasks, ensure_ascii=False), self.rev, time.time()
        try:
            os.makedirs(core.HOME, exist_ok=True)
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(self.path + ".tmp", self.path)
        except OSError:
            pass

    # ---- adding

    def look_up(self, link, visitor=None, name=None, media=False):
        """Find out what is behind a link. Raises UserError. `media`: it comes from a video on a page, which often
        is a list of many small parts that `stream` puts together."""
        given, streams = link, _streams()
        if visitor:
            self.visitors[self.address(link)] = visitor
        visitor = visitor or self.visitors.get(self.address(link))
        if streams and not ftp.is_ftp(link) and streams.is_stream(link):
            try:
                link, visitor = core.signed(*core.links.split(link), visitor)
            except ValueError:
                raise core.UserError("bad_link")
            sub, files = streams.look_up(link, visitor, name)
        else:
            try:
                link, sub, files = core.locate(link, visitor)
            except core.UserError as e:
                if not (media and streams and e.key == "web_page"):
                    raise
                sub, files = streams.look_up(link, visitor, name)
        visitor = getattr(files[0], "visitor", None) or visitor
        # The browser often knows the name better, but not that of what is in a torrent.
        if name and not sub and len(files) == 1 and not core.is_hf(link) and not getattr(files[0], "torrent", ""):
            f = files[0]                    # a stream ends as a video, whatever the page calls its list
            f.path = streams._name(link, name) + os.path.splitext(f.path)[1] if getattr(f, "stream", False) else \
                os.path.basename(core.safe_path(name))
        with self.lock:
            if visitor:
                self.visitors[link] = visitor
            if link != given:
                self.addresses = {**dict(list(self.addresses.items())[-core.LINKS:]), given: link}
            self.found = {**dict(list(self.found.items())[-2 * core.LINKS:]), given: (sub, files), link: (sub, files)}
        return sub, files

    def address(self, link):
        """How this link is remembered."""
        return self.addresses.get(link) or core.links.hidden(link)

    def choose(self, link, quality=None, language=None):
        """Take another quality or sound of a video. Asks the site. Returns the link that stands for this choice."""
        found, link = self.found[link], self.address(link)
        f = found[1][0]
        f.choose(quality, language)
        chosen = f.link_for(quality, language)
        with self.lock:
            self.found[chosen] = found
            if link in self.visitors:
                self.visitors[chosen] = self.visitors[link]
        return chosen

    def choose_height(self, link, height):
        """Take the quality of a video that is this many lines high, or comes next to it. Returns the link for it."""
        f = self.found[link][1][0]
        if not height or not getattr(f, "stream", False):
            return link
        pictures = [c for c in f.source.choices if c.height]
        if len(pictures) < 2:
            return link
        return self.choose(link, min(pictures, key=lambda c: abs(c.height - height)).label)

    def folder_for(self, category):
        name = FOLDERS.get(category, "") if self.settings["sort"] == "on" else ""
        return os.path.join(self.settings["folder"], name) if name else self.settings["folder"]

    def same(self, link):
        """An unfinished download of this link, if there is one."""
        with self.lock:
            link = self.address(link)
            return next((t for t in self.tasks if t["link"] == link and t["status"] != "finished"), None)

    def listed(self, link):
        """"active" or "finished" if the list has this link already, and what came is still there; else ""."""
        with self.lock:
            link = self.address(link)
            mine = [t for t in self.tasks if t["link"] == link]
            return "active" if any(t["status"] != "finished" for t in mine) else \
                "finished" if any(t["paths"] and os.path.exists(after._long(t["paths"][0])) for t in mine) else ""

    def add(self, link, picks=None, name=None, category=None, folder=None, media=False, found=None, start=None):
        """Put a link that was looked up on the list. `start`: not before this time. Returns the task."""
        sub, files = found or self.found[link]
        files = [files[i] for i in picks] if picks is not None else files
        category, link = category or category_of(files, sub), self.address(link)
        release = getattr(files[0], "release", False)
        if release and len(files) == 1:     # one of many: from here on it is a download like any other
            link, sub = files[0].page_url, ""
        folder = os.path.normpath(os.path.join(folder or self.folder_for(category), "" if release else sub))
        names, torrent = [f.path for f in files], getattr(files[0], "torrent", "")
        for id, (t, *_) in list(self.removed.items()):      # it was just taken off the list, and its pieces are still there
            if t["status"] != "finished" and t["names"] == names and (t["link"] == link or torrent and t["torrent"] == torrent):
                self.undo(id)
        visitor = self.visitors.get(link)
        with self.lock:
            old = self.same(link)
            if torrent:                 # the same one may come by a magnet link and as a file, and one file name may stand for two
                old = next((t for t in self.tasks if t["torrent"] == torrent and t["names"] == names and t["status"] != "finished"), None)
            if old and old["names"] == names:
                self.resume(old["id"])
                if start and old["status"] == "waiting":
                    old["start"] = start
                return old
            renamed = None
            if len(files) == 1 and not sub:
                wanted = os.path.basename(core.safe_path(name)) if name else names[0]
                renamed = self._free_name(folder, wanted)
                renamed = None if renamed == names[0] else renamed
            title = renamed or (names[0] if len(files) == 1 else sub if torrent or release else sub.replace("_", "/", 1))
            task = {"id": f"{time.time_ns():x}", "link": link, "title": title.replace(os.sep, "/"), "names": names,
                    "renamed": renamed, "folder": folder, "category": category, "status": "waiting",
                    "size": sum(max(f.size, 0) for f in files), "done": 0, "added": time.time(), "ended": None,
                    "took": 0, "pc": 0, "phone": 0, "devices": {}, "error": None, "paths": [], "unpacked": None,
                    "missing": 0, "limit": "0", "saved": 0, "start": start, "media": media, "torrent": torrent, "source": "",
                    # For the case that the site wants to see the browser's cookies again. Those themselves are never saved.
                    "page": visitor.referer if visitor else "", "signed": bool(visitor and visitor.cookie(link)), "relinked": False,
                    "stream": any(getattr(f, "stream", False) for f in files)}
            self.tasks.insert(0, task)
            self.rev += 1
        return task

    def received(self, paths, title, folder, size, source):
        """Files that another device has sent are on the list like finished downloads. `source`: the name of that device."""
        names = [os.path.relpath(p, folder) for p in paths]
        task = {"id": f"{time.time_ns():x}", "link": "", "title": title, "names": names, "renamed": None, "folder": folder,
                "category": category_of([core.RemoteFile("", names[0], size)], "") if len(names) == 1 else "other", "status": "finished", "size": size,
                "done": size, "added": time.time(), "ended": time.time(), "took": 0, "pc": 0, "phone": 0, "devices": {}, "error": None,
                "paths": paths, "unpacked": None, "missing": 0, "limit": "0", "saved": 0, "start": None, "media": False, "torrent": "", "source": source, "stream": False,
                "page": "", "signed": False, "relinked": False}
        with self.lock:
            self.tasks.insert(0, task)
            self.rev += 1
        return task

    def _free_name(self, folder, name):
        """Two unfinished downloads must not write the same file."""
        taken = {core.same_name(os.path.join(t["folder"], t["renamed"] or t["names"][0]))
                 for t in [*self.tasks, *(r[0] for r in self.removed.values())] if t["status"] != "finished"}
        stem, ext = os.path.splitext(name)
        n, k = name, 1
        while core.same_name(os.path.join(folder, n)) in taken:
            k += 1
            n = f"{stem} ({k}){ext}"
        return n

    # ---- controls

    def _task(self, id):
        return next((t for t in self.tasks if t["id"] == id), None)

    # `ids`: one, several, or None for all

    def pause(self, ids=None):
        with self.lock:
            ids = _set(ids)
            for t in self.tasks:
                if (ids is None or t["id"] in ids) and t["status"] in ("waiting", "running"):
                    run = self.jobs.get(t["id"])
                    if run:
                        run.stop()
                    else:
                        t["status"] = "paused"
                    self.rev += 1

    def resume(self, ids=None):
        with self.lock:
            ids = _set(ids)
            for t in self.tasks:
                if (ids is None or t["id"] in ids) and (t["status"] in ("paused", "error") or ids and later(t)):
                    t["status"], t["error"] = "waiting", None
                    if ids:                     # "Resume all" does not start what is planned for the night
                        t["start"] = None
                    self.rev += 1

    def move(self, ids, other=None, after=False):
        """Put unfinished downloads before or after another one; without that one, before all. This is the order in which they
        begin: the first one shown is the next one, and lies at the end of `tasks`."""
        with self.lock:
            ids = _set(ids)
            moved = [t for t in self.tasks if t["id"] in ids and t["status"] != "finished"]
            chosen = {t["id"] for t in moved}
            rest = [t for t in self.tasks if t["id"] not in chosen]
            at = next((i + (not after) for i, t in enumerate(rest) if t["id"] == other), None) if other else len(rest)
            if moved and at is not None:
                self.tasks = rest[:at] + moved + rest[at:]
                self.rev += 1

    def first(self, ids):
        """These are the next to begin, also if they were paused or planned for later."""
        with self.lock:
            self.resume(ids)
            self.move(ids)

    def limit(self, ids, megabytes):
        """The most that each of these may take per second, below the limit for all. "0": no limit."""
        with self.lock:
            ids = _set(ids)
            for t in self.tasks:
                if t["id"] in ids and t["status"] != "finished":
                    t["limit"] = megabytes
                    self.rev += 1

    def relink(self, id, link):
        """Continue a download with a new address, for links that have expired."""
        with self.lock:
            t, (_, files) = self._task(id), self.found[link]
            if not t or getattr(files[0], "torrent", "") != t["torrent"] or \
                    [f.path for f in files if f.path in t["names"]] != t["names"] and len(files) != 1:
                raise core.UserError("other_file")
            if len(files) == 1 and len(t["names"]) == 1:
                if t["size"] and files[0].size != t["size"] and not t["stream"]:        # those are estimates
                    raise core.UserError("other_file")
                if t["done"] and not (files[0].ranges or t["stream"] or t["torrent"]):
                    raise core.UserError("link_restarts")       # rather than throw away silently what is there
                t["renamed"] = t["renamed"] or (t["names"][0] if t["names"][0] != files[0].path else None)
                t["names"] = [files[0].path]
            link = self.address(link)
            visitor = self.visitors.get(link)
            t["link"], t["relinked"], t["signed"] = link, True, bool(visitor and visitor.cookie(link))
            if visitor and visitor.referer:
                t["page"] = visitor.referer
        self.expected.pop(id, None)
        self.resume(id)

    # ---- downloads that need the browser's cookies

    def wanted(self):
        """The downloads that cannot go on without the browser: [{"id", "link"}]"""
        with self.lock:
            return [{"id": t["id"], "link": t["link"].partition("#")[0]} for t in self.tasks if t["signed"] and
                    (t["status"] == "error" and (t["error"] or {}).get("key") == "sign_in_again" or
                     t["id"] in self.jobs and self.jobs[t["id"]].asks)]

    def signed(self):
        """Is there any download that may need the browser again?"""
        with self.lock:
            return any(t["signed"] and t["status"] != "finished" for t in self.tasks)

    def visit(self, id, visitor):
        """The browser's cookies for a download that is `wanted`. Returns whether it goes on with them."""
        with self.lock:
            t, run = self._task(id), self.jobs.get(id)
            if not t or not t["signed"] or id not in [w["id"] for w in self.wanted()]:
                return False
            old, new = self.visitors.get(t["link"]), visitor.cookie(t["link"])
            if not new or old and old.cookie(t["link"]) == new:         # the user has not signed in yet
                return False
            visitor.referer = visitor.referer or t["page"]
            visitor.login = visitor.login or old and old.login
            self.visitors[t["link"]] = visitor
            self.found.pop(t["link"], None)
        if run:
            run.visited.set()
        else:
            self.resume(id)
        return True

    def expect(self, id):
        """The user opens the page of a download, to begin it there once more. Returns the address of the page."""
        with self.lock:
            t = self._task(id)
            if t and t["page"]:
                self.expected[id] = time.time()
            return t["page"] if t else ""

    def continues(self, files):
        """The unfinished download that this new one from the browser belongs to, if the user went to its page for it."""
        with self.lock:
            for id, when in list(self.expected.items()):
                t = self._task(id)
                if not t or time.time() - when > 3600 or t["status"] not in ("error", "paused"):
                    del self.expected[id]
                elif len(files) == len(t["names"]) == 1 and not t["stream"] and not t["torrent"] and t["size"] > 0 and files[0].size == t["size"] \
                        and os.path.splitext(files[0].path)[1].lower() == os.path.splitext(t["names"][0])[1].lower():
                    return id
        return None

    def remove(self, ids, patience=0):
        """Take downloads off the list. Finished files stay; unfinished pieces are deleted, but only after `patience` seconds:
        until then `undo` brings everything back. Returns whether that is possible."""
        with self.lock:
            ids = _set(ids)
            if not patience:
                for id in ids:
                    self._remove(id)
                return False
            gone = {}
            for i, t in enumerate(self.tasks):
                if t["id"] in ids:
                    run = self.jobs.get(t["id"])
                    if run:
                        run.stop()
                    earlier = {id for id, (*_, below) in self.removed.items() if t["id"] not in below}
                    gone[t["id"]] = t, "waiting" if run else t["status"], earlier | {o["id"] for o in self.tasks[i + 1:]}
            if not gone:
                return False
            self.removed.update(gone)
            self.tasks = [t for t in self.tasks if t["id"] not in ids]
            self.rev += 1
            if self.undoing:                    # several one after the other come back together
                self.undoing.cancel()
            timer = self.undoing = threading.Timer(patience, lambda: self._forget(timer))
            timer.daemon = True
            timer.start()
            return True

    def _remove(self, id):
        """Now, and for good."""
        with self.lock:
            t, run = self._task(id), self.jobs.get(id)
            if t:
                self.tasks.remove(t)
                self.rev += 1
                if run:
                    run.stop()
            elif id in self.removed:
                t = self.removed.pop(id)[0]
            else:
                return
            self.alone.pop(id, None)
            files = [core.RemoteFile("", t["renamed"] or n, 0) for n in t["names"]] if t["status"] != "finished" else []
            streams = _streams() if t.get("stream") else core._torrents() if t["torrent"] else None
        def clean():
            if run:
                run.ended.wait(15)
            for f in files:
                f.stream, f.torrent = bool(streams), t["torrent"]
            (streams or core).discard(files, t["folder"])
        cleaning = threading.Thread(target=clean, daemon=True)
        cleaning.start()
        if self.over.is_set():              # PinDown ends
            cleaning.join(8)

    def _forget(self, timer):
        """The time for `undo` is over. It may have come at the last moment: what is on the list again stays there."""
        with self.lock:
            if timer is self.undoing:           # else more was removed just now, and all of it has time again
                for id in list(self.removed):
                    self._remove(id)

    def undo(self, ids):
        """Put back what `remove` has just taken off the list. It goes on where it was."""
        for id in _set(ids):
            self._undo(id)

    def _undo(self, id):
        with self.lock:
            t, status, below = self.removed.pop(id, (None, None, None))
            run = self.jobs.get(id)
        if not t:
            return
        if run:                             # two at once must not write the same file
            run.ended.wait(15)
        with self.lock:
            if run:
                self._measure(t, run)
                self.jobs.pop(id, None)
            t["status"] = status
            self.tasks.insert(next((i for i, o in enumerate(self.tasks) if o["id"] in below), len(self.tasks)), t)
            self.rev += 1

    def close(self):
        """Stop everything, remember it, and carry on at the next start."""
        self.over.set()
        self.thread.join(3)
        with self.lock:
            runs = list(self.jobs.items())
        for _, run in runs:
            run.stop()
        end = time.time() + 8
        while self.unpacking and time.time() < end:     # it notices `over` and cleans up
            time.sleep(0.05)
        for id, run in runs:
            run.ended.wait(8)
            t = self._task(id)
            if t:
                self._measure(t, run)
        self._save()                    # still "running": continues next time
        for id in list(self.removed):
            self._remove(id)

    # ---- progress

    def state(self, rev=0):
        with self.lock:
            live = {}
            for t in self.tasks:
                run = self.jobs.get(t["id"])
                if run:
                    live[t["id"]] = {"stage": run.stage(), "done": t["done"], "size": t["size"], "pc": run.speed[0],
                                     "phone": run.speed[1], "left": run.speed[2], "took": t["took"],
                                     "from_pc": t["pc"], "from_phone": t["phone"], "retry": run.retry, "saved": Worth.word(t["saved"], t["took"]),
                                     "devices": dict(run.meter.devices), "brought": t["devices"],
                                     "peers": run.snap.get("peers") if run.snap else None}
            speeds = [r.speed for r in self.jobs.values()]
            return {"rev": self.rev, "tasks": None if rev == self.rev else [dict(t) for t in self.tasks], "live": live,
                    "pc": sum(s[0] for s in speeds), "phone": sum(s[1] for s in speeds)}

    def helpers(self):
        """What the running downloads say: ({devices that help now}, status key, whether they look for devices),
        or None if there is nothing to say."""
        with self.lock:
            snaps = [r.snap for r in self.jobs.values() if r.snap]
        if not snaps:
            return None
        best = max(snaps, key=lambda s: (len(s.get("phones", ())), s.get("looking", False),
                                         s.get("note") == "standby"))
        return {d for s in snaps for d in s.get("phones", ())}, best.get("note", "standby"), best.get("looking", False)

    def running(self):
        """The downloads that are moving: [{"id", "title", "fraction", "speed", "left", "done", "size", "took", "stage"}]"""
        with self.lock:
            return [{"id": t["id"], "title": t["title"], "speed": sum(run.speed[:2]), "left": run.speed[2], "done": t["done"],
                     "size": t["size"], "fraction": min(t["done"] / t["size"], 1) if t["size"] else None, "took": t["took"],
                     "stage": run.stage()} for t in self.tasks if (run := self.jobs.get(t["id"]))]

    def speeds(self):
        """device -> bytes per second, everything together"""
        with self.lock:
            all = {}
            for run in self.jobs.values():
                for d, v in run.meter.devices.items():
                    all[d] = all.get(d, 0) + v
            return all

    def moving(self):
        """Is anything downloading, or about to? What waits for its time does not count."""
        with self.lock:
            return any(t["status"] in ("waiting", "running") and not later(t) for t in self.tasks)

    def locked_out(self):
        """Does the network want a login before anything can go on?"""
        with self.lock:
            return any((run.retry or {}).get("key") == "network_login" for run in self.jobs.values())

    def paused(self):
        with self.lock:
            return any(t["status"] == "paused" for t in self.tasks)

    def set_mode(self, mode):
        """Whether other devices help, also for downloads that are running."""
        with self.lock:
            for run in self.jobs.values():
                if run.job:
                    run.job.mode = mode

    def set_limit(self, megabytes):
        """The most that may come in per second, all downloads together. "0": no limit."""
        core.limit.set(float(megabytes) * 1e6)

    def fair_share(self, id=None):
        """Bytes per second for a torrent, 0: no limit."""
        with self.lock:
            share, own = core.limit.rate // max(len(self.jobs) + bool(self.guest()), 1), self.own_limit(id)
            return min(share or own, own) if own else share

    def own_limit(self, id):
        """Of a single download, in bytes per second. 0: none."""
        t = self._task(id)
        return int(float(t["limit"]) * 1e6) if t else 0

    def _limit_each(self):
        """Torrents keep to the limit by themselves, so tell them how much the others leave. If those want more than they
        get, everybody gets the same."""
        for id, run in self.jobs.items():
            own = self.own_limit(id)
            if hasattr(run.job, "cap") and run.job.cap.rate != own:
                run.job.cap.set(own)
            if not hasattr(run.job, "set_limit") or not run.snap:
                continue
            got = sum(run.snap["bytes"].values())
            core.limit.charge(max(got - run.charged, 0))
            run.charged = got
            guest = self.guest()
            share = core.limit.rate // (len(self.jobs) + bool(guest))
            if share and not core.limit.holding():
                share = max(share, core.limit.rate - int(sum(guest.values())) - sum(sum(r.speed[:2]) for r in self.jobs.values() if r is not run))
            share = min(share or own, own) if own else share
            if abs(share - run.job.limit) > share / 20 or not share and run.job.limit:
                run.job.set_limit(share)

    def busy(self):
        """Is there anything left to do, now or later?"""
        with self.lock:
            return bool(self.unpacking) or any(t["status"] in ("waiting", "running") for t in self.tasks)

    def _measure(self, t, run):
        run.look()
        s = run.snap
        if s:
            t["done"], t["size"] = max(s["done"], 0), s["total"] or t["size"]
            # What each device brought is kept with the pieces themselves, so it is right even after a crash.
            by = s.get("by")
            if by is None:
                by = {d: run.before[1].get(d, 0) + s["useful"].get(d, 0) for d in {*run.before[1], *s["useful"]}}
            t["devices"] = {d: {**(core.about(d) if d in core._known else t["devices"].get(d) or core.about(d)), "bytes": n}
                            for d, n in by.items() if n}
            t["pc"] = by.get("pc", 0)
            t["phone"] = sum(by.values()) - t["pc"]
            t["missing"] = s.get("missing", 0)
            t["took"] = run.before[0] + (run.ended_at or time.time()) - run.began
            self._value(t, run)

    def _value(self, t, run):
        """What are the other devices worth? A torrent finds more and more peers, so how it was at first says nothing."""
        if t["torrent"]:
            return
        job, w, others = run.job, run.worth, {i: r.speed[0] for i, r in self.jobs.items() if r is not run and r.speed[0]}
        if mine := self.guest().get("pc"):
            others["steam"] = mine
        w.update(run.ended_at or time.time(), run.snap, getattr(job, "settled", False), bool(run.retry) or getattr(job, "cap", core.limit).holding(),
                 others)
        t["saved"] = run.saved + w.saved
        if w.alone and w.alone is not run.known:
            self.alone[t["id"]] = run.began, w.alone

    def _loop(self):
        awake = False
        while not self.over.wait(0.4):
            ended = []
            with self.lock:
                for id, run in list(self.jobs.items()):
                    t = self._task(id)
                    if t:
                        self._measure(t, run)
                    if not run.ended.is_set():
                        continue
                    del self.jobs[id]
                    self.rev += 1
                    if not t:
                        continue
                    t["status"], t["error"] = run.outcome()
                    if t["status"] == "finished":
                        t["saved"] = Worth.word(t["saved"], t["took"])
                        self.alone.pop(id, None)
                        t["ended"], t["paths"] = time.time(), [e.target for e in run.job.entries]
                        t["done"] = t["size"] = t["size"] or t["done"]
                        if len(t["paths"]) == 1:
                            t["title"] = os.path.basename(t["paths"][0])
                        if self.settings.get("unpack") == "on":
                            self._unpack_finished(t)
                    if t["status"] in ("finished", "error"):
                        ended.append(dict(t))
                self._limit_each()
                for t in reversed(self.tasks):
                    if len(self.jobs) >= int(self.settings["at_once"]):
                        break
                    if t["status"] == "waiting" and not later(t):
                        t["status"], t["start"] = "running", None
                        self.jobs[t["id"]] = _Running(self, dict(t))
                        self.rev += 1
                if not self.jobs:
                    core.together = False       # everything is done: the next download decides anew
                planned = any(map(later, self.tasks)) or any((since := run.waiting()) and net.worth_staying_awake(since) for run in self.jobs.values())
                save = self._saved != self.rev or (self.jobs and time.time() - self._saved_at > 5)
            if save:
                self._save()
            if planned != awake:                # a computer that sleeps would miss the time
                awake = planned
                core._keep_awake(awake)
            for t in ended:
                self.on_end(t)
        if awake:
            core._keep_awake(False)

    def _unpack_finished(self, t):
        """Unpack what is one archive. Of a split one, the download that finishes last does it."""
        try:
            archive = after.one_archive(t["paths"])
        except OSError:
            return
        if not archive:
            return
        mine = after.volume(archive)[0]
        others = (os.path.join(o["folder"], n) for o in self.tasks if o is not t and o["status"] != "finished"
                  for n in ([o["renamed"]] if o["renamed"] else o["names"]))
        if mine[2] in ("split", "part", "old") and any((v := after.volume(p)) and v[0] == mine for p in others):
            return
        self.unpacking.add(t["id"])
        threading.Thread(target=self._unpack, args=(t, archive), daemon=True).start()

    def _unpack(self, t, archive):
        folder = ""                     # stays empty when the archive is better opened by hand
        try:
            folder = after.unpack(archive, self.over.is_set, _mark_from_web)
        except (after.Unusable, OSError):
            pass
        finally:
            with self.lock:
                t["unpacked"] = None if self.over.is_set() and not folder else folder
                self.unpacking.discard(t["id"])
                self.rev += 1


class _Running:
    """A task that is being downloaded: reads the link again if needed, then runs core.Download."""

    def __init__(self, manager, task):
        self.manager, self.task = manager, task
        self.job, self.error, self.snap, self.retry = None, None, None, None
        self.offline = None                     # since when the network is gone, while the link is read
        self.asks, self.visited = False, threading.Event()      # it needs the browser's cookies; they have come
        self.meter, self.speed, self.charged = core.Meter(), (0, 0, None), 0
        when, alone = manager.alone.get(task["id"], (0, None))      # after half an hour the network may be another
        self.known = alone if time.time() - when < 1800 else None
        self.worth, self.saved = Worth(self.known), task["saved"]
        self.before = (task["took"], {d: v["bytes"] for d, v in task["devices"].items()})
        self.began, self.ended_at = time.time(), None
        self.halt, self.ended = threading.Event(), threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        t = self.task
        try:
            found = self.manager.found.get(t["link"])
            if found and getattr(found[1][0], "torrent", "") != t["torrent"]:       # another file lies there by now
                found = None
            sub, files = found or self._read()
            by_name = {f.path: f for f in files}
            if len(files) == len(t["names"]) == 1:
                by_name = {t["names"][0]: files[0]}
            if any(n not in by_name for n in t["names"]):
                raise core.UserError("changed")
            files = [by_name[n] for n in t["names"]]
            f = files[0]
            if getattr(f, "stream", False):
                f.path = t["renamed"] or t["names"][0]
                job = _streams().StreamDownload(files, t["folder"], self.manager.settings.get("helpers", "auto"))
            elif t["torrent"]:
                names = [t["renamed"] or t["names"][0]] if len(files) == 1 else t["names"]
                job = core._torrents().TorrentDownload(core._torrents().renamed(files, names), t["folder"], self.manager.settings.get("helpers", "auto"),
                                                       self.manager.fair_share(t["id"]), t["done"])
            elif t["renamed"] or f.path != t["names"][0]:
                mark, files = f.mark, [core.RemoteFile(f.page_url, t["renamed"] or t["names"][0], f.size, f.sha256, f.git_sha1, f.etag,
                                                       f.ranges, f.visitor, f.private)]
                files[0].mark = mark
            if not getattr(f, "stream", False) and not t["torrent"]:
                job = core.Download(files, t["folder"], self.manager.settings.get("helpers", "auto"))
                job.relinked = t["relinked"]
            if any(d != "pc" and v["bytes"] for d, v in t["devices"].items()):
                job.advisor.helping = True      # others helped before the pause, so they go on
            if hasattr(job, "cap"):
                job.cap.set(self.manager.own_limit(t["id"]))
            if not self.halt.is_set():
                self.job = job
                job.start()
                if self.halt.is_set():
                    job.stop()
                job.thread.join()
                if job.stage == "finished" and (t["torrent"] or len(job.entries) == 1 and t["category"] != "models"):
                    for e in job.entries:       # here, because thousands of files take a while
                        _mark_from_web(e.target)
        except core.UserError as e:
            self.error = None if self.halt.is_set() and e.key in net.WAIT | net.LOST | {"sign_in_again"} else e
        except Exception as e:      # never leave a task running for ever
            self.error = core.UserError("unexpected", detail=f"{type(e).__name__}: {e}")
        finally:
            self.ended_at = time.time()
            self.ended.set()

    def _read(self):
        """What is behind the link now. Waits for the network, and for the browser if its cookies are needed again."""
        t, m = self.task, self.manager
        work = (lambda: core._torrents().again(t["torrent"], t["link"], m.visitors.get(t["link"]))) if t["torrent"] else \
            lambda: m.look_up(t["link"], media=t.get("media", False))
        read = lambda: net.patiently(work, t["link"], self.halt.is_set, self._gone, core.SITE_PATIENCE)
        try:
            return read()
        except core.UserError as e:
            if not t["signed"] or e.key not in (*_SIGNED_OUT, "not_found") or t["link"] in m.visitors:
                raise
        self._gone(core.UserError("waiting_browser"))
        self.asks, end = True, time.time() + BROWSER_PATIENCE
        while not self.visited.wait(0.2) and not self.halt.is_set() and time.time() < end:
            pass
        self.asks = False
        self._gone(None)
        if not self.visited.is_set():
            raise core.UserError("sign_in_again")
        return read()

    def _gone(self, why):
        self.offline = (self.offline or time.time()) if why and why.key in net.WAIT else None
        self.retry = {"key": why.key, "values": why.values} if why else None

    def stop(self):
        self.halt.set()
        if self.job:
            self.job.stop()

    def look(self):
        if self.job:
            self.snap = self.job.snapshot()
            self.speed = self.meter.update(self.snap)
            fail = self.snap.get("last_fail")
            self.retry = {"key": fail.key, "values": fail.values} if fail and sum(self.speed[:2]) < 5e4 else None

    def waiting(self):
        """Since when it only waits for the network while its link is read, or None."""
        return self.offline if not self.job else None

    def stage(self):
        if self.halt.is_set():
            return "pausing"
        if not self.snap:
            return "reading"
        return "checking" if self.snap["stage"] == "checking" else "downloading"

    def outcome(self):
        error = self.error or (self.job.error if self.job else None)
        if error:
            if self.task["signed"] and not self.task["torrent"] and error.key in _SIGNED_OUT:        # its cookies have expired
                return "error", {"key": "sign_in_again", "values": {}}
            return "error", {"key": error.key, "values": error.values}
        return ("finished" if self.job and self.job.stage == "finished" else "paused"), None
