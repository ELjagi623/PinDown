"""Lets pip, uv and the library of Hugging Face download through all devices, by standing in for the place they download from.

These programs can be told to use another address as their source. This is one, on this computer and only for it:
http://127.0.0.1:48710/pypi.org/simple stands for https://pypi.org/simple. Lists of files are passed on from the real source, and the
addresses in them lead here again. A large file is fetched in parts, over several connections and by all devices, and handed over in
order as it comes, so the single connection the program has is enough. Nothing is kept: not on the disk, and in memory no more than ROOM.

What holds here:
- Only the sources in SITES, only the parts of them that belong to downloads, only for programs on this computer: no web page gets in.
- Every connection is encrypted from here to the source, also those that leave from another device: that one can neither read nor
  change anything. Checksums reach the program as the source states them. What is incomplete never looks as if it were complete.
- A request with a token goes from this computer to the source it is meant for. Other devices only ever fetch what needs none.
- Nothing is set in the other program or in the system. The user takes a command from the settings, for one command or one terminal."""
import re
import socket
import threading
import time
import urllib.parse
import zlib
from collections import deque

from . import core, gate, steam
from .wireless import _hang_up

PORTS = (*range(48710, 48720), 0)       # the first that is free. The command names it, so it should be the same tomorrow
FIRST = 2 << 20                 # bytes that are asked for at first, by this computer: a smaller file is complete with that
LEAST, LARGEST = 1 << 20, 8 << 20       # bytes in a part
TURN = 1.5                      # seconds that a part should take
CONNECTIONS = 8                 # for each device
ROOM = 128 << 20                # bytes that wait here at the most, all files together, until the programs take them
LATE = 2                        # seconds; what takes longer and holds up the rest is given to somebody faster
ANSWER = 15                     # seconds for the first word of a source
TRIES = 5                       # of this computer for one part, with a growing pause
PAGE = 64 << 20                 # bytes of the longest list
BODY = 8 << 20                  # bytes of the longest question

_HUB = r"/api/|/(?:(?:datasets|spaces)/)?[^/]+(?:/[^/]+)?/(?:resolve|raw)/"
# host -> (kind, the paths that belong to downloads)
SITES = {h: (kind, re.compile(paths)) for h, kind, paths in (
    ("pypi.org", "pip", "/simple/"), ("files.pythonhosted.org", "pip", "/packages/"),
    ("pypi.tuna.tsinghua.edu.cn", "pip", "/(?:simple|packages)/"), ("mirrors.aliyun.com", "pip", "/pypi/(?:simple|packages)/"),
    ("mirrors.ustc.edu.cn", "pip", "/pypi/(?:simple|packages)/"),
    ("download.pytorch.org", "pip", "/whl/"), ("download-r2.pytorch.org", "pip", "/whl/"),
    ("registry.npmjs.org", "npm", "/"), ("registry.npmmirror.com", "npm", "/"), ("cdn.npmmirror.com", "npm", "/packages/"),
    ("huggingface.co", "hub", _HUB), ("hf-mirror.com", "hub", _HUB))}
BEYOND = {"hub": (".huggingface.co", ".hf.co", ".hf-mirror.com")}       # where the sources keep their files, besides SITES
TOKEN = {"huggingface.co"}      # who may see the token that the program sends
# The only questions with a body: about some files of a repository, and whether packages have known faults.
ASKED = re.compile(r"/api/(?:models|datasets|spaces)/[^?]+/paths-info/|/-/npm/v1/security/(?:advisories/bulk|audits)")
# Of the first answer, when the file itself is somewhere else.
KEPT = ("X-Repo-Commit", "X-Linked-Size", "X-Linked-ETag", "X-Error-Code", "X-Error-Message")
# What the program must not get: it belongs to the connection or to the source, would let web pages read the answer, or would lead
# the library of Hugging Face past here, to its other way of downloading.
OUT = gate.HOP | {"content-length", "content-range", "set-cookie", "location", "alt-svc", "strict-transport-security", "content-security-policy", "link"}
MINE = gate.HOP | {"host", "content-length", "cookie", "accept-encoding", "range", "authorization"}


def place(path):
    """"/pypi.org/simple/x" as ("pypi.org", "/simple/x"), or None if that is not for us."""
    host, _, rest = path[1:].partition("/")
    rest, host = "/" + rest, host.lower()
    plain = urllib.parse.unquote(rest.partition("?")[0]).replace("\\", "/")
    return (host, rest) if path[:1] == "/" and host in SITES and SITES[host][1].match(rest) and ".." not in plain.split("/") else None


def beyond(host, kind):
    """May a source of this kind send us there?"""
    return host in SITES and SITES[host][0] == kind or host.endswith(BEYOND.get(kind, ()))


def lead_here(page, host, base):
    """The addresses in a list of files lead to us, the checksums behind them stay."""
    def turn(m):
        there = m[1].decode().lower(), m[2].decode("latin-1")
        return base + m[1].lower() + m[2] if there[0] in SITES and SITES[there[0]][1].match(there[1]) else m[0]
    page = re.sub(rb"""https://([\w.-]+)(/[^"'<>\s]*)""", turn, page)
    return re.sub(rb"""((?:href\s*=\s*|"url"\s*:\s*)["'])/(?!/)""", rb"\g<1>" + base + host.encode() + b"/", page)


class _Changed(Exception):
    """The source has another file there now."""


class _Part:
    def __init__(self, lo, size):
        self.lo, self.size, self.got, self.chunks = lo, size, 0, deque()        # in the file; what has come and was not handed over
        self.way = self.sock = None
        self.began = self.at = 0                    # when this device began with it, and how much was there then
        self.moved, self.tried = False, []


class _File:
    """One large file on its way to a program."""

    def __init__(self, source, ask, near, lo, end, total, tag):
        self.source, self.ask, self.near = source, ask, near
        self.next, self.end, self.total, self.tag = lo, end, total, tag     # the next byte nobody has yet; the one after the last
        self.news, self.parts, self.held = threading.Condition(), deque(), 0
        self.over = self.failed = False
        self.renewing = threading.Lock()

    def hand_over(self, conn, answer, way):
        """True if the program got everything. The first part comes with the answer that is there already."""
        first = self._add(answer.length)
        with self.source.lock:
            way.due += first.size - FIRST           # what it was thought to be
        threading.Thread(target=self._bring, args=(first, way, conn, answer), name="part", daemon=True).start()
        threading.Thread(target=self._share, name="file", daemon=True).start()
        try:
            while True:
                with self.news:
                    if not self.parts and self.next >= self.end:
                        return True
                    while not (self.parts and self.parts[0].chunks):
                        if self.failed or self.source.halt.is_set():
                            return False
                        self.news.wait(0.5)
                    part = self.parts[0]
                    data = part.chunks.popleft()
                self.source._say(self.near, data)
                with self.news:
                    self.held -= len(data)
                    if part.got == part.size and not part.chunks:
                        self.parts.popleft()
                    self.news.notify_all()
        finally:
            with self.news:
                self.over = True
                left = [p.sock for p in self.parts if p.sock]
                self.news.notify_all()
            for s in left:
                self.source._drop(s)

    def _add(self, size):
        part = _Part(self.next, size)
        self.next += size
        self.held += size
        self.parts.append(part)
        return part

    def _room(self):
        """How much more may be fetched before the program has taken what is there? At least two parts, so that nothing pauses."""
        return max(ROOM // max(len(self.source.files), 1), 2 * LEAST) - self.held

    # ---------------------------------------------------------------- who fetches what

    def _share(self):
        """Gives out the parts, one after the other, to whoever will be done first."""
        s = self.source
        while not self.over and not self.failed:
            left = self.end - self.next
            if not left or self._room() < LEAST:
                if not left and not any(p.got < p.size for p in list(self.parts)):
                    return
                self._hurry(not left)
                with self.news:
                    self.news.wait(0.2)
                continue
            way = s._choose(self.ask.there[0], self._not(), LEAST, 1e9, lambda: self.over or self.failed, 2 if core.limit.holding() else CONNECTIONS)
            if not way:
                continue
            size = int(max(min(way.rate * TURN / CONNECTIONS, LARGEST, self._room()), LEAST))
            size = left if left < size + LEAST // 2 else size
            with s.lock:
                way.due += size - LEAST
            with self.news:
                if self.over:
                    s._done(way, size)
                    return
                part = self._add(size)
            threading.Thread(target=self._bring, args=(part, way), name="part", daemon=True).start()

    def _not(self):
        """What needs the user's token is fetched by this computer alone."""
        with self.source.lock:
            return [w for w in self.source.ways.values() if w.device != "pc"] if self.ask.private else []

    def _hurry(self, last):
        """Nothing more to give out. Is somebody so slow that the rest has to wait for it, and another one could do it?"""
        s, now = self.source, time.monotonic()
        with self.news:
            open = [p for p in self.parts if p.got < p.size and p.sock and not p.moved and now - p.began > LATE]
            if not open or core.limit.holding() or not last and (self.parts[0] is not open[0] or self.parts[0].chunks):
                return
            need = lambda p: (p.size - p.got) * (now - p.began) / max(p.got - p.at, 1)
            p = max(open, key=need) if last else open[0]
        with s.lock:
            free = [w for w in s.ways.values() if w not in self._not() and w not in p.tried and w.free(self.ask.there[0], now) and w.busy < CONNECTIONS]
            could = min((1 + (p.size - p.got) * (w.busy + 1) / max(w.rate, 1e5) for w in free), default=1e9)
        if need(p) > max(LATE, 2.5 * could):
            p.moved = True
            s._drop(p.sock)

    # ---------------------------------------------------------------- one part

    def _bring(self, part, way, conn=None, answer=None):
        s, tries = self.source, 0
        while way:
            fine, there, size = False, self.ask.there, part.size
            try:
                if not conn:
                    part.sock = None
                    head = {**self.ask.plain(way.device == "pc"), "Host": there[0], "Range": f"bytes={part.lo + part.got}-{part.lo + part.size - 1}"}
                    conn, answer = s._request(way, *there[:2], "GET", there[2], head, gate.STALL)
                    self._check(answer, part)
                part.way, part.began, part.at, part.sock = way, time.monotonic(), part.got, conn.under
                since, came = time.monotonic(), 0
                while not self.over and (data := answer.read1(core.limit.room(262144))):
                    s._came(way, there[0], len(data))
                    came += len(data)
                    with self.news:
                        part.chunks.append(data)
                        part.got += len(data)
                        self.news.notify_all()
                    core.limit.take(len(data), s.halt)
                    if way.device != "pc" and (took := time.monotonic() - since) > gate.STALL and came < gate.SLOW * took and not core.limit.holding():
                        raise OSError("too slow")
                if part.got == part.size:
                    fine = not answer.will_close
                    return
                raise OSError("cut off")
            except _Changed:
                self.failed = True
            except (OSError, ValueError, gate.http.client.HTTPException) as e:
                if self.over or s.halt.is_set():
                    return
                if part.moved:                      # that one was only too slow
                    part.tried = [way]
                else:
                    s._fail(way, there[0], gate.SOON if part.got > part.at else gate.AWAY, not isinstance(e, gate._Refused))
                    if way.device == "pc":
                        tries += 1
                        if tries >= TRIES:
                            self.failed = True
                        elif isinstance(e, gate._Refused):
                            self._renew(there)
                    elif way not in part.tried:
                        part.tried.append(way)
            finally:
                part.moved, part.sock = False, None
                s._done(way, size)
                if conn:
                    s._keep(way, conn, fine)
                    conn = None
                with self.news:
                    self.news.notify_all()
            if self.failed:
                return
            if tries and way.device == "pc":
                s.halt.wait(min(0.25 * 2 ** tries, 4))
            stop = lambda: self.over or self.failed
            way = s._choose(there[0], part.tried + self._not(), size, 1, stop) or s._choose(there[0], self._not(), size, 1, stop)

    def _check(self, answer, part):
        """Is this really that part of that file?"""
        if answer.status != 206 or answer.headers.get("Content-Encoding", "identity") != "identity":
            raise gate._Refused(answer.status)
        if answer.headers.get("Content-Range") != f"bytes {part.lo + part.got}-{part.lo + part.size - 1}/{self.total}" \
                or self.tag and answer.headers.get("ETag", self.tag) != self.tag:
            raise _Changed

    def _renew(self, there):
        """The address of the file was only good for an hour, or is not any more for another reason."""
        with self.renewing:
            if self.ask.there == there and not self.over:
                try:
                    self.ask.again()
                except (OSError, ValueError, gate.http.client.HTTPException):
                    pass


class _Ask:
    """What a program wants, and where the real source has it."""

    def __init__(self, source, method, host, path, headers, body=None):
        self.source, self.method, self.body = source, method, body
        self.kind, self.asked = SITES[host][0], (host, source.ports.get(host, 443), path)
        self.there = self.asked                     # where it was in the end: (host, port, path)
        self.headers = {k: v for k, v in headers.items() if k.lower() not in MINE}
        self.token = headers.get("Authorization") if host in TOKEN else None
        self.private = False                        # the last one wanted the token too
        self.said = {}

    def plain(self, here=True):
        """What others are told: nothing that could be a secret."""
        return {"User-Agent": self.headers.get("User-Agent", core.UA), "Accept": "*/*", "Accept-Encoding": "identity",
                **({"Authorization": self.token} if self.private and here else {})}

    def go(self, way, span=None, coding="identity"):
        """(connection, answer) from this computer, wherever that leads. `span`: the line "Range"."""
        s, there, said = self.source, self.asked, {}
        for step in range(8):
            own = there[0] == self.asked[0]
            head = {**(self.headers if own else self.plain()), "Accept-Encoding": coding, "Host": there[0] if there[1] in (80, 443) else f"{there[0]}:{there[1]}"}
            head.pop("Authorization", None)
            if own and self.token:
                head["Authorization"] = self.token
            if span:
                head["Range"] = span
            conn, answer = s._request(way, *there[:2], self.method, there[2], head, ANSWER, self.body)
            next = answer.headers.get("Location") if answer.status in (301, 302, 303, 307, 308) else None
            if not next:
                break
            said = {**{k: v for k in KEPT if (v := answer.headers.get(k))}, **said}
            url = urllib.parse.urlsplit(urllib.parse.urljoin(f"https://{there[0]}{there[2]}", next))
            host = (url.hostname or "").lower()
            if url.scheme != "https" or url.port not in (None, 443) or not beyond(host, self.kind) or \
                    self.method == "HEAD" and host != there[0] and "X-Linked-Size" in said:
                break                               # the program may go there by itself, or knows enough already
            answer.read()
            s._keep(way, conn, not answer.will_close)
            there = host, s.ports.get(host, 443), (url.path or "/") + (f"?{url.query}" if url.query else "")
        self.there, self.said, self.private, self.when = there, said, bool(own and self.token), time.monotonic()
        return conn, answer

    def again(self):
        """Find out anew where the file is."""
        s = self.source
        way = s._mine(LEAST)
        try:
            conn, answer = self.go(way, "bytes=0-0")
            s._keep(way, conn, False)
        finally:
            s._done(way, LEAST)


class Source(gate.Gate):
    """The address that stands for others. The devices and their connections are looked after as for Steam, see gate.py."""

    def __init__(self, ways=lambda: {}, ports=PORTS):
        self.files = {}                             # what is on its way: key -> facts for the window
        self.ports = {}                             # for tests: host -> port, without encryption
        super().__init__(ways, ports)

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}/"

    def _mine(self, size):
        """This computer, which has this much more to do now."""
        with self.lock:
            way = self.ways["pc"]
            way.due += size
            way.busy += 1
        return way

    def _came(self, way, host, count):
        with self.lock:
            way.got += count
            self.total += count
            way.row = 0
            way.good.add(host)
        self.came = time.monotonic()

    def _refuse(self, near, status, words):
        """The library of Hugging Face shows the line X-Error-Message, others the text."""
        near.sendall((f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\nX-Error-Message: {words}\r\nContent-Length: {len(words)}\r\n"
                      f"Connection: close\r\n\r\n{words}").encode())
        return False

    def _pass_on(self, near, method, path, headers, inn=None):
        """Answer one request of a program. True if the connection can be used for another one."""
        # Web pages can reach this port as well, also under a name that they have led here. Both give themselves away.
        if (headers.get("Host") or "").lower() not in (f"127.0.0.1:{self.port}", f"localhost:{self.port}") or "Origin" in headers or "Sec-Fetch-Site" in headers \
                or (headers.get("Referer") or "").lower().startswith("http"):
            return self._refuse(near, "403 Forbidden", "PinDown: not available to web pages.")
        found = place(path)
        if not found or method not in ("GET", "HEAD") and not (method == "POST" and ASKED.match(found[1])):
            return self._refuse(near, "403 Forbidden", "PinDown: this address is only for downloads from the supported sources.")
        body = None
        if method == "POST":
            size = headers.get("Content-Length") or ""
            if not size.isdigit() or int(size) > BODY:
                return self._refuse(near, "411 Length Required", "PinDown: the length of the request is missing or too large.")
            body = inn.read(int(size))
        ask, way = _Ask(self, method, *found, headers, body), None
        self.came, conn, fine, key = time.monotonic(), None, False, object()
        try:
            try:
                way, conn, answer, lo, end, total = self._first(ask, headers.get("Range"))
            except (OSError, ValueError, gate.http.client.HTTPException):
                return self._refuse(near, "502 Bad Gateway", "PinDown: the source cannot be reached.")
            stay = "close" not in (headers.get("Connection") or "").lower()
            head = self._head(answer, ask)
            status, reason, length = answer.status, answer.reason, answer.length
            empty = method == "HEAD" or status in (204, 304)
            if ask.kind == "pip" and status == 200 and not empty and (page := self._page(answer, ask)) is not None:
                fine = not answer.will_close
                head.pop("content-encoding", None)
                self._begin(near, status, reason, {**head, "content-length": str(len(page))}, stay)
                self._say(near, page)
                return stay
            if 300 < status < 400 and status != 304:
                if method == "HEAD" and "x-linked-size" in head:        # the program is content with this and then asks for the file here
                    status, reason, head["content-length"] = 200, "OK", head["x-linked-size"]
                else:
                    head["location"], head["content-length"], empty = answer.headers["Location"], "0", True
            elif total is not None:
                length = end - lo
                head["content-length"], head["accept-ranges"] = str(length), "bytes"
                if headers.get("Range"):
                    head["content-range"] = f"bytes {lo}-{end - 1}/{total}"
                else:
                    status, reason = 200, "OK"
            else:
                head.update({k: v for k in ("content-length", "content-range") if (v := answer.headers.get(k)) is not None})
            pieces = "content-length" not in head and not empty
            if pieces:
                head["transfer-encoding"] = "chunked"
            self._begin(near, status, reason, head, stay)
            if empty:
                fine = (method == "HEAD" or status in (204, 304)) and not answer.will_close
                return stay
            with self.lock:
                self.files[key] = {"name": _name(found[1]), "program": _program(headers), "size": length or 0, "sent": 0, "began": time.monotonic(), "got": self.total}
            if total is not None:
                file, taken = _File(self, ask, _Counted(near, self.files[key]), lo, end, total, answer.headers.get("ETag")), (conn, answer, way)
                conn = way = None                   # they belong to the first part now
                return file.hand_over(*taken) and stay
            while data := answer.read1(core.limit.room(262144)):
                self._came(way, ask.there[0], len(data))
                core.limit.take(len(data), self.halt)
                self._say(near, b"%x\r\n%s\r\n" % (len(data), data) if pieces else data)
            if answer.length:
                return False                        # cut off: the program notices, and asks for the rest
            if pieces:
                self._say(near, b"0\r\n\r\n")
            fine = not answer.will_close
            return stay
        except gate._Gone:
            return False
        finally:
            with self.lock:
                self.files.pop(key, None)
            if way:
                self._done(way, FIRST)
                self._keep(way, conn, fine)

    def _first(self, ask, span):
        """(device, connection, answer, first byte, the one after the last, size of the file) - the last three are None if it is not
        a file that could be fetched in parts. A file is asked for in such a way that a small one is complete with this answer."""
        m, path = re.fullmatch(r"bytes=(\d+)-(\d*)", span or "bytes=0-"), ask.asked[2].partition("?")[0]
        lo, last = (int(m[1]), int(m[2]) if m[2] else None) if m else (0, None)
        page = {"pip": "/simple/" in path or not re.search(r"\.\w+$", path), "npm": not path.endswith(".tgz"), "hub": path.startswith("/api/")}[ask.kind]
        parts = m and ask.method == "GET" and not page and (last is None or last - lo >= FIRST)
        # Many small files at once are shared too. This computer asks where something has to be found out first.
        anyone, tries, unwelcome = parts and ask.kind != "hub" and not path.endswith(".metadata"), 0, None
        while True:
            way, conn = anyone and self._choose(ask.asked[0], (), FIRST) or self._mine(FIRST), None
            try:
                conn, answer = ask.go(way, f"bytes={lo}-{lo + FIRST - 1}" if parts else span, "gzip" if page else "identity")
                if not parts:
                    return way, conn, answer, None, None, None
                found = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", answer.headers.get("Content-Range") or "") if answer.status == 206 else None
                if found and int(found[1]) == lo and answer.length == int(found[2]) + 1 - lo and "Content-Encoding" not in answer.headers:
                    total = int(found[3])
                    end = total if last is None else min(last + 1, total)
                    if int(found[2]) + 1 == min(lo + FIRST, end):
                        if unwelcome:               # so it was not the file
                            self._fail(unwelcome, ask.asked[0], gate.AWAY, False)
                        return way, conn, answer, lo, end, total
                if way.device == "pc" and answer.status not in (206, 416):
                    return way, conn, answer, None, None, None
                if way.device != "pc":
                    unwelcome = way
                else:
                    parts = False                   # an empty file, or a source that counts in its own way
                again = None
            except (OSError, ValueError, gate.http.client.HTTPException) as e:
                again = e
            self._done(way, FIRST)
            if conn:
                self._keep(way, conn, False)
            anyone = False
            if again:
                self._fail(way, ask.asked[0], gate.AWAY)
                tries += way.device == "pc"
                if tries > 2 or tries and self.halt.wait(0.5 * tries):
                    raise again

    def _page(self, answer, ask):
        """A list of files with addresses that lead here, or None if it is something else."""
        kind, coding = (answer.headers.get("Content-Type") or "").lower(), (answer.headers.get("Content-Encoding") or "identity").lower()
        if not ("text/html" in kind or "pypi.simple" in kind) or coding not in ("gzip", "identity") or (answer.length or 0) > PAGE:
            return None
        data = answer.read(PAGE + 1)
        if answer.length or len(data) > PAGE:
            raise OSError("cut off, or too long")
        if coding == "gzip":
            open = zlib.decompressobj(31)
            data = open.decompress(data, 4 * PAGE)
            if not open.eof:
                raise OSError("cut off, or too long")
        return lead_here(data, ask.there[0], self.base.encode())

    def _head(self, answer, ask):
        """What the source says about its answer, by names in small letters: some sources write them so, others do not."""
        head = {}
        for k, v in answer.headers.items():
            k = k.lower()
            if k not in OUT and not k.startswith(("access-control-", "x-xet-", "cross-origin-")):
                head[k] = f"{head[k]}, {v}" if k in head else v
        head = {**{k.lower(): v for k, v in ask.said.items()}, **head, "cross-origin-resource-policy": "same-origin"}
        # The line "Link" leads to the next page of a list, or past here.
        links = [w for w in re.split(r",\s*(?=<)", answer.headers.get("Link") or "") if w and "xet" not in w.lower()]
        if links:
            here = lambda m: f"<{self.base}{m[1]}{m[2]}>" if place(f"/{m[1]}{m[2]}") else m[0]
            head["link"] = ", ".join(re.sub(r"<https://([\w.-]+)(/[^>]*)>", here, w) for w in links)
        return head

    def _begin(self, near, status, reason, head, stay):
        lines = [f"HTTP/1.1 {status} {reason}", *(f"{k.title()}: {v}" for k, v in head.items()), f"Connection: {'keep-alive' if stay else 'close'}", "", ""]
        self._say(near, "\r\n".join(lines).encode("latin-1"))


class _Counted:
    """The program's connection, with a count of what it took."""

    def __init__(self, near, facts):
        self.near, self.facts = near, facts

    def sendall(self, data):
        self.near.sendall(data)
        self.facts["sent"] += len(data)


def _name(path):
    return urllib.parse.unquote(path.partition("?")[0].rstrip("/").rsplit("/", 1)[-1])[:200]


def _program(headers):
    agent = (headers.get("User-Agent") or "").lower()
    return "pip" if agent.startswith("pip/") else "uv" if agent.startswith("uv/") else "Hugging Face" if "hf_hub" in agent or "huggingface" in agent else ""
