"""Other computers, and iPhones with the PinDown app, that help: paired once, then found again by themselves.

Every PinDown can ask others for help and help others. Two devices are paired in one of two ways:
* Two computers show the same six digits, and the user confirms them on both (as with Bluetooth).
* An iPhone scans a QR code, which carries a secret that is good for one pairing.
Afterwards both have a key that nobody else knows. A computer can only be found by strangers while its sheet
"Add a device" is open.

Whoever reaches the other one first keeps a line open. It says who is there and whether that device can help. Every part
of a file then travels over a connection of its own, always opened by the side that has reached the other before: a
firewall on one of the two computers does no harm. Requests are encrypted and every block of data carries a check value.

For torrents, a computer can also open a connection to an address for the other one, see roads.py. It carries what both ends
say, over a line of its own like the parts of a file, and under the same conditions.

The core rule: nobody downloads over a line that costs by use, see `Peers.refusal`. Cookies never leave this computer."""
import ctypes
import hashlib
import hmac
import io
import ipaddress
import json
import os
import platform
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse

from . import core, qr, roads, seal, update, web
from .wireless import Fetch, _cipher, _hang_up, _mac, _until_there

PORTS = range(47360, 47364)
SILENCE, PING = 16, 5           # seconds without a word until a line counts as dead, and between words
SHEET = 6                       # seconds that strangers may find this computer after `nearby()` was last called
DECIDE = 90                     # seconds to compare the digits
SOON, LATER = 8, 40             # seconds between attempts to reach a device: when it matters, and otherwise
WORKS, STRANGERS = 48, 24       # parts at the same time; connections that have not proven anything yet
WAYS = 128                      # connections for torrents at the same time
SLOW = 200                      # seconds without a word on such a connection; peers say something every two minutes
LOW = 20                        # per cent of battery
FAKE = ipaddress.ip_network("198.18.0.0/15")        # some proxy programs give every site an address from here
REFUSED = {"low": "phone_low", "none": "phone_no_wifi", "metered": "phone_metered", "off": "peer_off"}
KINDS = ("windows", "mac", "linux", "iphone", "ipad")
KIND = "windows" if core.WINDOWS else "mac" if sys.platform == "darwin" else "linux"


# ---------------------------------------------------------------- keys

P25519 = 2 ** 255 - 19


def _x25519(secret, point=b"\x09" + bytes(31)):
    """RFC 7748. Used once per pairing, so it may be slow."""
    k = int.from_bytes(secret, "little") & ~7 & (1 << 255) - 1 | 1 << 254
    u = int.from_bytes(point, "little") & (1 << 255) - 1
    p, x2, z2, x3, z3, swap = P25519, 1, 0, u, 1, 0
    for t in range(254, -1, -1):
        bit = k >> t & 1
        if swap ^ bit:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swap = bit
        a, b, c, d = x2 + z2, x2 - z2, x3 + z3, x3 - z3
        aa, bb, da, cb = a * a % p, b * b % p, d * a % p, c * b % p
        e = aa - bb
        x3, z3 = (da + cb) ** 2 % p, u * (da - cb) ** 2 % p
        x2, z2 = aa * bb % p, e * (aa + 121665 * e) % p
    if swap:
        x2, z2 = x3, z3
    return (x2 * pow(z2, p - 2, p) % p).to_bytes(32, "little")


class Key:
    def __init__(self, key):
        if len(key) != 32:
            raise ValueError("key")
        self.key, self.id = key, _mac(key, b"id")[:8]


def invitation(secret):
    """The key behind a QR code. The one that both keep is `_mac(key, b"pair")`."""
    return Key(hashlib.sha256(b"PinDown qr " + secret.encode("ascii")).digest())


# ---------------------------------------------------------------- a connection

class Forgotten(OSError):
    """The other device does not know this one any more."""


def _exactly(sock, n):
    data, got = bytearray(n), 0
    view = memoryview(data)
    while got < n:
        _until_there(sock)
        k = sock.recv_into(view[got:])
        if not k:
            raise OSError("closed")
        got += k
    return data


class Line:
    """A connection on which both sides have proven that they know the key. Messages: J (encrypted), D (data), E (end),
    F (a piece of a file that one device sends to the other, encrypted, see moves.py)."""

    def __init__(self, sock, key, hello, nonce, dialed):
        base = _mac(key, hello, nonce)
        self.sock, self.dialed, self.sent, self.got, self.lock = sock, dialed, 0, 0, threading.Lock()
        words = (b"up", b"up check", b"down", b"down check") if dialed else (b"down", b"down check", b"up", b"up check")
        self.mine, self.mine_check, self.theirs, self.theirs_check = (_mac(base, w) for w in words)
        self.base, self.files = base, [None, None]              # ciphers for files: ours, theirs

    def send(self, kind, data=b""):
        with self.lock:
            if kind == b"F":
                self.files[0] = self.files[0] or seal.Stream(_mac(self.base, b"up file" if self.dialed else b"down file"))
                data = self.files[0](self.sent, data)
            head = kind + struct.pack(">I", len(data))
            self.sock.sendall(b"".join((head, data, _mac(self.mine_check, struct.pack(">Q", self.sent), head, data)[:16])))
            self.sent += 1

    def pour(self, data):
        self.send(b"F", data)

    def say(self, what):
        with self.lock:
            number = self.sent
            data = _cipher(self.mine, number, json.dumps(what).encode())
            head = b"J" + struct.pack(">I", len(data))
            self.sock.sendall(head + data + _mac(self.mine_check, struct.pack(">Q", number), head, data)[:16])
            self.sent += 1

    def read(self):
        """The next (kind, data); a dict for J."""
        head = bytes(_exactly(self.sock, 5))
        n = struct.unpack(">I", head[1:])[0]
        if n > 1 << 20:
            raise OSError("bad message")
        view = memoryview(_exactly(self.sock, n + 16))
        if not hmac.compare_digest(_mac(self.theirs_check, struct.pack(">Q", self.got), head, view[:n])[:16], view[n:]):
            raise OSError("bad check")
        self.got += 1
        if head[:1] == b"F":
            self.files[1] = self.files[1] or seal.Stream(_mac(self.base, b"down file" if self.dialed else b"up file"))
            return b"F", self.files[1](self.got - 1, view[:n])
        if head[:1] != b"J":
            return head[:1], view[:n]
        what = json.loads(_cipher(self.theirs, self.got - 1, bytes(view[:n])))
        if not isinstance(what, dict):
            raise OSError("bad message")
        return b"J", what

    def hear(self):
        kind, what = self.read()
        if kind != b"J":
            raise OSError("bad message")
        return what

    def close(self):
        _hang_up(self.sock)


def _connect(address, seconds=4):
    host, _, port = address.partition(":")
    s = socket.create_connection((host, int(port or PORTS[0])), seconds)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s


def _first(addresses, seconds):
    """A connection to the first of these that answers, or None. All at once: where nobody answers, each takes its full time."""
    found, turn, left = [], threading.Condition(), [len(addresses)]

    def reach(a):
        try:
            s = _connect(a, seconds)
        except (OSError, ValueError):
            s = None
        with turn:
            left[0] -= 1
            if s and not found:
                found.append(s)
            elif s:
                s.close()
            turn.notify_all()
    for a in addresses:
        threading.Thread(target=reach, args=(a,), daemon=True).start()
    with turn:
        turn.wait_for(lambda: found or not left[0], seconds + 8)
        if not found:
            found.append(None)              # whoever comes now is too late
        return found[0]


def _dial(address, key):
    """Reach a paired device and check that it is the right one."""
    s = _connect(address)
    try:
        s.settimeout(SILENCE)
        hello = b"PND2" + key.id + secrets.token_bytes(16)
        s.sendall(hello)
        answer = bytes(_exactly(s, 32))
        if answer == bytes(32):
            raise Forgotten("forgotten")
        if not hmac.compare_digest(_mac(_mac(key.key, hello, answer[:16]), b"here")[:16], answer[16:]):
            raise OSError("not the same device")
        return Line(s, key.key, hello, answer[:16], True)
    except BaseException:
        _hang_up(s)
        raise


class _Contact:
    """A paired device that is there now."""

    def __init__(self, peer, line, hello, who, me):
        self.peer, self.line, self.who = peer, line, who
        self.run, self.helps = str(hello.get("run"))[:32], hello.get("helps") is True
        self.dialer = me if line.dialed else self.run
        self.no = str(hello.get("no") or "")[:20]
        self.roads = hello.get("roads") is True         # PinDown before 1.3 does not know about these
        self.files = hello.get("files") is True
        self.near = hello.get("near") is True


class _Part(io.RawIOBase):
    """A part of a file, through another device. Reads like the output of `curl -i`; starts with the first read."""

    def __init__(self, peers, contact, request):
        super().__init__()
        self.peers, self.contact, self.request = peers, contact, request
        self.line, self.rest, self.over = None, memoryview(b""), contact is None
        self.lock, self.came = threading.Lock(), threading.Event()

    def readable(self):
        return True

    def take(self, line):
        """The connection for this part. False if nobody wants it any more."""
        with self.lock:
            if self.over or self.line:
                return False
            self.line = line
        self.came.set()
        return True

    def _start(self):
        c = self.contact
        if c.line.dialed:
            line = _dial(c.who, self.peers.keys[c.peer])
            if not self.take(line):
                line.close()
                raise OSError("closed")
            line.say(self.request)
            return
        number = self.peers.expect(c.peer, self)
        try:
            c.line.say({**self.request, "n": number})
            if not self.came.wait(12):
                raise OSError("nobody came")
        finally:
            self.peers.expected.pop(number, None)

    def readinto(self, room):
        try:
            if not self.line and not self.over:
                self._start()
            while not self.rest:
                if self.over:
                    return 0
                kind, data = self.line.read()
                if kind not in (b"D", b"F"):        # the end, or a refusal
                    self.stop()
                    return 0
                self.rest = data
        except (OSError, ValueError, KeyError, AttributeError):         # to the download this is a lost connection
            return 0
        n = min(len(room), len(self.rest))
        room[:n], self.rest = self.rest[:n], self.rest[n:]
        return n

    def stop(self):
        with self.lock:
            self.over, line = True, self.line
        self.came.set()
        if line:
            line.close()


def _carry(line, sock, count=lambda n: None, stay=lambda: True):
    """Pass on what both ends say until both are done. `count` is told what comes in from `sock`."""
    def out():
        try:
            while (got := line.read())[0] == b"D":
                sock.sendall(got[1])
            sock.shutdown(socket.SHUT_WR)
        except (OSError, ValueError):
            _hang_up(sock)
    back = threading.Thread(target=out, daemon=True)
    back.start()
    try:
        while data := sock.recv(65536):
            if not stay():
                raise OSError("not any more")
            count(len(data))
            line.send(b"D", data)
        line.send(b"E")
        back.join()                             # it ends with the line, at the latest after SLOW seconds
    except (OSError, ValueError):
        pass
    _hang_up(sock)
    line.close()


# ---------------------------------------------------------------- this computer

_hosts = {}
LOCAL_OK = False                # for tests


def public(url):
    """The addresses behind a link if all are on the internet, else []. Nobody may look into another's home network."""
    try:
        p = urllib.parse.urlsplit(url)
        host, port = p.hostname or "", p.port or (443 if p.scheme.lower() == "https" else 80)
    except ValueError:
        return []
    found, when = _hosts.get((host, port), ([], 0))
    if time.time() - when > (300 if found else 10):
        try:
            found = list(dict.fromkeys(a[4][0].split("%")[0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
            if not LOCAL_OK and not all((a := ipaddress.ip_address(f)).is_global or a in FAKE for f in found):
                found = []
        except (OSError, ValueError, UnicodeError):
            found = []
        _hosts[host, port] = found, time.time()
    return found


def _battery_low():
    try:
        if core.WINDOWS:
            state = (ctypes.c_ubyte * 12)()
            return bool(ctypes.windll.kernel32.GetSystemPowerStatus(state)) and state[0] == 0 and state[2] < LOW
        if sys.platform == "darwin":
            out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
            left = re.search(r"(\d+)%", out)
            return "Battery Power" in out and bool(left) and int(left[1]) < LOW
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def _route():
    """The address with which this computer goes out to the internet. Sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("1.1.1.1", 9))
            return s.getsockname()[0]
        except OSError:
            return ""


def _mac_pays():
    """macOS knows which networks are a phone's hotspot and calls them expensive. True if it doesn't say."""
    try:
        way = re.search(r"interface: (\w+)", subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True, timeout=5).stdout)
        flags = re.search(r"eflags=\w+<([^>]*)>", subprocess.run(["ifconfig", "-v", way[1]], capture_output=True, text=True, timeout=5).stdout)
        return "EXPENSIVE" in flags[1].upper().split(",") or "CONSTRAINED" in flags[1].upper().split(",")
    except (OSError, TypeError, subprocess.SubprocessError):
        return True


def cost(here):
    """Why this computer must not download for another one, or "". `here`: its address on the line between the two."""
    out, phones = _route(), []
    if not out:
        return "none"
    ours = web.networks(phones)
    if out in phones or web.metered():
        return "metered"
    if ipaddress.ip_address(out) in web.IPHONE or out.startswith("192.168.43."):
        return "metered"
    if out == here:                     # both are on this very network: the bytes take the same line either way
        return ""
    return "metered" if sys.platform == "darwin" and _mac_pays() else "" if ours else "none"


def _name():
    return re.sub(r"\.(local|lan|home)$", "", platform.node())[:40] or "PinDown"


def _clean(text, usual=""):
    return re.sub(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", str(text or "")).strip()[:40] or usual


class _Caller:
    """Asks on every network this computer is in."""

    def __init__(self, places=None):
        self.fixed, self.socks = places, {}

    def places(self):
        """{own address: where a question reaches everybody}"""
        if self.fixed is not None:
            return self.fixed
        found = {n.address: str(n.network.broadcast_address) for n in web.networks()}
        if sys.platform == "darwin":    # looking up its own name takes long there
            return found
        try:                            # also two computers with a cable between them, without a router
            for a in socket.gethostbyname_ex(socket.gethostname())[2]:
                if not a.startswith("127."):
                    found.setdefault(a, "255.255.255.255")
        except OSError:
            pass
        return found

    def ask(self, question, ports, near=()):
        places = self.places()
        for a in set(self.socks) - set(places):
            self.socks.pop(a).close()
        for a, everybody in places.items():
            try:
                if a not in self.socks:
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((a, 0))
                    s.setblocking(False)
                    self.socks[a] = s
                for there in [(everybody, p) for p in ports] + [(h, int(p or PORTS[0])) for h, _, p in (n.partition(":") for n in near)]:
                    try:
                        self.socks[a].sendto(question, there)
                    except OSError:
                        pass
            except OSError:
                pass

    def answers(self):
        found = []
        for s in self.socks.values():
            for _ in range(200):
                try:
                    data, who = s.recvfrom(2048)
                    found.append((data, who[0]))
                except ConnectionError:         # Windows reports "nobody there" for an earlier question like this
                    continue
                except OSError:
                    break
        return found

    def close(self):
        for s in self.socks.values():
            s.close()
        self.socks = {}


# ---------------------------------------------------------------- everything together

class Peers:
    """Used by downloads like the other helpers: want(), look(), info(), fits(), open(). With `guest` it only asks for
    help: for the command line, which runs next to the program and must not take its place."""

    def __init__(self, path=None, guest=False, places=None, ports=PORTS, changed=lambda what, name: None):
        self.path = path or os.path.join(core.HOME, "peers.json")
        self.guest, self.ports, self.changed = guest, ports, changed
        self.run, self.name, self.share = secrets.token_hex(8), _name(), True
        self.lock = threading.RLock()
        self.caller = _Caller(places)
        self.contacts, self.expected, self.lost = [], {}, set()     # who is there; parts that wait; who has forgotten us
        self.next, self.away, self.dialing = {}, {}, set()          # peer -> when to try again, since when it is away
        self.questions, self.found, self.ring = [], {}, b""         # what was asked; computers that strangers can see
        self.sheet = self.wanted = 0.0
        self.invite = None                      # the secret in the QR code
        self.asked_wall = False, 0.0            # does the firewall block this program, and when that was read
        self.pairing, self.choice = None, threading.Event()
        self.server = self.ear = None
        self.port, self.running, self.closed = 0, False, False
        self.costs, self.cost = {}, cost
        self.strangers = threading.BoundedSemaphore(STRANGERS)
        self.busy, self.brought, self.rates, self.titles = {}, {}, {}, {}       # peer -> parts, bytes, bytes per second, title
        self.ways, self.asking = {}, threading.Lock()                           # peer -> connections for its torrents
        self.on_files = None                    # on_files(line, device): the other one sends files, see moves.py
        self.more = {}                          # what near.py answers: word of the protocol -> function(line, peer, request)
        self.id, self.peers, self.keys, usual = secrets.token_hex(8), {}, {}, 0
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            if re.fullmatch(r"[0-9a-f]{16}", saved["id"]):
                self.id = saved["id"]
            usual = saved.get("port") or 0
            for i, p in saved["peers"].items():
                self.keys[i] = Key(bytes.fromhex(p["key"]))
                self.peers[i] = {"name": _clean(p["name"], "PinDown"), "kind": p["kind"] if p["kind"] in KINDS else "windows",
                                 "key": p["key"], "at": [str(a) for a in p.get("at") or []][:6]}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        self.usual = usual if usual in ports else 0

    def _save(self):
        if self.guest:
            return
        with self.lock:
            data = {"id": self.id, "port": self.port or self.usual, "peers": self.peers}
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path + ".new", "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(self.path + ".new", self.path)
            except OSError:
                pass

    # ---- used by downloads

    @property
    def names(self):
        with self.lock:
            return {i: p["name"] for i, p in self.peers.items()}

    def want(self, seconds=20):
        """Somebody needs help: look for the devices that are away more often."""
        self.wanted = max(self.wanted, time.time() + seconds)
        self.start()

    def contact(self, peer):
        with self.lock:
            return next((c for c in reversed(self.contacts) if c.peer == peer and c.helps), None)

    def status(self, peer):
        """One key: how is this paired device?"""
        c = self.contact(peer)
        return REFUSED.get(c.no, "phone_ready") if c else "peer_again" if peer in self.lost else "peer_away"

    def look(self):
        """([device, ...], status key)"""
        states = {i: self.status(i) for i in self.names}
        ready = ["lan:" + i for i, s in states.items() if s == "phone_ready"]
        if ready or not states:
            return ready, "phone_ready" if ready else "phone_none"
        return [], next((s for s in states.values() if s != "peer_away"), "peer_away")

    def info(self, device):
        p = self.peers.get(device[4:]) or {}
        return {"name": p.get("name", ""), "kind": p.get("kind", "windows"), "phone_id": device[4:]}

    def fits(self, device, link, remote):
        return bool(re.match(r"https?://", link, re.I) and public(link))

    def open(self, device, url, lo, hi, headers=None):
        headers = {k: v for k, v in (headers or {}).items() if k.lower() in ("user-agent", "referer")}
        return Fetch(_Part(self, self.contact(device[4:]), {"do": "fetch", "url": url, "lo": lo, "hi": hi, "headers": headers}))

    def near(self):
        """The computers that are here and can say whether they have a file, see near.py."""
        with self.lock:
            return {c.peer: c for c in self.contacts if c.helps and c.near and c.peer in self.keys}

    def part(self, peer, request):
        """Something else that a paired computer sends over a connection of its own."""
        return _Part(self, self.contact(peer), request)

    def road(self, device):
        """For torrents, see roads.py."""
        c = self.contact(device[4:])
        return (lambda host, port: self.connect(device[4:], host, port)) if c and c.roads else None

    def connect(self, peer, host, port):
        """A connection to an address on the internet that leaves from the other computer. Returns a socket, or raises OSError."""
        part = _Part(self, self.contact(peer), {"do": "connect", "host": host, "port": port})
        try:
            if part.over:
                raise OSError("away")
            part._start()
            if not part.line.hear().get("ok"):
                raise OSError("no connection")
            part.line.sock.settimeout(SLOW)
            near, far = socket.socketpair()
        except (OSError, ValueError, KeyError, AttributeError):
            part.stop()
            raise OSError("no connection")
        threading.Thread(target=_carry, args=(part.line, far), daemon=True).start()
        return near

    def takes(self, peer):
        """Can this device receive files? None: it is not here."""
        c = self.contact(peer)
        return c.files if c else None

    def line(self, peer):
        """A connection for files to a device that is here. Raises OSError otherwise."""
        part = _Part(self, self.contact(peer), {"do": "files"})
        try:
            if part.over:
                raise OSError("away")
            part._start()
            part.line.sock.settimeout(30)
            return part.line
        except (OSError, ValueError, KeyError, AttributeError):
            part.stop()
            raise OSError("away")

    def begin(self, device, title):
        c = self.contact(device[4:])
        try:
            if c:
                c.line.say({"do": "begin", "title": title[:200]})
        except OSError:
            pass

    def expect(self, peer, part):
        number = secrets.randbits(48)
        self.expected[number] = peer, part
        return number

    def helping(self):
        """Whom does this computer help right now? [{"id", "name", "speed", "title"}]"""
        with self.lock:
            return [{"id": i, "name": self.peers[i]["name"], "speed": self.rates.get(i, 0), "title": self.titles.get(i, "")}
                    for i in self.peers if self.busy.get(i, 0) + self.ways.get(i, 0) > 0]

    # ---- helping others

    def refusal(self, line=None):
        """Why this computer does not help now, or ""."""
        if self.guest or not self.share:
            return "off"
        try:
            here = line.sock.getsockname()[0] if line else ""
        except OSError:
            here = ""
        why, when = self.costs.get(here, ("none", 0))
        if time.time() - when > 20:
            try:
                why = "low" if _battery_low() else self.cost(here)
            except Exception:               # whatever it was: no proof that it is free
                why = "metered"
            self.costs[here] = why, time.time()
        return why

    def _work(self, line, peer, request):
        """Download a part and pass it on as it comes."""
        url, lo, hi = request.get("url"), request.get("lo"), request.get("hi")
        headers = {k: v for k, v in (request.get("headers") or {}).items() if k in ("User-Agent", "Referer")
                   and isinstance(v, str) and len(v) < 8000 and not re.search(r"[\x00-\x1f\x7f]", v)}
        good = isinstance(url, str) and len(url) < 16000 and re.match(r"https?://[^\s\x00-\x1f]+$", url, re.I) \
            and isinstance(lo, int) and isinstance(hi, int) and 0 <= lo <= hi
        at = public(url) if good else []
        with self.lock:
            free = sum(self.busy.values()) < WORKS
            if free:
                self.busy[peer] = self.busy.get(peer, 0) + 1
        p = None
        try:
            if not free or not at or self.refusal(line):
                line.say({"no": self.refusal(line) or "link"})
                return
            core._keep_awake(True)
            where = urllib.parse.urlsplit(url)
            command = core.range_command("pc", url, lo, hi, {"User-Agent": core.UA, **headers})
            command[1:1] = ["-q", "--proto", "=http,https"]
            if not re.fullmatch(r"[\d.]+|.*:.*", where.hostname):       # the very addresses that were checked
                command[1:1] = ["-q", "--resolve", f"{where.hostname}:{where.port or (443 if where.scheme.lower() == 'https' else 80)}:"
                                + ",".join(f"[{a}]" if ":" in a else a for a in at)]
            p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=core.NO_WINDOW)
            while data := p.stdout.read1(core.limit.room(65536)):
                core.limit.take(len(data))          # what this computer fetches for others counts as well
                line.send(b"D", data)
                with self.lock:
                    self.brought[peer] = self.brought.get(peer, 0) + len(data)
                if self.closed or not self.share or peer not in self.peers:
                    return
            line.send(b"E")
        finally:
            with self.lock:
                if free:
                    self.busy[peer] -= 1
            if p:
                core._end(p)
                core._keep_awake(False)

    def _way(self, line, peer, request):
        """Open a connection for a torrent of the other computer and pass on what both ends say."""
        host, port = request.get("host"), request.get("port")
        good = isinstance(host, str) and roads.public(host, port)
        with self.lock:
            free = sum(self.ways.values()) < WAYS
            if free:
                self.ways[peer] = self.ways.get(peer, 0) + 1
        sock, asked = None, time.time()

        def stay():
            """These connections last long, so look again and again whether this computer may still help."""
            nonlocal asked
            if time.time() - asked > 5 and self.asking.acquire(blocking=False):     # one of them asks for all
                try:
                    asked = time.time()
                    self.refusal(line)
                finally:
                    self.asking.release()
            return self.share and not self.closed and peer in self.peers and not self._known_refusal(line)

        def count(n):
            core.limit.take(n)
            with self.lock:
                self.brought[peer] = self.brought.get(peer, 0) + n
        try:
            if not free or not good or self.refusal(line):
                line.say({"no": self.refusal(line) or "link"})
                return
            core._keep_awake(True)
            try:
                sock = socket.create_connection((host, port), 8)
            except OSError:
                line.say({"no": "link"})
                return
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            line.say({"ok": True})
            line.sock.settimeout(SLOW)
            _carry(line, sock, count, stay)
        finally:
            with self.lock:
                if free:
                    self.ways[peer] -= 1
            if sock:
                sock.close()
                core._keep_awake(False)

    def _known_refusal(self, line):
        """Like refusal, without asking the system."""
        try:
            return self.costs.get(line.sock.getsockname()[0], ("none", 0))[0]
        except OSError:
            return "none"

    # ---- lines that stay open

    def _hello(self, line):
        return {"do": "hello", "id": self.id, "name": self.name, "kind": KIND, "run": self.run, "helps": not self.guest,
                "no": self.refusal(line), "at": self.addresses(), "app": update.code(), "roads": not self.guest,
                "files": bool(self.on_files) and seal.possible(), "near": bool(self.more)}

    def addresses(self):
        return [f"{a}:{self.port}" for a in self.caller.places()][:4] if self.port else []

    def _follow(self, line, peer, hello, who):
        """Until the other one is gone."""
        c = _Contact(peer, line, hello, who, self.run)
        if hello.get("id") == self.id:
            return
        extra = []
        with self.lock:
            p = self.peers.get(peer)
            if not p or self.closed:                # closed: this line was on its way when the program ended
                return
            for old in [o for o in self.contacts if o.peer == peer and o.run == c.run]:
                if old.dialer != c.dialer and old.dialer < c.dialer:        # both have called: both keep the same one
                    return
                self.contacts.remove(old)
                extra.append(old)
            self.contacts.append(c)
            self.lost.discard(peer)
            self.away.pop(peer, None)
            if c.helps:
                before = dict(p)
                p["name"] = _clean(hello.get("name"), p["name"])
                p["kind"] = hello["kind"] if hello.get("kind") in KINDS else p["kind"]
                at = [a for a in hello.get("at") or () if isinstance(a, str) and re.fullmatch(r"[\d.]{7,15}:\d{1,5}", a)]
                port = at[0].partition(":")[2] if at else ""
                here = [who if line.dialed else f"{who}:{port}"] if line.dialed or port else []
                p["at"] = list(dict.fromkeys(here + at))[:6] or p["at"]
                if p != before:
                    self._save()
        for o in extra:
            o.line.close()
        try:
            while True:
                what = line.hear()
                do = what.get("do")
                if do == "ping":
                    c.no = str(what.get("no") or "")[:20]
                elif do == "begin":
                    self.titles[peer] = _clean(what.get("title"))
                    self.changed("begin", self.names.get(peer, ""))
                elif (do in ("fetch", "connect", "files") or do in self.more) and line.dialed:        # it cannot reach this computer, so bring it there
                    threading.Thread(target=self._bring, args=(c, what), daemon=True).start()
                elif do == "bye":
                    self._drop(peer)
                    return
        finally:
            with self.lock:
                if c in self.contacts:
                    self.contacts.remove(c)
                self.next[peer] = time.time() + 1

    def _bring(self, c, request):
        line = None
        try:
            line = _dial(c.who, self.keys[c.peer])
            line.say({"do": "data", "n": request.get("n")})
            {"connect": self._way, "files": self._files, **self.more}.get(request["do"], self._work)(line, c.peer, request)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        finally:
            if line:
                line.close()

    def _files(self, line, peer, request):
        if self.on_files:
            line.sock.settimeout(30)
            self.on_files(line, "lan:" + peer)

    def _call(self, peer, addresses):
        """Try to reach a device; stays as long as the line does."""
        try:
            for a in addresses:
                line = None
                try:
                    line = _dial(a, self.keys[peer])
                    line.say(self._hello(line))
                    hello = line.hear()
                    self._follow(line, peer, hello, a)
                    return
                except Forgotten:
                    self.lost.add(peer)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                finally:
                    if line:
                        line.close()
        finally:
            self.dialing.discard(peer)

    def _dial_soon(self, peer, addresses):
        with self.lock:
            if peer in self.dialing or peer not in self.peers or any(c.peer == peer for c in self.contacts) or not addresses:
                return
            self.dialing.add(peer)
        threading.Thread(target=self._call, args=(peer, list(addresses)), daemon=True).start()

    # ---- being reached

    def _listen(self):
        """TCP for connections and UDP for questions, on the same port."""
        if self.server or self.guest or self.closed:
            return
        for port in dict.fromkeys([self.usual or self.ports[0], *self.ports]):
            server = ear = None
            try:
                host = "127.0.0.1" if self.caller.fixed is not None else ""
                server = socket.create_server((host, port), backlog=64)
                ear = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                ear.bind((host, port))
            except OSError:
                for s in (server, ear):
                    if s:
                        s.close()
                continue
            self.server, self.ear, self.port = server, ear, port
            threading.Thread(target=self._accept, args=(server,), daemon=True).start()
            threading.Thread(target=self._answer, args=(ear,), daemon=True).start()
            return

    def _accept(self, server):
        while not self.closed:
            try:
                sock, who = server.accept()
            except OSError:
                if self.closed or self.server is not server:
                    return
                time.sleep(0.2)
                continue
            if self.closed or self.server is not server:        # a Mac may hand out one more
                sock.close()
                return
            if not self.strangers.acquire(blocking=False):
                sock.close()
                continue
            threading.Thread(target=self._meet, args=(sock, who[0]), daemon=True).start()

    def _key_for(self, id):
        with self.lock:
            for i, k in self.keys.items():
                if hmac.compare_digest(k.id, id):
                    return k, i
            if self.invite and time.time() < self.sheet:
                k = invitation(self.invite)
                if hmac.compare_digest(k.id, id):
                    return k, None
        return None, None

    def _meet(self, sock, who):
        strange, given = True, False
        try:
            sock.settimeout(8)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            start = bytes(_exactly(sock, 4))
            if start == b"PNDP":
                self._asked(sock, who)
                return
            if start != b"PND2":
                return
            hello = start + bytes(_exactly(sock, 24))
            key, peer = self._key_for(hello[4:12])
            if not key:
                sock.sendall(bytes(32))
                return
            nonce = secrets.token_bytes(16)
            sock.sendall(nonce + _mac(_mac(key.key, hello, nonce), b"here")[:16])
            line = Line(sock, key.key, hello, nonce, False)
            what = line.hear()                      # only now has the other one proven anything
            self.strangers.release()
            strange = False
            sock.settimeout(SILENCE)
            do = what.get("do")
            if not peer:
                self._invited(line, key, what, who)
            elif do == "hello":
                line.say(self._hello(line))
                self._follow(line, peer, what, who)
            elif do == "fetch":
                self._work(line, peer, what)
            elif do == "connect":
                self._way(line, peer, what)
            elif do == "files":
                self._files(line, peer, what)
            elif do in self.more:
                self.more[do](line, peer, what)
            elif do == "data":
                owner, part = self.expected.pop(what.get("n"), (None, None))
                given = owner == peer and part.take(line)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        finally:
            if strange:
                self.strangers.release()
            if not given:
                _hang_up(sock)

    def _answer(self, ear):
        """Tell those who may know that this computer is here."""
        while not self.closed:
            try:
                data, who = ear.recvfrom(512)
            except ConnectionError:
                continue
            except OSError:
                return
            reply = None
            if len(data) == 48 and data[:4] == b"PD?2":
                key, peer = self._key_for(data[4:12])
                if peer and data[12:16] != self._tag() and hmac.compare_digest(_mac(key.key, data[:32])[:16], data[32:]):
                    reply = b"PD:2" + _mac(key.key, b"here", data)[:16] + struct.pack(">H", self.port)
            elif len(data) == 12 and data[:4] == b"PD!2" and time.time() < self.sheet and data[4:] != self.ring:
                reply = b"PD=2" + data[4:] + json.dumps({"id": self.id, "name": self.name, "kind": KIND, "port": self.port}).encode()
            if reply:
                try:
                    ear.sendto(reply, who)
                except OSError:
                    pass

    def _tag(self):
        return hashlib.sha256(self.id.encode()).digest()[:4]

    # ---- finding them again

    def start(self):
        """Be there for the paired devices. Without any, nothing happens."""
        with self.lock:
            if not self.running and not self.closed and (self.peers or time.time() < self.sheet):
                self.running = True
                threading.Thread(target=self._keep, daemon=True).start()

    def _keep(self):
        pinged = rang = measured = 0.0
        counted = {}
        while not self.closed:
            now = time.time()
            with self.lock:
                if not self.peers and now > self.sheet and not self.pairing:        # nobody left: leave the network alone
                    self._deaf()
                    self.running = False
                    return
                peers = {i: dict(p) for i, p in self.peers.items()}
                there = {c.peer for c in self.contacts}
                contacts = list(self.contacts)
            self._listen()
            if now - pinged > PING:
                pinged = now
                for c in contacts:
                    # In a thread of its own: a line that is stuck must not hold up the others.
                    threading.Thread(target=self._ping, args=(c,), daemon=True).start()
            for i, p in peers.items():
                if i in there or now < self.next.get(i, 0):
                    continue
                gone = now - self.away.setdefault(i, now)
                self.next[i] = now + (SOON if now < self.wanted or gone < 120 or now < self.sheet else LATER)
                if p["kind"] in ("iphone", "ipad") or i not in self.keys:       # these call by themselves
                    continue
                q = b"PD?2" + self.keys[i].id + self._tag() + secrets.token_bytes(16)
                q += _mac(self.keys[i].key, q)[:16]
                self.questions = [(i, q), *self.questions[:63]]
                self.caller.ask(q, self.ports, p["at"])
                self._dial_soon(i, p["at"])
            if now < self.sheet and now - rang > 2:
                rang, self.ring = now, secrets.token_bytes(8)
                self.caller.ask(b"PD!2" + self.ring, self.ports)
            for data, who in self.caller.answers():
                self._heard(data, who, now)
            if now - measured >= 1:
                with self.lock:
                    self.rates = {i: (n - counted.get(i, n)) / (now - measured) for i, n in self.brought.items()}
                    counted, measured = dict(self.brought), now
            time.sleep(0.25)

    def _ping(self, c):
        try:
            c.line.say({"do": "ping", "no": self.refusal(c.line)})
        except OSError:
            c.line.close()

    def _heard(self, data, who, now):
        if len(data) == 22 and data[:4] == b"PD:2":
            for i, q in self.questions:
                if i in self.keys and hmac.compare_digest(_mac(self.keys[i].key, b"here", q)[:16], data[4:20]):
                    self._dial_soon(i, [f"{who}:{struct.unpack('>H', data[20:])[0]}"])
                    return
        elif data[:12] == b"PD=2" + self.ring and self.ring and len(self.found) < 20:
            try:
                d = json.loads(data[12:])
                if d["id"] != self.id and re.fullmatch(r"[0-9a-f]{16}", d["id"]) and 0 < int(d["port"]) < 65536:
                    self.found[d["id"]] = {"address": f"{who}:{int(d['port'])}", "name": _clean(d.get("name"), "PinDown"),
                                           "kind": d["kind"] if d.get("kind") in KINDS else "windows", "seen": now}
            except (ValueError, KeyError, TypeError):
                pass

    def _deaf(self):
        for s in (self.server, self.ear):
            if s:
                s.close()
        self.server = self.ear = None
        self.caller.close()

    # ---- the sheet "Add a device"

    def nearby(self):
        """Call it every second or so while the sheet is open: {"name", "found": [{"address", "name", "kind"}], "pairing", "note"}"""
        now = time.time()
        with self.lock:
            if now > self.sheet:
                self.found, self.invite, self.opened = {}, None, now
            self.sheet = now + SHEET
            self.invite = self.invite or secrets.token_urlsafe(18)
            there = {c.peer for c in self.contacts}
            found = [{"address": f["address"], "name": f["name"], "kind": f["kind"]} for i, f in sorted(self.found.items(), key=lambda f: f[1]["name"])
                     if now - f["seen"] < 7 and i not in there]
        self.start()
        return {"name": self.name, "found": found, "pairing": dict(self.pairing) if self.pairing else None,
                "note": "web_offline" if not self.caller.places() else "web_blocked" if self._blocked() else "",
                "address": next(iter(self.addresses()), "").partition(":")[0], "long": now - self.opened > 20}

    opened = 0.0                                # since when the sheet is open

    def _blocked(self):
        """Reading the rules of the firewall takes a while, so not every second."""
        if time.time() - self.asked_wall[1] > 10:
            self.asked_wall = web.firewall_blocks(), time.time()
        return self.asked_wall[0]

    def nearby_end(self):
        self.sheet, self.invite = 0.0, None
        self.answer(False)
        if self.pairing and self.pairing["state"] in ("done", "failed"):        # told once is enough
            self.pairing = None

    def code(self):
        """The QR code for the PinDown app on an iPhone."""
        at = self.addresses()
        if not self.invite or not at:
            return ""
        return qr.svg("pindown://pair?" + urllib.parse.urlencode({"k": self.invite, "a": ",".join(at[:3]), "n": self.name[:24]}, safe=":,"))

    def answer(self, yes):
        """The user has compared the digits."""
        p = self.pairing
        if p and p["state"] == "code":
            p["state"] = "wait" if yes else "failed"
            self.choice.set()

    def ask(self, address):
        """Pair with a computer that `nearby()` has found, or one at an address the user typed."""
        address = str(address).strip()
        if re.fullmatch(r"[\w.-]+(:\d{1,5})?", address, re.A) and self._begin():
            threading.Thread(target=self._pair, args=(address,), daemon=True).start()
            return True
        return False

    def _begin(self):
        with self.lock:
            if self.pairing and self.pairing["state"] in ("busy", "code", "wait"):
                return False
            self.choice = threading.Event()
            self.pairing = {"state": "busy", "name": "", "kind": "", "code": ""}
            return True

    def _fail(self, note):
        self.pairing = {**(self.pairing or {}), "state": "failed", "note": note}

    def _pair(self, address):
        """The side that asks. It commits to its key before it sees the other one, so nobody in between can choose the digits."""
        sock = None
        try:
            sock = _first([address] if ":" in address else [f"{address}:{p}" for p in self.ports], 4)
            if not sock:
                return self._fail("peer_unreachable")
            sock.settimeout(10)
            mine, nonce = secrets.token_bytes(32), secrets.token_bytes(16)
            opened = _x25519(mine) + nonce
            sock.sendall(b"PNDP" + hashlib.sha256(b"PinDown commit" + opened).digest())
            theirs = bytes(_exactly(sock, 48))
            if theirs == bytes(48):
                return self._fail("peer_closed")
            sock.sendall(opened)
            self._compare(sock, _x25519(mine, theirs[:32]), opened, theirs, True, sock.getpeername()[0])
        except (OSError, ValueError, KeyError, TypeError):
            self._fail("peer_unreachable")
        finally:
            _hang_up(sock)

    def _asked(self, sock, who):
        """The side that is asked."""
        promise = bytes(_exactly(sock, 32))
        if time.time() > self.sheet or not self._begin():
            sock.sendall(bytes(48))
            return
        try:
            mine = secrets.token_bytes(32)
            ours = _x25519(mine) + secrets.token_bytes(16)
            sock.sendall(ours)
            theirs = bytes(_exactly(sock, 48))
            if not hmac.compare_digest(hashlib.sha256(b"PinDown commit" + theirs).digest(), promise):
                raise OSError("changed its mind")
            self._compare(sock, _x25519(mine, theirs[:32]), theirs, ours, False, who)
        except (OSError, ValueError, KeyError, TypeError):
            self._fail("peer_failed")

    def _compare(self, sock, shared, first, second, dialed, who):
        """Both show the same digits, and the user says yes on both."""
        if not any(shared):
            raise OSError("bad key")
        base = _mac(hashlib.sha256(b"PinDown pair 2" + shared).digest(), first, second)
        line, key = Line(sock, base, b"", b"", dialed), _mac(base, b"key")
        line.say(self._hello(None))
        hello = line.hear()
        peer = hello.get("id")
        if not isinstance(peer, str) or not re.fullmatch(r"[0-9a-f]{16}", peer) or peer == self.id:
            raise OSError("bad id")
        self.pairing.update(name=_clean(hello.get("name"), "PinDown"), kind=hello["kind"] if hello.get("kind") in KINDS else "windows",
                            code="%06d" % (int.from_bytes(_mac(base, b"digits")[:8], "big") % 1000000), state="code")
        theirs, turn = [], threading.Event()
        sock.settimeout(DECIDE + 5)

        def listen():
            try:
                theirs.append(line.hear().get("do"))
            except (OSError, ValueError):
                theirs.append("gone")
            turn.set()
        threading.Thread(target=listen, daemon=True).start()
        end, said = time.time() + DECIDE, False
        while time.time() < end and not self.closed:
            if self.choice.is_set() and not said:
                said = True
                line.say({"do": "yes" if self.pairing["state"] == "wait" else "no"})
                if self.pairing["state"] != "wait":
                    return self._fail("")
            if turn.is_set() and theirs[0] != "yes":
                return self._fail("peer_refused" if theirs[0] == "no" else "peer_failed")
            if said and turn.is_set():
                self._keep_peer(peer, key, hello, who)
                self.pairing = {**self.pairing, "state": "done"}
                return
            time.sleep(0.05)
        self._fail("peer_failed")

    def _keep_peer(self, peer, key, hello, who):
        with self.lock:
            at = [a for a in hello.get("at") or () if isinstance(a, str) and re.fullmatch(r"[\d.]{7,15}:\d{1,5}", a)]
            here = [f"{who}:{at[0].partition(':')[2]}"] if at else []
            self.peers[peer] = {"name": _clean(hello.get("name"), "PinDown"), "kind": hello["kind"] if hello.get("kind") in KINDS else "windows",
                                "key": key.hex(), "at": list(dict.fromkeys(here + at))[:6]}
            self.keys[peer] = Key(key)
            self.lost.discard(peer)
            self.next[peer] = 0
            old = [c for c in self.contacts if c.peer == peer]      # with the key from before
        for c in old:
            c.line.close()
        self._save()
        self.changed("paired", self.peers[peer]["name"])
        self.start()

    def _invited(self, line, key, hello, who):
        """An iPhone has scanned the QR code."""
        peer = hello.get("id")
        if hello.get("do") != "hello" or not isinstance(peer, str) or not re.fullmatch(r"[0-9a-f]{16}", peer) or peer == self.id:
            return
        with self.lock:
            if not self.invite or invitation(self.invite).id != key.id:     # good for one device only
                return
            self.invite = secrets.token_urlsafe(18)
        self._keep_peer(peer, _mac(key.key, b"pair"), hello, who)
        line.say(self._hello(line))

    def forget(self, device):
        """Unpair. The other device is told if it is there; otherwise it learns that when it calls."""
        peer = device.split(":")[-1]
        for c in [c for c in list(self.contacts) if c.peer == peer]:
            try:
                c.line.say({"do": "bye"})
            except OSError:
                pass
        self._drop(peer)

    def _drop(self, peer):
        with self.lock:
            self.peers.pop(peer, None)
            self.keys.pop(peer, None)
            self.lost.discard(peer)
            old = [c for c in self.contacts if c.peer == peer]
        self._save()
        for c in old:
            c.line.close()

    def close(self):
        with self.lock:
            self.closed, contacts = True, list(self.contacts)
        self.choice.set()
        for c in contacts:
            c.line.close()
        for _, part in list(self.expected.values()):
            part.stop()
        self._deaf()
