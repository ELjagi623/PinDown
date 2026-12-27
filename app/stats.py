"""Totals over time: what has come and how much time working together has saved, month by month. Kept apart from the list,
which the user empties, in stats.json on this computer; nothing of it is sent anywhere.

A download is counted as it goes. How much of it has been counted is written into the same file as the totals, in one go, so
that nothing is counted twice after a pause, a restart or a crash. Bytes that were not saved yet at a crash are counted again
from what the pieces on the disk say."""
import json
import os
import threading
import time

PARTS = ("bytes", "other", "saved")     # everything; what other devices brought of it; seconds


def month(when):
    return time.strftime("%Y-%m", time.localtime(when))


def split(task):
    """(bytes that have come, of them through other devices). The other connections of this computer are this computer."""
    total = task.get("pc", 0) + task.get("phone", 0)
    devices = task.get("devices")
    other = sum(v["bytes"] for d, v in devices.items() if d != "pc" and not d.startswith("nic:")) if devices else task.get("phone", 0)
    return total, min(other, total)


class Totals:
    def __init__(self, path, tasks=()):
        self.path, self.lock, self.writing = path, threading.RLock(), threading.Lock()
        self.changed, self.written, self.keep = False, 0.0, True
        self.since, self.months, self.seen, self.until = time.time(), {}, {}, 0.0
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            self.since, self.until = float(d["since"]), float(d["until"])
            self.months = {str(m): {k: int(v.get(k, 0)) for k in PARTS} for m, v in d["months"].items()}
            self.seen = dict(d["seen"])
            for id in set(self.seen) - {t["id"] for t in tasks}:        # gone without a word
                del self.seen[id]
        except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
            self._begin(tasks)
        except OSError:                 # it is there but cannot be read now: better leave it as it is
            self.keep = False

    def _begin(self, tasks):
        """The first time: what the list still knows."""
        for t in sorted(tasks, key=lambda t: t.get("ended") or t.get("added") or 0):
            when = t.get("ended") or t.get("added")
            if split(t)[0] and when:
                self.since = min(self.since, t.get("added") or when)
                self.count(t, when)
        self.changed = True

    def _add(self, when, **parts):
        m = self.months.setdefault(month(when), dict.fromkeys(PARTS, 0))
        for k, v in parts.items():
            m[k] += v
        self.changed = True

    def count(self, t, when=None):
        """What is new of this download."""
        total, other = split(t)
        with self.lock:
            mark = self.seen.get(t["id"]) or {"bytes": 0, "other": 0, "saved": 0}
            # Never downwards: a download that is being taken up again says for a moment that it has nothing.
            new = max(total - mark["bytes"], 0)
            theirs = min(max(other - mark["other"], 0), new)
            saved = int(t.get("saved") or 0) if t.get("status") == "finished" else 0
            fresh = max(saved - mark["saved"], 0)
            if not new and not fresh:
                return
            self.seen[t["id"]] = mark
            mark["bytes"] += new
            mark["other"] += theirs
            now = when or time.time()
            if fresh:
                # Downloads that ran at the same time saved the same minutes: only the part of the time that no other has
                # covered yet counts.
                mark["saved"] = saved
                end = t.get("ended") or now
                long = max(t.get("took") or 0, 1)
                fresh = int(fresh * min(max((end - max(end - long, self.until)) / long, 0), 1))
                self.until = max(self.until, end)
            self._add(now, bytes=new, other=theirs, saved=fresh)

    def guest(self, pc, other):
        """Bytes of Steam, which has no entry on the list."""
        if pc + other > 0:
            with self.lock:
                self._add(time.time(), bytes=pc + other, other=other)

    def anew(self, id, version):
        """A newer file takes the place of the one this download had: its bytes count again, the time saved before stays."""
        with self.lock:
            mark = self.seen.get(id)
            if mark and mark.get("version") != version:
                mark.update(bytes=0, other=0, version=version)
                self.changed = True

    def forget(self, id):
        """It has left the list for good."""
        with self.lock:
            if self.seen.pop(id, None):
                self.changed = True

    def reset(self):
        """Begin again. What is on the list and was counted is not counted once more."""
        with self.lock:
            self.months, self.since, self.changed = {}, time.time(), True
        self.save()

    def view(self, now=None):
        """{"month", "last", "all": {"bytes", "other", "saved"}, "since"}"""
        now = time.localtime(now)
        this, last = f"{now.tm_year}-{now.tm_mon:02}", f"{now.tm_year - (now.tm_mon == 1)}-{(now.tm_mon - 2) % 12 + 1:02}"
        with self.lock:
            none = dict.fromkeys(PARTS, 0)
            return {"month": dict(self.months.get(this, none)), "last": dict(self.months.get(last, none)),
                    "all": {k: sum(m[k] for m in self.months.values()) for k in PARTS}, "since": self.since}

    def save(self, after=0):
        """Write it down, if something is new; `after`: not sooner than this many seconds after the last time."""
        with self.writing:
            with self.lock:
                if not self.changed or not self.keep or time.time() - self.written < after:
                    return
                data = json.dumps({"since": self.since, "until": self.until, "months": self.months, "seen": self.seen})
                self.changed, self.written = False, time.time()
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                    f.write(data)
                os.replace(self.path + ".tmp", self.path)
            except OSError:
                self.changed = True
