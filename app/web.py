"""iPhones, iPads and everything else with a browser help through a web page, without an app.

The computer shows a QR code; it leads to a small page that this program serves on the local network. The page
fetches parts of the file itself, over the device's own Wi-Fi connection, and passes them on through a WebSocket.

No mobile data, ever: a page can't see which network the phone uses, so it has to prove that it goes out through
the same line as the computer (see `_Line`). Without a fresh proof it fetches nothing.

What protects the connection: every device has a secret. It is in the part of the address after "#", which browsers
never send. Both sides prove that they know it, messages are encrypted, every block of data carries a check value.
What doesn't: the page itself arrives over plain http, because no phone would trust a certificate made by this
computer. Someone who can change traffic inside the local network could change the page. They could then see
the links of helped downloads and send wrong data (found where the site publishes a checksum), nothing else:
the page can't ask this computer for anything."""
import base64
import ctypes
import hashlib
import hmac
import http.client
import http.server
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import socketserver
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import core, qr

PORTS = range(47340, 47350)
LETTERS = "abcdefghijkmnpqrstuvwxyz23456789"
LINGER = 25                     # seconds to keep listening after the last download
RETURN = 10 * 60                # and for a page that was open a moment ago
SHEET = 20                      # the QR code is worthless this many seconds after `joining()` was last called
SILENCE = 10                    # a page that says nothing for so long is asleep
WINDOW = 3 << 20                # bytes on their way per request, so that neither side fills its memory
PROOF = 25                      # seconds a passed network check counts; the page repeats it every 10
SPAN = 32 << 20                 # and bytes the page may fetch until the next one
UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
FILES = {"/": ("join.html", "text/html; charset=utf-8"), "/join.js": ("join.js", "text/javascript; charset=utf-8"),
         "/work.js": ("join-work.js", "text/javascript; charset=utf-8"), "/ball.js": ("join-ball.js", "text/javascript; charset=utf-8"),
         "/inter.woff2": ("fonts/Inter.woff2", "font/woff2"),
         "/awake.mp4": ("awake.mp4", "video/mp4"), "/icon.png": ("icon.png", "image/png")}
RULES = "default-src 'none'; script-src 'self'; worker-src 'self'; style-src 'unsafe-inline'; font-src 'self'; " \
        "media-src 'self'; img-src 'self' data:; connect-src * ws:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def _mac(key, *parts):
    m = hmac.new(key, digestmod=hashlib.sha256)
    for p in parts:
        m.update(p)
    return m.digest()


def _cipher(key, number, data):
    pad = b"".join(_mac(key, struct.pack(">QQ", number, i)) for i in range((len(data) + 31) // 32))
    return bytes(a ^ b for a, b in zip(data, pad))


def _new_code():
    return "".join(secrets.choice(LETTERS) for _ in range(26))


class _Key:
    def __init__(self, code):
        self.code = code
        self.key = hashlib.sha256(b"PinDown web " + code.encode("ascii")).digest()
        self.id = _mac(self.key, b"id")[:8]


# ---------------------------------------------------------------- the networks of this computer

class _Address(ctypes.Structure):
    pass


_Address._fields_ = [("next", ctypes.POINTER(_Address)), ("address", ctypes.c_char * 16), ("mask", ctypes.c_char * 16),
                     ("context", ctypes.c_uint32)]


class _Adapter(ctypes.Structure):
    pass


_Adapter._fields_ = [("next", ctypes.POINTER(_Adapter)), ("combo", ctypes.c_uint32), ("name", ctypes.c_char * 260),
                     ("description", ctypes.c_char * 132), ("length", ctypes.c_uint32), ("physical", ctypes.c_ubyte * 8),
                     ("index", ctypes.c_uint32), ("type", ctypes.c_uint32), ("dhcp", ctypes.c_uint32),
                     ("current", ctypes.c_void_p), ("addresses", _Address), ("gateways", _Address), ("server", _Address),
                     ("wins", ctypes.c_int), ("wins1", _Address), ("wins2", _Address), ("from_", ctypes.c_int64),
                     ("until", ctypes.c_int64)]


class Network:
    def __init__(self, address, network, gateway="", kind="wifi"):
        self.address, self.kind = address, kind
        self.network, self.gateway = ipaddress.ip_network(network, False), gateway


IPHONE = ipaddress.ip_network("172.20.10.0/28")         # what a computer gets from an iPhone's hotspot


def adapters():
    """What Windows knows about its adapters for IPv4: (_Adapter, MIB_IF_ROW2 as bytes) of each."""
    helper, size = ctypes.windll.iphlpapi, ctypes.c_uint32(32768)
    room = ctypes.create_string_buffer(size.value)
    code = helper.GetAdaptersInfo(room, ctypes.byref(size))
    if code == 111:                         # more room needed
        room = ctypes.create_string_buffer(size.value)
        code = helper.GetAdaptersInfo(room, ctypes.byref(size))
    if code:
        return
    a = ctypes.cast(room, ctypes.POINTER(_Adapter))
    while a:
        d = a.contents
        a = d.next
        row = ctypes.create_string_buffer(1352)
        struct.pack_into("<I", row, 8, d.index)
        if not helper.GetIfEntry2(row):
            yield d, row


def networks(phones=None):
    """The networks a phone can be in together with this computer, the likeliest first. Real adapters with a router only:
    no VPN, no virtual machines, no network that this computer has opened itself, no phone that shares its mobile data.
    `phones`: a list that gets the addresses on phones that do that."""
    if sys.platform == "darwin":
        from . import mac
        found = [Network(*n) for n in mac.networks() if ipaddress.ip_address(n[0]) not in IPHONE]
        if found:
            return found
    if not core.WINDOWS:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))     # sends nothing, only picks the way out
            a = s.getsockname()[0]
            return [Network(a, a + "/24")] if not a.startswith("127.") and ipaddress.ip_address(a) not in IPHONE else []
        except OSError:
            return []
        finally:
            s.close()
    found = []
    for d, row in adapters():
        if d.type not in (6, 71) or struct.unpack_from("<I", row, 1156)[0] != 1:
            continue
        real = row.raw[1152] & 1
        words = row.raw[542:1056].decode("utf-16-le", "replace").split("\0")[0]
        # Hyper-V and network bridges put the address of a real adapter on a virtual one.
        if re.search("NDIS|Apple Mobile", words):
            if phones is not None:
                phones.append(d.addresses.address.decode())
            continue
        if not (real or re.search("Hyper-V|Bridge", words)):
            continue
        gateway, at = d.gateways.address.decode(), d.addresses
        while True:
            try:
                n = Network(at.address.decode(), f"{at.address.decode()}/{at.mask.decode()}", gateway, "wifi" if d.type == 71 else "cable")
                if ipaddress.ip_address(gateway) in n.network and gateway != "0.0.0.0" and ipaddress.ip_address(n.address) not in IPHONE \
                        and not n.address.startswith(("127.", "169.254.")):
                    found.append((not real, d.type != 71, n))
            except ValueError:
                pass
            if not at.next:
                break
            at = at.next.contents
    return [n for _, _, n in sorted(found, key=lambda f: f[:2])]


def metered():
    """Is this computer itself on a line that costs by use, such as a phone's hotspot? True as well if Windows doesn't say."""
    if not core.WINDOWS:
        return False
    ole = ctypes.windll.ole32
    began = ole.CoInitializeEx(None, 0)
    try:
        guid = lambda s: (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(s).bytes_le)
        p, cost = ctypes.c_void_p(), ctypes.c_uint32()
        if ole.CoCreateInstance(guid("dcb00c01-570f-4a9b-8d69-199fdba5723b"), None, 23,
                                guid("dcb00008-570f-4a9b-8d69-199fdba5723b"), ctypes.byref(p)):
            return True
        table = ctypes.cast(ctypes.cast(p, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        bad = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(table[3])(p, ctypes.byref(cost), None)
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(p)
        return bool(bad) or cost.value & 0xFFFF != 1            # 1: unrestricted
    except OSError:
        return True
    finally:
        if began in (0, 1):
            ole.CoUninitialize()


def firewall_blocks():
    """Did somebody answer Windows' question about this program with "Cancel"? Windows then remembers a "no"."""
    if not core.WINDOWS:
        return False
    import winreg
    me = {os.path.normcase(os.path.realpath(p)) for p in (sys.executable, getattr(sys, "_base_executable", None)) if p}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters"
                                                       r"\FirewallPolicy\FirewallRules") as k:
            for i in range(winreg.QueryInfoKey(k)[1]):
                rule = str(winreg.EnumValue(k, i)[1])
                if "|Action=Block|Active=TRUE|Dir=In|" in rule and "|Protocol=17|" not in rule:
                    app = re.search(r"\|App=([^|]+)", rule)
                    if app and os.path.normcase(os.path.expandvars(app.group(1))) in me:
                        return True
    except OSError:
        pass
    return False


class _Line:
    """Do a page and this computer use the same internet line?

    Both ask the same public service for the address they are seen with: Cloudflare (1.1.1.1) or ipify. The request
    says nothing else. The IPv4 addresses must be equal. For IPv6 the network part must be equal, or neither has it;
    this catches a mobile network that happens to share its IPv4 address. Anything unclear counts as "no"."""

    ASK4 = ("https://1.1.1.1/cdn-cgi/trace", "https://1.0.0.1/cdn-cgi/trace", "https://api4.ipify.org/")
    ASK6 = ("https://[2606:4700:4700::1111]/cdn-cgi/trace", "https://api6.ipify.org/")
    KEEP = 60

    def __init__(self):
        self.lock, self.known, self.cost = threading.Lock(), {}, (0.0, True)

    def fetch(self, url, source):
        """Never through a proxy, and from the address the page has reached."""
        p = urllib.parse.urlsplit(url)
        kind = http.client.HTTPSConnection if p.scheme == "https" else http.client.HTTPConnection
        c = kind(p.hostname, p.port, timeout=4, source_address=(source, 0) if source else None,
                 **({"context": ssl.create_default_context()} if p.scheme == "https" else {}))
        try:
            c.request("GET", p.path or "/", headers={"User-Agent": core.UA})
            r = c.getresponse()
            return r.read(2000).decode("ascii", "replace") if r.status == 200 else ""
        except (OSError, ValueError, http.client.HTTPException):
            return ""
        finally:
            c.close()

    @staticmethod
    def read(text, version):
        m = re.search(r"^ip=(\S+)$", text, re.M) or re.fullmatch(r"\s*(\S+)\s*", text)
        try:
            a = ipaddress.ip_address(m.group(1))
            return a if a.version == version and a.is_global else None
        except (AttributeError, ValueError):
            return None

    def mine(self, url, version, source):
        with self.lock:
            when, a = self.known.get((url, source), (0, None))
        if time.time() - when < (self.KEEP if a or version == 6 else 5):
            return a
        a = self.read(self.fetch(url, source if version == 4 else None), version)
        with self.lock:
            self.known[url, source] = time.time(), a
        return a

    def same(self, said, source):
        """`said`: {"at": address of the service, "v4": its answer to the page, "v6": the answer over IPv6 or ""}.
        True, False, or None if it can't be known."""
        if time.time() - self.cost[0] > 30:
            self.cost = time.time(), metered()
        if self.cost[1]:
            return False
        if said.get("at") not in self.ASK4:
            return None
        theirs, ours = self.read(str(said.get("v4"))[:2000], 4), self.mine(said["at"], 4, source)
        if not theirs or not ours:
            return None
        if theirs != ours:
            return False
        theirs = self.read(str(said.get("v6"))[:2000], 6)
        ours = next((a for a in (self.mine(u, 6, source) for u in self.ASK6) if a), None)
        if not theirs and not ours:
            return True
        return bool(theirs and ours and int(theirs) >> 64 == int(ours) >> 64)


# ---------------------------------------------------------------- one request to a page

class _Stream(io.RawIOBase):
    """What a page fetches. Reads like the output of `curl -i`."""

    def __init__(self, link, number, url, lo, hi):
        super().__init__()
        self.link, self.number, self.url, self.lo, self.hi = link, number, url, lo, hi
        self.turn = threading.Condition()
        self.parts, self.waiting, self.head, self.over = [], 0, None, False
        self.rest, self.taken, self.told = memoryview(b""), 0, 0

    def readable(self):
        return True

    def give(self, part):
        """From the page: the head (a dict), data, or None at the end."""
        with self.turn:
            if part is None or self.over:
                self.over = True
            elif isinstance(part, dict):
                self.head = self.head or part
                self.parts.append(part)
            else:
                self.waiting += len(part)
                if self.waiting > 3 * WINDOW:       # it ignores the limit
                    self.over = True
                else:
                    self.parts.append(part)
            self.turn.notify_all()

    def _start(self, head):
        code = head.get("code")
        code = code if isinstance(code, int) and 100 <= code <= 999 else 0
        lines = [f"HTTP/1.1 {code or 'none'} -"]
        span = head.get("range")
        if code == 206 and not span:
            # Many sites don't let pages see this header. The page has checked the length;
            # the computer has asked the site for the full size itself.
            size = self.link.web.size_of(self.url)
            span = size and f"bytes {self.lo}-{self.hi}/{size}"
        for name, value in (("Content-Range", span), ("ETag", head.get("etag"))):
            if isinstance(value, str) and re.fullmatch(r"[\x20-\x7e]{1,300}", value):
                lines.append(f"{name}: {value}")
        return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")

    def readinto(self, room):
        if not self.rest:
            with self.turn:
                if not self.parts and not self.over:
                    self.turn.wait_for(lambda: self.parts or self.over, 20)
                if not self.parts:
                    return 0                # the end, or nothing for too long: a lost connection
                part = self.parts.pop(0)
                if not isinstance(part, dict):
                    self.waiting -= len(part)
            if isinstance(part, dict):
                part = self._start(part)
            else:
                self.taken += len(part)
                if self.taken - self.told > WINDOW // 8:
                    self.told = self.taken
                    self.link.say({"do": "more", "n": self.number, "to": self.taken})
            self.rest = memoryview(part)
        n = min(len(room), len(self.rest))
        room[:n] = self.rest[:n]
        self.rest = self.rest[n:]
        return n


class _Fetch:
    """Looks like the subprocess the download engine expects."""

    def __init__(self, stream):
        self.stream = stream
        self.stdout = io.BufferedReader(stream, 262144)

    def poll(self):
        return 0 if self.stream.over else None

    def kill(self):
        s = self.stream
        with s.turn:
            s.over = True
            s.parts.clear()
            s.turn.notify_all()
        if s.link:
            s.link.drop(s)

    def wait(self):
        self.kill()
        return 0


# ---------------------------------------------------------------- one open page

class _Gone(Exception):
    pass


class _Link:
    def __init__(self, web, sock, stream, address, port):
        self.web, self.sock, self.file, self.address = web, sock, stream, address
        self.origin = f"http://{address}:{port}"
        self.lock = threading.Lock()
        self.sent = self.got = self.next = 0
        self.streams, self.id = {}, None
        self.agent, self.simple, self.willing, self.proven, self.checking = "", False, False, 0.0, False
        self.refused, self.site = {}, 0.0       # host -> [failures, when]; when a site did not allow pages

    @property
    def ready(self):
        """The person has agreed, and the network check has passed a moment ago."""
        return self.willing and time.time() - self.proven < PROOF

    # WebSocket frames

    def _exactly(self, n):
        data = self.file.read(n)
        if len(data) != n:
            raise _Gone
        return data

    def message(self, limit):
        whole = []
        while True:
            a, b = self._exactly(2)
            n = b & 127
            if n > 125:
                n = int.from_bytes(self._exactly(2 if n == 126 else 8), "big")
            if n > limit or not b & 128:
                raise _Gone
            mask = self._exactly(4)
            data = self._exactly(n)
            long = int.from_bytes((mask * (n // 4 + 1))[:n], "little")
            data = (int.from_bytes(data, "little") ^ long).to_bytes(n, "little")
            kind = a & 15
            if kind == 8:
                raise _Gone
            if kind == 9:
                with self.lock:
                    self.frame(10, data[:125])
            if kind > 7:
                continue
            whole.append(data)
            limit -= n
            if a & 128:
                return b"".join(whole)

    def frame(self, kind, data):
        n = len(data)
        head = bytes([128 | kind, n]) if n < 126 else struct.pack(">BBH", 128 | kind, 126, n) if n < 65536 else \
            struct.pack(">BBQ", 128 | kind, 127, n)
        self.sock.sendall(head + data)

    # Messages of PinDown

    def greet(self):
        hello = self.message(64)
        if len(hello) != 28 or hello[:4] != b"PDW1":
            raise _Gone
        key = self.web.key_for(hello[4:12])
        if not key:
            self.frame(8, struct.pack(">H", 4001))
            raise _Gone
        nonce = secrets.token_bytes(16)
        base = _mac(key.key, hello, nonce)
        self.frame(2, nonce + _mac(base, b"here")[:16])
        self.up, self.up_check, self.down, self.down_check = \
            (_mac(base, w) for w in (b"up", b"up check", b"down", b"down check"))
        return key

    def say(self, what):
        """Send something to the page. Never raises: a lost page is noticed by the reader."""
        try:
            with self.lock:
                data = b"J" + _cipher(self.down, self.sent, json.dumps(what).encode())
                data += _mac(self.down_check, struct.pack(">Q", self.sent), data)[:16]
                self.sent += 1
                self.frame(2, data)
        except (OSError, ValueError):
            self.end()

    def hear(self):
        """The next message: a dict, or (number, data)."""
        data = self.message(1 << 20)
        body = memoryview(data)[:-16]
        if len(data) < 17 or not hmac.compare_digest(_mac(self.up_check, struct.pack(">Q", self.got), body)[:16], data[-16:]):
            raise _Gone
        self.got += 1
        if data[:1] == b"D":
            return struct.unpack(">I", body[1:5])[0], body[5:]
        what = json.loads(_cipher(self.up, self.got - 1, bytes(body[1:])))
        if not isinstance(what, dict):
            raise _Gone
        return what

    def run(self):
        try:
            key = self.greet()
            while True:
                what = self.hear()
                if isinstance(what, tuple):
                    s = self.streams.get(what[0])
                    if s:
                        s.give(what[1])
                    continue
                do, s = what.get("do"), self.streams.get(what.get("n"))
                if do == "info":
                    self.agent = re.sub(r"[^\x20-\x7e]", "", str(what.get("agent")))[:400]
                    self.simple, self.willing = what.get("simple") is True, what.get("ready") is True
                    if not self.id:
                        self.web.welcome(self, key, str(what.get("name")))
                    if not self.willing:
                        self.halt()
                elif do == "ping":
                    self.say({"do": "pong", "site": time.time() - self.site < 15, **self.web.progress})
                elif do == "line" and not self.checking:
                    self.checking = True            # asking the service takes a moment; data must go on meanwhile
                    threading.Thread(target=self.check, args=(what,), daemon=True).start()
                elif do == "head" and s:
                    self.refused.pop(urllib.parse.urlsplit(s.url).hostname, None)
                    s.give(what)
                elif do == "end" and s:
                    if what.get("why") == "refused" and not s.head:
                        r = self.refused.setdefault(urllib.parse.urlsplit(s.url).hostname, [0, 0])
                        r[0], r[1] = r[0] + 1, time.time()
                    self.streams.pop(s.number, None)
                    s.give(None)
        except (_Gone, OSError, ValueError, TypeError):
            pass
        finally:
            self.end()
            self.web.left(self)

    def check(self, said):
        try:
            same = self.web.line.same(said, self.address)
        except Exception:                           # whatever it was: no proof
            same = None
        self.checking = False
        if same is not True:
            self.proven = 0.0
            self.halt()
        self.say({"do": "line", "same": same, "seconds": PROOF, "bytes": SPAN})
        if same is True:                            # after telling the page, so that no request arrives before the news
            self.proven = time.time()

    def fetch(self, url, lo, hi):
        with self.lock:
            self.next += 1
            s = self.streams[self.next] = _Stream(self, self.next, url, lo, hi)
        self.say({"do": "fetch", "n": s.number, "url": url, "lo": lo, "hi": hi})
        return s

    def drop(self, s):
        if self.streams.pop(s.number, None):
            self.say({"do": "stop", "n": s.number})

    def halt(self):
        for s in list(self.streams.values()):
            s.give(None)
            self.drop(s)

    def end(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        for s in list(self.streams.values()):
            s.give(None)
        self.streams.clear()


# ---------------------------------------------------------------- the server

class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    request_queue_size = 64
    daemon_threads = True
    allow_reuse_address = not core.WINDOWS      # on Windows this would let others take the port as well

    def __init__(self, web, network, port):
        self.web, self.network = web, network
        super().__init__((network.address, port), _Handler)
        threading.Thread(target=self.serve_forever, args=(0.2,), daemon=True).start()

    def verify_request(self, request, client):
        # Only from the local network, and not from a phone that gives this computer its internet.
        a, me = ipaddress.ip_address(client[0]), ipaddress.ip_address(self.network.address)
        return (a in self.network.network or a.is_private and me.is_private) and client[0] != self.network.gateway \
            and threading.active_count() < 400

    def handle_error(self, *a):
        pass


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = SILENCE
    disable_nagle_algorithm = True

    def log_message(self, *a):
        pass

    def version_string(self):
        return "PinDown"

    def _reply(self, code, body=b"", **headers):
        self.send_response(code)
        for k, v in {"Content_Length": str(len(body)), "Connection": "close", "Cache_Control": "no-store",
                     "X_Content_Type_Options": "nosniff", "Referrer_Policy": "no-referrer",
                     "Content_Security_Policy": RULES, **headers}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.close_connection = True
        self.wfile.write(body)

    def do_GET(self):
        # The Host check stops web pages that point their own name at this computer.
        if self.headers.get("Host") != "%s:%d" % self.server.server_address:
            return self._reply(404)
        path = self.path.split("?")[0]
        if path == "/link":
            return self._link()
        if path not in FILES:
            return self._reply(404)
        if path == "/":
            self.server.web.visited = time.time()
        name, kind = FILES[path]
        with open(os.path.join(UI, name), "rb") as f:
            body = f.read()
        span = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")      # Safari insists on this for video
        if span and int(span[1]) < len(body):
            lo, hi = int(span[1]), min(int(span[2] or len(body)), len(body) - 1)
            return self._reply(206, body[lo:hi + 1], Content_Type=kind, Accept_Ranges="bytes",
                               Content_Range=f"bytes {lo}-{hi}/{len(body)}")
        self._reply(200, body, Content_Type=kind, Accept_Ranges="bytes")

    def _link(self):
        link = _Link(self.server.web, self.connection, self.rfile, *self.server.server_address)
        key = self.headers.get("Sec-WebSocket-Key") or ""
        if self.headers.get("Origin") != link.origin or (self.headers.get("Upgrade") or "").lower() != "websocket" or not key:
            return self._reply(403)
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", base64.b64encode(hashlib.sha1(
            key.encode() + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode())
        self.end_headers()
        self.close_connection = True
        link.run()


class _Site:
    """Whether pages may fetch a link, asked by the computer the way the page would ask."""

    def __init__(self):
        self.done, self.when = threading.Event(), time.time()
        self.size, self.simple, self.strict, self.sure = 0, False, False, False


class Web:
    """`join()` opens the door for new devices; `want()` and `look()` are for downloads."""

    def __init__(self, path=None, ways=None, line=None):
        self.path = path or os.path.join(core.HOME, "web.json")
        self.fixed, self.line = ways, line or _Line()       # both for tests: listen only here, ask only there
        self.lock = threading.RLock()
        self.wanted = self.sheet = self.visited = self.opened = self.back = 0.0
        self.code, self.fresh = None, []    # the QR code's key, and who has joined with it
        self.links, self.sites, self.servers = {}, {}, {}
        self.progress = {}
        self.port, self.running, self.closed = 0, False, False
        self.blocked = False
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            self.known = {i: {"key": _Key(str(d["code"])), "name": str(d["name"])[:40], "seen": float(d["seen"])}
                          for i, d in saved["devices"].items() if time.time() - d["seen"] < 90 * 86400}
            self.port = saved["port"] if saved["port"] in PORTS else 0
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.known = {}

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"port": self.port, "devices": {i: {"code": d["key"].code, "name": d["name"], "seen": int(d["seen"])}
                                                          for i, d in self.known.items()}}, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    # ---- the sheet with the QR code

    def join(self, way=0):
        """Start waiting for new devices: {"url", "svg", "code", "network", "ways"}, or {"note"} if it can't work here.
        `way` picks another network if the computer is in several. Call `joining()` every second or so meanwhile."""
        if metered() and not self.fixed:
            return {"note": "web_metered"}
        with self.lock:
            now = time.time()
            if not self.code or now > self.sheet:
                self.code, self.fresh, self.opened, self.visited = _Key(_new_code()), [], now, 0.0
            self.sheet = now + SHEET
            self.blocked = firewall_blocks()
            self._listen()
            self._start()
            ways = [w for w in self._ways() if w.address in self.servers]
            if not ways:
                return {"note": "web_offline"}
            w = ways[way % len(ways)]
            url = f"http://{w.address}:{self.port}/#{self.code.code}"
            return {"url": url, "svg": qr.svg(url), "code": self.code.code, "network": w.kind, "ways": len(ways)}

    def joining(self):
        """While the sheet is open: {"note", "devices": [ids that have joined]}."""
        with self.lock:
            now = time.time()
            if self.code and now <= self.sheet:
                self.sheet = now + SHEET
            waited = now - self.opened
            wide = any(w.network.prefixlen < 23 for w in self._ways())      # a campus, a hotel, an office
            done = any(self.links[i[4:]].ready for i in self.fresh if i[4:] in self.links)
            note = "connected" if done else "web_opening" if self.fresh or self.visited else \
                "web_blocked" if self.blocked else "web_apart" if waited > (20 if wide else 45) else \
                "web_allow" if waited > 10 else "web_scan"
            return {"note": note, "devices": list(self.fresh)}

    def join_end(self):
        """The sheet was closed: its code is worth nothing from now on."""
        with self.lock:
            self.code, self.sheet = None, 0.0

    def forget(self, device):
        with self.lock:
            self.known.pop(device[4:], None)
            self._save()
        link = self.links.get(device[4:])
        if link:
            link.end()

    # ---- used by downloads

    def want(self, seconds=8):
        with self.lock:
            self.wanted = max(self.wanted, time.time() + seconds)
            if self.known:
                self._start()

    def look(self):
        """([device, ...], status key)"""
        links = list(self.links.items())
        ready = ["web:" + i for i, l in links if l.ready]
        if ready:
            return ready, "phone_ready"
        return [], "web_none" if not self.known else "web_line" if any(l.willing for _, l in links) else "web_away"

    def info(self, device):
        known = self.known.get(device[4:])
        # Browsers open at most six connections to one site.
        return {"name": known["name"] if known else "", "kind": "web", "phone_id": device[4:], "connections": 6}

    def fits(self, device, link, remote):
        """May this page fetch this link? Asks the site once and remembers it; waits three seconds at most."""
        l = self.links.get(device[4:])
        if not l or remote.private or not remote.ranges:
            return False
        count, when = l.refused.get(urllib.parse.urlsplit(link).hostname, (0, 0))
        site = self._ask(link, l)
        site.done.wait(3)
        ok = site.size == remote.size and (site.simple and l.simple or site.strict) and \
            not (count > 2 and time.time() - when < 600)
        if site.done.is_set() and site.sure and not ok:
            l.site = time.time()            # the page then says why it isn't helping
        return ok

    def open(self, device, url, lo, hi, headers=None):
        l = self.links.get(device[4:])
        if l and l.ready:
            return _Fetch(l.fetch(url, lo, hi))
        s = _Stream(None, 0, url, lo, hi)
        s.over = True
        return _Fetch(s)

    def tell(self, fraction=None, left=None):
        """Optional: how far the download is and the seconds left, for the pages to show."""
        self.progress = {"fraction": fraction, "left": left}

    def close(self):
        self.closed = True
        for l in list(self.links.values()):
            l.say({"do": "bye"})
            l.end()
        end = time.time() + 3
        while self.running and time.time() < end:
            time.sleep(0.05)

    # ---- which sites allow it

    def _ask(self, url, link=None):
        place = urllib.parse.urlsplit(url)._replace(query="", fragment="").geturl()
        with self.lock:
            s = self.sites.get(place)
            if s and time.time() - s.when < (900 if s.sure or not s.done.is_set() else 15):
                return s
            for old in [k for k, v in self.sites.items() if time.time() - v.when > 900]:
                del self.sites[old]
            s = self.sites[place] = _Site()
        threading.Thread(target=self._probe, args=(s, url, link), daemon=True).start()
        return s

    def _probe(self, s, url, link):
        origin = link.origin if link else "http://192.168.0.2:47340"
        headers = {"User-Agent": link and link.agent or core.UA, "Origin": origin, "Accept": "*/*",
                   "Accept-Encoding": "gzip, deflate, br"}

        def ask(method, more):
            try:
                return core._opener.open(urllib.request.Request(url, method=method, headers={**headers, **more}), timeout=8)
            except urllib.error.HTTPError as e:
                return e
        try:
            with ask("GET", {"Range": "bytes=0-0"}) as r:
                span = re.fullmatch(r"bytes 0-0/(\d+)", r.headers.get("Content-Range") or "")
                if r.status == 206 and span and (r.headers.get("Content-Encoding") or "identity") == "identity":
                    s.size, s.simple = int(span[1]), r.headers.get("Access-Control-Allow-Origin") in ("*", origin)
            if s.simple:                # Safari before 16 asks the site for permission first
                with ask("OPTIONS", {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "range"}) as r:
                    allowed = {w.strip().lower() for w in (r.headers.get("Access-Control-Allow-Headers") or "").split(",")}
                    s.strict = 200 <= r.status < 300 and bool(allowed & {"range", "*"}) and \
                        r.headers.get("Access-Control-Allow-Origin") in ("*", origin)
            s.sure = True
        except (OSError, ValueError, http.client.HTTPException):
            pass
        s.done.set()

    def size_of(self, url):
        s = self._ask(url)
        s.done.wait(10)
        return s.size

    # ---- pages that come and go

    def key_for(self, id):
        with self.lock:
            if self.code and time.time() <= self.sheet and hmac.compare_digest(self.code.id, id):
                return self.code
            return next((d["key"] for d in self.known.values() if hmac.compare_digest(d["key"].id, id)), None)

    def welcome(self, link, key, name):
        with self.lock:
            id = next((i for i, d in self.known.items() if d["key"] is key), None)
            if not id:                              # new: from now on it has a secret of its own
                id, own = secrets.token_hex(4), _Key(_new_code())
                name = re.sub(r"[^\w .+-]", "", name).strip()[:30] or "Browser"
                taken = {d["name"] for d in self.known.values()}
                name = next(n for n in [name, *(f"{name} {i}" for i in range(2, 99))] if n not in taken)
                self.known[id] = {"key": own, "name": name, "seen": time.time()}
                for old in sorted(self.known, key=lambda i: self.known[i]["seen"])[:-20]:
                    del self.known[old]
                link.say({"do": "own", "code": own.code})
            if self.code and "web:" + id not in self.fresh:
                self.fresh.append("web:" + id)
            self.known[id]["seen"] = time.time()
            self._save()
            before = self.links.get(id)
            link.id = id
            self.links[id] = link
            name = self.known[id]["name"]
        if before:
            before.end()
        link.say({"do": "welcome", "name": name, "ask4": self.line.ASK4, "ask6": self.line.ASK6})

    def left(self, link):
        with self.lock:
            if link.id and self.links.get(link.id) is link:
                del self.links[link.id]
                self.back = time.time() + RETURN

    # ---- listening, only while it is needed

    def _ways(self):
        return self.fixed or networks()

    def _listen(self):
        ways = {w.address: w for w in self._ways()}
        for a in set(self.servers) - set(ways):
            self._stop(a)
        for port in [self.port] if self.servers else dict.fromkeys([self.port or PORTS[0], *PORTS]):
            for a in set(ways) - set(self.servers):
                try:
                    self.servers[a] = _Server(self, ways[a], port)
                    self.port = port
                except OSError:
                    pass
            if self.servers:
                return

    def _stop(self, address):
        s = self.servers.pop(address)
        s.shutdown()
        s.server_close()

    def _start(self):
        if not self.running and not self.closed:
            self.running = True
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        looked = 0.0
        while True:
            with self.lock:
                now = time.time()
                if self.closed or not (self.links or now < self.sheet or
                                       self.known and now < max(self.wanted + LINGER, self.back)):
                    for a in list(self.servers):
                        self._stop(a)
                    self.running = False
                    return
                if now - looked > 5:            # networks change
                    looked = now
                    self._listen()
            time.sleep(0.3)
