"""Other programs download through the paired devices as well. A prototype, not yet part of the window.

The gate is a port on this computer, and only on it, that programs can be pointed to. Nothing is changed on the computer: a
program comes here because its own settings, or the environment it was started with, say so. The gate understands three ways of
asking:

  CONNECT host:443        what programs say to a proxy when they use https. It cannot be looked into, so a whole connection goes
                          through one device. One connection never becomes faster, several do.
  GET http://host/path    what they say to a proxy without encryption. Every request may take another device.
  GET /depot/...          what Steam says to a "local content cache": pieces of about 1 MB each, whose server is named in the line
                          "Host". Every piece may take another device, and if a device leaves, another one brings the rest.

Only servers that are known to hand out downloads are shared among the devices. Everything else, such as logins and shops,
leaves from this computer as always, so nobody sees an account move from one address to another."""
import http.client
import ipaddress
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse

from . import core, net, roads
from .wireless import _hang_up

# Steam: its own servers, and those of its partners in China. The others: github.com/uklans/cache-domains (MIT).
STEAM = ("steamcontent.com", "steampipe.akamaized.net", "steampipe-kr.akamaized.net", "steampipe-partner.akamaized.net",
         "dl.steam.clngaa.com", "st.dl.eccdnx.com", "st.dl.bscstorage.net", "xz.pphimalayanrt.com")
EPIC = ("epicgamescdn.com", "download.epicgames.com", "download2.epicgames.com", "download3.epicgames.com", "download4.epicgames.com",
        "fastly-download.epicgames.com", "epicgames-download1.akamaized.net", "egdownload.fastly-edge.com")
BLIZZARD = ("cdn.blizzard.com", "dist.blizzard.com", "level3.blizzard.com", "blzddist1-a.akamaihd.net", "blzddist2-a.akamaihd.net",
            "blzddist3-a.akamaihd.net")
SHARED = STEAM + EPIC + BLIZZARD
HOP = {"connection", "proxy-connection", "keep-alive", "te", "trailer", "transfer-encoding", "upgrade", "proxy-authorization"}
FAKE = ipaddress.ip_network("198.18.0.0/15")        # some proxy programs give every site an address from here
STALL = 8                       # seconds without a byte after which another device brings the rest of a request
AWAY = 120                      # seconds for which a device is not asked again for a server it could not reach
GUESS = 1e6                     # bytes per second, as long as nothing is known
ACTIVE = 3                      # seconds for which a connection counts as in use after something came
AHEAD = 2                       # seconds of work that a device is given in advance; more requests wait for whoever is free first
PIECE = 1 << 20                 # what a connection that cannot be looked into counts as


def among(host, names):
    host = host.lower().rstrip(".")
    return any(host == n or host.endswith("." + n) for n in names)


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
        self.got = self.due = self.busy = 0         # bytes that came, bytes that were asked for, requests
        self.tunnels = {}                           # connections that cannot be looked into -> when something came last
        self.rate, self.mark = 0.0, (time.monotonic(), 0)
        self.bad, self.idle = {}, {}                # host -> not before; (host, secure) -> connections that can be used again
        self.failed = 0                             # connections that could not be made or broke

    def measure(self, now):
        when, got = self.mark
        if now - when >= 1:
            rate, self.mark = (self.got - got) / (now - when), (now, self.got)
            # What it has shown it can do, forgotten slowly: a device whose programs ask for little is not slow.
            self.rate = max(rate, self.rate * 0.97 ** (now - when) if self.busy or self.tunnels else self.rate)

    def load(self, now):
        return self.due + PIECE * sum(now - last < ACTIVE for last in list(self.tunnels.values()))


class Gate:
    """`ways()` tells who can help now: {device: road}, see roads.py. This computer always takes part.
    `every`: share the connections to all servers, for a program that was started for this."""

    def __init__(self, ways=lambda: {}, every=False, shared=SHARED, steam=STEAM, port=0):
        self.ask, self.every, self.shared, self.steam = ways, every, shared, steam
        self.lock, self.ways, self.asked, self.over = threading.Condition(), {"pc": Way("pc", None)}, -9.0, False
        self.plain, self.open = {}, set()           # servers without https; sockets in use
        self.door = socket.create_server(("127.0.0.1", port), backlog=128)
        self.port = self.door.getsockname()[1]
        threading.Thread(target=self._listen, name="gate", daemon=True).start()

    # ---------------------------------------------------------------- who takes the next one

    def _look(self):
        now = time.monotonic()
        with self.lock:
            if now - self.asked < 2:
                return
            self.asked = now
        found = self.ask()
        with self.lock:
            for d in [d for d in self.ways if d != "pc" and d not in found]:
                del self.ways[d]                    # what it is bringing now may still come to its end
            for d, road in found.items():
                if d not in self.ways:
                    self.ways[d] = Way(d, road)
                self.ways[d].road = road

    def _choose(self, host, size, without=(), tunnel=None):
        """The device that would be done first. It counts as busy from now on."""
        while True:
            self._look()
            with self.lock:
                best = self._best(host, size, without, tunnel)
                if best is not False:
                    return best
                self.lock.wait(0.5)

    def _best(self, host, size, without, tunnel):
        """None: nobody can. False: everybody has enough to do."""
        now = time.monotonic()
        for w in self.ways.values():
            w.measure(now)
        known = [w.rate for w in self.ways.values() if w.rate > 1e4]
        guess = sum(known) / len(known) if known else GUESS
        free = [w for w in self.ways.values() if w not in without and w.bad.get(host, 0) < now]
        if not (self.every or among(host, self.shared)):
            free = [w for w in free if w.device == "pc"]
        if not free or self.over:
            return None
        if not tunnel:
            free = [w for w in free if w.due < max(3 * PIECE, w.rate * AHEAD)]
            if not free:
                return False
        best = min(free, key=lambda w: (w.load(now) + size) / max(w.rate or guess, guess / 5))
        if tunnel:
            best.tunnels[tunnel] = now
        else:
            best.due += size
            best.busy += 1
        return best

    def _done(self, way, size):
        with self.lock:
            way.due -= size
            way.busy -= 1
            self.lock.notify_all()

    def _end(self, way, near):
        with self.lock:
            way.tunnels.pop(near, None)

    def _fail(self, way, host, seconds=AWAY):
        with self.lock:
            way.failed += 1
            if way.device != "pc":
                way.bad[host] = time.monotonic() + seconds

    def _reach(self, way, host, port):
        """A connection that leaves from this device."""
        if way.device == "pc":
            s = direct(host, port)
        else:
            found = [a[4][0] for a in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)]
            if not found or ipaddress.ip_address(found[0]) in FAKE or not roads.public(found[0], port):
                raise OSError("not on the internet")
            s = way.road(found[0], port)
        with self.lock:
            self.open.add(s)
        if self.over:
            self._drop(s)
            raise OSError("closed")
        return s

    def _drop(self, s):
        with self.lock:
            self.open.discard(s)
        _hang_up(s)
        s.close()

    # ---------------------------------------------------------------- what programs ask for

    def _listen(self):
        while not self.over:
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
            while not self.over:
                line = inn.readline(65537).split()
                if len(line) != 3 or len(line[1]) > 65000:
                    return
                headers = http.client.parse_headers(inn)
                method, target = line[0].decode("latin-1"), line[1].decode("latin-1")
                if method == "CONNECT":
                    return self._tunnel(near, inn, *split(target, 443))
                if not self._pass_on(near, inn, method, target, headers):
                    return
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            self._drop(near)

    def _tunnel(self, near, inn, host, port):
        tried = []
        while way := self._choose(host, PIECE, tried, near):
            try:
                far = self._reach(way, host, port)
                break
            except (OSError, ValueError):
                self._end(way, near)
                self._fail(way, host)
                tried.append(way)
        else:
            near.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        came, asked = 0, False

        def up():
            nonlocal asked
            try:
                while data := inn.read1(65536):
                    asked = True
                    far.sendall(data)
                far.shutdown(socket.SHUT_WR)
            except (OSError, ValueError):
                _hang_up(far)
        try:
            far.settimeout(None)
            near.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            threading.Thread(target=up, name="gate", daemon=True).start()
            while data := far.recv(262144):
                near.sendall(data)
                came += len(data)
                way.got += len(data)
                way.tunnels[near] = time.monotonic()
        except OSError:
            pass
        finally:
            self._end(way, near)
            self._drop(far)
            if asked and not came:          # somebody on the way does not let it through: next time from another device
                self._fail(way, host)

    def _pass_on(self, near, inn, method, target, headers):
        """Answer one request without encryption. True if the connection can be used for another one."""
        if target.startswith("/"):
            host, port = split(headers.get("Host") or "", 80)
            # Web pages can reach this port too, so nothing but pieces of games goes this way.
            if not among(host, self.steam) or method not in ("GET", "HEAD") or not target.startswith("/depot/"):
                near.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return False
            path, steam = target, True
        else:
            u = urllib.parse.urlsplit(target)
            if u.scheme.lower() != "http" or not u.hostname:
                raise ValueError(target)
            host, port, steam = u.hostname, u.port or 80, False
            path = (u.path or "/") + ("?" + u.query if u.query else "")
        send = {k: v for k, v in headers.items() if k.lower() not in HOP | {"host"}}     # twice "Host" is refused
        send["Host"] = host if port == 80 else f"{host}:{port}"
        if "chunked" in (headers.get("Transfer-Encoding") or "").lower():
            raise ValueError("not supported")
        body = inn.read(int(headers.get("Content-Length") or 0))
        stay = "close" not in (headers.get("Connection") or headers.get("Proxy-Connection") or "").lower()
        again = method in ("GET", "HEAD")               # may be asked twice
        got, total, mark, begun, tried = 0, None, None, False, []
        while way := self._choose(host, PIECE, tried):
            conn, fine = None, False
            try:
                conn, answer = self._request(way, host, port, steam, method, path, body,
                                             {**send, "Range": f"bytes={got}-"} if got else send)
                length, stamp = answer.length, answer.headers.get("ETag") or answer.headers.get("Last-Modified")
                if got and (answer.status != 206 or answer.headers.get("Content-Range") != f"bytes {got}-{total - 1}/{total}" or stamp != mark):
                    raise ValueError("another file")
                if not begun:
                    empty = method == "HEAD" or answer.status in (204, 304)
                    total, mark, stay = length, stamp, stay and (length is not None or empty)
                    lines = [f"HTTP/1.1 {answer.status} {answer.reason}", *(f"{k}: {v}" for k, v in answer.headers.items() if k.lower() not in HOP),
                             f"Connection: {'keep-alive' if stay else 'close'}"]
                    near.sendall("\r\n".join([*lines, "", ""]).encode("latin-1"))
                    begun = True
                    again = again and answer.status == 200 and total is not None and "Range" not in headers
                while data := answer.read1(262144):
                    way.got += len(data)
                    got += len(data)
                    try:
                        near.sendall(data)
                    except OSError:
                        return False                    # the program has what it wanted
                if total is None or empty or got >= total:
                    fine = not answer.will_close
                    return stay
                raise OSError("cut off")
            except (OSError, ValueError, http.client.HTTPException):
                self._fail(way, host, 10 if got else AWAY)
                tried.append(way)
                if not again:
                    break
            finally:
                self._done(way, PIECE)
                if conn:
                    self._keep(way, conn, fine)
        if not begun:
            near.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return False

    def _request(self, way, host, port, steam, method, path, body, headers):
        """(connection, answer) from this device. Steam asks here without encryption; from here on it is used where the server can."""
        for attempt in range(3):
            secure = steam and port == 80 and not self.plain.get(host)
            with self.lock:
                idle = way.idle.get((host, secure))
                conn = idle.pop() if idle else None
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
                except ssl.SSLError:                # partners of Steam that have no certificate for this name
                    self._drop(sock)
                    self.plain[host] = True
                    continue
                except BaseException:
                    self._drop(sock)
                    raise
            try:
                conn.request(method, path, body or None, headers)
                return conn, conn.getresponse()
            except (OSError, http.client.HTTPException):
                self._keep(way, conn, False)
                if not old:                         # one that has waited may have been closed by the server
                    raise
        raise OSError("no connection")

    def _keep(self, way, conn, fine):
        with self.lock:
            idle = way.idle.setdefault((conn.host, conn.secure), [])
            if fine and conn.sock and len(idle) < 32 and not self.over:
                idle.append(conn)
                return
        conn.close()
        self._drop(conn.under)

    def shares(self):
        with self.lock:
            return {d: w.got for d, w in self.ways.items()}

    def close(self):
        self.over = True
        self.door.close()
        with self.lock:
            left = list(self.open)
        for s in left:
            self._drop(s)


_context = None


def _trust():
    global _context
    _context = _context or ssl.create_default_context()
    return _context


# ---------------------------------------------------------------- for trying it out

def helpers():
    """The devices that can lend their way, as for torrents."""
    return {d: road for d in core.find_devices(want=True)[0] if (road := core.road(d))}


def run(command, gate):
    """Start a program that comes to the gate. Only this program is told, by its environment; the computer's settings stay."""
    here = f"http://127.0.0.1:{gate.port}"
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
    env.update({k: here for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}, NO_PROXY="localhost,127.0.0.1,::1")
    if os.name != "nt":                             # on Windows the names are the same whatever their case
        env.update({k.lower(): v for k, v in env.items() if k.endswith("_PROXY")})
    return subprocess.run([shutil.which(command[0]) or command[0], *command[1:]], env=env).returncode


def main():
    """python -m app.gate [command ...]: run a command through the devices. Without one: only open the gate."""
    from . import cli
    net.remembered(os.path.join(core.HOME, "settings.json"))
    command = sys.argv[1:]
    others = cli._others()
    gate = Gate(helpers, every=bool(command))
    code = 0
    try:
        if command:
            code = run(command, gate)
        else:
            print(f"Proxy for programs: 127.0.0.1:{gate.port}\nFor Steam, in steam_dev.cfg: @sForceLocalContentCache 127.0.0.1:{gate.port}")
            while True:
                time.sleep(5)
                print("  ".join(f"{d} {n / 1e6:.1f} MB" for d, n in gate.shares().items()))
    except KeyboardInterrupt:
        pass
    finally:
        print("  ".join(f"{d} {n / 1e6:.1f} MB" for d, n in gate.shares().items()), file=sys.stderr)
        gate.close()
        if others:
            others.close()
        roads.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
