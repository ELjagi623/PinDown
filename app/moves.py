"""Files that go from one of the user's devices to another: this computer, paired computers (peers.py), paired Android phones
(wireless.py, Files.java), and an Android phone on the cable without the app, through adb.

Nothing here touches the internet. A file only travels over the cable or between two addresses of the same local network
(`near`), over a connection on which both have proven that they are paired, and encrypted (seal.py).

How one file travels; "from" is the side that has it, "to" the other one:
    from  {"do": "put", "id", "n", "of", "all", "title", "name", "size"}     file n of a set of `of` files with `all` bytes
    to    {"at", "sum"}         it has so much of it already, with this SHA-256;  or {"done"}, or {"no": why}
    from  {"from"}              it goes on there: at `at` if its own file begins with the same bytes, otherwise at 0
    from  F F F ...             the contents; meanwhile the other one says {"got"}, or {"no"} if it wants no more
    from  {"sum"}               SHA-256 of the whole file;  or {"stop"}: the user has changed their mind
    to    {"done", "name"}      it was complete and correct and is now under its real name
Both say {"busy"} while something takes long. The computer fetches files from a phone in the same way, after {"do": "give"}.

What arrives is written under a name of its own and gets its real name, one that is still free, when it was checked. Names
from the other side are made harmless, nothing is ever opened by itself, and Windows and macOS are told that the file came
from elsewhere, like a download."""
import ctypes
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import deque

from . import after, core, manager, seal, web

ROOM = 500 * 1024 * 1024        # bytes that must stay free on this computer
MOST = 20_000                   # files in one set
DAYS = 3                        # after so many days an unfinished file is given up, and what had arrived is deleted
AT_ONCE = 8                     # files that may come in at the same time
PATIENCE = 120                  # seconds during which a device that is away is called again and again
SAY, REPORT = 4, 0.5            # seconds between two words while something takes long, and between two reports
AGAIN = ("busy",)               # refusals that pass by themselves
LOCAL = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
SPOT = ipaddress.ip_network("192.168.137.0/24")         # the private network that this computer opens for a phone, see wireless.py
PHONE = "/sdcard/Download"
WHY = {"full": "send_full", "off": "send_off", "far": "send_far", "stopped": "send_declined", "damaged": "send_damaged",
       "rights": "send_rights", "write": "send_write"}


class No(Exception):
    """The other side, or this one, does not want the file. `why`: one of the words of the protocol, or a key of strings.json."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


class Stopped(Exception):
    """The user has cancelled it here."""


def near(sock):
    """Is the other end on the cable or in the same local network? Never through a VPN or the internet."""
    try:
        here, there = (ipaddress.ip_address(a()[0]) for a in (sock.getsockname, sock.getpeername))
    except (OSError, ValueError):
        return False
    if there.is_loopback or here.is_link_local and there.is_link_local or here in SPOT and there in SPOT:
        return True                                     # loopback: through adb over the cable
    net = next((n.network for n in web.networks() if n.address == str(here)), None)
    # Large networks, such as those of a university, consist of several parts, and some have public addresses.
    return net is not None and (there in net or any(there in n for n in LOCAL) or int(there) >> 16 == int(here) >> 16)


def clean(name, usual="file"):
    """A relative path that is harmless on this computer. Also without the invisible letters that turn "exe.txt" around."""
    name = re.sub(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]", "", str(name or ""))[:2000]
    parts = core.safe_path(name).split(os.sep) if name.strip(" ./\\") else [usual]
    return os.path.join(*parts[-10:])


def _number(v, most):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= most


def mark(path):
    """Tell the system that this file came from elsewhere. It then checks it before it is opened."""
    if core.WINDOWS:
        manager._mark_from_web(path)
    elif sys.platform == "darwin":
        value = f"0081;{int(time.time()):08x};PinDown;".encode()
        ctypes.CDLL("/usr/lib/libSystem.B.dylib").setxattr(os.fsencode(path), b"com.apple.quarantine", value, ctypes.c_size_t(len(value)), 0, 0)


def _settle(part, target):
    """Give a finished file its name. Never replaces anything: the name must still be free."""
    stem, ext = os.path.splitext(target)
    k, tries = 1, 0
    while True:
        name = target if k == 1 else f"{stem} ({k}){ext}"
        try:
            if core.WINDOWS:
                if os.path.lexists(after._long(name)):
                    raise FileExistsError
                os.rename(after._long(part), after._long(name))
            else:
                os.close(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY))   # elsewhere renaming would replace a file
                os.replace(part, name)
            return name
        except FileExistsError:
            k += 1
        except PermissionError:                         # a virus scanner still has it open
            tries += 1
            if tries > 20:
                raise
            time.sleep(0.25)


class _Talking:
    """Says {"busy"} again and again as long as the block runs."""

    def __init__(self, line):
        self.line, self.over = line, threading.Event()

    def __enter__(self):
        def run():
            while not self.over.wait(SAY):
                try:
                    self.line.say({"busy": True})
                except (OSError, ValueError):
                    return
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def __exit__(self, *a):
        self.over.set()
        self.thread.join()


def _answer(line):
    while (r := line.hear()).get("busy"):
        pass
    return r


def _digest(path, end, halt):
    """SHA-256 of the first `end` bytes, ready to go on."""
    h = hashlib.sha256()
    with open(after._long(path), "rb") as f:
        while end > 0 and (data := f.read(min(end, 1 << 20))):
            if halt.is_set():
                raise Stopped
            h.update(data)
            end -= len(data)
    if end:
        raise OSError("shorter than it was")
    return h


class _Pace:
    """How fast it goes, over the last seconds."""

    def __init__(self):
        self.seen = deque()

    def __call__(self, done):
        now = time.monotonic()
        self.seen.append((now, done))
        while self.seen[0][0] < now - 4 and len(self.seen) > 2:
            self.seen.popleft()
        (a, x), (b, y) = self.seen[0], self.seen[-1]
        return max(0, (y - x) / (b - a)) if b - a > 0.4 else 0


class Moves:
    """`ways`: "air" and "lan" -> what knows these devices. `where(name, size)`: the folder for a file that arrives.
    `came(paths, title, folder, size, name, count)`: a file or a folder from the device `name` is there; `count`: with it a set of
    so many is complete, otherwise 0. `ended(job)`: a file was sent, or could not be."""

    def __init__(self, ways, where, came=lambda *a: None, ended=lambda job: None, allowed=lambda: True, path=None):
        self.ways, self.where, self.came, self.ended, self.allowed = ways, where, came, ended, allowed
        self.path = path or os.path.join(core.HOME, "transfers.json")
        self.marks = {}                     # what the window was told last: id -> (bytes, since when)
        self.lock, self.over = threading.RLock(), threading.Event()
        self.jobs, self.got = [], {}            # what goes out, newest last; what comes in: "device id" -> record
        self.busy_with, self.live = set(), {}   # devices with a thread of their own; key of a file that comes in -> its line
        self.fetching, self.sour = set(), {}    # devices that are being asked; sets that were refused -> when to try again
        self.halts, self.paces = {}, {}         # job id -> event that ends it; id of what comes in -> how fast
        self.used = {}                          # device -> when somebody last needed it
        self._load()
        for prefix, way in ways.items():
            if prefix in ("air", "lan"):
                way.on_files = self.fetch if prefix == "air" else self.serve
        for d in {j["device"] for j in self.jobs if j["status"] == "waiting"}:
            self._start(d)

    # ---- remembered between starts

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            jobs, got = list(saved["out"]), dict(saved["in"])
        except (OSError, ValueError, KeyError, TypeError):
            return
        old = time.time() - DAYS * 86400
        for j in jobs:
            if j.get("added", 0) > old and j["status"] in ("waiting", "sending", "failed"):
                self.jobs.append({**j, "status": "failed" if j["status"] == "failed" else "waiting", "speed": 0})
        for key, r in got.items():
            if r.get("when", 0) > old:
                self.got[key] = {**r, "status": "", "speed": 0}
            else:
                for p in r.get("parts", {}).values():
                    core._remove(after._long(p))

    def _save(self):
        with self.lock:
            data = json.dumps({"out": [j for j in self.jobs if j["status"] != "sent"], "in": self.got}, ensure_ascii=False)
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path + ".new", "w", encoding="utf-8") as f:
                    f.write(data)
                os.replace(self.path + ".new", self.path)
            except OSError:
                pass

    # ---- what the window shows

    def state(self):
        """[{"id", "way": "out" or "in", "title", "count", "name", "status", "size", "done", "speed", "left", "error"}], newest first.
        "waiting": the device is away; "queued": others go first."""
        now = time.time()
        with self.lock:
            self.marks = {i: m for i, m in self.marks.items() if now - m[1] < 600}
            self.jobs = [j for j in self.jobs if j["status"] != "sent" or now - j.setdefault("seen", now) < 20]
            found = [("out", j["id"], j, j["device"]) for j in self.jobs]
            found += [("in", key, r, key.partition(" ")[0]) for key, r in self.got.items() if r["status"] == "coming" or r["status"] in ("waiting", "failed") and now - r["when"] < 600]
            shown, taken = [], {j["device"] for j in self.jobs if j["status"] == "sending"}
            for way, id, j, device in sorted(found, key=lambda f: -f[2]["added"]):
                was = self.marks.get(id)
                if not was or was[0] != j["done"]:
                    self.marks[id] = was = (j["done"], now)
                if now - was[1] > 4:                    # it stands still, so the last speed is not true any more
                    j["speed"] = 0
                left = (j["size"] - j["done"]) / j["speed"] if j["speed"] > 1e4 and j["status"] in ("sending", "coming") else None
                shown.append({"id": id, "way": way, "title": j["title"], "count": j["count"], "name": j["name"], "device": device,
                              "status": "queued" if j["status"] == "waiting" and device in taken else j["status"],
                              "size": j["size"], "done": min(j["done"], j["size"]), "speed": j["speed"], "left": left, "error": j.get("error")})
        return shown

    def busy(self):
        """Is something on its way right now? What waits for a device that is away does not count."""
        with self.lock:
            return bool(self.live) or any(j["status"] == "sending" for j in self.jobs)

    def missed(self):
        """Files that wait for a device that is not here."""
        with self.lock:
            return sum(j["status"] == "waiting" for j in self.jobs)

    # ---- sending

    def send(self, device, name, paths, title=None):
        """Put files on their way: a file, a folder, or several of them. What a download has brought as a folder comes with its
        `title` and as [(path, "folder/name")]. Raises UserError."""
        files = []
        for p in paths:
            p, inside = p if isinstance(p, (tuple, list)) else (p, None)
            p = os.path.abspath(p)
            if inside:
                files.append((p, inside.replace(os.sep, "/")))
            elif os.path.isdir(p):
                base = os.path.basename(p.rstrip("\\/")) or "Folder"
                for at, dirs, names in os.walk(p):
                    dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(at, d))]
                    files += [(os.path.join(at, n), "/".join((base, *os.path.relpath(os.path.join(at, n), p).split(os.sep))))
                              for n in sorted(names) if os.path.isfile(os.path.join(at, n)) and not os.path.islink(os.path.join(at, n))]
                    if len(files) > MOST:
                        raise core.UserError("send_many", n=MOST)
            else:
                files.append((p, os.path.basename(p)))
        items = []
        for p, inside in files[:MOST + 1]:
            try:
                s = os.stat(after._long(p))
            except OSError:
                raise core.UserError("file_gone")
            items.append({"path": p, "name": inside, "size": s.st_size, "time": s.st_mtime_ns, "sent": False})
        if not items:
            raise core.UserError("send_empty")
        if len(items) > MOST:
            raise core.UserError("send_many", n=MOST)
        count = 1 if title else len(paths)
        title = title or items[0]["name"].split("/")[0]
        job = {"id": secrets.token_hex(8), "device": device, "name": name, "title": title, "count": count,
               "files": items, "size": sum(i["size"] for i in items), "done": 0, "speed": 0, "status": "waiting", "added": time.time(), "error": None}
        with self.lock:
            self.jobs.append(job)
        self._save()
        self._start(device)
        return job["id"]

    def _job(self, id):
        return next((j for j in self.jobs if j["id"] == id), None)

    def cancel(self, id):
        """Stop it and take it off the list; what had arrived of an unfinished file is deleted on the other side too."""
        with self.lock:
            job = self._job(id)
            if job:
                self.jobs.remove(job)
                halt = self.halts.get(id)
                if halt:
                    halt.set()
            r = self.got.get(id)
            if r and not job:
                r.update(status="", refused=r["status"] != "failed")
                for key, (_, stop) in list(self.live.items()):
                    if key[0] == id:
                        stop.set()
                if not any(key[0] == id for key in self.live):
                    self._forget_parts(r)
        if job and job["device"].startswith("usb:") and not halt:       # otherwise its thread does that
            threading.Thread(target=core.adb, args=("-s", job["device"][4:], "shell", f"rm -f {PHONE}/.pindown-{id}-*.part"), daemon=True).start()
        self._save()

    def again(self, id):
        with self.lock:
            job = self._job(id)
            if job and job["status"] == "failed":
                if (job["error"] or {}).get("key") == "send_declined":  # this one is not wanted any more: a new one
                    job["id"] = secrets.token_hex(8)
                job.update(status="waiting", error=None, added=time.time())
                for i in job["files"]:          # the user wants the file as it is now
                    try:
                        s = os.stat(after._long(i["path"]))
                    except OSError:
                        continue
                    if not i["sent"] and (s.st_size, s.st_mtime_ns) != (i["size"], i["time"]):
                        i.update(size=s.st_size, time=s.st_mtime_ns)
                job["size"] = sum(i["size"] for i in job["files"])
                self._start(job["device"])

    def forget(self, device):
        """This device is no longer paired."""
        for j in [j for j in list(self.jobs) if j["device"] == device]:
            self.cancel(j["id"])
        for key in [k for k in list(self.got) if k.startswith(device + " ")]:
            self.cancel(key)

    def _start(self, device):
        self.used[device] = time.time()
        with self.lock:
            if device not in self.busy_with and not self.over.is_set():
                self.busy_with.add(device)
                threading.Thread(target=self._work, args=(device,), daemon=True).start()

    def _next(self, device):
        with self.lock:
            job = next((j for j in self.jobs if j["device"] == device and j["status"] == "waiting"), None)
            if not job:
                self.busy_with.discard(device)
            return job

    def _work(self, device):
        """Everything for one device, one after the other."""
        while not self.over.is_set() and (job := self._next(device)):
            halt = self.halts[job["id"]] = threading.Event()
            again = 0
            try:
                (self._by_cable if device.startswith("usb:") else self._by_line)(job, device, halt)
                job.update(status="sent", speed=0, done=job["size"])
            except Stopped:
                pass
            except No as e:
                if e.why in AGAIN:
                    again = 5
                    job["status"] = "waiting"
                else:
                    key = WHY.get(e.why, e.why)
                    job.update(status="failed", speed=0, error={"key": key, "values": {"name": job["name"]}})
            except core.UserError as e:
                job.update(status="failed", speed=0, error={"key": e.key, "values": e.values})
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):      # the device is away, or was cut off
                job.update(status="waiting", speed=0)
                again = 2 if time.time() - self.used[device] < PATIENCE else 12
                if time.time() - job["added"] > DAYS * 86400:
                    job.update(status="failed", error={"key": "send_away", "values": {"name": job["name"]}})
            finally:
                self.halts.pop(job["id"], None)
            self._save()
            if job["status"] in ("sent", "failed") and job in self.jobs:
                self.ended(dict(job))
            if again:
                self.over.wait(again)

    def _reach(self, device):
        """A connection to this device. Raises OSError if it is not here, No if it can't."""
        prefix, id = device.split(":", 1)
        way = self.ways.get(prefix)
        if not way or id not in way.names:
            raise No("send_unpaired")
        if not seal.possible():
            raise No("unavailable")
        if time.time() - self.used.get(device, 0) < PATIENCE:   # an absent device is not called for hours: that costs power
            way.want()
        line = way.line(id) if prefix == "air" or way.takes(id) is not False else None
        why = "send_old" if not line or prefix == "air" and not way.takes.get(id) else "" if near(line.sock) else "far"
        if why:
            if line:
                line.close()
            raise No(why)
        return line

    def _by_line(self, job, device, halt):
        line = self._reach(device)
        try:
            job["status"], pace = "sending", _Pace()
            base = sum(i["size"] for i in job["files"] if i["sent"])
            for n, i in enumerate(job["files"]):
                if i["sent"]:
                    continue
                offer = {"do": "put", "id": job["id"], "n": n, "of": len(job["files"]), "all": job["size"], "title": job["title"][:200],
                         "name": i["name"], "size": i["size"]}

                def told(got):
                    job["done"] = base + got
                    job["speed"] = pace(job["done"])
                for left in (2, 1, 0):
                    try:
                        self._give(line, i, offer, halt, told)
                        break
                    except No as e:
                        if e.why != "damaged" or not left:
                            raise
                i["sent"] = True
                base += i["size"]
                told(0)
                self.used[device] = time.time()
        finally:
            line.close()

    def _give(self, line, item, offer, halt, told):
        """Send one file."""
        path, size = item["path"], item["size"]
        with self._read(item) as f:
            line.say(offer)
            r = _answer(line)
            if r.get("no"):
                raise No(str(r["no"]))
            if r.get("done"):                           # the last word was lost on the way
                return
            at = r.get("at")
            if not _number(at, size):
                raise OSError("bad answer")
            with _Talking(line):
                h = _digest(path, at, halt)
            if h.hexdigest() != r.get("sum"):
                at, h = 0, hashlib.sha256()
            line.say({"from": at})
            told(at)
            end, news = [], threading.Event()

            def listen():
                try:
                    while not (r := _answer(line)).get("done") and not r.get("no"):
                        if _number(r.get("got"), size):
                            told(r["got"])
                    end.append(r)
                except (OSError, ValueError, KeyError, TypeError) as e:
                    end.append(e)
                news.set()
            ear = threading.Thread(target=listen, daemon=True)
            ear.start()
            try:
                f.seek(at)
                while at < size and not news.is_set():
                    if halt.is_set() or self.over.is_set():
                        break
                    try:
                        data = f.read(min(seal.BLOCK, size - at))
                    except OSError:
                        line.say({"stop": True})
                        raise core.UserError("send_unreadable")
                    if not data:
                        break
                    h.update(data)
                    line.pour(data)
                    at += len(data)
                if halt.is_set():
                    line.say({"stop": True})
                    raise Stopped
                if self.over.is_set():
                    raise OSError("closing")
                if not news.is_set():
                    try:
                        self._same(item)
                        if at < size:
                            raise core.UserError("send_changed")
                    except core.UserError:
                        line.say({"stop": True})
                        raise
                    line.say({"sum": h.hexdigest()})
            except OSError:
                news.wait(1)                            # it may have said why before it hung up
                if not end or isinstance(end[0], Exception):
                    raise
            while not news.wait(0.2):
                if halt.is_set():
                    raise Stopped
        if isinstance(end[0], Exception):
            raise OSError("cut off")
        if end[0].get("no"):
            raise No(str(end[0]["no"]))
        told(size)

    @staticmethod
    def _same(item):
        """The path of the file, if it is still the one the user has chosen."""
        path = after._long(item["path"])
        try:
            s = os.stat(path)
        except OSError:
            raise core.UserError("file_gone")
        if (s.st_size, s.st_mtime_ns) != (item["size"], item["time"]):
            raise core.UserError("send_changed")
        return path

    def _read(self, item):
        try:
            return open(self._same(item), "rb", buffering=0)
        except OSError:                                 # another program has locked it
            raise core.UserError("send_unreadable")

    # ---- receiving

    def serve(self, line, device):
        """Another computer sends files. Returns when it has hung up."""
        try:
            while self._try(line, device, line.hear()) in ("", "damaged"):       # a damaged one comes again
                pass
            self._drain(line)
        finally:
            self._rest(device)

    def _try(self, line, device, offer):
        """Receive one file. Returns why not, or ""."""
        try:
            self._take(line, device, offer)
        except No as e:
            return e.why
        except Stopped:
            pass
        return ""

    @staticmethod
    def _drain(line):
        """Hanging up while more is coming could wipe out the word that says why. So hear the other one out for a moment."""
        end = time.time() + 3
        try:
            line.sock.settimeout(1)
            while time.time() < end and line.sock.recv(1 << 18):
                pass
        except OSError:
            pass

    def _rest(self, device):
        """The line is gone: what is not complete waits."""
        with self.lock:
            for id, r in self.got.items():
                if id.startswith(device + " ") and r["status"] == "coming" and not any(k[0] == id for k in self.live):
                    r.update(status="waiting", speed=0, when=time.time())

    def fetch(self, device):
        """A phone has files for this computer (it said so)."""
        with self.lock:
            if device in self.fetching or self.over.is_set() or time.time() < self.sour.get(device, 0):
                return
            self.fetching.add(device)
        threading.Thread(target=self._fetch, args=(device,), daemon=True).start()

    def _fetch(self, device):
        line, wait = None, 0
        try:
            line = self._reach(device)
            line.say({"do": "files"})
            for s in list(line.hear().get("files") or ())[:200]:
                for n in list(s["n"])[:MOST]:
                    for _ in range(3):
                        line.say({"do": "give", "id": s["id"], "n": n})
                        offer = line.hear()
                        if offer.get("no"):
                            break
                        if (offer.get("id"), offer.get("n")) != (s["id"], n):
                            raise OSError("something else")
                        why = self._try(line, device, offer)
                        if why != "damaged":
                            break
                    if not offer.get("no") and why:
                        raise No(why)
        except No as e:
            if line:
                self._drain(line)
            wait = 30 if e.why in ("full", "write", "far", "off") else 3
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            wait = 2
        finally:
            if line:
                line.close()
            self._rest(device)
            with self.lock:
                self.sour[device] = time.time() + wait
                self.fetching.discard(device)

    def _name_of(self, device):
        """What this computer calls the device, not what a message says. None: it is not paired any more."""
        prefix, id = device.split(":", 1)
        return self.ways[prefix].names.get(id) if prefix in self.ways else None

    def _take(self, line, device, q):
        """Receive one file. Raises No after it has told the other side why not, OSError if the line is gone."""
        def no(why):
            line.say({"no": why})
            raise No(why)
        good = q.get("do") == "put" and isinstance(q.get("id"), str) and re.fullmatch(r"[0-9a-f]{16}", q["id"]) and _number(q.get("of"), MOST) \
            and _number(q.get("n"), q["of"] - 1) and _number(q.get("size"), 1 << 50) and _number(q.get("all"), 1 << 50) and q["size"] <= q["all"] \
            and isinstance(q.get("name"), str)
        if not good:
            raise OSError("bad offer")
        name, id, n = self._name_of(device), f"{device} {q['id']}", str(q["n"])
        if not self.allowed():
            no("off")
        if not name or not near(line.sock):
            no("far")
        halt, key = threading.Event(), (id, n)
        with self.lock:
            old = self.live.get(key)
        if old:                                         # the sender has lost this line and calls again
            old[0].close()
            end = time.time() + 8
            while key in self.live and time.time() < end:
                time.sleep(0.05)
        with self.lock:
            if key in self.live or len(self.live) >= AT_ONCE:
                no("busy")
            self.live[key] = line, halt
            r = self.got.setdefault(id, {"added": time.time(), "sizes": {}, "done": 0, "speed": 0, "parts": {}, "files": {}, "tops": {}, "base": ""})
            pace = self.paces.setdefault(id, _Pace())
            one = q["of"] == 1 or "/" in q["name"]
            if r.get("refused"):
                del self.live[key]
                no("stopped")
            r.update(name=name, title=clean(q.get("title")).split(os.sep)[-1], count=1 if one else q["of"], size=q["all"], status="coming", when=time.time(), error=None)
        try:
            core._keep_awake(True)
            self._receive(line, q, r, n, halt, no, device, pace)
        except No as e:
            if e.why == "full":
                r.update(status="failed", error={"key": "disk_full_now", "values": {}})
            elif e.why != "damaged":
                r["status"] = ""
            raise
        except Stopped:
            r["status"] = ""
            raise
        except OSError as e:
            r["status"] = "" if halt.is_set() else "waiting"
            if getattr(e, "disk", False):
                full = e.errno == 28 or getattr(e, "winerror", 0) in (39, 112)
                r.update(status="failed", error={"key": "disk_full_now", "values": {}} if full else {"key": "file_error", "values": {"detail": ""}})
                no("full" if full else "write")
            raise
        finally:
            core._keep_awake(False)
            with self.lock:
                self.live.pop(key, None)
                r["when"] = time.time()
                if halt.is_set():
                    self._forget_parts(r)
                if len(r["files"]) == q["of"]:
                    r.update(status="", speed=0)
                    self.paces.pop(id, None)
                    self.got = {k: v for k, v in self.got.items() if len(self.got) < 300 or v["status"] or v["parts"] or v is r}
            self._save()

    @staticmethod
    def _forget_parts(r):
        for p in list(r["parts"].values()):
            try:
                core._remove(after._long(p))
            except OSError:
                pass
        r["parts"] = {}

    def _receive(self, line, q, r, n, halt, no, device, pace):
        size, wanted, name = q["size"], clean(q["name"]), r["name"]
        if n in r["files"]:                             # it is here already; only the last word was lost
            line.say({"done": True, "name": r["files"][n]})
            return

        def disk(f, *a, **k):
            try:
                return f(*a, **k)
            except OSError as e:
                e.disk = True
                raise
        r["base"] = r["base"] or self.where(q["title"] if os.sep in wanted else wanted, size, os.sep in wanted)
        base = r["base"]
        disk(os.makedirs, after._long(base), exist_ok=True)
        part = r["parts"].get(n)
        have = os.path.getsize(after._long(part)) if part and os.path.isfile(after._long(part)) else 0
        if have > size:
            have = 0
        if disk(shutil.disk_usage, base).free < size - have + ROOM:
            no("full")
        if not part or not os.path.isfile(after._long(part)):
            stem = os.path.splitext(os.path.basename(wanted))[0][:60].rstrip(". ")
            part = os.path.join(base, f"{stem}.{q['id'][:8]}-{n}.part")
            disk(open, after._long(part), "xb" if not os.path.lexists(after._long(part)) else "wb").close()
            mark(part)                                  # at once, so that it never lies here without
            r["parts"][n] = part
            self._save()
        others = r["done"] - r["sizes"].get(n, 0)       # what the other files of the set have brought

        def told(got):
            r["sizes"][n], r["done"] = got, others + got
            r["speed"] = pace(r["done"])
        with _Talking(line):
            h = _digest(part, have, halt)
        line.say({"at": have, "sum": h.hexdigest()})
        at = _answer(line)
        if at.get("stop"):
            self._forget_parts(r)
            raise Stopped
        at = at.get("from")
        if at not in (0, have) or isinstance(at, bool):
            raise OSError("bad answer")
        if at != have:
            h = hashlib.sha256()
        said = 0.0
        with disk(open, after._long(part), "r+b", buffering=0) as f:
            f.truncate(at)
            f.seek(at)
            told(at)
            while True:
                kind, what = line.read()
                if kind == b"F":
                    at += len(what)
                    if at > size:
                        break                           # more than it said
                    h.update(what)
                    disk(f.write, what)
                    if time.monotonic() - said > REPORT:
                        said = time.monotonic()
                        told(at)
                        line.say({"got": at})
                        if halt.is_set() or self._name_of(device) is None:
                            halt.set()
                            no("stopped")
                        if self.over.is_set():
                            raise OSError("closing")
                elif kind != b"J" or what.get("stop"):
                    break
                elif not what.get("busy"):
                    break
            if halt.is_set():
                no("stopped")
            whole = kind == b"J" and at == size and what.get("sum") == h.hexdigest()
            if whole:
                with _Talking(line):
                    disk(os.fsync, f.fileno())
        if not whole:
            self._forget_part(r, n)
            told(0)
            if kind == b"J" and what.get("stop"):
                r["status"] = ""
                raise Stopped
            no("damaged")
        with _Talking(line):
            target = os.path.join(base, wanted)
            if os.sep in wanted:                        # a folder of its own for this set, never one that exists
                top, rest = wanted.split(os.sep, 1)
                with self.lock:
                    if top not in r["tops"]:
                        r["tops"][top] = after._free(os.path.join(base, top))
                        disk(os.mkdir, after._long(r["tops"][top]))
                target = os.path.join(r["tops"][top], rest)
                disk(os.makedirs, after._long(os.path.dirname(target)), exist_ok=True)
            target = disk(_settle, part, target)
        with self.lock:
            r["parts"].pop(n, None)
            r["files"][n] = os.path.relpath(target, base)
        told(size)
        self._save()
        last = len(r["files"]) == q["of"]
        if os.sep not in wanted:
            self.came([target], os.path.basename(target), base, size, name, r["count"] if last and not r["tops"] else 0)
        if last:
            for top in r["tops"].values():
                inside = {k: p for k, p in r["files"].items() if p.startswith(os.path.basename(top) + os.sep)}
                self.came([os.path.join(base, p) for p in inside.values()], os.path.basename(top), top, sum(r["sizes"][k] for k in inside), name, 1)
        line.say({"done": True, "name": r["files"][n].replace(os.sep, "/")})

    @staticmethod
    def _forget_part(r, n):
        p = r["parts"].pop(n, None)
        if p:
            core._remove(after._long(p))

    # ---- a phone on the cable without the app

    def _by_cable(self, job, device, halt):
        """Through adb. The user has allowed this computer to do that on the phone itself."""
        serial = device[4:]

        def ask(command, seconds=30):
            r = subprocess.run([core.adb_path() or "adb", "-s", serial, "shell", command + "; echo \"[$?]\""], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=seconds, stdin=subprocess.DEVNULL, creationflags=core.NO_WINDOW)
            out, mark_, code = r.stdout.rstrip().rpartition("[")
            if not mark_:
                raise OSError("no phone")
            return out.strip(), code == "0]"
        q, pace = shlex.quote, _Pace()
        out, good = ask(f"mkdir -p {PHONE} && df -k {PHONE} | tail -n 1")
        job["status"] = "sending"
        base = sum(i["size"] for i in job["files"] if i["sent"])
        if good and len(f := out.split()) > 3 and f[3].isdigit() and int(f[3]) * 1024 < job["size"] - base + ROOM:
            raise No("full")
        for n, i in enumerate(job["files"]):
            if i["sent"]:
                continue
            path, size = i["path"], i["size"]
            part = f"{PHONE}/.pindown-{job['id']}-{n}.part"

            def stop():
                if halt.is_set():
                    ask(f"rm -f {part}")
                    raise Stopped
                if self.over.is_set():
                    raise OSError("closing")

            def told(got):
                job["done"] = base + got
                job["speed"] = pace(job["done"])

            def there():
                out, good = ask(f"stat -c %s {part}")
                return int(out) if good and out.isdigit() else 0
            at, h = there(), hashlib.sha256()
            if 0 < at <= size and ask(f"sha256sum {part}", 900)[0][:64] == (h := _digest(path, at, halt)).hexdigest():
                pass
            elif at:
                at, h = 0, hashlib.sha256()
                ask(f"rm -f {part}")
            told(at)
            with self._read(i) as f:
                f.seek(at)
                p = subprocess.Popen([core.adb_path() or "adb", "-s", serial, "exec-in", f"cat >> {part}"], stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=core.NO_WINDOW)
                try:
                    while at < size and (data := f.read(min(seal.BLOCK, size - at))):
                        h.update(data)
                        p.stdin.write(data)
                        at += len(data)
                        told(at)
                        if halt.is_set() or self.over.is_set():
                            break
                    p.stdin.close()
                    p.wait(120)
                finally:
                    core._kill(p)
            stop()
            self._same(i)
            end = time.time() + 20                      # adb may return before the phone has written everything
            while (now := there()) < size:
                if time.time() > end:
                    raise OSError("cut off") if now else No("write")
                time.sleep(0.3)
            if ask(f"sha256sum {part}", 900)[0][:64] != h.hexdigest():
                ask(f"rm -f {part}")
                raise No("damaged")
            inside = [re.sub(r'[<>:"|?*\\\x00-\x1f]', "_", s).strip() or "_" for s in i["name"].split("/")]
            if len(inside) > 1:
                tops = job.setdefault("tops", {})
                for k in range(1, 1000):                # a folder of its own for this set
                    top = tops.get(inside[0]) or f"{PHONE}/{inside[0]}" + (f" ({k})" if k > 1 else "")
                    if inside[0] in tops or ask(f"[ ! -e {q(top)} ] && mkdir {q(top)}")[1]:       # Android's mkdir alone finds an old one good enough
                        break
                tops[inside[0]] = top
                ask(f"mkdir -p {q('/'.join([top, *inside[1:-1]]))}")
                target = "/".join([top, *inside[1:]])
            else:
                target = f"{PHONE}/{inside[0]}"
            stem, ext = os.path.splitext(target)
            for k in range(1, 1000):
                name = target if k == 1 else f"{stem} ({k}){ext}"
                # -n: never replace anything
                if ask(f"[ ! -e {q(name)} ] && mv -n {part} {q(name)} && [ ! -e {part} ]")[1]:
                    break
                if not ask(f"[ -e {q(name)} ]")[1]:
                    raise No("write")
            else:
                raise No("write")
            shown = top if len(inside) > 1 else name
            if shown not in job.setdefault("shown", []):
                job["shown"].append(shown)
            i["sent"] = True
            base += size
            told(0)
        for some in range(0, len(job.get("shown", ())), 20):        # so that other apps know them, with their size
            ask("; ".join("am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d "
                          + q("file://" + urllib.parse.quote(p.replace("/sdcard/", "/storage/emulated/0/", 1))) for p in job["shown"][some:some + 20]), 120)
        ask(f"cmd notification post -t {q(self.words(job))} pindown-file {q(job['title'] + (' ...' if job['count'] > 1 else ''))}")

    words = staticmethod(lambda job: "PinDown")         # what the phone shows above the name of the file

    def close(self):
        """Stop at once. What is unfinished goes on at the next start."""
        self.over.set()
        with self.lock:
            lines = [line for line, _ in self.live.values()]
        for line in lines:
            line.close()
        end = time.time() + 4
        while (self.live or any(j["status"] == "sending" for j in self.jobs)) and time.time() < end:
            time.sleep(0.05)
        self._save()
