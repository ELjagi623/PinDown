"""The downloads of this computer on the paired Android phones: a list, pause and continue, and notifications.

The connection is one of those in wireless.py: over the cable or the same network, made by the computer, encrypted, and only with
phones that know their pairing code. It stands while something is downloaded, or while somebody looks at the app on the phone:

* The computer sends {"do": "board", "jobs": [...], "say": [...]}. The phone answers each with {"look": n, "heard": n, "lang": "zh"}.
* In between, the phone may send {"pause": [ids]} or {"go": [ids]}; True instead of the ids means all.

`look` is how much the phone wants to know: 2 the list is on its screen, 1 a notification can be seen, 0 only what has changed
(its screen is off, so nothing else may wake it), -1 nothing. In the answer to "hello" it is called "board"; a phone without that
has an older app. A phone that wants something while no connection stands knocks, as for a link that was shared (wireless.py).
Only names, sizes and states go to the phone: no links, no folders, no cookies, and nothing of what came from a private window. Nothing can be removed from there. Board.java is
the other half."""
import re
import secrets
import threading
import time

from . import manager

PACE = {2: 1, 1: 2, 0: 50}      # seconds between two reports, when nothing but the numbers has changed
TICK = 0.4                      # seconds between looks at the list while a phone is connected
SILENT = 25                     # seconds without an answer until a connection counts as lost
LINGER = 4                      # seconds a connection outlasts the last download
MOST, DONE = 30, 8              # downloads in one report; finished ones among them
LONG = 120                      # characters of a name
LATE = 30 * 60                  # seconds after which the end of a download is no news any more
QUICK = 10                      # seconds: faster ones are told together, as on the computer (window.py)
AGAIN = (3, 6, 15, 30, 60)      # seconds until the next try, when a phone cannot be reached


def _name(s):
    """Never a link, whatever a download is called."""
    s = re.sub(r"\b[a-z][a-z0-9+.-]*:/\S*|\bmagnet:\S*", "", re.sub(r"[\x00-\x1f\x7f]", " ", str(s)), flags=re.I).strip()
    return s if len(s) <= LONG else s[:LONG * 2 // 3] + "…" + s[1 - LONG // 3:]


class Boards:
    """`words(lang, error)`: what an error means; `on()`: does the user allow all this?; `pause` and `go`: take a list of ids or None."""

    def __init__(self, list_, air, words, on, pause=None, go=None):
        self.list, self.air, self.words, self.on = list_, air, words, on
        self.pause, self.go = pause or list_.pause, go or list_.resume
        self.lock, self.over = threading.Lock(), threading.Event()
        self.held = {}                          # phone id -> its connection, or None while it is being made
        self.tries = {}                         # phone id -> (how often in vain, not before)
        self.called = {}                        # phone id -> when it was called at its last address
        self.run, self.news, self.number, self.quick = secrets.token_hex(4), [], 0, 0      # the ends of downloads: [(number, when, what)]
        self.told = {}                          # phone id -> the last number it has heard
        air.sees = on
        threading.Thread(target=self._watch, daemon=True).start()

    def close(self):
        self.over.set()
        for line in list(self.held.values()):
            if line:
                line.close()

    def ended(self, task):
        """A download is finished or has failed. Many small ones that follow each other are told as one."""
        good = task["status"] == "finished"
        if task.get("source") or task.get("private"):
            return
        with self.lock:
            if good and self.list.moving() and task["took"] < QUICK:
                self.quick += 1
                return
            n, self.quick = self.quick + 1 if good else 1, 0
            self.number += 1
            error = None if good else {"key": "scan_threat", "values": {}} if task["status"] == "threat" else task["error"]
            self.news = [*(x for x in self.news[-20:] if time.time() - x[1] < LATE), (self.number, time.time(), {
                "k": self.number, "id": task["id"], "t": _name(task["title"]), "n": n, "ok": good, "of": max(task["size"], 0), "e": error})]

    # ---- which phones

    def _watch(self):
        while not self.over.wait(1):
            try:
                busy = self.list.moving()
                for id in list(self.air.names) if self.on() else ():
                    if id not in self.held and self._wanted(id, busy):
                        self.held[id] = None
                        threading.Thread(target=self._hold, args=(id,), daemon=True).start()
            except Exception:                   # a list that changes at this moment; the next look will do
                continue

    def _news(self, id):
        with self.lock:
            return [w for n, when, w in self.news if n > self.told.get(id, 0) and time.time() - when < LATE]

    def _wanted(self, id, busy):
        look, now = self.air.boards.get(id, 0), time.time()        # not known yet: ask
        if look is None or look < 0 or not (look == 2 or busy or self._news(id)):
            return False
        if self.air.there(id):
            return now >= self.tries.get(id, (0, 0))[1]
        if busy and not self.air.running and now - self.called.get(id, 0) > 60:       # it may sleep where it was last
            self.called[id] = now
            self.air.call(id)
        return False

    def _hold(self, id):
        line, good = None, False
        try:
            line = self.air.line(id, PACE[0] + SILENT)
            self.held[id] = line
            if self.air.boards.get(id) is not None and not self.over.is_set():
                good = self._report(id, line)
        except Exception:                       # gone; the next try comes by itself
            pass
        finally:
            if line:
                line.close()
            n = 0 if good else min(self.tries.get(id, (0, 0))[0] + 1, len(AGAIN))
            self.tries[id] = n, time.time() + (AGAIN[n - 1] if n else 1)
            self.held.pop(id, None)

    # ---- one phone

    def _report(self, id, line):
        """Until it is not needed any more. True if the phone has answered at all."""
        s = {"look": max(self.air.boards.get(id) or 0, 0), "lang": "", "heard": 0.0, "gone": False}
        turn = threading.Event()

        def listen():
            try:
                while True:
                    a = line.hear()
                    if "look" in a:
                        s["look"] = self.air.boards[id] = a["look"] if a["look"] in (0, 1, 2) else -1
                        s["lang"] = str(a.get("lang") or "")
                    if a.get("run") == self.run and isinstance(a.get("heard"), int):
                        self.told[id] = max(self.told.get(id, 0), a["heard"])
                    if self.on():
                        self._obey(a)
                    if a.get("re"):             # the answer to a report
                        s["heard"] = time.time()
                    turn.set()
            except Exception:
                s["gone"] = True
                turn.set()
        threading.Thread(target=listen, daemon=True).start()
        sent, before, idle = 0.0, None, None
        while not s["gone"] and not self.over.is_set():
            now, on = time.time(), self.on() and id in self.air.names
            answered = s["heard"] >= sent
            if not answered and now - sent > SILENT:
                break
            busy, news = self.list.moving(), self._news(id)
            idle = None if busy or news or s["look"] == 2 else idle or now
            leave = not on or s["look"] < 0 or idle and now - idle > LINGER
            jobs, all = self._jobs(s["look"] == 2, s["lang"]) if on else ([], {})
            mark = [(j["id"], j["s"], j["t"]) for j in jobs], all, [w["k"] for w in news], s["look"], on
            if answered and (mark != before or now - sent >= PACE.get(s["look"], 50)):
                say = [{**w, "e": self._words(s["lang"], w["e"])} for w in news]
                sent, before = time.time(), mark
                line.send({"do": "board", "run": self.run, **({"jobs": jobs, "all": all, "say": say} if on else {"off": True})})
            elif leave and answered:
                break
            turn.wait(TICK)
            turn.clear()
        return s["heard"] > 0

    def _words(self, lang, error):
        """`detail` may be a folder or an address of this computer, so it stays here."""
        if not error:
            return ""
        return _name(self.words(lang, {"key": error["key"], "values": {k: v for k, v in (error.get("values") or {}).items() if k != "detail"}}))

    def _jobs(self, whole, lang):
        """(the downloads as the phone shows them, what can be done with all). The running ones first, then the newest."""
        found = {k: [] for k in ("run", "wait", "pause", "error", "done")}
        with self.list.lock:
            for t in self.list.tasks:
                run = self.list.jobs.get(t["id"])
                if t["source"] or t.get("private"):     # a file from another device is no download
                    continue
                kind = "run" if run else {"waiting": "wait", "running": "wait", "paused": "pause", "error": "error"}.get(t["status"], "done")
                if kind == "done" and (not whole or len(found["done"]) >= DONE):
                    continue
                j = {"id": t["id"], "t": t["title"], "s": kind, "n": max(int(t["done"]), 0), "of": max(int(t["size"]), 0)}
                if run:
                    j.update(s={"pausing": "stop", "checking": "check", "reading": "read"}.get(run.stage(), "run"), v=int(sum(run.speed[:2])),
                             left=int(run.speed[2]) if run.speed[2] is not None else -1)
                if kind == "error":
                    j["e"] = t["error"]
                if run and self._live(t, run):  # a broadcast cannot go on after a pause
                    j["live"] = True
                elif kind == "wait" and (manager.later(t) or self.list.held(t)):
                    j["later"] = True
                found[kind].append(j)
        jobs = [j for k in found for j in found[k]]
        all = {"pause": sum(j["s"] in ("run", "read", "check") and "live" not in j or j["s"] == "wait" and "later" not in j for j in jobs),
               "go": len(found["pause"]) + len(found["error"]), "more": max(len(jobs) - MOST, 0)}
        jobs = jobs[:MOST]
        for j in jobs:
            j["t"] = _name(j["t"])
            if "e" in j:
                j["e"] = self._words(lang, j["e"])
        return jobs, all

    @staticmethod
    def _live(t, run):
        return bool(t["live"]) or hasattr(run.job, "finish")

    def _obey(self, a):
        """Pause or continue. What a pause would end for good is left alone."""
        for what in ("pause", "go"):
            ids = a.get(what)
            if ids is True and what == "go":
                self.go(None)
            elif ids:
                with self.list.lock:
                    mine = [t["id"] for t in self.list.tasks if (ids is True or isinstance(ids, list) and t["id"] in ids) and not (
                        (run := self.list.jobs.get(t["id"])) and self._live(t, run)) and (
                        t["status"] in ("waiting", "running") and (ids is not True or not manager.later(t) and not self.list.held(t))
                        if what == "pause" else t["status"] in ("paused", "error", "waiting"))]
                if mine:
                    (self.pause if what == "pause" else self.go)(mine)
