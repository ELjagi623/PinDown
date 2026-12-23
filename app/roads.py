"""Torrents through other devices: every connection to a peer may leave from another device's network.

A road is a function open(host, port) that returns a socket. It leads to that address, but through a phone on the cable or a
paired computer. libtorrent knows nothing about this: it is told to call a port on this computer, and what it says there goes
down the road. So there is one download, with one list of pieces, one speed limit and one upload limit, whoever brings the
data. If a device leaves, its connections close and libtorrent asks others for the missing pieces.

On the phone, a small program (android/relay) opens the connections, bound to the phone's Wi-Fi. It is started through adb, is
not installed, and ends when this program lets go."""
import atexit
import http.server
import ipaddress
import os
import re
import secrets
import select
import socket
import struct
import subprocess
import threading
import time
import urllib.parse

from . import core
from .wireless import _hang_up

PROGRAM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", "relay.dex")
LOCAL_OK = False                # for tests
PEERS, TRIES = 60, 24           # connections to peers through one device, and how many of them may be on their way at once
WEB = 3                         # connections to a web server that has the files
QUIET = 60                      # seconds after which a peer that sends nothing makes room for another one
AGAIN = 20                      # seconds until an address that did not answer is tried again; twice as long every time
LINGER = 60                     # seconds the program on the phone stays for the next torrent
ALIVE = 5000                    # bytes per second that count as sending


def public(host, port):
    """Is this an address on the internet? Nobody may look into another's home network."""
    try:
        a = ipaddress.ip_address(host)
        return isinstance(port, int) and (LOCAL_OK or a.is_global and not a.is_multicast and (port in (80, 443) or 1024 <= port < 65536))
    except ValueError:
        return False


# ---------------------------------------------------------------- a phone on the cable

class Phone:
    """The road through one phone. Starts with the first connection."""

    def __init__(self, serial):
        self.serial, self.lock = serial, threading.Lock()
        self.process, self.port, self.secret = None, 0, ""
        self.failed = self.used = 0.0

    def open(self, host, port):
        with self.lock:
            if not self.process or self.process.poll() is not None:
                if time.time() - self.failed < 15:
                    raise OSError("not now")
                self._stop()
                try:
                    self._start()
                except (OSError, ValueError):
                    self.failed = time.time()
                    self._stop()
                    raise OSError("the phone did not answer")
            self.used = time.time()
            at, secret = self.port, self.secret
        s = socket.create_connection(("127.0.0.1", at), 5)
        try:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            say = f"{secret} {host} {port}".encode()
            s.settimeout(12)
            s.sendall(struct.pack(">H", len(say)) + say)
            if s.recv(1) != b"\0":
                raise OSError("no connection")
            s.settimeout(None)
            return s
        except BaseException:
            s.close()
            raise

    def _tidy(self):
        """Take back what a PinDown that crashed has left in adb. On the phone nothing stays."""
        left = re.findall(rf"^{re.escape(self.serial)} tcp:(\d+) localabstract:(pindown-\w+)\s*$", core.adb("forward", "--list"), re.M)
        there = core.adb("-s", self.serial, "shell", "cat /proc/net/unix; echo end") if left else ""
        for port, name in left if there.rstrip().endswith("end") and "@" in there else ():
            if name not in there:
                core.adb("-s", self.serial, "forward", "--remove", f"tcp:{port}", timeout=5)

    def _start(self):
        self._tidy()
        name = "pindown-" + secrets.token_hex(6)
        file, self.secret = f"/data/local/tmp/{name}.dex", secrets.token_hex(16)
        core.adb("-s", self.serial, "push", PROGRAM, file)
        run = f"CLASSPATH={file} app_process / Relay {name} {core._wifi.get(self.serial, 'wlan0')}; rm -f {file}"
        self.process = p = subprocess.Popen([core.adb_path() or "adb", "-s", self.serial, "shell", "-T", run], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=core.NO_WINDOW)
        p.stdin.write(self.secret.encode() + b"\n")
        p.stdin.flush()
        late = threading.Timer(15, core._kill, (p,))
        late.start()
        word = p.stdout.readline()
        late.cancel()
        if word.strip() != b"ready":
            raise OSError("not started")
        self.port = int(core.adb("-s", self.serial, "forward", "tcp:0", "localabstract:" + name))
        threading.Thread(target=self._keep, args=(p,), daemon=True).start()

    def _keep(self, p):
        while p.poll() is None:
            time.sleep(1)
            with self.lock:
                if p is self.process and time.time() - self.used > LINGER:
                    self._stop()

    def _stop(self):
        p, port, self.process, self.port = self.process, self.port, None, 0
        if port:
            core.adb("-s", self.serial, "forward", "--remove", f"tcp:{port}", timeout=5)
        if p:
            try:
                p.stdin.close()             # that is its sign to end
                p.wait(3)
            except (OSError, subprocess.TimeoutExpired):
                core._kill(p)

    def close(self):
        free = self.lock.acquire(timeout=3)
        try:
            self._stop()
        finally:
            if free:
                self.lock.release()


_phones, _lock = {}, threading.Lock()


def phone(serial):
    """The road through a phone on the cable, or None if the program for it was not built. Ask again now and then to keep it."""
    if not os.path.exists(PROGRAM):
        return None
    with _lock:
        p = _phones.setdefault(serial, Phone(serial))
    p.used = time.time()
    return p.open


@atexit.register
def close():
    with _lock:
        phones = list(_phones.values())
        _phones.clear()
    for p in phones:
        p.close()


# ---------------------------------------------------------------- what one device does for one torrent

class _Tunnel:
    def __init__(self, address, proven):
        self.address, self.got, self.began, self.proven = address, 0, time.time(), proven
        self.live = self.over = False
        self.socks, self.mark, self.rate = [], (self.began, 0), 0.0

    def measure(self, now):
        when, got = self.mark
        if now - when > 4:
            self.rate, self.mark = (self.got - got) / (now - when), (now, self.got)

    def hold(self, sock):
        self.socks.append(sock)
        if self.over:
            _hang_up(sock)
            raise OSError("closed")
        return sock

    def close(self):
        self.over = True
        for s in list(self.socks):
            _hang_up(s)


def _door():
    """A port on this computer for libtorrent to call, over TCP and over UDP."""
    for attempt in range(10):
        door, bell = socket.create_server(("127.0.0.1", 0)), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            bell.bind(door.getsockname())
            return door, bell
        except OSError:                             # somebody else has the one over UDP
            door.close()
            bell.close()
    raise OSError("no port")


def _answer(door, bell, seconds):
    """Wait until libtorrent calls. It tries its own protocol over UDP (uTP) first, and would wait for seconds before it takes
    TCP, so tell it at once that nobody is there: a packet of the kind "reset", see BEP 29."""
    end = time.time() + seconds
    while (left := end - time.time()) > 0:
        ready = select.select([door, bell], [], [], left)[0]
        if door in ready:
            near = door.accept()[0]
            near.setblocking(True)
            return near
        if bell in ready:
            try:
                data, who = bell.recvfrom(2048)
                if len(data) >= 20 and data[0] == 0x41:             # "syn", version 1
                    bell.sendto(b"\x31\0" + data[2:4] + bytes(12) + secrets.token_bytes(2) + data[16:18], who)
            except OSError:
                pass
    raise OSError("nobody called")


class Team:
    """The connections of one device. `call(address)` tells libtorrent about a peer; `ours` collects the local addresses that
    stand for others."""

    def __init__(self, device, road, call, ours):
        self.device, self.road, self.call, self.ours = device, road, call, ours
        self.lock, self.tunnels, self.failed = threading.Lock(), {}, {}         # address -> _Tunnel; -> (not before, how often)
        self.got, self.over, self.done = 0, False, []       # bytes; addresses that are free again: (address, was it any good)
        self.worked = time.time()                           # when a connection last came about
        self.site = None

    def count(self, n):
        with self.lock:
            self.got += n

    def room(self):
        """How many more addresses to try now."""
        with self.lock:
            trying = sum(not t.live for t in self.tunnels.values())
            return max(0, min(PEERS - len(self.tunnels) + trying, TRIES) - trying)

    def sending(self):
        with self.lock:
            return sum(t.rate > ALIVE for t in self.tunnels.values())

    def starting(self):
        """Connections to peers that have sent something to this computer, and probably will here."""
        with self.lock:
            return sum(t.proven and t.rate <= ALIVE and time.time() - t.began < 12 for t in self.tunnels.values())

    def can(self, address):
        return time.time() > self.failed.get(address, (0, 0))[0]

    def take(self, address, proven=False):
        with self.lock:
            if self.over or address in self.tunnels:
                return
            t = self.tunnels[address] = _Tunnel(address, proven)
        threading.Thread(target=self._serve, args=(t,), name="tunnel", daemon=True).start()

    def look(self, waiting):
        """Measure, and let go of who sends nothing while others wait."""
        now = time.time()
        with self.lock:
            tunnels = list(self.tunnels.values())
        for t in tunnels:
            t.measure(now)
        full = sum(t.live for t in tunnels) >= PEERS * 3 // 4
        lazy = [t for t in tunnels if t.live and t.rate < 100 and now - t.began > QUIET]
        for t in lazy[:3] if waiting and full else ():
            t.close()

    def give_back(self, count):
        """Let go of the fastest: the computer needs them more."""
        with self.lock:
            tunnels = sorted(self.tunnels.values(), key=lambda t: -t.rate)[:count]
        for t in tunnels:
            t.close()

    def free(self):
        """The addresses this device has done with since the last call: [(address, was it any good), ...]"""
        with self.lock:
            done, self.done = self.done, []
            return done

    def _serve(self, t):
        far = door = bell = None
        try:
            far = t.hold(self.road(*t.address))
            self.worked = time.time()
            door, bell = _door()
            t.hold(door)
            self.ours.add(door.getsockname())
            self.call(door.getsockname())
            for attempt in range(3):                # libtorrent calls again when the peer wants no encryption, or insists on it
                near = t.hold(_answer(door, bell, 5 if attempt else 15))
                far = far or t.hold(self.road(*t.address))
                t.live, before = True, t.got
                self._join(t, near, far)
                far = None
                if t.got - before > 65536:
                    break
        except (OSError, RuntimeError, ValueError):         # nobody there, nobody calls, or the torrent is gone
            pass
        finally:
            for s in (far, door, bell):
                if s:
                    s.close()
            t.close()
            good = t.got > 65536
            with self.lock:
                self.tunnels.pop(t.address, None)
                times = 0 if good else self.failed.get(t.address, (0, 0))[1]
                self.failed[t.address] = time.time() + AGAIN * 2 ** min(times, 5), times + 1
                self.done.append((t.address, good))

    def _join(self, t, near, far):
        def up():
            try:
                while data := near.recv(65536):
                    far.sendall(data)
            except OSError:
                pass
            _hang_up(far)
        back = threading.Thread(target=up, daemon=True)
        back.start()
        try:
            while data := far.recv(262144):
                near.sendall(data)
                t.got += len(data)
                self.count(len(data))
        except OSError:
            pass
        _hang_up(far)
        _hang_up(near)
        back.join(5)

    def web(self, links, name, single):
        """The same for web servers that have the files: local links that stand for these. `name` and `single` tell about the
        torrent what decides where on the server a file lies."""
        links = [u for u in links if re.match(r"https?://", u, re.I)]
        if links and not self.site:
            self.site = _Site(self, links, name, single)
        return self.site.links if self.site else []

    def close(self):
        with self.lock:
            self.over, tunnels = True, list(self.tunnels.values())
        for t in tunnels:
            t.close()
        if self.site:
            self.site.close()


class _Site:
    """A web server for libtorrent alone. Another device fetches the parts it asks for, just as in other downloads."""

    def __init__(self, team, servers, name, single):
        self.team, self.lock, self.procs, self.over = team, threading.Lock(), set(), False
        self.remotes, secret, site = {}, "/" + secrets.token_hex(12), self
        self.good = 0                       # the server that worked

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version, timeout = "HTTP/1.1", 300

            def log_message(self, *a):
                pass

            def do_GET(self):
                m = re.fullmatch(re.escape(secret) + r"/\d+(/.*)?", self.path)
                part = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range") or "")
                came = None
                for i in range(len(servers)) if m and part else ():
                    k = (site.good + i) % len(servers)
                    link = servers[k]
                    link = link.rstrip("/") + m[1] if m[1] else link + urllib.parse.quote(name) if link.endswith("/") else link
                    try:
                        came = site.fetch(self, link, int(part[1]), int(part[2]))
                    except core.UserError:
                        continue
                    except (OSError, ValueError):   # libtorrent has hung up
                        came = False
                    if came is not None:
                        site.good = k
                        break
                if came is None:                    # libtorrent tries again after a while
                    self.send_error(503)
                if not came:
                    self.close_connection = True

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def server_bind(self):                  # the usual one asks the network for this computer's name, which takes long on a Mac
                http.server.socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = self.server_address[:2]

            def handle_error(self, *a):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.links = [f"http://127.0.0.1:{self.server.server_port}{secret}/{k}" + "/" * (not single) for k in range(WEB)]

    def fetch(self, reply, link, lo, hi):
        """True if everything came, None if there was no answer that could be passed on."""
        with self.lock:
            remote = self.remotes.setdefault(link, core.RemoteFile(link, "", -1))
        direct = remote.link()
        if self.over or not core._fits(self.team.device, direct, remote):
            return None
        p = core.open_range(self.team.device, remote, direct, lo, hi)
        with self.lock:
            self.procs.add(p)
        try:
            if self.over:
                return None
            code, headers = core._read_head(p.stdout)
            if code != 206 or not headers.get("content-range", "").startswith(f"bytes {lo}-{hi}/"):
                if code:
                    remote._link = None             # it may have expired
                return None
            self.team.worked = time.time()
            reply.send_response(206)
            reply.send_header("Content-Range", headers["content-range"])
            reply.send_header("Content-Length", str(hi - lo + 1))
            reply.end_headers()
            left = hi - lo + 1
            while left and (data := p.stdout.read1(min(left, 262144))):
                reply.wfile.write(data)
                left -= len(data)
                self.team.count(len(data))
            return not left
        finally:
            core._end(p)
            with self.lock:
                self.procs.discard(p)

    def close(self):
        self.over = True
        with self.lock:
            procs = list(self.procs)
        for p in procs:
            core._kill(p)
        threading.Thread(target=lambda: (self.server.shutdown(), self.server.server_close()), daemon=True).start()
