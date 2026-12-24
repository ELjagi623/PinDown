"""Queues: lists of downloads that begin when their queue is started, by hand or by the clock.

A queue is a dict. The user sets "name", "on" (does the clock start it?), "days" ("1" is Monday), "begin" and "end" ("HH:MM" or ""),
"at_once", "tries" (how often a download that failed is tried again), "sync" (files stay in the queue and are fetched again when the
site has a newer one), "every" (hours between two rounds of a synchronisation), "then" (what the computer does afterwards) and
"program" (what is opened afterwards). The rest is how it is right now."""
import ctypes
import json
import os
import re
import threading
import time

from . import core

USUAL = {"name": "", "on": "off", "days": "1234567", "begin": "01:00", "end": "", "at_once": "2", "tries": "3", "sync": "off", "every": "0",
         "then": "nothing", "program": ""}
ALLOWED = {"on": r"on|off", "days": r"[1-7]{0,7}", "begin": r"([01]\d|2[0-3]):[0-5]\d", "end": r"|([01]\d|2[0-3]):[0-5]\d", "at_once": r"[1-9]|10",
           "tries": r"\d{1,2}", "sync": r"on|off", "every": r"0|0\.5|[1-9]\d?", "then": r"nothing|sleep|hibernate|off|force|quit"}
NOW = {"active": False, "since": 0.0, "ran": 0.0, "next": 0.0, "did": False}
LATE = 3600                         # seconds a start may be late when the computer was off, for a queue without an end
MOST = 30


def _moment(clock, day):
    """The time at which a clock shows "HH:MM" on that day (a struct_time of any moment of it)."""
    hour, minute = map(int, clock.split(":"))
    return time.mktime((day.tm_year, day.tm_mon, day.tm_mday, hour, minute, 0, 0, 0, -1))


def _around(clock, now, days="1234567", ahead=False):
    """The last moment the clock showed this on one of these days, or the next one with `ahead`; None if there is none."""
    t = time.localtime(now)
    for n in range(9):
        day = time.localtime(time.mktime((t.tm_year, t.tm_mon, t.tm_mday + (n if ahead else -n), 12, 0, 0, 0, 0, -1)))
        at = _moment(clock, day)
        if str(day.tm_wday + 1) in days and (at > now if ahead else at <= now):
            return at
    return None


class Queues:
    """All methods are safe to call from any thread."""

    def __init__(self, path=None):
        self.path, self.lock, self.all, self._alarm = path, threading.RLock(), [], None
        try:
            with open(path, encoding="utf-8") as f:
                self.all = [{**USUAL, **NOW, **q} for q in json.load(f) if q.get("id") and q.get("name")]
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save(self):
        if self.path:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path + ".new", "w", encoding="utf-8") as f:
                    json.dump(self.all, f, ensure_ascii=False, indent=1)
                os.replace(self.path + ".new", self.path)
            except OSError:
                pass

    def get(self, id):
        with self.lock:
            return next((q for q in self.all if q["id"] == id), None)

    def active(self, id):
        q = self.get(id)
        return bool(q and q["active"] and not q["next"])

    def put(self, id, values):
        """Change a queue, or add one if the id is "". Returns its id."""
        good = {k: str(v) for k, v in values.items() if k in USUAL and (k not in ALLOWED or re.fullmatch(ALLOWED[k], str(v)))}
        if "name" in good:
            good["name"] = re.sub(r"\s+", " ", good["name"]).strip()[:40]
        with self.lock:
            q = self.get(id)
            if not q:
                if not good.get("name") or len(self.all) >= MOST:
                    return ""
                q = {"id": f"q{time.time_ns():x}", **USUAL, **NOW}
                self.all.append(q)
            if not good.get("name", "x"):
                del good["name"]
            q.update(good)
            if {"on", "begin", "days"} & set(good):
                q["ran"] = time.time()              # the time that is just over does not count
            self._save()
            return q["id"]

    def remove(self, id):
        with self.lock:
            self.all = [q for q in self.all if q["id"] != id]
            self._save()

    def start(self, id, now=None):
        with self.lock:
            q = self.get(id)
            if q:
                now = now or time.time()
                q.update(active=True, next=0.0, did=False, ran=now, since=q["since"] if q["active"] else now)
                self._save()
            return q

    def stop(self, id):
        with self.lock:
            q = self.get(id)
            if q:
                q.update(active=False, next=0.0)
                self._save()
            return q

    def over(self, id, now=None):
        """Everything in it is done. True: this was the end; False: a synchronisation rests until its next round."""
        with self.lock:
            q, now = self.get(id), now or time.time()
            if q["sync"] == "on" and float(q["every"]):
                following = now + float(q["every"]) * 3600
                last = _around(q["end"], q["since"], ahead=True) if q["end"] else time.mktime((*time.localtime(q["since"])[:2], time.localtime(q["since"])[2] + 1, 0, 0, 0, 0, 0, -1))
                if following < last:
                    q["next"] = following
                    self._save()
                    return False
            self.stop(id)
            return True

    def tick(self, now=None):
        """[("start" or "stop", queue), ...]: what the clock says since it was asked last."""
        now, said = now or time.time(), []
        with self.lock:
            for q in self.all:
                if q["active"] and q["end"] and (_around(q["end"], q["since"], ahead=True) or now + 1) <= now:
                    said.append(("stop", q))
                elif q["active"] and q["next"] and q["next"] <= now:
                    said.append(("start", q))
                elif not q["active"] and q["on"] == "on" and (at := _around(q["begin"], now, q["days"])) and at > q["ran"]:
                    until = _around(q["end"], at, ahead=True) if q["end"] else at + LATE
                    if now < until:
                        said.append(("start", q))
        return said

    def coming(self, now=None, ids=None):
        """When the clock starts a queue next, or None. `ids`: only these count."""
        now = now or time.time()
        with self.lock:
            return min((at for q in self.all if (ids is None or q["id"] in ids) and (at := q["next"] or q["on"] == "on" and not q["active"] and _around(q["begin"], now, q["days"], ahead=True))), default=None)

    def wake(self, at):
        """Let Windows wake the computer at this time, if it sleeps then. None: no more. It needs no rights and changes no setting."""
        if not core.WINDOWS or at == (self._alarm or (None,))[0]:
            return
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateWaitableTimerW.restype = ctypes.c_void_p
        if not self._alarm:
            self._alarm = None, ctypes.c_void_p(k.CreateWaitableTimerW(None, True, None))
        timer = self._alarm[1]
        if at:
            when = ctypes.c_longlong(int((at + 11644473600) * 1e7))
            k.SetWaitableTimer(timer, ctypes.byref(when), 0, None, None, True)
        else:
            k.CancelWaitableTimer(timer)
        self._alarm = at, timer
