"""A file that a paired computer has already comes from there, over the local network, instead of from the internet.

For a download, such a computer is one more device: it answers a request for a part of the file from its own disk. So it works together
with the others, is replaced when it disappears, and a pause changes nothing. Its bytes are counted under the name "near:<id>", next to
"lan:<id>", under which the same computer may help over the internet with other files. Both are shown as one, see `shown`.

    ask     {"do": "have", "nonce", "want": [word, ...]}        a word is a keyed hash of what a file is known by
    answer  {"has": {word: id}, "later"}                        later: something has to be read first, ask again soon
    ask     {"do": "take", "id", "lo", "hi"}                    these bytes of that file
    answer  F F F ... E                                         encrypted; begins like the answer of a web server

Which file is the same: one with the same official checksum; without that, one from the same address with the same size, the same mark
(a strong ETag) and the same date. In that second case the site's own bytes at some random places are compared, with those of the holder
before anything is taken and with those on the disk at the end. If a check fails, everything that came from a holder is thrown away and
fetched from the site.

What is asked for can only be recognised by a computer that knows the file; the others see random numbers, new ones each time. The holder
answers paired computers only and never opens a path named by them: they get an id for each file, good for them alone. Neither asked for
nor offered is what came from a private window, or with cookies or a password."""
import bisect
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import stat
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from . import core, ftp, net, seal
from .net import UserError

PREFIX = "near:"
LEAST = 1024 * 1024             # smaller files are here before the answer is
MOST = 5000                     # files in one question
CONNECTIONS = 4                 # to one holder
AGAIN, SOON = 30, 5             # seconds until the same computer is asked once more
BLOCK = 128 * 1024              # bytes in one message; not more, so that something comes also when the user has set a low limit
SPOTS, SPOT = 8, 16 * 1024      # places that are compared, and their size
TOKENS = 20_000


def is_near(device):
    return device.startswith(PREFIX)


def plain(device):
    """The name under which this computer is shown."""
    return "lan:" + device[len(PREFIX):] if is_near(device) else device


def shown(by):
    """{device: number}, for the user: a computer is one device, whichever way its bytes came."""
    out = {}
    for d, n in by.items():
        out[plain(d)] = out.get(plain(d), 0) + n
    return out


def only(by):
    """What of it came from the disks of other computers."""
    return {plain(d): n for d, n in by.items() if is_near(d)}


class Spans:
    """Parts of a file, [first byte, end) each, in order and without overlaps."""

    def __init__(self, spans=()):
        self.all = []
        for lo, hi in spans:
            self.add(int(lo), int(hi))

    def __bool__(self):
        return bool(self.all)

    def listed(self):
        return [list(s) for s in self.all]

    def add(self, lo, hi):
        i = bisect.bisect_left(self.all, [lo])
        if i and self.all[i - 1][1] >= lo:
            i -= 1
            lo = self.all[i][0]
        j = i
        while j < len(self.all) and self.all[j][0] <= hi:
            hi = max(hi, self.all[j][1])
            j += 1
        self.all[i:j] = [[lo, hi]]

    def hits(self, lo, hi):
        """Is any of these bytes in it?"""
        i = bisect.bisect_left(self.all, [hi])
        return bool(i) and self.all[i - 1][1] > lo

    def holds(self, lo, hi):
        """Are all of them?"""
        i = bisect.bisect_left(self.all, [lo + 1])
        return bool(i) and self.all[i - 1][1] >= hi


# ---------------------------------------------------------------- what a file is known by

def names_of(f, digest=None):
    """The surest first. `digest`: a checksum the site publishes elsewhere."""
    found, sha256 = [], f.sha256 or digest
    if sha256:
        found.append(f"sha256 {sha256.lower()} {f.size}")
    if f.git_sha1:
        found.append(f"git {f.git_sha1.lower()} {f.size}")
    # A weak mark (W/"...") only promises something similar.
    if re.match(r"https?://", f.page_url, re.I) and re.fullmatch(r'"[^"]+"', f.etag or ""):
        address = json.dumps([f.page_url.partition("#")[0], f.etag, f.modified])
        found.append(f"site {hashlib.sha256(address.encode()).hexdigest()} {f.size}")
    return found


_open = {}                      # repository -> can everybody have it?


def _hub_open(url):
    """Would Hugging Face give this file also to somebody without the user's token?"""
    repo = url.partition("/resolve/")[0]
    if repo not in _open:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": core.UA, "Range": "bytes=0-0"})
            with core._opener.open(request, timeout=8) as r:
                _open[repo] = r.status in (200, 206)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (301, 302, 303, 307, 308, 401, 403, 404):
                _open[repo] = e.code < 400
        except (OSError, ValueError):
            pass
    return _open.get(repo, False)


def for_all(f):
    """Can everybody have this file? Nothing else is told to other computers, not even as a question."""
    v = f.visitor
    if f.private or v and (v.private or v.cookies or v.login) or ftp.is_ftp(f.page_url) or urllib.parse.urlsplit(f.page_url).username:
        return False
    return not (core.is_hf(f.page_url) and core.hf_token()) or _hub_open(f.page_url)


def marks(names, files, job):
    """{name: what it is known by} of a download that has just finished."""
    if job.nameless:
        return {}
    digests = {id(e.remote): e.digest for e in job.entries}
    return {n: known for n, f in zip(names, files) if (known := names_of(f, digests.get(id(f)))) and for_all(f)}


def _word(key, nonce, name):
    return hmac.new(key, b"near" + nonce + name.encode(), hashlib.sha256).hexdigest()[:32]


def _local(line):
    """Never through a VPN or the internet."""
    from . import moves
    return moves.near(line.sock)


# ---------------------------------------------------------------- the side that needs a file

def open_range(device, remote, lo, hi):
    """Like core.open_range."""
    from .wireless import Fetch
    try:
        helper, peer, id = remote.holders[device]
    except (AttributeError, KeyError):
        raise UserError("no_connection")
    return Fetch(helper.part(peer, {"do": "take", "id": id, "lo": lo, "hi": hi}))


class Finder:
    """For one download: asks the paired computers for its files, and lets those take part that have them."""

    def __init__(self, job):
        self.job = job
        self.holders = {}               # device -> its files, as entries of the download
        self.asked, self.asking = {}, set()     # peer -> (contact, when, checksums known then); who is being asked
        self.wait = {}                  # peer -> seconds until it is asked again
        self.other = set()              # (peer, entry): what it has is another file
        self.failures = {}
        self.samples = {}               # entry -> [(first byte, what the site has there), ...]

    def names(self):
        """The computers from which something is coming, for the user."""
        return [core.about(d)["name"] for d in list(self.holders) if d in self.job.phones and self.job.bytes.get(d)] if self.job.stage == "downloading" else []

    def covers(self, device):
        """Everything that this helper could fetch from the internet lies on its disk."""
        with self.job.lock:
            files = self.holders.get(PREFIX + device[4:], ()) if device.startswith("lan:") else ()
            return bool(files) and all(e in files for e, free in self.job.free.items() if free)

    def step(self, crew):
        """Called several times a second by the thread that looks after the devices. `crew`: device -> its threads."""
        job, now = self.job, time.time()
        if job.mode == "off" or job.nameless or not seal.possible():
            for device in list(self.holders):
                self._leave(device)
        else:
            known = sum(bool(e.digest) for e in job.entries)
            for h in list(core.helpers):
                for peer, c in (h.near() if hasattr(h, "part") else {}).items():
                    last, when, had = self.asked.get(peer, (None, 0, 0))
                    if peer not in self.asking and (c is not last or known != had or now - when > self.wait.get(peer, AGAIN)):
                        self.asked[peer] = c, now, known
                        self.asking.add(peer)
                        threading.Thread(target=self._ask, args=(h, peer), daemon=True).start()
        with job.lock:
            mine = []
            for device, files in self.holders.items():
                for e in job.free:
                    job.unfit.add((plain(device) if e in files else device, e))       # it need not fetch what it has
                if any(len(e.done) < e.count for e in files):
                    mine.append(device)
            job.phones = [p for p in job.phones if not is_near(p)] + mine
            gone = [p for p in job.procs.values() if is_near(p.device) and p.device not in mine]
        for p in gone:
            core._kill(p)
        for device in mine:
            crew[device] = [t for t in crew.get(device, ()) if t.is_alive()]
            while len(crew[device]) < CONNECTIONS and not job._finished_all() and not job.halt.is_set():
                crew[device].append(job._spawn(device))

    def _ask(self, helper, peer):
        device = PREFIX + peer
        try:
            nonce, wanted, key = secrets.token_bytes(16), {}, helper.keys[peer].key
            for e in self.job.entries:
                if e in self.job.free and len(e.done) < e.count and len(wanted) < MOST and e.remote.size >= LEAST and not e.far \
                        and e not in self.holders.get(device, ()) and (peer, e) not in self.other and for_all(e.remote):
                    wanted.update({_word(key, nonce, n): e for n in names_of(e.remote, e.digest)})
            if not wanted:
                return
            said = self._question(helper, peer, {"do": "have", "nonce": nonce.hex(), "want": list(wanted)})
            self.wait[peer] = SOON if said.get("later") else AGAIN
            for word, id in said["has"].items():
                e = wanted.get(word)
                if e and isinstance(id, str) and not self.job.halt.is_set() and e not in self.holders.get(device, ()):
                    self._join(e, device, helper, peer, id)
        except (UserError, OSError, ValueError, KeyError, TypeError, AttributeError):       # then everything goes on without it
            pass
        finally:
            self.asking.discard(peer)

    @staticmethod
    def _question(helper, peer, request):
        part = helper.part(peer, request)
        try:
            if part.over:
                raise OSError("away")
            part._start()
            if not _local(part.line):
                raise OSError("far")
            return part.line.hear()
        finally:
            part.stop()

    def _join(self, e, device, helper, peer, id):
        job = self.job
        e.remote.holders = {**getattr(e.remote, "holders", {}), device: (helper, peer, id)}
        if not (e.remote.sha256 or e.remote.git_sha1 or e.digest):
            if e not in self.samples:
                self.samples[e] = self._from_site(e, _spots([[0, e.remote.size]]))
            for lo, right in self.samples[e]:
                got = self._bytes(device, e.remote, lo, lo + len(right) - 1)
                if got != right:
                    if len(got) == len(right):
                        self.other.add((peer, e))
                    return
        info = helper.info("lan:" + peer)
        core._meet("lan:" + peer, info["name"], info["kind"], peer)
        core._meet(device, info["name"], info["kind"], peer)
        with job.lock:
            job.unfit.discard((device, e))
            self.failures.pop(device, None)
            self.holders.setdefault(device, set()).add(e)

    def _leave(self, device, entry=None):
        """It is not asked for this file any more, or for none."""
        with self.job.lock:
            files = self.holders.get(device, set())
            for e in [entry] if entry else list(files):
                files.discard(e)
                self.job.unfit.discard((plain(device), e))
                self.job.unfit.add((device, e))
            if not files:
                self.holders.pop(device, None)

    def failed(self, device, entry, why):
        """A connection has brought nothing. If the file is not there any more, or this happens again and again, the others take over
        at once; the computer is asked anew after a while."""
        if why.key == "no_connection" or why.key == "site_error":
            with self.job.lock:
                self.failures[device] = self.failures.get(device, 0) + 1
                if self.failures[device] < CONNECTIONS:
                    return
            entry = None
        self._leave(device, entry)
        self.wait[device[len(PREFIX):]] = SOON

    # ---- is it really the same file?

    def _bytes(self, device, remote, lo, hi):
        p = open_range(device, remote, lo, hi)
        try:
            return p.stdout.read(hi - lo + 1) if core._read_head(p.stdout)[0] == 206 else b""
        finally:
            core._end(p)

    def _from_site(self, e, spots):
        """What the site has at these places: [(first byte, bytes), ...]"""
        def read(spot):
            lo, hi = spot
            try:
                return lo, self.job._sample(e.remote, lo, hi)
            except UserError as why:
                if why.key in net.WAIT | net.LOST:
                    raise
            e.remote.link(e.remote.link())              # it may have expired
            return lo, self.job._sample(e.remote, lo, hi)
        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(read, spots))

    def agrees(self, e):
        """For a complete file without a checksum: does what came from holders look like what the site has? Raises UserError if it
        cannot be asked now. False also when the user stops it."""
        known = [s for s in self.samples.get(e, ()) if e.near.holds(s[0], s[0] + len(s[1]))]
        try:
            if len(known) < 3:
                known += self.job._patiently(lambda: self._from_site(e, _spots(e.near.listed(), 3)), e.remote.page_url)
        except UserError:
            if self.job.halt.is_set():
                return False
            raise
        with open(e.part, "rb") as f:
            for lo, right in known:
                f.seek(lo)
                if f.read(len(right)) != right:
                    return False
        return True

    def undo(self, e):
        """The file is not right: throw away everything that came from holders, and ask none again. False if nothing did."""
        job = self.job
        if not e.near:
            return False
        with job.lock:
            e.done = {n for n in e.done if not e.near.hits(e.bounds(n)[0], e.bounds(n)[1] + 1)}
            e.have, e.near, e.far = {}, Spans(), True
            e.by = {d: n for d, n in e.by.items() if not is_near(d)}
            e.by["pc"] = max(0, e.by.get("pc", 0) - max(0, sum(e.by.values()) - e.bytes_done()))
            for device in list(self.holders):
                self._leave(device, e)
            job.base = sum(x.bytes_done() for x in job.entries)
        e.save()
        return True


def _spots(spans, count=SPOTS):
    """[(first byte, last byte), ...]: random places in these parts of a file; if there are many, also its beginning and its end."""
    size, found = sum(hi - lo for lo, hi in spans), []
    for i in range(count):
        at = 0 if count == SPOTS and i == 0 else size - 1 if count == SPOTS and i == 1 else random.randrange(size)
        for lo, hi in spans:
            if at < hi - lo:
                first = max(lo, min(lo + at, hi - SPOT))
                found.append((first, min(first + SPOT, hi) - 1))
                break
            at -= hi - lo
    return sorted(set(found))


# ---------------------------------------------------------------- the side that has it

def _look(path):
    """(size, when it was changed last) of a file, or None."""
    from . import after
    try:
        s = os.stat(after._long(path))
        return (s.st_size, s.st_mtime_ns) if stat.S_ISREG(s.st_mode) else None
    except (OSError, ValueError):
        return None


def _head(code, more=""):
    return f"HTTP/1.1 {code} -\r\n{more}\r\n".encode()


class Shelf:
    """The finished downloads that paired computers can have from here. Of every file it is remembered what it is known by, and how large
    it was and when it was changed last when it was complete. If that has changed, a file with an official checksum is read once more;
    another is not offered any longer."""

    def __init__(self, manager, path):
        self.m, self.path, self.on, self.peers = manager, path, lambda: False, None
        self.lock, self.items = threading.RLock(), {}       # task id -> {name: [what it is known by, size, when it was changed]}
        self.ids, self.given = OrderedDict(), {}            # id -> (peer, task id, name), and the other way round
        self.todo, self.wrong, self.reader = {}, set(), None        # files to read; what turned out to be something else
        try:
            with open(path, encoding="utf-8") as f:
                there = {t["id"] for t in manager.tasks}
                self.items = {str(i): dict(files) for i, files in json.load(f).items() if i in there}
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def serve(self, peers, on):
        """`on`: a function that says whether the user allows it."""
        self.on, self.peers = on, peers
        if seal.possible():
            peers.more = {"have": self._have, "take": self._take}

    def _save(self):
        with self.lock:
            try:
                with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(self.items, f, ensure_ascii=False)
                os.replace(self.path + ".tmp", self.path)
            except OSError:
                pass

    def note(self, t, marks):
        """A download has finished. `marks`: see above; only what was fetched now, if some of its files were there."""
        with self.lock:
            before = self.items.pop(t["id"], None) or {}
            if len(t["paths"]) == len(t["names"]):
                files = {}
                for name, path in zip(t["names"], t["paths"]):
                    fresh = name in ((t.get("redo") or {}).get("names") or t["names"])
                    if marks.get(name) and (now := _look(path)):
                        files[name] = [marks[name], *now]
                    elif not fresh and name in before:
                        files[name] = before[name]
                if files:
                    self.items[t["id"]] = files
            if before or t["id"] in self.items:
                self._save()

    def _known(self, t):
        """What is known about the files of a finished download: {name: [...]}. Not of one that did not match the user's checksum."""
        if t["status"] != "finished" or t.get("check") == "mismatch" or t["private"] or t["torrent"] or t["stream"] or len(t["paths"]) != len(t["names"]):
            return {}
        if t["id"] in self.items:
            return self.items[t["id"]]
        # From before 1.7: the list has the checksums, but whether the files are still the same has to be read.
        if t["signed"] or not t["link"] or len(t["version"] or ()) != len(t["names"]) or core.is_hf(t["link"]) and core.hf_token():
            return {}
        found = {n: re.match(r"([0-9a-f]{64}) (\d+) ", v) for n, v in zip(t["names"], t["version"])}
        return {n: [[f"sha256 {m[1]} {m[2]}"], int(m[2]), None] for n, m in found.items() if m}

    def _same(self, task, name, path, known):
        """Is the file still what it was? None: it has to be read first."""
        now = _look(path)
        if not now or now[0] != known[1]:
            return False
        if now[1] == known[2]:
            return True
        if known[0][0].startswith("site ") or (path, *now) in self.wrong:
            return False
        with self.lock:
            self.todo[task, name] = path, known
            if not self.reader or not self.reader.is_alive():
                self.reader = threading.Thread(target=self._read, daemon=True)
                self.reader.start()
        return None

    def _read(self):
        """One after the other, so that the disk is left to the user."""
        while True:
            with self.lock:
                if not self.todo:
                    self.reader = None
                    return
                (task, name), (path, known) = next(iter(self.todo.items()))
            now, good = _look(path), False
            try:
                how, sum, size = known[0][0].split()
                h = hashlib.sha256() if how == "sha256" else hashlib.sha1(b"blob %d\0" % int(size))
                with core.quietly(path, 5) as f:
                    while data := f.read(4 * 1024 * 1024):
                        if self.m.over.is_set():
                            return
                        h.update(data)
                good = h.hexdigest() == sum and now == _look(path)
            except (OSError, ValueError):
                pass
            with self.lock:
                self.todo.pop((task, name), None)
                if good:
                    self.items.setdefault(task, {})[name] = [known[0], *now]
                    self._save()
                elif now:
                    self.wrong.add((path, *now))

    # ---- what others ask

    def _have(self, line, peer, request):
        want, nonce, has, later = request.get("want"), request.get("nonce"), {}, False
        if self.on() and _local(line) and isinstance(want, list) and len(want) <= 3 * MOST and isinstance(nonce, str) and re.fullmatch(r"[0-9a-f]{32}", nonce):
            want, nonce, key = {w for w in want if isinstance(w, str)}, bytes.fromhex(nonce), self.peers.keys[peer].key
            with self.m.lock, self.lock:
                files = [(t["id"], n, p, known[n]) for t in self.m.tasks if (known := self._known(t)) for n, p in zip(t["names"], t["paths"]) if n in known]
            for task, name, path, known in files:
                words = [w for x in known[0] if (w := _word(key, nonce, x)) in want]
                if words and not any(w in has for w in words):
                    good = self._same(task, name, path, known)
                    later = later or good is None
                    if good:
                        has.update(dict.fromkeys(words, self._id(peer, task, name)))
        line.say({"has": has, "later": later})

    def _id(self, peer, task, name):
        with self.lock:
            who = peer, task, name
            if who not in self.given:
                self.given[who] = secrets.token_hex(16)
            self.ids[self.given[who]] = who
            self.ids.move_to_end(self.given[who])
            while len(self.ids) > TOKENS:
                self.given.pop(self.ids.popitem(last=False)[1], None)
            return self.given[who]

    def _file(self, peer, id):
        """(path, size) behind an id that was given to this computer, if it may have it and the file has not changed; else None."""
        with self.m.lock, self.lock:
            who, task, name = self.ids.get(id, ("", "", "")) if isinstance(id, str) else ("", "", "")
            t = self.m._task(task) if who == peer and self.on() else None
            known = self._known(t).get(name) if t else None
            path = t["paths"][t["names"].index(name)] if known else ""
        return (path, known[1]) if known and _look(path) == tuple(known[1:]) else None

    def _take(self, line, peer, request):
        """Read a part of a file and send it. On Windows nobody can write to the file meanwhile; elsewhere it is looked at after every
        block, before that is sent. It can be moved and deleted at any time."""
        lo, hi, id, p = request.get("lo"), request.get("hi"), request.get("id"), self.peers
        found = self._file(peer, id) if _local(line) else None
        if not found or type(lo) is not int or type(hi) is not int or not 0 <= lo <= hi < found[1]:
            return line.send(b"F", _head(410))
        with p.lock:
            free = sum(p.busy.values()) < 48
            if free:
                p.busy[peer] = p.busy.get(peer, 0) + 1
        if not free:
            return line.send(b"F", _head(503))
        try:
            core._keep_awake(True)
            line.sock.settimeout(60)                    # the other one may have a low limit
            try:
                f = core.quietly(found[0], 5)
            except OSError:                             # somebody is writing to it
                return line.send(b"F", _head(410))
            with f:
                first, looked, at = os.fstat(f.fileno()), time.time(), lo
                if first.st_size != found[1] or not self._file(peer, id):
                    return line.send(b"F", _head(410))
                f.seek(lo)
                line.send(b"F", _head(206, f"Content-Range: bytes {lo}-{hi}/{found[1]}\r\n"))
                while at <= hi:
                    data = f.read(min(BLOCK, hi - at + 1))
                    now = os.fstat(f.fileno())
                    if not data or (now.st_size, now.st_mtime_ns) != (first.st_size, first.st_mtime_ns) or p.closed or peer not in p.peers:
                        return
                    if time.time() - looked > 1:        # still allowed, on the list, and there?
                        looked = time.time()
                        if not self._file(peer, id):
                            return
                    line.send(b"F", data)
                    at += len(data)
                    with p.lock:
                        p.brought[peer] = p.brought.get(peer, 0) + len(data)
            line.send(b"E")
        finally:
            core._keep_awake(False)
            with p.lock:
                p.busy[peer] -= 1
