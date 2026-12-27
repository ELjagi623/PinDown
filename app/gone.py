"""A finished download whose files were deleted or moved afterwards: what can be said about it, and fetching it again from the
same address, in the same entry of the list. `Again` is a part of the list of downloads, `Gone` of what the pages can ask for."""
import os
import re

from . import after, core, net, places, subs

_MOUNTED = re.compile(r"/Volumes/[^/]+|/(run/)?media/[^/]+/[^/]+")       # where a Mac and Linux put drives and shares


def away(path):
    """The drive or network share a path lies on, if that is not there now; else ""."""
    if core.WINDOWS:
        drive = os.path.splitdrive(os.path.abspath(path))[0]
        return drive if drive and not os.path.exists(drive + os.sep) else ""
    found = _MOUNTED.match(path)
    return os.path.basename(found[0]) if found and not os.path.isdir(found[0]) else ""


def split(t):
    """(the files of a finished download that are there, those that are not)."""
    paths = t["paths"] or [os.path.join(t["folder"], n) for n in t["names"]]
    there = [p for p in paths if os.path.exists(after._long(p))]
    return there, [p for p in paths if p not in there]


def headless(t):
    """Is the video gone, while subtitles of it are still there?"""
    return len(t["names"]) == 1 < len(t["paths"]) and not os.path.exists(after._long(t["paths"][0]))


def unpacked(t):
    """The folder its archive was unpacked into, if that is still there; else ""."""
    folder = t.get("unpacked")
    return folder if folder and os.path.isdir(folder) else ""


def lost(t):
    """Finished, from a link, nothing of it is there any more, and that is not because a drive is missing."""
    return t["status"] == "finished" and bool(t["link"]) and (not split(t)[0] or headless(t)) and not away(t["folder"])


class Again:
    """For the Manager."""

    def fetch_again(self, id, stopped=lambda: False, bad=False):
        """`bad`: the files are there, but did not match the user's checksum; the new one takes their place when it is complete.
        Fetch a finished download again whose files are gone. The entry is only changed when its address has answered: else
        this raises UserError and all stays as it was. Returns the id of the download that now runs (this one, or an
        unfinished one of the same files), or None if there is nothing to do."""
        t = self._task(id)
        if not t or t["status"] != "finished" or not t["link"]:
            return None
        there, gone = split(t)
        if bad:
            gone = gone + there
        if not gone:
            return None
        drive = away(gone[0]) or away(t["folder"])
        if drive:                           # nothing is downloaded to nowhere
            raise core.UserError("gone_away_text", drive=drive)
        with self.lock:                     # two must not write the same files
            twin = next((o for o in self.tasks if o["status"] != "finished" and o["names"] == t["names"] and places.same(o["place"], t["place"])
                         and (o["torrent"] == t["torrent"] if t["torrent"] else o["link"] == t["link"])), None)
        if twin:
            self.resume(twin["id"])
            return twin["id"]
        self._reach(t, [n for n, p in zip(t["names"], t["paths"]) if p in gone] or t["names"])
        return id if not stopped() and self._anew(id, bad) else None

    def _reach(self, t, names):
        """Is the address still there, with these files? Asks it as a download that begins would. Raises UserError."""
        from .manager import _SIGNED_OUT
        link = places.link(t["link"], t["place"])
        try:
            if t["torrent"]:
                core._torrents().again(t["torrent"], t["link"], self.visitors.get(t["link"]))
                return
            if t["page"] and not t["signed"] and t["link"] not in self.visitors:       # some sites only answer when they know the page
                self.visitors[t["link"]] = core.Visitor(referer=t["page"], agent=core.sites.value(t["link"], "agent"))
            _, files = self.look_up(link, self.visitors.get(t["link"]) if t["place"] else None, media=t.get("media", False))
            if not len(files) == len(t["names"]) == 1 and not set(names) <= {f.path for f in files}:
                raise core.UserError("changed")
        except core.UserError as e:
            # The browser's sign-in is not saved. The download itself asks the browser for it, or says that it is needed.
            if t["signed"] and t["link"] not in self.visitors and e.key in (*_SIGNED_OUT, "not_found"):
                return
            why = net.explain(e, link)
            # Nothing waits here: the sheet says what is the matter and offers to try again.
            raise core.UserError("no_connection") if why.key == "waiting_network" else why
        except Exception as e:
            raise core.UserError("unexpected", detail=f"{type(e).__name__}: {e}")

    def _anew(self, id, bad=False):
        """Make a finished download whose files are gone an unfinished one again. What is still there of it stays."""
        with self.lock:
            t = self._task(id)
            if not t or t["status"] != "finished" or id in self.unpacking:
                return False
            there, gone = split(t)
            if bad:
                there, gone = [], gone + there
            if not gone:
                return False
            redo, renamed = {}, t["renamed"]
            pairs = list(zip(t["names"], t["paths"])) if len(t["paths"]) == len(t["names"]) or t["subs"] else []
            beside = subs.redo(t, there)
            if beside:                                      # only the missing subtitles, or the video without those that are there
                redo["subs"] = beside
                if beside["video"]:
                    beside["check"] = t["check"]            # what its checksum said still holds
            if there and pairs and not t["place"] and not beside:          # only what is missing; a model's place sees to that itself
                redo = {"names": [n for n, p in pairs if p in gone], "paths": {n: p for n, p in pairs if p in there}, "size": t["size"]}
            elif len(pairs) == 1 and not t["place"]:        # under the name it had, without "(2)" and the like
                try:
                    had = os.path.relpath(pairs[0][1], t["folder"])
                except ValueError:                          # another drive
                    had = ".."
                name = os.path.normpath(t["names"][0])
                if had == name:
                    renamed = None
                elif not had.startswith("..") and (not t["stream"] or beside.get("video") or os.path.splitext(had)[1] == os.path.splitext(name)[1]):
                    renamed = had
                free = self._free_name(t["folder"], renamed or t["names"][0])      # another download may be writing that one
                renamed = free if free != (renamed or t["names"][0]) else renamed
            if unpacked(t):
                redo["unpacked"] = True                     # not a second time
            self.totals.count(t)
            self.totals.forget(id)                          # what comes now has come once more
            t.update(status="waiting", error=None, ended=None, done=0, pc=0, phone=0, devices={}, took=0, saved=0, missing=0, paths=[], subs=None, unsaved="",
                     tries=0, start=None, now=bool(t["queue"]), scan="", look=False, live=False, renamed=renamed,      # a broadcast: as it is now
                     replace=bad or self.settings.get("again") == "replace", check="", unpacked=unpacked(t) or None, redo=redo or None)
            self.alone.pop(id, None)
            self.rev += 1
        return True


class Gone:
    """For the Api of the window."""

    _stopped = frozenset()              # the checks that nobody waits for any more

    def gone(self, ids, action):
        """What is missing of the finished downloads among these, if it stands in the way of `action` ("open", "show" the folder,
        "copy", or another that needs every file); else None."""
        items = []
        for t in map(self._list._task, ids):
            if not t or t["status"] != "finished":
                continue
            there, gone = split(t)
            if action == "copy" and there:          # what is there is copied
                return None
            if not gone or action in ("open", "open_with", "verify") and there and not headless(t) or action in ("open", "show") and not there and unpacked(t):
                continue
            items.append({"id": t["id"], "title": t["title"], "missing": len(gone), "count": len(there) + len(gone), "again": bool(t["link"]),
                          "source": t["source"], "page": t["page"].lower().startswith(("http://", "https://")), "torrent": bool(t["torrent"]),
                          "drive": away(gone[0]), "unpacked": bool(unpacked(t))})
        return {"items": items} if items else None

    def fetch_again(self, id, ask=0, bad=False):
        """`ask`: the number by which `fetch_stop` can call this off while the address is checked."""
        try:
            return {"id": self._list.fetch_again(id, lambda: ask in self._stopped, bad)}
        except core.UserError as e:
            return {"error": {"key": e.key, "values": e.values}}

    def fetch_stop(self, ask):
        self._stopped = self._stopped | {ask}
