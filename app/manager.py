"""The list of downloads: what is waiting, running and finished, where files go, and what is remembered."""
import json
import os
import shutil
import threading
import time
from collections import deque

from . import after, checksum, core, ftp, gone, kinds, near, net, places, play, queues, stats, subs

BROWSER_PATIENCE = 90             # seconds for the browser to hand over its cookies again; the extension asks once a minute
_SIGNED_OUT = ("web_page", "denied", "hf_denied")       # what a site says to somebody who is not signed in
_KEEP = ("id", "link", "title", "names", "renamed", "folder", "category", "status", "size", "done", "added", "ended",
         "took", "pc", "phone", "error", "paths")


def category_of(files, sub):
    """`sub` is the folder name of a whole repository, empty for a single file."""
    if any(getattr(f, "stream", False) for f in files):
        return "music" if getattr(files[0], "path", "").lower().endswith(".m4a") else "video"
    if sub and not any(getattr(f, "torrent", "") or getattr(f, "release", False) or getattr(f, "netdisk", "") for f in files):
        return "models"
    name = max(files, key=lambda f: f.size).path.lower()
    if after.volume(name) and after.volume(name)[0][2] in ("split", "part", "old"):      # .7z.001 or .r00 as well
        return "compressed"
    return kinds.usual.by_type.get(name.rsplit(".", 1)[-1], "other") if "." in name else "other"


def version(files):
    """What tells whether a site has a newer file by now."""
    return [str(f.sha256 or f.git_sha1 or f.etag or "") + f" {f.size} " + str(getattr(f, "modified", None) or "") for f in files]


def later(task):
    """Does it wait for the time the user has set?"""
    return task["status"] == "waiting" and (task.get("start") or 0) > time.time()


# What a download has besides: its queue; whether it begins without that being started; how often it was tried there; whether it takes
# the place of a file of the same name; what the site had last; whether it is only a look for something newer; the user's words
# about it; what the virus scanner said ("scanning", "clean", "threat", "failed"); the place of another program it goes to, see places.py;
# the subtitles beside a video: {"keys", "marks"} for the paths after the first one, see subs.py; what is missing of them ("partly", "failed").
_NEW = {"queue": "", "now": False, "tries": 0, "replace": False, "version": None, "look": False, "note": "", "scan": "", "live": False, "place": None, "checksum": "", "check": "",
        "subs": None, "unsaved": ""}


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


class Manager(gone.Again):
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
        self.player = play.Player(self)
        kinds.usual = kinds.Kinds(os.path.join(core.HOME, "types.json"))
        self.queues = queues.Queues(os.path.join(core.HOME, "queues.json"))
        self.on_queue = self.on_start = lambda queue: None      # a queue has done its work, or begins with it
        self.gathers = lambda id: False         # does a walk through a website belong to this queue?
        self.gathering = set()                  # queues whose walks are not over yet
        self.back = set()               # ids of downloads that stop now but wait for their queue or the allowance afterwards
        self.used = self._used()        # the allowance: when its time began, bytes since then
        self.empty = 0.0                # it is used up until then
        self.tasks = self._load()       # newest first
        self.totals = stats.Totals(os.path.join(core.HOME, "stats.json"), self.tasks)
        self.set_limit(settings.get("limit", "0"))
        self.shelf = near.Shelf(self, os.path.join(core.HOME, "near.json"))      # what paired computers can have from here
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
            t.setdefault("private", False)
            t.setdefault("limit", "0")
            t.setdefault("saved", 0)
            for key, usual in _NEW.items():     # since 1.5
                t.setdefault(key, usual)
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
            if self.used[0]:
                with open(os.path.join(core.HOME, "allowance.json"), "w", encoding="utf-8") as f:
                    json.dump(self.used, f)
        except OSError:
            pass
        self.totals.save()

    # ---- adding

    def look_up(self, link, visitor=None, name=None, media=False):
        """Find out what is behind a link. Raises UserError. `media`: it comes from a video on a page, which often
        is a list of many small parts that `stream` puts together."""
        given, link, streams = link, core.links.unwrap(link), _streams()
        if visitor:
            self.visitors[self.address(link)] = visitor
        visitor = core.introduced(link, visitor or self.visitors.get(self.address(link)))
        if streams and not ftp.is_ftp(link) and not link.lower().startswith("netdisk://") and streams.is_stream(link):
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
        return self.addresses.get(link) or core.links.hidden(core.links.unwrap(link))

    def choose(self, link, quality=None, language=None, subtitle=None):
        """Take another quality, sound or subtitles of a video. Asks the site. Returns the link that stands for this choice."""
        (sub, files), link = self.found[link], self.address(link)
        f = files[0].twin()
        f.choose(quality, language, subtitle)
        chosen = f.link_for(quality, language, subtitle)
        with self.lock:
            self.found[chosen] = sub, [f]
            if link in self.visitors:
                self.visitors[chosen] = self.visitors[link]
        return chosen

    def choose_height(self, link, height):
        """Take the quality of a video that is this many lines high, or comes next to it. Returns the link for it."""
        f = self.found[link][1][0]
        if height < 0 and getattr(f, "stream", False):
            sound = next((c for c in f.source.choices if c.only_sound), None)
            return self.choose(link, sound.label) if sound else link
        if not height or not getattr(f, "stream", False):
            return link
        pictures = [c for c in f.source.choices if c.height]
        if len(pictures) < 2:
            return link
        return self.choose(link, min(pictures, key=lambda c: abs(c.height - height)).label)

    def folder_for(self, category):
        return kinds.usual.folder(category, self.settings["folder"]) if self.settings["sort"] == "on" else self.settings["folder"]

    @staticmethod
    def category(link, files, sub):
        """The type of a download. What the user has set for its site goes first."""
        return not sub and kinds.usual.of_site(link, max(files, key=lambda f: f.size).path) or category_of(files, sub)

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

    def add(self, link, picks=None, name=None, category=None, folder=None, media=False, found=None, start=None, queue="", replace=None, place=None, checksum=""):
        """Put a link that was looked up on the list. `start`: not before this time; `queue`: only when this one is started;
        `replace`: take the place of a file of the same name (None: as the settings say); `place`: "lmstudio" or "hf", to put a model
        where these look for it. Returns the task."""
        sub, files = found or self.found[link]
        files = [files[i] for i in picks] if picks is not None else files
        category, link = category or self.category(link, files, sub), self.address(link)
        release = getattr(files[0], "release", False)
        if release and len(files) == 1:     # one of many: from here on it is a download like any other
            link, sub = files[0].page_url, ""
        if place:
            place, files = places.plan(place, link, files, lambda address: self.look_up(address, self.visitors.get(link))[1])
        folder = places.folder(place) if place else os.path.normpath(os.path.join(folder or self.folder_for(category), "" if release else sub))
        names, torrent = [f.path for f in files], getattr(files[0], "torrent", "")
        for id, (t, *_) in list(self.removed.items()):      # it was just taken off the list, and its pieces are still there
            if t["status"] != "finished" and t["names"] == names and places.same(t["place"], place) and (t["link"] == link or torrent and t["torrent"] == torrent):
                self.undo(id)
        if len(files) != 1 or torrent or getattr(files[0], "stream", False):     # those check themselves, or have nothing to compare
            checksum = ""
        visitor = self.visitors.get(link)
        with self.lock:
            old = next((t for t in self.tasks if t["link"] == link and t["status"] != "finished" and t["names"] == names and places.same(t["place"], place)), None)
            if place:                   # the same files, perhaps from another site
                old = old or next((t for t in self.tasks if t["place"] and t["status"] != "finished" and places.same(t["place"], place)), None)
            if torrent:                 # the same one may come by a magnet link and as a file, and one file name may stand for two
                old = next((t for t in self.tasks if t["torrent"] == torrent and t["names"] == names and t["status"] != "finished"), None)
            if old:
                if checksum:
                    old["checksum"] = checksum
                    if getattr(self.jobs.get(old["id"]), "job", None):
                        self.jobs[old["id"]].job.checksum = checksum
                self.resume(old["id"])
                if old["status"] == "waiting":
                    old["start"], old["queue"], old["now"] = start or old["start"], queue or old["queue"], not queue and not start
                return old
            renamed = None
            if len(files) == 1 and not sub and not place:
                wanted = os.path.basename(core.safe_path(name)) if name else names[0]
                renamed = self._free_name(folder, wanted)
                renamed = None if renamed == names[0] else renamed
            as_named = torrent or release or getattr(files[0], "netdisk", "")        # else a repository: "owner_name"
            title = renamed or (names[0] if len(files) == 1 else sub if as_named else sub.replace("_", "/", 1))
            task = {"id": f"{time.time_ns():x}", "link": link, "title": title.replace(os.sep, "/"), "names": names,
                    "renamed": renamed, "folder": folder, "category": category, "status": "waiting",
                    "size": sum(max(f.size, 0) for f in files), "done": 0, "added": time.time(), "ended": None,
                    "took": 0, "pc": 0, "phone": 0, "devices": {}, "error": None, "paths": [], "unpacked": None,
                    "missing": 0, "limit": "0", "saved": 0, "start": start, "media": media, "torrent": torrent, "source": "",
                    # For the case that the site wants to see the browser's cookies again. Those themselves are never saved.
                    "page": visitor.referer if visitor else "", "signed": bool(visitor and visitor.cookie(link)), "relinked": False,
                    "private": bool(visitor and visitor.private), "stream": any(getattr(f, "stream", False) for f in files)}
            task.update(_NEW, queue=queue if self.queues.get(queue) else "", replace=self.settings.get("again") == "replace" if replace is None else replace, place=place, checksum=checksum)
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
                "page": "", "signed": False, "relinked": False, "private": False, **_NEW}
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
                    self.back.discard(t["id"])
                    if run and hasattr(run.job, "finish"):      # a broadcast: what was recorded becomes a video
                        run.job.finish()
                    elif run:
                        run.stop()
                    else:
                        t["status"] = "paused"
                    t["now"] = False
                    self.rev += 1

    def resume(self, ids=None):
        with self.lock:
            ids = _set(ids)
            for t in self.tasks:
                if (ids is None or t["id"] in ids) and (t["status"] in ("paused", "error") or ids and (later(t) or self.held(t))):
                    t["status"], t["error"] = "waiting", None
                    if ids:                     # "Resume all" does not start what is planned for the night
                        t["start"], t["now"] = None, bool(t["queue"])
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

    # ---- other places and names

    def _aside(self, t):
        """Stop a download so that its files can be moved. Returns the status it had. Not while holding the lock."""
        with self.lock:
            run, status = self.jobs.get(t["id"]), t["status"]
            if run:
                run.stop()
        if run:
            if not run.ended.wait(15):
                raise core.UserError("file_error", detail="")
            end = time.time() + 5
            while t["id"] in self.jobs and time.time() < end:       # the loop takes note of the end
                time.sleep(0.05)
        return status

    def place(self, id, folder=None, name=None):
        """Move a download into another folder, or give its file another name. What has come already goes along. Raises UserError."""
        t = self._task(id)
        if not t:
            return
        if t["place"] and t["place"]["kind"] == "hf":       # the library knows them by where they are
            raise core.UserError("place_fixed")
        if (t["torrent"] or t["place"] or (t.get("redo") or {}).get("paths") or ((t.get("redo") or {}).get("subs") or {}).get("video")) and t["status"] != "finished" or name and len(t["names"]) > 1 or t["id"] in self.unpacking:
            raise core.UserError("not_movable")
        name = os.path.basename(core.safe_path(name)) if name else None
        before, folder = self._aside(t), os.path.normpath(folder or t["folder"])
        moved = []

        def move(old, new):
            if core.same_name(old) != core.same_name(new) or old != new:
                os.makedirs(after._long(os.path.dirname(new)), exist_ok=True)
                shutil.move(after._long(old), after._long(new))
                moved.append((old, new))
        try:
            with self.lock:
                if t["status"] == "finished":
                    if not t["paths"] or any(not os.path.exists(after._long(p)) for p in t["paths"]):
                        raise core.UserError("file_gone")
                    if len(t["names"]) == 1:            # perhaps with subtitles beside it
                        news = subs.along(t["paths"], os.path.join(folder, name or os.path.basename(t["paths"][0])))
                        for old, new in zip(list(t["paths"]), news):
                            move(old, new)
                        t["paths"], t["title"], t["renamed"] = news, os.path.basename(news[0]), os.path.basename(news[0])
                    else:
                        news = [os.path.join(folder, os.path.relpath(p, t["folder"])) for p in t["paths"]]
                        if any(os.path.exists(after._long(n)) for n in news):
                            raise core.UserError("exists_there")
                        for old, new in zip(list(t["paths"]), news):
                            move(old, new)
                        t["paths"] = news
                else:
                    olds = [os.path.join(t["folder"], t["renamed"] or n) for n in t["names"]]
                    if len(t["names"]) == 1:
                        wanted = name or os.path.basename(olds[0])
                        free = wanted if core.same_name(os.path.join(folder, wanted)) == core.same_name(olds[0]) else self._free_name(folder, wanted)
                        news = [os.path.join(folder, free)]
                    else:
                        news = [os.path.join(folder, n) for n in t["names"]]
                    pairs = [(o + e, n + e) for o, n in zip(olds, news) for e in (".part", ".part.json", ".parts") if os.path.exists(after._long(o + e))]
                    if any(core.same_name(a) != core.same_name(b) and os.path.exists(after._long(b)) for a, b in pairs):
                        raise core.UserError("exists_there")
                    for old, new in pairs:
                        move(old, new)
                    if len(t["names"]) == 1:
                        t["renamed"], t["title"] = free, free
                if t["place"] and core.same_name(folder) != core.same_name(t["folder"]):        # from now on it is like any other
                    places.tidy(t["place"])
                    t["place"] = None
                elif t["place"] and len(t["names"]) == 1:
                    t["place"] = {**t["place"], "into": [t["title"]]}
                t["folder"] = folder
        except (OSError, shutil.Error) as e:
            for old, new in reversed(moved):        # all or nothing
                try:
                    shutil.move(after._long(new), after._long(old))
                except OSError:
                    pass
            raise core.UserError("file_error", detail=getattr(e, "strerror", None) or "")
        finally:
            with self.lock:
                if before in ("running", "waiting") and t["status"] == "paused":
                    t["status"] = "waiting"
                self.rev += 1

    def say(self, id, note):
        """The user's own words about a download."""
        with self.lock:
            t = self._task(id)
            if t:
                t["note"] = str(note).strip()[:500]
                self.rev += 1

    def relink(self, id, link):
        """Continue a download with a new address, for links that have expired."""
        with self.lock:
            t, (_, files) = self._task(id), self.found[link]
            if not t or getattr(files[0], "torrent", "") != t["torrent"] or \
                    [f.path for f in files if f.path in t["names"]] != t["names"] and len(files) != 1:
                raise core.UserError("other_file")
            anew = gone.lost(t)                 # finished, but the files are gone: it begins again with this address
            if t["place"] and t["place"]["kind"] == "hf":           # the same repository, also on another site
                a, b = places.source(t["link"]), places.source(link)
                if not b or not b["hf"] or (a["type"], a["repo"].lower()) != (b["type"], b["repo"].lower()):
                    raise core.UserError("other_file")
            if len(files) == 1 and len(t["names"]) == 1:
                if t["size"] and files[0].size != t["size"] and not t["stream"]:        # those are estimates
                    raise core.UserError("other_file")
                if t["done"] and not (anew or files[0].ranges or t["stream"] or t["torrent"]):
                    raise core.UserError("link_restarts")       # rather than throw away silently what is there
                t["renamed"] = t["renamed"] or (t["names"][0] if t["names"][0] != files[0].path else None)
                t["names"] = [files[0].path]
            found, link = self.found[link], self.address(link)
            subtitle = subs.wanted(t["link"]) if t["stream"] and hasattr(files[0], "link_for") else None
            if subtitle and "#" not in link:        # the new address does not say which were wanted
                with_, visitor = files[0].link_for(subtitle=subtitle), self.visitors.get(link)
                self.found[with_] = found
                if visitor:
                    self.visitors[with_] = visitor
                link = with_
            visitor = self.visitors.get(link)
            t["link"], t["relinked"], t["signed"] = link, True, bool(visitor and visitor.cookie(link))
            if visitor and visitor.referer:
                t["page"] = visitor.referer
            if anew:
                self._anew(id)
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
            if not visitor.login and old:
                visitor.login, visitor.knock = old.login, old.knock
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
                if not t or time.time() - when > 3600 or t["status"] not in ("error", "paused") and not gone.lost(t):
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
                        self._measure(t, run)       # what has come so far is counted before it leaves the list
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
                if run:
                    self._measure(t, run)
                self.tasks.remove(t)
                self.rev += 1
                if run:
                    run.stop()
            elif id in self.removed:
                t = self.removed.pop(id)[0]
            else:
                return
            self.alone.pop(id, None)
            self.totals.count(t)
            self.totals.forget(id)
            fetched = (t.get("redo") or {}).get("names") or t["names"]        # only those, if it was fetched again in part
            files = [core.RemoteFile("", t["renamed"] or n, 0) for n in fetched] if t["status"] != "finished" else []
            streams = _streams() if t.get("stream") else core._torrents() if t["torrent"] else None
            unfinished = t["status"] != "finished"

        def clean():
            if run:
                run.ended.wait(15)
            if t["place"] and not unfinished:
                return
            for f in files:
                f.stream, f.torrent = bool(streams), t["torrent"]
            if t["place"]:
                places.discard(t["place"])
            else:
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
        self.player.close()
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
        for t in self.tasks:
            if t["look"] and t["status"] in ("waiting", "running"):       # the file is there; only the look for a newer one did not come
                t["status"], t["look"] = "finished", False
        self._save()                    # still "running": continues next time
        for id in list(self.removed):
            self._remove(id)
        self.totals.save()

    # ---- progress

    def state(self, rev=0):
        with self.lock:
            live = {}
            for t in self.tasks:
                run = self.jobs.get(t["id"])
                if run:
                    live[t["id"]] = {"connections": len(getattr(run.job, "procs", ()) or getattr(run.job, "active", ())), "stage": run.stage(), "done": t["done"], "size": t["size"], "pc": run.speed[0],
                                     "phone": run.speed[1], "left": run.speed[2], "took": t["took"], "hashed": run.snap.get("hashed") if run.snap else None,
                                     "from_pc": t["pc"], "from_phone": t["phone"], "retry": run.retry, "saved": Worth.word(t["saved"], t["took"]),
                                     "plays": run.playable()[:100], "play": self.player.state(t["id"]),
                                     "devices": dict(run.meter.devices), "brought": t["devices"], "near": run.job.near.names() if hasattr(run.job, "near") else [],
                                     "recorded": run.snap.get("recorded") if run.snap else None,
                                     "peers": run.snap.get("peers") if run.snap else None}
            speeds = [r.speed for r in self.jobs.values()]
            return {"rev": self.rev, "tasks": None if rev == self.rev else [dict(t) for t in self.tasks], "live": live,
                    "pc": sum(s[0] for s in speeds), "phone": sum(s[1] for s in speeds), "empty": self.empty,
                    "queues": [{"id": q["id"], "name": q["name"], "active": q["active"], "sync": q["sync"], "clock": q["on"] == "on", "next": q["next"],
                                "begin": q["begin"]} for q in self.queues.all]}

    def helpers(self):
        """What the running downloads say: ({devices that help now}, status key, whether they look for devices),
        or None if there is nothing to say."""
        with self.lock:
            snaps = [r.snap for r in self.jobs.values() if r.snap]
        if not snaps:
            return None
        best = max(snaps, key=lambda s: (len(s.get("phones", ())), s.get("looking", False),
                                         s.get("note") == "standby"))
        return {near.plain(d) for s in snaps for d in s.get("phones", ())}, best.get("note", "standby"), best.get("looking", False)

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
            return any(t["status"] in ("waiting", "running") and not later(t) and not self.held(t) for t in self.tasks)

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
        """Is there anything left to do, now or later? What waits in a queue that nobody has started does not count."""
        with self.lock:
            return bool(self.unpacking) or any(t["status"] in ("waiting", "running") and not self.held(t) for t in self.tasks)

    # ---- queues, and how much may come in

    def held(self, t):
        """Does it wait until its queue is started?"""
        return bool(t["queue"]) and not t["now"] and t["status"] == "waiting" and not self.queues.active(t["queue"])

    def enqueue(self, ids, queue):
        """Put downloads into a queue, or take them out with "". Finished ones only fit into a synchronisation."""
        with self.lock:
            q = self.queues.get(queue)
            for t in self.tasks:
                if t["id"] in _set(ids) and (t["status"] != "finished" or not q or q["sync"] == "on" and t["link"] and not t["torrent"]):
                    t["queue"], t["now"], t["start"], t["tries"] = q["id"] if q else "", False, None, 0
                    if not q and t["status"] == "waiting":      # it was not meant to begin at this moment
                        t["status"] = "paused"
                    self.rev += 1

    def queue_start(self, id):
        with self.lock:
            q = self.queues.start(id)
            if not q:
                return
            for t in self.tasks:
                if t["queue"] != id or t["status"] == "running":
                    continue
                if t["status"] == "finished":
                    if q["sync"] != "on" or not t["link"]:
                        continue
                    t["look"] = t["replace"] = True
                    if t["paths"] and len(t["names"]) == 1 and not t["place"]:     # that file is meant, also when it had to get a number then
                        t["folder"], t["renamed"] = os.path.split(t["paths"][0])
                t["status"], t["error"], t["start"], t["now"], t["tries"] = "waiting", None, None, False, 0
            self.on_start(q)
            self.rev += 1

    def queue_stop(self, id):
        """What is running stops and waits for the next start."""
        with self.lock:
            self.queues.stop(id)
            for t in self.tasks:
                if t["queue"] == id and t["id"] in self.jobs and not t["now"]:
                    self.back.add(t["id"])
                    self.jobs[t["id"]].stop()
                elif t["queue"] == id and t["look"] and t["status"] == "waiting":
                    t["status"], t["look"] = "finished", False
            self.rev += 1

    def queue_remove(self, id):
        with self.lock:
            self.queue_stop(id)
            self.queues.remove(id)
            for t in self.tasks:
                if t["queue"] == id:
                    t["queue"], t["now"] = "", False
                    if t["status"] == "waiting":
                        t["status"] = "paused"
                    self.back.discard(t["id"])
            self.rev += 1

    def _queues(self):
        """Starts and stops by the clock, and the end of a queue that has nothing left."""
        for what, q in self.queues.tick():
            (self.queue_start if what == "start" else self.queue_stop)(q["id"])
        done = []
        for q in list(self.queues.all):
            if self.queues.active(q["id"]):
                mine = [t for t in self.tasks if t["queue"] == q["id"]]
                q["did"] = q["did"] or any(t["status"] == "running" for t in mine)
                if q["id"] not in self.gathering and not any(t["status"] in ("waiting", "running") for t in mine):
                    if self.queues.over(q["id"]) and q["did"]:
                        done.append(dict(q))
                    self.rev += 1
        used = {t["queue"] for t in self.tasks if t["queue"] and (t["status"] != "finished" or self.queues.get(t["queue"]) and self.queues.get(t["queue"])["sync"] == "on")}
        used |= {q["id"] for q in self.queues.all if self.gathers(q["id"])}
        self.queues.wake(self.queues.coming(ids=used) if used else None)
        return done

    def _again(self, t):
        """A download has failed. In a queue it is tried again, after the others."""
        q = self.queues.get(t["queue"])
        if not q or not self.queues.active(q["id"]) or t["tries"] >= int(q["tries"]):
            return False
        if (t["error"] or {}).get("key") == "pan_bad_checksum":      # each attempt would keep another copy
            return False
        t["tries"], t["status"], t["error"], t["start"] = t["tries"] + 1, "waiting", None, time.time() + self.PAUSE
        self.tasks.remove(t)
        self.tasks.insert(0, t)
        return True

    PAUSE = 30                          # seconds until a failed download of a queue is tried again

    def _used(self):
        try:
            with open(os.path.join(core.HOME, "allowance.json"), encoding="utf-8") as f:
                when, count = json.load(f)
            return [float(when), int(count)]
        except (OSError, ValueError, TypeError):
            return [0.0, 0]

    def _allowance(self):
        """Keeps to the most that may come in within some hours ("400/5": MB, hours). True: nothing more for now."""
        most, _, hours = self.settings.get("allowance", "0").partition("/")
        if not hours or not float(most):
            self.used, self.empty = [0.0, 0], 0.0
            return False
        now, length = time.time(), float(hours) * 3600
        for run in self.jobs.values():
            got = sum(n for d, n in run.snap["bytes"].items() if not near.is_near(d)) if run.snap else 0       # the local network costs nothing
            self.used[1] += max(got - run.counted, 0)
            run.counted = got
        if not self.used[0] or now - self.used[0] > length or now < self.used[0]:
            self.used, self.empty = [now, 0], 0.0
        if self.used[1] >= float(most) * 1e6:
            self.empty = self.used[0] + length
            for id, run in self.jobs.items():
                if not run.halt.is_set():
                    self.back.add(id)
                    run.stop()
        return bool(self.empty)

    def _measure(self, t, run):
        run.look()
        s = run.snap
        if s:
            t["done"], t["size"], t["live"] = max(s["done"], 0), s["total"] or t["size"], run.live
            # What each device brought is kept with the pieces themselves, so it is right even after a crash.
            by = s.get("by")
            if by is None:
                by = {d: run.before[1].get(d, 0) + s["useful"].get(d, 0) for d in {*run.before[1], *s["useful"]}}
            by, copied = near.shown(by), near.only(by)
            t["devices"] = {d: {**(core.about(d) if d in core._known else t["devices"].get(d) or core.about(d)), "bytes": n, "near": copied.get(d, 0)}
                            for d, n in by.items() if n}
            t["pc"] = by.get("pc", 0)
            t["phone"] = sum(by.values()) - t["pc"]
            t["missing"] = s.get("missing", 0)
            t["took"] = run.before[0] + (run.ended_at or time.time()) - run.began
            self._value(t, run)
            self.totals.count(t)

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
                    if id in self.back:         # stopped by a queue or the allowance, not by the user
                        self.back.discard(id)
                        if t["status"] == "paused":
                            t["status"] = "waiting"
                    if t["status"] == "error" and self._again(t):
                        continue
                    if t["status"] in ("finished", "error"):
                        t["now"] = False
                    if run.same:                # a synchronisation found nothing new
                        t["look"] = False
                        continue
                    if t["status"] == "finished":
                        t["look"], t["version"] = False, run.version
                        checksum.ended(t, run)
                        t["saved"] = Worth.word(t["saved"], t["took"])
                        self.alone.pop(id, None)
                        t["ended"], t["paths"] = time.time(), list(getattr(run.job, "paths", None) or [e.target for e in run.job.entries])
                        t["done"] = t["size"] = t["size"] or t["done"]
                        redo = t.pop("redo", None) or {}            # fetched again, see gone.py
                        if redo.get("paths"):                       # only what was missing: the others are where they were
                            now = {**dict(zip(redo["names"], t["paths"])), **redo["paths"]}
                            t["paths"] = [now[n] for n in t["names"] if n in now]
                            t["done"] = t["size"] = redo["size"]
                        t["check"] = (redo.get("subs") or {}).get("check") or t["check"]
                        t["subs"], t["unsaved"] = getattr(run.job, "titles", None), getattr(run.job, "unsaved", "")
                        self.totals.count(t)
                        self.shelf.note(t, run.marks)
                        if len(t["paths"]) == 1 or t["subs"]:
                            t["title"] = os.path.basename(t["paths"][0])
                        if self.settings.get("scan", "off") != "off" and t["paths"]:
                            t["scan"] = "scanning"
                            self.unpacking.add(id)
                            threading.Thread(target=self._scan, args=(t, not redo.get("unpacked")), daemon=True).start()
                        elif self.settings.get("unpack") == "on" and not redo.get("unpacked"):
                            self._unpack_finished(t)
                    if t["status"] in ("finished", "error"):
                        ended.append(dict(t))
                self._limit_each()
                done, empty, room = self._queues(), self._allowance(), {}
                for id in self.jobs:            # every queue has a number of its own
                    t = self._task(id)
                    key = t["queue"] if t and not t["now"] else ""
                    room[key] = room.get(key, 0) + 1
                for t in reversed(self.tasks) if not empty else ():
                    key = t["queue"] if not t["now"] else ""
                    if t["status"] == "waiting" and not later(t) and not self.held(t) and t["id"] not in self.jobs \
                            and room.get(key, 0) < int(self.queues.get(key)["at_once"] if key else self.settings["at_once"]):
                        room[key] = room.get(key, 0) + 1
                        t["status"], t["start"] = "running", None
                        self.jobs[t["id"]] = _Running(self, dict(t))
                        self.rev += 1
                if not self.jobs:
                    core.together = False       # everything is done: the next download decides anew
                planned = any(map(later, self.tasks)) or any((since := run.waiting()) and net.worth_staying_awake(since) for run in self.jobs.values())
                save = self._saved != self.rev or (self.jobs and time.time() - self._saved_at > 5)
            if save:
                self._save()
            self.totals.save(after=5)           # what Steam brings changes no list
            if planned != awake:                # a computer that sleeps would miss the time
                awake = planned
                core._keep_awake(awake)
            for t in ended:
                self.on_end(t)
            for q in done:
                self.on_queue(q)
        if awake:
            core._keep_awake(False)

    def placed(self, task, place):
        """A running download goes to this place now: another commit in the cache."""
        with self.lock:
            for t in filter(None, (task, self._task(task["id"]))):
                t["place"], t["folder"] = place, places.folder(place)
            self.rev += 1

    def compared(self, id, value, match):
        """The sheet "Verify file" has compared a finished download with a value."""
        with self.lock:
            t = self._task(id)
            if not t or t["status"] != "finished":
                return
            was, t["checksum"], t["check"] = t["check"], value, "ok" if match else "mismatch"
            self.rev += 1
            if was == "mismatch" and match and self.settings.get("unpack") == "on" and not t["unpacked"] and t["scan"] not in ("scanning", "threat"):
                self._unpack_finished(t)        # what was held back

    def scanned(self, t, said):
        with self.lock:
            t["scan"] = said
            self.rev += 1

    def _scan(self, t, unpack=True):
        """Let the virus scanner look at what has come. What it finds is not unpacked."""
        said = "failed"
        try:
            said = after.scan(t["paths"], self.settings, self.over.is_set)
        finally:
            with self.lock:
                t["scan"] = said
                self.unpacking.discard(t["id"])
                self.rev += 1
                if unpack and said != "threat" and self.settings.get("unpack") == "on" and not self.over.is_set():
                    self._unpack_finished(t)
        if said == "threat":
            self.on_end({**t, "status": "threat"})

    def _unpack_finished(self, t):
        """Unpack what is one archive. Of a split one, the download that finishes last does it."""
        if t["place"] or t["check"] == "mismatch":       # nothing else belongs there; what does not match is left alone
            return
        try:
            archive = after.one_archive(t["paths"])
        except OSError:
            return
        if not archive:
            return
        mine = after.volume(archive)[0]
        others = (os.path.join(o["folder"], n) for o in self.tasks if o is not t and (o["status"] != "finished" or o["check"] == "mismatch")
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
        self.stale = False                      # the user's checksum belongs to an older version of the file
        self.same, self.version, self.counted, self.live = False, None, 0, task["live"]      # for a synchronisation; bytes that count for the allowance
        self.offline = None                     # since when the network is gone, while the link is read
        self.asks, self.visited = False, threading.Event()      # it needs the browser's cookies; they have come
        self.meter, self.speed, self.charged = core.Meter(), (0, 0, None), 0
        when, alone = manager.alone.get(task["id"], (0, None))      # after half an hour the network may be another
        self.known = alone if time.time() - when < 1800 else None
        self.worth, self.saved = Worth(self.known), task["saved"]
        self.before = (task["took"], {d: v["bytes"] for d, v in task["devices"].items()})
        self.began, self.ended_at = time.time(), None
        self.halt, self.ended, self.plays = threading.Event(), threading.Event(), None
        self.marks = {}                         # name -> what the file is known by, see near.py
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        t, fresh = self.task, False
        try:
            if t["look"] and t["place"]:            # is there a newer commit?
                place = net.patiently(lambda: places.renew(t["place"], t["link"]), t["link"], self.halt.is_set, self._gone, core.SITE_PATIENCE)
                self._gone(None)
                fresh = place is not t["place"]
                self.manager.placed(t, place)
            found = self.manager.found.get(places.link(t["link"], t["place"])) if not t["look"] else None
            if found and getattr(found[1][0], "torrent", "") != t["torrent"]:       # another file lies there by now
                found = None
            try:
                sub, files = found or self._read()
                over = t["live"] and not getattr(files[0], "live", False)
            except core.UserError:
                if not t["live"] or not t["done"] or self.halt.is_set():
                    raise
                over = True
            if over:                            # the broadcast has ended meanwhile: make a video of what was recorded
                files = [core.RemoteFile(t["link"], t["renamed"] or t["names"][0], 0)]
                files[0].stream = files[0].live = True
            by_name = {f.path: f for f in files}
            if len(files) == len(t["names"]) == 1:
                by_name = {t["names"][0]: files[0]}
            names = (t.get("redo") or {}).get("names") or t["names"]        # or only those that are missing, see gone.py
            if any(n not in by_name for n in names):
                raise core.UserError("changed")
            files = [by_name[n] for n in names]
            f, self.version = files[0], version([by_name[n] for n in t["names"] if n in by_name])
            if t["look"] and not fresh and t["version"] == self.version and t["paths"] and all(os.path.exists(after._long(p)) for p in t["paths"]):
                self.same = True
                return
            if t["look"]:
                self.manager.totals.anew(t["id"], self.version)
                self.stale = t["version"] != self.version
            if getattr(f, "stream", False):
                f.path = t["renamed"] or t["names"][0]
                self.live = f.live
                f.subtitle = subs.wanted(t["link"])        # other downloads of this video may have chosen others
                job = _streams().LiveDownload(files, t["folder"], over=over) if f.live else \
                    _streams().StreamDownload(files, t["folder"], self.manager.settings.get("helpers", "auto"))
            elif t["torrent"]:
                names = [t["renamed"] or names[0]] if len(files) == 1 else names
                job = core._torrents().TorrentDownload(core._torrents().renamed(files, names), t["folder"], self.manager.settings.get("helpers", "auto"),
                                                       self.manager.fair_share(t["id"]), t["done"])
            elif (t["renamed"] or f.path != names[0]) and getattr(f, "netdisk", ""):
                files = [f.named(t["renamed"] or names[0])]
            elif t["renamed"] or f.path != names[0]:
                mark, files = f.mark, [core.RemoteFile(f.page_url, t["renamed"] or names[0], f.size, f.sha256, f.git_sha1, f.etag,
                                                       f.ranges, f.visitor, f.private)]
                files[0].mark, files[0].modified = mark, f.modified
            if getattr(f, "stream", False):
                job.again = (t.get("redo") or {}).get("subs") or {}
            for f in files:
                f.replace = t["replace"]
            if not getattr(f, "stream", False) and not t["torrent"]:
                helpers = self.manager.settings.get("helpers", "auto")
                job = places.Placed(files, t["place"], helpers) if t["place"] else core.Download(files, t["folder"], helpers)
                job.relinked = t["relinked"]
            if any(d != "pc" and v["bytes"] > v.get("near", 0) for d, v in t["devices"].items()):
                job.advisor.helping = True      # others helped before the pause, so they go on
            if hasattr(job, "cap"):
                job.cap.set(self.manager.own_limit(t["id"]))
            if not self.stale:
                job.checksum = (self.manager._task(t["id"]) or t)["checksum"]
            if not self.halt.is_set():
                job.nameless = t["private"]
                self.job = job
                job.start()
                if self.halt.is_set():
                    job.stop()
                job.thread.join()
                if job.stage == "finished" and not t["place"] and not getattr(job, "again", None) and (t["torrent"] or len(job.entries) == 1 and t["category"] != "models"):
                    for e in job.entries:       # here, because thousands of files take a while
                        _mark_from_web(e.target)
                        if self.manager.settings.get("server_time") == "on" and getattr(f, "modified", None):
                            os.utime(after._long(e.target), (f.modified, f.modified))
                if job.stage == "finished" and type(job) in (core.Download, places.Placed):
                    self.marks = near.marks(names, files, job)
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
        if t["page"] and not t["signed"] and not t["torrent"] and t["link"] not in m.visitors:       # some sites only answer when they know the page
            m.visitors[t["link"]] = core.Visitor(referer=t["page"], agent=core.sites.value(t["link"], "agent"))
        work = (lambda: core._torrents().again(t["torrent"], t["link"], m.visitors.get(t["link"]))) if t["torrent"] else \
            lambda: m.look_up(places.link(t["link"], t["place"]), m.visitors.get(t["link"]) if t["place"] else None, media=t.get("media", False))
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

    def playable(self):
        """The files that can be played now, while they arrive: [(number, name), ...]"""
        job = self.job
        if not job or self.halt.is_set() or job.stage != "downloading" or not hasattr(job, "aims"):
            return []
        if self.plays is None and hasattr(job, "plan_ready"):
            if not job.ready:
                return []
            self.plays = [(0, os.path.basename(self.task["renamed"] or self.task["names"][0]))] if job.plan_ready() else []
        if self.plays is None:
            self.plays = [(i, e.remote.path.replace(os.sep, "/")) for i, e in enumerate(job.entries) if play.can(e.remote.path, e.remote.size)]
        return self.plays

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
        return ("finished" if self.same or self.job and self.job.stage == "finished" else "paused"), None
