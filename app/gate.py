"""Steam downloads through all devices.

Steam can fetch its games from a "local content cache" instead of from its servers: pieces of about 1 MB, each asked for by
itself, over plain HTTP, with the real server in the line "Host". The gate is such a cache, on this computer and only for it. It
keeps nothing. It passes every piece on from the server, by way of the device that will be done first: this computer, a phone on
the cable or a paired computer. If a device leaves in the middle, another one brings the rest. How Steam is told about the gate:
see steam.py.

Nothing but pieces of games goes this way, and only from the servers that Steam has them on. Logins, the shop and everything
else never come here."""
import http.client
import random
import socket
import ssl
import threading
import time
import urllib.parse

from . import core, net
from .adapters import addresses
from .wireless import _hang_up

# Its own servers, and those of its partners in China.
STEAM = ("steamcontent.com", "steampipe.akamaized.net", "steampipe-kr.akamaized.net", "steampipe-partner.akamaized.net",
         "dl.steam.clngaa.com", "st.dl.eccdnx.com", "st.dl.bscstorage.net", "xz.pphimalayanrt.com")
HOP = {"connection", "proxy-connection", "keep-alive", "te", "trailer", "transfer-encoding", "upgrade", "proxy-authorization"}
PAGE = ("Origin", "Referer", "Sec-Fetch-Site", "Sec-Fetch-Mode")        # what only browsers send
STALL = 8                       # seconds without a byte after which another device brings the rest of a piece
MUTE = 4                        # seconds for which this computer waits for an answer before it asks once more: Steam waits little longer
SLOW = 30e3                     # and the same for one connection of another device that is slower than this many bytes per second
AWAY = 120                      # seconds for which a device is not asked again for a server it could not reach
SOON = 10                       # the same if it has brought something from there before: a cable that was moved, for example
FAILS, REST = 3, 60             # after so many failures in a row a device is left alone for this many seconds
FRESH = 45                      # seconds after which a connection that waits is not used any more
GUESS = 1e6                     # bytes per second, as long as nothing is known
AHEAD = 2                       # seconds of work that a device is given in advance; more pieces wait for whoever is free first
PATIENCE = 4                    # but not longer than this: Steam gives up a cache that says nothing
PIECE = 1 << 20


def known(host, port):
    """Does Steam have its games there?"""
    host = host.lower().rstrip(".")
    return port in (80, 443) and any(host == n or host.endswith("." + n) for n in STEAM)


def split(address, port):
    """"host:port" or "[host]:port" as (host, port)."""
    p = urllib.parse.urlsplit("//" + address)
    return p.hostname or "", p.port or port


def direct(host, port):
    """From this computer, the way its other programs go: through the proxy that is set, if any."""
    via = net.proxy(f"{'http' if port == 80 else 'https'}://{f'[{host}]' if ':' in host else host}:{port}")
    if not via:
        return socket.create_connection((host, port), 8)
    if not via.startswith("http:"):
        return net.socks(via, (host, port), 10)
    p, word = urllib.parse.urlsplit(via), net.login(via)
    s = socket.create_connection((p.hostname, p.port), 8)
    try:
        there = f"{f'[{host}]' if ':' in host else host}:{port}"
        s.sendall(f"CONNECT {there} HTTP/1.1\r\nHost: {there}\r\n{f'Proxy-Authorization: {word}' + chr(13) + chr(10) if word else ''}\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            more = s.recv(1)                    # what follows belongs to the program
            if not more or len(head) > 65536:
                raise OSError("the proxy hung up")
            head += more
        if head.split(None, 2)[1:2] != [b"200"]:
            raise OSError("the proxy refuses")
        return s
    except BaseException:
        s.close()
        raise


class Way:
    """One device, and what is known about it."""

    def __init__(self, device, road):
        self.device, self.road = device, road
        self.got = self.due = self.busy = 0         # bytes that came, bytes that were asked for, pieces
        self.rate, self.mark = 0.0, (time.monotonic(), 0)
        self.bad, self.idle = {}, {}                # host -> not before; (host, secure) -> [(connection, since when it waits)]
        self.row, self.rest = 0, 0.0                # failures since something came; not before
        self.good = set()                           # servers from which it has brought something

    def measure(self, now):
        when, got = self.mark
        if now - when >= 1:
            rate, self.mark = (self.got - got) / (now - when), (now, self.got)
            # What it has shown it can do, forgotten slowly: a device that is asked for little is not slow.
            self.rate = max(rate, self.rate * 0.97 ** (now - when) if self.busy else self.rate)

    def free(self, host, now):
        return self.rest < now and self.bad.get(host, 0) < now


class _Gone(Exception):
    """Steam has hung up: it has what it wanted. No fault of the device."""


class _Refused(ValueError):
    """Not this server through this device. That says nothing about the device."""


class Gate:
    """`ways()` tells who can help now: {device: road}, see roads.py. It is asked for every piece, so it must know at once.
    This computer always takes part."""

    def __init__(self, ways=lambda: {}, ports=(0,), known=known):
        self.ask, self.known = ways, known
        self.lock, self.ways, self.halt = threading.Condition(), {"pc": Way("pc", None)}, threading.Event()
        self.plain, self.open, self.total = set(), set(), 0     # servers without https; sockets in use; bytes that came
        self.came = -1e9                            # when a piece was last asked for
        for i, port in enumerate(ports):
            try:
                self.door = socket.create_server(("127.0.0.1", port), backlog=128)
                break
            except OSError:                         # somebody else has this one
                if i == len(ports) - 1:
                    raise
        self.port = self.door.getsockname()[1]
        threading.Thread(target=self._listen, name="gate", daemon=True).start()

    # ---------------------------------------------------------------- who brings the next one

    def _look(self):
        found = self.ask()
        with self.lock:
            gone = [self.ways.pop(d) for d in list(self.ways) if d != "pc" and d not in found]      # what they are bringing may still come
            for d, road in found.items():
                if d not in self.ways:
                    self.ways[d] = Way(d, road)
                self.ways[d].road = road
        for w in gone:
            self._clear(w)

    def _choose(self, host, without=(), size=PIECE, patience=PATIENCE, stop=lambda: False, most=1e9, alone=False):
        """The device that would be done first with `size` bytes. It counts as busy from now on. None: nobody can, or `stop` says that
        nobody waits any more. `most`: connections of one device; `alone`: only this computer."""
        began = time.monotonic()
        while not self.halt.is_set() and not stop():
            self._look()
            with self.lock:
                now = time.monotonic()
                for w in self.ways.values():
                    w.measure(now)
                free = [w for w in self.ways.values() if w not in without and w.free(host, now) and (not alone or w.device == "pc")]
                if not free:
                    return None
                rates = [w.rate for w in self.ways.values() if w.rate > 1e4]
                guess = sum(rates) / len(rates) if rates else GUESS
                ready = [w for w in free if w.due < max(3 * PIECE, w.rate * AHEAD) and w.busy < most] if now - began < patience else free
                if ready:
                    best = min(ready, key=lambda w: (w.due + size) / max(w.rate or guess, guess / 5))
                    best.due += size
                    best.busy += 1
                    return best
                self.lock.wait(0.5)

    def _done(self, way, size=PIECE):
        with self.lock:
            way.due -= size
            way.busy -= 1
            self.lock.notify_all()

    def _fail(self, way, host, seconds, fault=True):
        """This computer is always asked again: there is nobody else for whom it could step aside."""
        with self.lock:
            way.row += fault
            if way.device != "pc":
                known = fault and host in way.good
                way.bad[host] = time.monotonic() + (min(seconds, SOON) if known else seconds)
                if way.row >= FAILS:
                    way.rest = time.monotonic() + (SOON if known else REST)

    def _reach(self, way, host, port):
        """A connection that leaves from this device."""
        if way.device == "pc":
            s = direct(host, port)
        else:
            found = addresses(host)                 # none if a proxy program makes them up: then this computer does it alone
            if not found:
                raise _Refused("no address")
            s = way.road(random.choice(found[:3]), port)
        with self.lock:
            self.open.add(s)
        if self.halt.is_set():
            self._drop(s)
            raise OSError("closed")
        return s

    def _drop(self, s):
        with self.lock:
            self.open.discard(s)
        _hang_up(s)
        s.close()

    # ---------------------------------------------------------------- what Steam asks for

    def _listen(self):
        while not self.halt.is_set():
            try:
                near = self.door.accept()[0]
            except OSError:
                return
            with self.lock:
                self.open.add(near)
            threading.Thread(target=self._serve, args=(near,), name="gate", daemon=True).start()

    def _serve(self, near):
        try:
            near.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            inn = near.makefile("rb")
            while not self.halt.is_set():
                line = inn.readline(65537).split()
                if len(line) != 3 or len(line[1]) > 65000:
                    return
                headers = http.client.parse_headers(inn)
                if not self._pass_on(near, line[0].decode("latin-1"), line[1].decode("latin-1"), headers, inn):
                    return
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            self._drop(near)

    def _pass_on(self, near, method, path, headers, inn=None):
        """Answer one request. True if the connection can be used for another one."""
        host, port = split(headers.get("Host") or "", 80)
        # Web pages can reach this port too. They cannot choose the line "Host", and they say that they are pages.
        if method not in ("GET", "HEAD") or not path.startswith("/depot/") or not self.known(host, port) or any(h in headers for h in PAGE):
            near.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return False
        self.came = time.monotonic()
        send = {k: v for k, v in headers.items() if k.lower() not in HOP | {"host", "content-length"}}      # Steam writes it "host"; twice is refused
        send["Host"] = host if port == 80 else f"{host}:{port}"
        stay = "close" not in (headers.get("Connection") or "").lower()
        got, total, begun, again, tried, once = 0, None, False, True, [], []       # `again`: another one could bring the rest
        while way := self._choose(host, tried + once) or once and self._choose(host, tried):
            conn, fine = None, False
            try:
                conn, answer = self._request(way, host, port, method, path, {**send, "Range": f"bytes={got}-"} if got else send, STALL if once or way.device != "pc" else MUTE)
                length, skip = answer.length, 0
                if way.device != "pc" and answer.status not in (200, 206):
                    raise _Refused(answer.status)
                if answer.status == 200 and (answer.headers.get("Content-Type") or "").lower().startswith("text/html"):
                    raise ValueError("the login page of a network")
                if begun:
                    if answer.status == 200 and length == total:        # Steam's own servers know no parts
                        skip = got
                    elif answer.status != 206 or answer.headers.get("Content-Range") != f"bytes {got}-{total - 1}/{total}":
                        raise _Refused("another file")
                if not begun:
                    empty = method == "HEAD" or answer.status in (204, 304)
                    total, stay = length, stay and (length is not None or empty)
                    again = answer.status == 200 and total is not None and "Range" not in headers
                    lines = [f"HTTP/1.1 {answer.status} {answer.reason}", *(f"{k}: {v}" for k, v in answer.headers.items() if k.lower() not in HOP),
                             f"Connection: {'keep-alive' if stay else 'close'}"]
                    begun = True
                    self._say(near, "\r\n".join([*lines, "", ""]).encode("latin-1"))
                since, came = time.monotonic(), 0
                while data := answer.read1(core.limit.room(262144)):
                    with self.lock:
                        way.got += len(data)
                        self.total += len(data)
                        way.row = 0
                        way.good.add(host)
                    came += len(data)
                    core.limit.take(len(data), self.halt)
                    if skip:
                        cut = min(skip, len(data))
                        skip, data = skip - cut, data[cut:]
                    got += len(data)
                    self._say(near, data)
                    if way.device != "pc" and again and (took := time.monotonic() - since) > STALL and came < SLOW * took and not core.limit.holding():
                        raise OSError("too slow")
                if total is None or empty or got >= total:
                    way.row, fine = 0, not answer.will_close
                    return stay
                raise OSError("cut off")
            except _Gone:
                return False
            except (OSError, ValueError, http.client.HTTPException) as e:
                if self.halt.is_set():
                    return False
                self._fail(way, host, SOON if got else AWAY, not isinstance(e, _Refused))
                (tried if once or way.device != "pc" else once).append(way)        # nobody else may be there: this computer tries twice
                if not again:
                    return False
            finally:
                self._done(way)
                if conn:
                    self._keep(way, conn, fine)
        if not begun:
            near.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return False

    @staticmethod
    def _say(near, data):
        try:
            near.sendall(data)
        except OSError:
            raise _Gone

    def _request(self, way, host, port, method, path, headers, wait, body=None):
        """(connection, answer) from this device, which has `wait` seconds for its first word. Steam asks here without encryption; from here on it is used where the server can."""
        while True:
            secure = port == 443 or port == 80 and host not in self.plain
            conn = self._waiting(way, host, secure)
            old = conn is not None
            if not conn:
                sock = self._reach(way, host, 443 if secure else port)
                try:
                    sock.settimeout(STALL)
                    conn = http.client.HTTPConnection(host, port)
                    conn.secure, conn.under = secure, sock
                    conn.auto_open = 0              # or it would connect again by itself, from this computer
                    conn.sock = _trust().wrap_socket(sock, server_hostname=host) if secure else sock
                    with self.lock:
                        self.open.discard(sock)
                        self.open.add(conn.sock)
                    conn.under = conn.sock
                except ssl.SSLCertVerificationError:
                    self._drop(sock)
                    # Some partners have no certificate for this name, and Steam goes there without. Only this computer may
                    # find that out: for a phone it can also be the login page of its network.
                    if way.device != "pc" or port == 443:
                        raise
                    self.plain.add(host)
                    continue
                except BaseException:
                    self._drop(sock)
                    raise
            try:
                conn.sock.settimeout(wait)
                conn.request(method, path, body, headers)
                answer = conn.getresponse()
                conn.under.settimeout(STALL)
                return conn, answer
            except (OSError, http.client.HTTPException) as e:
                self._keep(way, conn, False)
                if not old or isinstance(e, TimeoutError):
                    raise
                self._clear(way, (host, secure))    # the server has closed it meanwhile, and the others probably too

    def _waiting(self, way, host, secure):
        """A connection from before that can be used again."""
        old = []
        with self.lock:
            idle, found = way.idle.get((host, secure), []), None
            while idle and not found:
                conn, since = idle.pop()
                if time.monotonic() - since < FRESH:
                    found = conn
                else:
                    old.append(conn)
        for conn in old:
            self._keep(way, conn, False)
        return found

    def _keep(self, way, conn, fine):
        with self.lock:
            idle = way.idle.setdefault((conn.host, conn.secure), [])
            if fine and conn.sock and len(idle) < 32 and not self.halt.is_set() and self.ways.get(way.device) is way:
                idle.append((conn, time.monotonic()))
                return
        conn.close()
        self._drop(conn.under)

    def _clear(self, way, key=None):
        with self.lock:
            idle = [c for k in ([key] if key else list(way.idle)) for c, _ in way.idle.pop(k, ())]
        for conn in idle:
            self._keep(way, conn, False)

    def shares(self):
        """{device: bytes} of those that help now."""
        with self.lock:
            return {d: w.got for d, w in self.ways.items()}

    def close(self):
        self.halt.set()
        _hang_up(self.door)
        self.door.close()
        with self.lock:
            left = list(self.open)
            self.lock.notify_all()
        for s in left:
            self._drop(s)


_context = None


def _trust():
    global _context
    _context = _context or ssl.create_default_context()
    return _context
