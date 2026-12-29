"""An iPhone or iPad helps over its USB cable, with nothing installed on it.

Why a cable: many campus networks keep devices apart, so the phone can't hand anything to the computer over Wi-Fi.
How: Apple's own USB service on this computer leads to Safari's Web Inspector on the phone. A page in Safari fetches
parts of the file over the phone's Wi-Fi, and the bytes come back through the inspector, over the cable.

    usbmux (127.0.0.1:27015) -> lockdown (pairing, TLS) -> com.apple.webinspector -> a page in Safari -> fetch()

No mobile data, ever: see `Proof`. What can't be proven is not fetched.
Only a page that was opened for this purpose is used. The phone lists the addresses of all open pages in one message;
everything but our own page is thrown away on arrival (see `Inspector._listing`) and is never kept, shown or logged.
The pairing keys stay in memory (see `_tls`)."""
import binascii
import collections
import concurrent.futures
import ctypes
import hashlib
import http.client
import io
import ipaddress
import json
import os
import plistlib
import re
import secrets
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import uuid

from . import core

MUX = ("127.0.0.1", 27015)
SAFARI = "com.apple.mobilesafari"
# Where the page can be: in Safari, or in the small browser that comes up over the Camera or the code scanner.
BROWSERS = (SAFARI, "com.apple.SafariViewService")
HOME = "example.com"            # the page the user opens for PinDown: short to type, and it has no rules of its own
STEP = 256 << 10                # bytes per block inside the page
BITE = 1 << 20                  # bytes per answer over the cable
FLIGHT = 4                      # questions on their way at the same time
ROOM = 12 << 20                 # bytes a page may hold for one request before it waits
LINGER = 25
ENOUGH = 3                      # packets of our own network check that must be seen on Wi-Fi
PROOF = 25                      # seconds a passed network check counts
AGAIN = 12                      # it is repeated this often while the phone downloads


class Trouble(Exception):
    """`key` says what is wrong; `check.py` and the interface have a sentence for each."""

    def __init__(self, key, detail=""):
        super().__init__(f"{key} {detail}".strip())
        self.key, self.detail = key, detail


def _exactly(sock, n):
    data = bytearray(n)
    view, got = memoryview(data), 0
    while got < n:
        k = sock.recv_into(view[got:])
        if not k:
            raise OSError("closed")
        got += k
    return bytes(data)


# ---------------------------------------------------------------- Apple's USB service on this computer

def _mux(message, keep=False):
    """One question to the USB service. With `keep`, returns the open connection too."""
    try:
        s = socket.create_connection(MUX, 3)
    except OSError:
        raise Trouble("no_driver") from None
    try:
        s.settimeout(6)
        body = plistlib.dumps({"ClientVersionString": "PinDown", "ProgName": "PinDown", "kLibUSBMuxVersion": 3, **message})
        s.sendall(struct.pack("<4I", 16 + len(body), 1, 8, 1) + body)
        n = struct.unpack("<4I", _exactly(s, 16))[0] - 16
        if not 0 <= n < 1 << 24:
            raise ValueError
        answer = plistlib.loads(_exactly(s, n))
    except (OSError, ValueError, plistlib.InvalidFileException):
        s.close()
        raise Trouble("driver_silent") from None
    if keep:
        return answer, s
    s.close()
    return answer


def devices():
    """[(number, serial)] of what is on a cable. Devices that Apple's service reaches over Wi-Fi don't count."""
    found = _mux({"MessageType": "ListDevices"}).get("DeviceList") or []
    return [(d["DeviceID"], d["Properties"]["SerialNumber"]) for d in found
            if d.get("Properties", {}).get("ConnectionType") == "USB"]


def _dial(device, port):
    # The port travels in network byte order inside a little-endian world.
    answer, s = _mux({"MessageType": "Connect", "DeviceID": device, "PortNumber": socket.htons(port)}, keep=True)
    if answer.get("Number") != 0:
        s.close()
        raise Trouble("phone_gone" if answer.get("Number") == 2 else "refused", str(answer.get("Number")))
    s.settimeout(15)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s


# ---------------------------------------------------------------- pairing and TLS

def _tls(record):
    """Python reads certificates only from files. The key must not touch the disk, so it goes through named pipes."""
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    c.check_hostname, c.verify_mode = False, ssl.CERT_NONE      # the phone shows a certificate made for this pairing
    c.minimum_version = ssl.TLSVersion.TLSv1
    c.set_ciphers("ALL:!aNULL:!eNULL:@SECLEVEL=0")              # older phones sign with SHA-1
    c.options |= 0x4                                            # and don't know secure renegotiation
    parts = [record["HostCertificate"], record["HostPrivateKey"]]
    if not core.WINDOWS:
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            names = [os.path.join(d, n) for n in "ck"]
            for n, p in zip(names, parts):
                with open(os.open(n, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as f:
                    f.write(p)
            c.load_cert_chain(*names)
        return c
    import _winapi
    names, threads = [rf"\\.\pipe\pindown-{secrets.token_hex(16)}" for _ in parts], []
    for name, data in zip(names, parts):
        # outbound, first of its name; bytes; one instance; nobody from outside this computer
        h = _winapi.CreateNamedPipe(name, 2 | 0x80000, 0x8, 1, 65536, 65536, 0, 0)

        def serve(h=h, data=data):
            try:
                try:
                    _winapi.ConnectNamedPipe(h)
                except OSError as e:
                    if e.winerror != 535:           # already connected
                        raise
                _winapi.WriteFile(h, data)
                ctypes.windll.kernel32.FlushFileBuffers(ctypes.c_void_p(h))
            except OSError:
                pass
            finally:
                _winapi.CloseHandle(h)
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        threads.append(t)
    try:
        c.load_cert_chain(*names)
    finally:
        for name, t in zip(names, threads):         # if nobody read a pipe, its thread still waits
            if t.is_alive():
                try:
                    open(name, "rb").close()
                except OSError:
                    pass
    return c


class Lockdown:
    """The phone's front desk: answers questions and starts services for computers it trusts."""

    def __init__(self, device):
        self.device, serial = device
        self.sock = None
        saved = _mux({"MessageType": "ReadPairRecord", "PairRecordID": serial}).get("PairRecordData")
        if not saved:
            raise Trouble("not_trusted")
        record = plistlib.loads(saved)
        try:
            self.context = _tls(record)
        except (ssl.SSLError, OSError, KeyError) as e:
            raise Trouble("bad_record", type(e).__name__) from None
        self.sock = _dial(self.device, 62078)
        try:
            answer = self.ask("StartSession", HostID=record["HostID"], SystemBUID=record["SystemBUID"])
            if answer.get("EnableSessionSSL"):
                self.sock = self.context.wrap_socket(self.sock)
        except (OSError, KeyError) as e:
            self.close()
            raise Trouble("tls", str(e)[:120]) from None
        except Trouble:
            self.close()
            raise

    def ask(self, what, **more):
        body = plistlib.dumps({"Label": "PinDown", "Request": what, **more})
        try:
            self.sock.sendall(struct.pack(">I", len(body)) + body)
            n = struct.unpack(">I", _exactly(self.sock, 4))[0]
            answer = plistlib.loads(_exactly(self.sock, n))
        except (OSError, ValueError, plistlib.InvalidFileException):
            raise Trouble("phone_silent", what) from None
        error = answer.get("Error")
        if error:
            key = {"PasswordProtected": "locked", "InvalidHostID": "not_trusted", "PairingDialogResponsePending": "not_trusted",
                   "UserDeniedPairing": "not_trusted", "InvalidPairRecord": "not_trusted"}.get(error, "lockdown")
            raise Trouble(key, str(error))
        return answer

    def get(self, key, domain=None):
        """One value, or None where this phone has no answer."""
        try:
            return self.ask("GetValue", Key=key, **({"Domain": domain} if domain else {})).get("Value")
        except Trouble as e:
            if e.key == "phone_silent":
                raise
            return None

    def service(self, name):
        answer = self.ask("StartService", Service=name)
        s = _dial(self.device, answer["Port"])
        try:
            return self.context.wrap_socket(s) if answer.get("EnableServiceSSL") else s
        except OSError as e:
            s.close()
            raise Trouble("tls", str(e)[:120]) from None

    def close(self):
        if self.sock:
            self.sock.close()


# ---------------------------------------------------------------- which network does the phone use?

class Watch:
    """Counts the phone's packets per network interface for a moment (com.apple.pcapd).

    en0 is Wi-Fi, pdp_ip0 mobile data. The phone offers no filter, it sends all its packets. Of each we read the name
    of the interface and compare the two IPv4 addresses with that of our own check; then it is thrown away. Only
    counts per interface remain. It runs for about two seconds per check."""

    def __init__(self, lockdown, probes=("1.1.1.1", "1.0.0.1")):
        self.probes = {ipaddress.ip_address(p).packed for p in probes}
        self.all, self.ours, self.over = collections.Counter(), collections.Counter(), False
        self.sock = lockdown.service("com.apple.pcapd")
        self.sock.settimeout(1)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        data = bytearray()
        while not self.over:
            try:
                got = self.sock.recv(65536)
            except TimeoutError:
                continue
            except OSError:
                return
            if not got:
                return
            data += got
            while len(data) >= 4:
                n = struct.unpack(">I", data[:4])[0]
                if len(data) < 4 + n:
                    break
                try:
                    packet = plistlib.loads(bytes(data[4:4 + n]))
                    if isinstance(packet, bytes):
                        self._packet(packet)
                except (ValueError, struct.error, plistlib.InvalidFileException):
                    pass
                del data[:4 + n]

    def _packet(self, p):
        # header size (4), version (1), length (4), type (1), unit (2), direction (1), family (4), link header (4), trailer (4), name (16)
        size, before = struct.unpack(">I", p[:4])[0], struct.unpack(">I", p[17:21])[0]
        name = p[25:41].split(b"\0")[0].decode("ascii", "replace")
        if name and not name[-1].isdigit():             # iOS 27 says "en" and 0, not "en0"
            name += str(struct.unpack(">H", p[10:12])[0])
        if not re.fullmatch(r"[a-z_]+\d+", name):
            name = "?"
        self.all[name] += 1
        ip = p[size + before:size + before + 20]
        if len(ip) == 20 and ip[0] >> 4 == 4 and (ip[12:16] in self.probes or ip[16:20] in self.probes):
            self.ours[name] += 1

    @property
    def mobile(self):
        return any(n.startswith("pdp_ip") for n in list(self.all))

    def stop(self):
        """True: our check went over Wi-Fi and nothing used mobile data. False: something did. None: can't be said."""
        self.over = True
        self.thread.join(3)
        self.sock.close()
        if self.mobile:
            return False
        ours = {n for n in self.ours if not n.startswith(("utun", "ipsec", "lo"))}
        return True if ours == {"en0"} and self.ours["en0"] >= ENOUGH else None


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


class Proof:
    """May the phone fetch? Only if both hold:

    * It goes out through the same internet line as this computer: a public service (Cloudflare, 1.1.1.1) sees both
      with the same IPv4 address, and the same IPv6 network if there is one. Mobile data has another address.
    * The packets of this very check were seen on Wi-Fi, none on an unknown interface, and nothing at all on mobile
      data (see `Watch`). A phone that doesn't offer watching doesn't help.

    The user is also told to switch on airplane mode and then Wi-Fi. No value on the phone tells us about it reliably."""

    ASK4 = "https://1.1.1.1/cdn-cgi/trace"
    ASK6 = "https://[2606:4700:4700::1111]/cdn-cgi/trace"

    def __init__(self, lockdown=None):
        self.lockdown = lockdown
        self.why, self.packets = "", {}

    @staticmethod
    def read(text, version):
        m = re.search(r"^ip=(\S+)$", text or "", re.M)
        try:
            a = ipaddress.ip_address(m.group(1))
            return a if a.version == version and a.is_global else None
        except (AttributeError, ValueError):
            return None

    @staticmethod
    def mine(url):
        """Never through a proxy: the phone doesn't use the computer's proxy either."""
        p = urllib.parse.urlsplit(url)
        kind = http.client.HTTPSConnection if p.scheme == "https" else http.client.HTTPConnection
        c = kind(p.hostname, p.port, timeout=4)
        try:
            c.request("GET", p.path, headers={"User-Agent": core.UA})
            return c.getresponse().read(2000).decode("ascii", "replace")
        except (OSError, http.client.HTTPException):
            return ""
        finally:
            c.close()

    def check(self, page):
        """True or False; `why` is a key: same_line, no_answer, other_line, mobile, unclear, metered."""
        if metered():
            self.why = "metered"
            return False
        self.wire, watch = None, None
        try:
            watch = self.lockdown and Watch(self.lockdown)
        except (Trouble, OSError):
            pass
        if not watch:                       # no evidence, no download
            self.why = "unclear"
            return False
        time.sleep(0.8)                     # first only look: if mobile data is in use, not even the question is sent
        if watch.mobile:
            self.wire, self.why, self.packets = watch.stop(), "mobile", dict(watch.all)
            return False
        ask = "(async()=>{const g=u=>fetch(u,{cache:'no-store',credentials:'omit',signal:AbortSignal.timeout(4000)})" \
              ".then(r=>r.text()).catch(()=>'');return await Promise.all([g(%s),g(%s)])})()" % (json.dumps(self.ASK4), json.dumps(self.ASK6))
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            ours = [pool.submit(self.mine, u) for u in (self.ASK4, self.ASK6)]
            try:
                theirs = page.later(ask, 9)
                end = time.time() + 3               # the phone hands packets over in batches
                while sum(watch.ours.values()) < ENOUGH and time.time() < end:
                    time.sleep(0.05)
            finally:
                wire = watch.stop()
                self.packets = dict(watch.all)
            ours = [f.result() for f in ours]
        self.wire = wire
        a, b = self.read(theirs[0], 4), self.read(ours[0], 4)
        c, d = self.read(theirs[1], 6), self.read(ours[1], 6)
        if wire is False:
            self.why = "mobile"
        elif not a or not b:
            self.why = "no_answer"
        elif not wire:
            self.why = "unclear"
        elif a != b or bool(c) != bool(d) or c and int(c) >> 64 != int(d) >> 64:
            self.why = "other_line"
        else:
            self.why = "same_line"
            return True
        return False


# ---------------------------------------------------------------- the web inspector

class Inspector:
    """Messages with the phone's web inspector service. One thread does all reading and writing, because one TLS
    connection must not be used by two threads at once."""

    def __init__(self, sock, home=None, mark=None):
        """`mark`: take the page whose address ends in "#mark" (opened with the QR code), else one that was typed in,
        without any ending. Never one with another ending: it belongs to another computer."""
        self.sock, self.home, self.mark, self.me = sock, home or HOME, mark, str(uuid.uuid4()).upper()
        self.apps, self.lists, self.pages = {}, {}, {}
        self.coded, self.asked = set(), 0.0         # apps that show the page with our code; when they were last asked
        self.turn = threading.Condition()
        self.queue, self.over, self.heard = collections.deque(), False, False
        self.half = b""
        self.got = 0                                # bytes that came over the cable
        sock.setblocking(False)
        self.bell, self.ring = socket.socketpair()
        self.bell.setblocking(False)
        threading.Thread(target=self._run, daemon=True).start()
        self.tell("_rpc_reportIdentifier:")
        self.tell("_rpc_getConnectedApplications:")

    def tell(self, what, **more):
        body = plistlib.dumps({"__selector": what, "__argument": {"WIRConnectionIdentifierKey": self.me, **more}}, fmt=plistlib.FMT_BINARY)
        with self.turn:
            if self.over:
                raise Trouble("inspector_closed")
            self.queue.append(struct.pack(">I", len(body)) + body)
        try:
            self.ring.send(b"!")
        except OSError:
            pass

    def _run(self):
        data, out = bytearray(), memoryview(b"")
        need, wants_write = 4, False
        try:
            while not self.over:
                readable, _, _ = select.select([self.sock, self.bell], [self.sock] if out and wants_write else [], [], 1)
                if self.bell in readable:
                    try:
                        self.bell.recv(4096)
                    except BlockingIOError:
                        pass
                while True:                         # everything that is there
                    try:
                        got = self.sock.recv(262144)
                    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                        break
                    if not got:
                        return
                    self.got += len(got)
                    data += got
                    while len(data) >= need:
                        if need == 4:
                            need = 4 + struct.unpack(">I", data[:4])[0]
                            if need > 1 << 27:
                                raise ValueError("bad message")
                            continue
                        message = bytes(memoryview(data)[4:need])
                        del data[:need]
                        need = 4
                        self._message(plistlib.loads(message))
                while True:
                    if not out:
                        with self.turn:
                            out = memoryview(self.queue.popleft() if self.queue else b"")
                        if not out:
                            break
                    try:
                        out = out[self.sock.send(out):]
                        wants_write = False
                    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                        wants_write = True
                        break
        except (OSError, ValueError, plistlib.InvalidFileException):
            pass
        finally:
            with self.turn:
                self.over = True
                self.turn.notify_all()
            self.sock.close()
            for p in list(self.pages.values()):
                p.lost()

    def _message(self, m):
        if "WIRPartialMessageKey" in m:             # very old phones split long messages
            self.half += m["WIRPartialMessageKey"]
            return
        if "WIRFinalMessageKey" in m:
            whole, self.half = self.half + m["WIRFinalMessageKey"], b""
            m = plistlib.loads(whole)
        what, a = m.get("__selector"), m.get("__argument") or {}
        self.heard = True
        if what == "_rpc_applicationSentData:":
            page = self.pages.get(a.get("WIRDestinationKey"))
            if page:
                page.heard(a.get("WIRMessageDataKey") or a.get("WIRRawDataKey") or b"", a.get("WIRMessageDataTypeKey", ""))
            return
        with self.turn:
            if what == "_rpc_reportConnectedApplicationList:":
                self.apps = {k: self._app(v) for k, v in (a.get("WIRApplicationDictionaryKey") or {}).items()}
            elif what in ("_rpc_applicationConnected:", "_rpc_applicationUpdated:"):
                self.apps[a.get("WIRApplicationIdentifierKey")] = self._app(a)
            elif what == "_rpc_applicationDisconnected:":
                self.apps.pop(a.get("WIRApplicationIdentifierKey"), None)
                self.lists.pop(a.get("WIRApplicationIdentifierKey"), None)
            elif what == "_rpc_applicationSentListing:":
                self._listing(a.get("WIRApplicationIdentifierKey"), a.get("WIRListingKey") or {})
            self.turn.notify_all()

    @staticmethod
    def _app(a):
        return {"bundle": a.get("WIRApplicationBundleIdentifierKey"), "host": a.get("WIRHostApplicationIdentifierKey"),
                "active": a.get("WIRIsApplicationActiveKey")}

    def _listing(self, app, listing):
        """Keeps the numbers of our own pages and forgets the rest."""
        mine, typed = [], []
        for p in listing.values():
            if p.get("WIRTypeKey") in ("WIRTypeWebPage", "WIRTypeWeb", "WIRTypePage"):
                u = urllib.parse.urlsplit(str(p.get("WIRURLKey")))
                if (u.hostname or "").removeprefix("www.") == self.home:
                    if self.mark in (None, u.fragment):
                        mine.append(p.get("WIRPageIdentifierKey"))
                    elif not u.fragment and u.path in ("", "/"):
                        typed.append(p.get("WIRPageIdentifierKey"))
        self.lists[app] = sorted(mine, reverse=True) + typed         # the page that was opened last comes first
        (self.coded.add if mine and self.mark else self.coded.discard)(app)

    def safari(self, seconds=4):
        """The names under which the BROWSERS take part; raises if the inspector says nothing."""
        end = time.time() + seconds
        with self.turn:
            while time.time() < end and not self.over:
                found = [k for k, v in self.apps.items() if v["bundle"] in BROWSERS]
                if found:
                    return found + [k for k, v in self.apps.items() if v["host"] in found and k not in found]
                self.turn.wait(0.3)
            if self.heard and not self.over:
                raise Trouble("no_safari")
            raise Trouble("inspector_off")

    def find(self, seconds=4):
        """(app, page number) of the page that was opened for PinDown."""
        end = time.time() + seconds
        while time.time() < end:
            apps = self.safari(max(1, end - time.time()))
            for app in apps:
                self.tell("_rpc_forwardGetListing:", WIRApplicationIdentifierKey=app)
            with self.turn:
                self.turn.wait_for(lambda: all(a in self.lists for a in apps) or self.over, 1)
                best = self._best()
                if best:
                    return best
        raise Trouble("no_page")

    def _best(self):
        """Of several such pages: one with our code, then one in the app that is in front."""
        held = [a for a, pages in self.lists.items() if pages]
        if not held:
            return None
        app = max(held, key=lambda a: (a in self.coded, bool(self.apps.get(a, {}).get("active"))))
        return app, self.lists[app][0]

    def moved(self, app, number):
        """While the page is not in front: has it been opened again, somewhere else? Asks every other second."""
        if time.time() - self.asked > 2:
            self.asked = time.time()
            with self.turn:
                apps = [k for k, v in self.apps.items() if v["bundle"] in BROWSERS or v["host"] in self.lists]
            for a in apps:
                self.tell("_rpc_forwardGetListing:", WIRApplicationIdentifierKey=a)
        with self.turn:
            best = self._best()             # only to one in front: with the phone locked nothing is
            return best not in (None, (app, number)) and bool(self.apps.get(best[0], {}).get("active"))

    def close(self):
        self.over = True
        try:
            self.ring.send(b"!")
        except OSError:
            pass


PAGE = r"""(()=>{if(window.__pd)return 1;
const P=window.__pd={jobs:new Map,asked:new Map,turn:0};
const code=Uint8Array.prototype.toBase64?async u=>u.toBase64():u=>new Promise((ok,no)=>{const r=new FileReader;
 r.onload=()=>ok(r.result.slice(r.result.indexOf(',')+1));r.onerror=()=>no(r.error);r.readAsDataURL(new Blob([u]))});
const job=id=>{const j={out:[],size:0,sum:0,head:null,told:false,over:false,error:'',stop:new AbortController,wake:null};P.jobs.set(id,j);return j};
const put=(j,at,u)=>{const o={at,n:u.length,b:null};j.size+=u.length;j.sum+=u.length;j.out.push(o);
 code(u).then(b=>{o.b=b},e=>{j.error=String(e);j.stop.abort()})};
const pull=async(j,read,step,room)=>{let at=0,buf=new Uint8Array(step),n=0,last=Date.now();
 const flush=()=>{if(n){put(j,at,buf.subarray(0,n));at+=n;buf=new Uint8Array(step);n=0}last=Date.now()};
 for(;;){while(j.size>room&&!j.stop.signal.aborted)await new Promise(r=>{j.wake=r;setTimeout(r,500)});
  if(j.stop.signal.aborted)throw new Error('stopped');
  const {done,value}=await read();if(done)break;
  for(let i=0;i<value.length;){const k=Math.min(step-n,value.length-i);buf.set(value.subarray(i,i+k),n);n+=k;i+=k;if(n==step)flush()}
  if(Date.now()-last>400)flush()}
 flush()};
const run=(j,f)=>f().catch(e=>{j.error=j.error||String(e)||'error'}).finally(()=>{j.over=true});
P.start=(id,url,lo,hi,step,room)=>{const j=job(id);run(j,async()=>{
 const r=await fetch(url,{headers:{Range:`bytes=${lo}-${hi}`},credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',signal:j.stop.signal});
 const h=k=>r.headers.get(k);
 j.head={status:r.status,range:h('content-range'),length:h('content-length'),etag:h('etag'),packed:h('content-encoding')};
 if(r.status!=206){j.stop.abort();return}
 const s=r.body.getReader();await pull(j,()=>s.read(),step,room)})};
P.fake=(id,seed,total,step,room)=>{const j=job(id);run(j,async()=>{
 const w=new Uint32Array(16384);let x=seed>>>0;for(let i=0;i<w.length;i++){x=(Math.imul(x,1664525)+1013904223)>>>0;w[i]=x}
 let i=0;const all=Math.ceil(total/65536);j.head={status:206,range:`bytes 0-${total-1}/${total}`};
 await pull(j,async()=>{if(i>=all)return{done:true};w[0]=i;const u=new Uint8Array(w.slice().buffer);i++;
  return{done:false,value:i==all&&total%65536?u.subarray(0,total%65536):u}},step,room)})};
P.stop=id=>{const j=P.jobs.get(id);if(j){j.stop.abort();j.wake&&j.wake();P.jobs.delete(id)}return 1};
P.take=max=>{const heads=[],parts=[],ids=[...P.jobs.keys()];let room=max;P.turn++;
 for(let k=0;k<ids.length;k++){const id=ids[(k+P.turn)%ids.length],j=P.jobs.get(id),h={id,parts:[]};
  if(j.head&&!j.told){j.told=true;h.head=j.head}
  while(room>0&&j.out.length&&j.out[0].b!==null){const o=j.out.shift();h.parts.push([o.at,o.n]);parts.push(o.b);room-=o.n;j.size-=o.n}
  if(h.parts.length&&j.wake){j.wake();j.wake=null}
  if(j.over&&!j.out.length){h.end=true;h.total=j.sum;h.error=j.error;P.jobs.delete(id)}
  if(h.head||h.end||h.parts.length)heads.push(h)}
 return JSON.stringify(heads)+'\n'+parts.join('\n')};
P.ask=(id,f)=>{P.asked.set(id,null);f().then(v=>P.asked.set(id,{v}),e=>P.asked.set(id,{e:String(e)}));return 1};
P.answer=id=>{const a=P.asked.get(id);if(!a)return'';P.asked.delete(id);return JSON.stringify(a)};
return 1})()"""


def fake(seed, total):
    """The same bytes as `P.fake` in the page makes."""
    x, words = seed & 0xFFFFFFFF, []
    for _ in range(16384):
        x = (x * 1664525 + 1013904223) & 0xFFFFFFFF
        words.append(x)
    rest = struct.pack("<16384I", *words)[4:]
    return b"".join(struct.pack("<I", i) + rest for i in range((total + 65535) // 65536))[:total]


class Page:
    """One page in Safari under the inspector.

    Since iOS 13 the messages for a page are wrapped in messages to a "target" (one per web process). When the page
    goes to another site, a new target takes over; that is followed here."""

    def __init__(self, inspector, app, number):
        self.inspector, self.app, self.number = inspector, app, number
        self.sender = str(uuid.uuid4()).upper()
        self.lock = threading.RLock()
        self.turn = threading.Condition(self.lock)
        self.count, self.waiting, self.wraps = 0, {}, {}
        self.target, self.wrapped, self.chunks = None, None, b""
        self.jobs, self.pumping, self.pulse = {}, 0, None
        self.gone = False
        self.free = False                           # cross-origin limits are off
        self.carried = 0                            # bytes of files that came through
        self.bite, self.flight, self.step = BITE, FLIGHT, STEP
        inspector.pages[self.sender] = self
        self._tell("_rpc_forwardSocketSetup:", WIRAutomaticallyPause=False)
        with self.turn:
            self.turn.wait_for(lambda: self.target or self.gone, 3)
            self.wrapped = self.target is not None

    def _tell(self, what, **more):
        self.inspector.tell(what, WIRApplicationIdentifierKey=self.app, WIRPageIdentifierKey=self.number, WIRSenderKey=self.sender, **more)

    # ---- messages

    def _raw(self, message):
        self._tell("_rpc_forwardSocketData:", WIRSocketDataKey=json.dumps(message).encode())

    def call(self, method, **params):
        """Sends a command; the answer comes as a Future."""
        f = concurrent.futures.Future()
        with self.lock:
            if self.gone:
                raise Trouble("page_gone")
            self.count += 1
            n = self.count
            self.waiting[n] = f
            message = {"id": n, "method": method, "params": params}
            if self.wrapped:
                self.count += 1
                self.wraps[self.count] = n
                message = {"id": self.count, "method": "Target.sendMessageToTarget",
                           "params": {"targetId": self.target, "message": json.dumps(message)}}
            try:
                self._raw(message)
            except Trouble:
                self.waiting.pop(n, None)
                raise
        return f

    def ask(self, method, seconds=8, **params):
        try:
            return self.call(method, **params).result(seconds)
        except concurrent.futures.TimeoutError:
            raise Trouble("page_silent", method) from None

    def heard(self, data, kind=""):
        if kind == "WIRMessageDataTypeChunk":
            self.chunks += data
            return
        if kind == "WIRMessageDataTypeFinalChunk":
            data, self.chunks = self.chunks + data, b""
        try:
            m = json.loads(data)
        except ValueError:
            return
        if "id" in m:
            inner = self.wraps.pop(m["id"], None)
            if inner is None:
                self._answer(m)
            elif "error" in m:                      # the target is gone, its answer won't come
                self._answer({"id": inner, "error": m["error"]})
            return
        what, p = m.get("method", ""), m.get("params") or {}
        if what == "Target.dispatchMessageFromTarget":
            inner = json.loads(p["message"])
            if "id" in inner:
                self._answer(inner)
        elif what == "Target.targetCreated":
            t = p["targetInfo"]
            with self.turn:
                if t.get("type") == "page" and not t.get("isProvisional"):
                    self._target(t["targetId"])
        elif what == "Target.didCommitProvisionalTarget":
            with self.turn:
                if p.get("oldTargetId") in (self.target, None) or self.target is None:
                    self._target(p["newTargetId"])
        elif what == "Target.targetDestroyed":
            with self.turn:
                if p.get("targetId") == self.target:
                    self.target = None

    def _target(self, id):
        if id != self.target:
            self.target = id
            old, self.waiting, self.wraps = self.waiting, {}, {}
            for f in old.values():
                f.set_exception(Trouble("page_moved"))
        self.turn.notify_all()

    def _answer(self, m):
        with self.lock:
            f = self.waiting.pop(m["id"], None)
        if f and not f.done():
            if "error" in m:
                e = m["error"]
                f.set_exception(Trouble("command", str(e.get("message") if isinstance(e, dict) else e)[:200]))
            else:
                f.set_result(m.get("result") or {})

    def lost(self):
        """The connection or the page is gone."""
        with self.turn:
            self.gone = True
            old, self.waiting = self.waiting, {}
            jobs, self.jobs = self.jobs, {}
            self.turn.notify_all()
        for f in old.values():
            if not f.done():
                f.set_exception(Trouble("page_gone"))
        for j in jobs.values():
            j.give(None, "page_gone")

    # ---- JavaScript

    @staticmethod
    def _value(result):
        r = result.get("result") or {}
        if result.get("wasThrown"):
            raise Trouble("script", str(r.get("description") or r.get("value"))[:200])
        return r.get("value")

    def js(self, expression, seconds=8):
        return self._value(self.ask("Runtime.evaluate", seconds, expression=expression, returnByValue=True))

    def prepare(self, seconds=8):
        """Our script has to be there again after the page went elsewhere."""
        if self.js(PAGE, seconds) != 1:
            raise Trouble("script", "not loaded")

    def later(self, expression, seconds=10):
        """The value of a promise. Asking for it again and again works on every version; awaitPromise doesn't."""
        self.prepare()
        id = secrets.token_hex(4)
        self.js(f"__pd.ask('{id}',async()=>({expression}))")
        end = time.time() + seconds
        while time.time() < end:
            a = self.js(f"__pd.answer('{id}')")
            if a:
                a = json.loads(a)
                if "e" in a:
                    raise Trouble("script", a["e"][:200])
                return a.get("v")
            time.sleep(0.05)
        raise Trouble("page_silent", "promise")

    def go(self, url, seconds=10):
        """Leads the page to an address and waits until a document is there."""
        mark = secrets.token_hex(4)
        self.js(f"window.__was='{mark}'")
        self.js(f"setTimeout(()=>{{location.href={json.dumps(url)}}},0),1")
        self._arrive(mark, seconds)

    def reload(self, seconds=10):
        mark = secrets.token_hex(4)
        self.js(f"window.__was='{mark}'")
        try:
            self.ask("Page.reload")
        except Trouble as e:
            if e.key != "page_moved":           # the new page can be faster than the answer
                raise
        self._arrive(mark, seconds)

    def _arrive(self, mark, seconds):
        end = time.time() + seconds
        while time.time() < end:
            time.sleep(0.15)
            try:
                if self.js(f"window.__was!='{mark}'&&document.readyState!='loading'", 3):
                    return self.prepare()
            except Trouble as e:
                if e.key == "page_gone":
                    raise
        raise Trouble("page_silent", "navigation")

    def awake(self):
        """Keeps the screen on while the page is open (iOS 16.4 and later). Safari wants a tap for it; the inspector can pretend one."""
        self.js("window.__awake=0,1")
        self.ask("Runtime.evaluate", emulateUserGesture=True, returnByValue=True, expression="navigator.wakeLock&&navigator.wakeLock"
                 ".request('screen').then(l=>{window.__lock=l;window.__awake=1},()=>{}),1")
        time.sleep(0.3)
        return self.js("window.__awake") == 1

    def visible(self, seconds):
        """Is the page in front? Safari freezes it about 3 seconds after the phone is locked or another app comes up,
        and lets it go on when it is back. The question then stays open until the page wakes up."""
        with self.lock:
            f = self.pulse = self.pulse or self.call("Runtime.evaluate", expression="document.visibilityState", returnByValue=True)
        try:
            return self._value(f.result(seconds)) == "visible"
        except concurrent.futures.TimeoutError:
            return False
        finally:
            if f.done():
                self.pulse = None

    def paint(self, title, note):
        """The page shows that it belongs to PinDown: the page for phones without a cable (ui/join.html), only its looks."""
        ui, ball = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui"), ""
        try:
            with open(os.path.join(ui, "join.html"), encoding="utf-8") as f:
                html = f.read()
            html = re.sub(r"(?s)<script.*?</script>|<video.*?</video>|<link[^>]*>|@font-face\s*{.*?}", "", html)
            with open(os.path.join(ui, "join-ball.js"), encoding="utf-8") as f:
                ball = f.read()
        except OSError:
            html = "<style>html{color-scheme:light}body{margin:0;padding:38vh 24px 0;background:#fff;color:#1d1d1f;text-align:center;" \
                   "font-family:-apple-system,sans-serif}h2{font-size:26px;margin:0}p{color:#6e6e73}</style><h2 id=title></h2><p id=note></p>"
        language = "zh-CN" if re.search("[\u4e00-\u9fff]", title) else "en"
        self.js("""((html,title,note,lang)=>{const d=document,$=i=>d.getElementById(i);d.documentElement.innerHTML=html;d.title='PinDown';
d.documentElement.lang=lang;$('title').textContent=title;$('note').textContent=note;for(const i of ['go','bright','steps','foot'])if($(i))$(i).hidden=true
})(%s),1""" % ",".join(map(json.dumps, (html, title, note, language))))
        if ball:
            self.js("(()=>{" + ball + "\n;window.__ball=new WaterBall(document.querySelector('#ball'));__ball.show('ready')})(),1")

    def show(self, speed):
        """The ball in the page: waiting, or helping with so many bytes per second."""
        what = f"'helping',{{speed:{int(speed)},fraction:null}}" if speed else "'ready'"
        self.call("Runtime.evaluate", expression=f"window.__ball&&__ball.show({what}),1", returnByValue=True)

    # ---- cross-origin limits: two ways around "this site doesn't let other pages read its files"
    # What doesn't work: changing the reply on its way (Network.interceptWithResponse) comes too late, Safari's network
    # process has refused it by then. Asking without permission (mode no-cors) and reading the bytes with
    # Network.getResponseBody works from the start of a file, but Safari blocks parts from the middle.
    # Network.loadResource turns everything into text.

    def unlock(self):
        """Way "free": the switch "Disable Cross-Origin Restrictions" of the Web Inspector, for this page, until we leave."""
        try:
            self.ask("Page.enable")
        except Trouble as e:
            if e.key != "command":              # "already enabled" is fine
                raise
        self.ask("Page.overrideSetting", setting="WebSecurityEnabled", value=False)
        self.reload()                           # counts for documents loaded from now on
        self.free = True

    def lock_again(self):
        """Back to normal. When the cable is pulled, Safari does this by itself (it drops all inspector settings)."""
        if self.free:
            self.ask("Page.overrideSetting", setting="WebSecurityEnabled")
            self.free = False
            self.reload()                       # the open document would keep the permission

    def move_to(self, url):
        """Way "origin": a page of the file's own site may read it. The address doesn't exist, so nothing is downloaded."""
        p = urllib.parse.urlsplit(url)
        self.go(f"{p.scheme}://{p.netloc}/pindown-{secrets.token_hex(4)}")
        if self.js("location.origin") != self.js(f"new URL({json.dumps(url)}).origin"):
            raise Trouble("page_silent", "the site sent the page elsewhere")

    # ---- fetching

    def fetch(self, url, lo, hi, size=None):
        s = Stream(self, url, lo, hi, size)
        self._start(s, f"__pd.start('{s.id}',{json.dumps(url)},{lo},{hi},{self.step},{ROOM})")
        return s

    def generate(self, total, seed):
        s = Stream(self, "", 0, total - 1, total)
        self._start(s, f"__pd.fake('{s.id}',{seed},{total},{self.step},{ROOM})")
        return s

    def _start(self, stream, expression):
        self.prepare(3)                         # short: the page may be freezing at this moment
        with self.lock:
            self.jobs[stream.id] = stream
        try:
            self.js(expression + ",1", 3)
        except Trouble:
            self.drop(stream)
            raise
        with self.lock:
            while self.pumping < self.flight:
                self.pumping += 1
                threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        """Carries blocks over the cable. Several of these run, so that the cable is never idle while an answer is made."""
        nap = 0.004
        while True:
            with self.lock:
                if not self.jobs or self.gone or self.pumping > self.flight:
                    self.pumping -= 1
                    return
            try:
                f = self.call("Runtime.evaluate", expression=f"__pd.take({self.bite})", returnByValue=True)
                text = self._value(f.result(12))
                heads, _, rest = text.partition("\n")
                heads, at = json.loads(heads), 0
                for h in heads:
                    j = self.jobs.get(h["id"])
                    if j and h.get("head"):
                        j.give(h["head"])
                    for start, n in h["parts"]:
                        end = rest.find("\n", at)
                        end = len(rest) if end < 0 else end
                        if j:
                            data = binascii.a2b_base64(rest[at:end])
                            j.block(start, data if len(data) == n else None)
                            self.carried += n
                        at = end + 1
                    if h.get("end") and j:
                        j.finish(h.get("error"), h["total"])
                    if j and j.complete:            # another answer may still be on its way to `block`
                        with self.lock:
                            self.jobs.pop(h["id"], None)
                nap = 0.004 if heads else min(nap * 1.5, 0.05)
                if not heads:
                    time.sleep(nap)
            except (Trouble, concurrent.futures.TimeoutError, ValueError, AttributeError) as e:
                with self.lock:
                    self.pumping -= 1
                    jobs, self.jobs = self.jobs, {}
                for j in jobs.values():
                    j.give(None, getattr(e, "key", "page_silent"))
                return

    def drop(self, stream):
        with self.lock:
            known = self.jobs.pop(stream.id, None)
        if known and not self.gone:
            try:
                self.call("Runtime.evaluate", expression=f"window.__pd&&__pd.stop('{stream.id}')", returnByValue=True)
            except Trouble:
                pass

    def close(self):
        """Leaves the page as it was."""
        try:
            if not self.gone:
                self.js("window.__lock&&__lock.release(),1", 2)
                self.lock_again()
                self._tell("_rpc_forwardDidClose:")
        except Trouble:
            pass
        self.inspector.pages.pop(self.sender, None)
        self.lost()


class Stream(io.RawIOBase):
    """What the page fetches. Reads like the output of `curl -i`."""

    def __init__(self, page, url, lo, hi, size=None):
        super().__init__()
        self.page, self.url, self.lo, self.hi, self.size = page, url, lo, hi, size
        self.id = secrets.token_hex(6)
        self.turn = threading.Condition()
        self.parts, self.early = collections.deque(), {}
        self.head, self.first, self.error, self.over, self.total = None, b"", "", False, None
        self.waiting, self.next, self.rest = 0, 0, memoryview(b"")

    def readable(self):
        return True

    @property
    def complete(self):
        return self.over or self.next == self.total

    def give(self, head, error=""):
        """The head of the answer, or None when something went wrong."""
        with self.turn:
            if head is None:
                self.over, self.error = True, self.error or error
            else:
                self.head, self.first = head, self._lines(head)
            self.turn.notify_all()

    def _lines(self, h):
        if h.get("packed"):
            return b"HTTP/1.1 502 -\r\n\r\n"                        # unpacked by Safari: the positions would be wrong
        span = h.get("range")
        if not span and h.get("status") == 206 and self.size and str(h.get("length")) == str(self.hi - self.lo + 1):
            span = f"bytes {self.lo}-{self.hi}/{self.size}"         # the site hides this header from other sites' pages
        lines = [f"HTTP/1.1 {int(h.get('status') or 0) or 'none'} -"]
        lines += [f"{k}: {v}" for k, v in (("Content-Range", span), ("ETag", h.get("etag"))) if v]
        return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")

    def block(self, at, data):
        """Answers that were made at the same time can arrive in another order."""
        with self.turn:
            if data is None or at < self.next:
                self.over, self.error = True, "damaged"
            else:
                self.early[at] = data
                while self.next in self.early:
                    d = self.early.pop(self.next)
                    self.next += len(d)
                    self.waiting += len(d)
                    self.parts.append(d)
            self.turn.notify_all()

    def finish(self, error, total):
        with self.turn:
            self.total, self.error = total, error or ""
            self.turn.notify_all()

    def readinto(self, room):
        with self.turn:
            while not self.rest:
                if self.over:
                    return 0
                if self.first:
                    self.rest, self.first = memoryview(self.first), b""
                elif self.parts and self.head:
                    d = self.parts.popleft()
                    self.waiting -= len(d)
                    self.rest = memoryview(d)
                elif self.complete:
                    return 0
                elif not self.turn.wait(20):
                    self.over, self.error = True, "page_silent"
            n = min(len(room), len(self.rest))
            room[:n] = self.rest[:n]
            self.rest = self.rest[n:]
            return n

    def stop(self):
        with self.turn:
            if self.over:
                return
            self.over = True
            self.turn.notify_all()
        self.page.drop(self)


class Fetch:
    """Looks like the subprocess the download engine expects."""

    def __init__(self, stream):
        self.stream = stream
        self.stdout = io.BufferedReader(stream, 262144)

    def poll(self):
        return 0 if self.stream.over else None

    def kill(self):
        self.stream.stop()

    def wait(self):
        self.stream.stop()
        return 0


# ---------------------------------------------------------------- the helper for downloads

def apple_app():
    """Is Apple's program on this computer? Without it nothing answers at `MUX`, also when it is only closed."""
    try:
        names = os.listdir(os.path.join(os.environ["LOCALAPPDATA"], "Packages"))
    except (KeyError, OSError):
        return False
    return any(n.startswith(("AppleInc.AppleDevices_", "AppleInc.iTunes_")) for n in names)


class Cable:
    """`want()` connects to the iPhone on the cable; `look()` says whether it can help. Helper ids start with "ios:".

    The user opens `address` once, by QR code. Its end is a code of this computer; that is how PinDown knows its own page
    among the open ones. Safari keeps the page, so it is still there next time."""

    NOTES = {"no_driver": "ios_open_app", "driver_silent": "ios_open_app", "no_phone": "ios_none", "phone_gone": "ios_none",
             "not_trusted": "ios_trust", "bad_record": "ios_trust", "locked": "ios_away", "inspector_off": "ios_inspector",
             "no_safari": "ios_page", "no_page": "ios_page", "page_gone": "ios_page"}

    def __init__(self, mark=None, words=None, path=None):
        """`words`: title and note for the page, in the user's language (ios_here, ios_here_note)."""
        self.mark = mark or self._saved(path or os.path.join(core.HOME, "iphone.json"))
        self.words = words or ("Connected", "Keep this page open while downloading.")
        self.lock = threading.RLock()
        self.wanted, self.proved = 0.0, 0.0
        self.running, self.closed, self.away = False, False, False
        self.page, self.id, self.name = None, None, "iPhone"
        self.note, self.trouble = "ios_none", ""        # trouble: the key of what stopped the last try
        self.streams, self.sizes = set(), {}            # link -> size of the file, for sites that hide it from pages

    @staticmethod
    def _saved(path):
        try:
            with open(path, encoding="utf-8") as f:
                mark = json.load(f)["mark"]
            if re.fullmatch(r"pindown-[0-9a-f]{12}", mark):
                return mark
        except (OSError, ValueError, KeyError, TypeError):
            pass
        mark = "pindown-" + secrets.token_hex(6)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"mark": mark}, f)
        except OSError:
            pass
        return mark

    @property
    def address(self):
        return f"https://{HOME}/#{self.mark}"

    def want(self, seconds=8):
        with self.lock:
            self.wanted = max(self.wanted, time.time() + seconds)
            if not self.running and not self.closed:
                self.running = True
                threading.Thread(target=self._run, daemon=True).start()

    @property
    def ready(self):
        return bool(self.page and not self.page.gone and not self.away and time.time() - self.proved < PROOF)

    def look(self):
        return (["ios:" + self.id], "phone_ready") if self.ready else ([], self.note)

    def done(self):
        """Which steps of setting it up are behind the user, as far as that can be told: app, trust, inspector, page, wifi."""
        steps = ("app", "trust", "inspector", "page", "wifi")
        if self.ready:
            return list(steps)
        if self.trouble:
            return list(steps[:{"no_phone": 1, "phone_gone": 1, "not_trusted": 1, "bad_record": 1, "locked": 2, "inspector_off": 2,
                                "no_safari": 3, "no_page": 3, "page_gone": 3}.get(self.trouble, 0)])
        return list(steps[:4]) if self.note in ("searching", "ios_away", "ios_mobile", "ios_network") else []

    def info(self, device):
        return {"name": self.name, "kind": "ios", "phone_id": self.id}

    def fits(self, device, link, remote):
        # Our page came over https, so Safari doesn't let it fetch from http.
        if not getattr(remote, "stream", False) and getattr(remote, "size", 0) > 0:     # of a video it is an estimate
            self.sizes = {**dict(list(self.sizes.items())[-19:]), link: remote.size}
        return self.ready and link.startswith("https://") and not getattr(remote, "private", False)

    def open(self, device, url, lo, hi, headers=None):
        page = self.page
        s = Stream(page, url, lo, hi)
        try:
            if not self.ready:
                raise Trouble("page_gone")
            s = page.fetch(url, lo, hi, self.sizes.get(url))
            with self.lock:
                self.streams = {t for t in self.streams if not t.complete} | {s}
            if not self.ready:                  # the phone was put away, or the proof failed, in this very moment
                s.stop()
        except (Trouble, AttributeError):       # to the download this is a lost connection
            s.over = True
        return Fetch(s)

    def close(self):
        self.closed, self.wanted = True, 0
        end = time.time() + 4
        while self.running and time.time() < end:
            time.sleep(0.05)

    def _stop(self, note):
        """Ends all requests at once, so that the computer can take over their parts."""
        with self.lock:
            self.note, self.proved = note, 0.0
            streams, self.streams = self.streams, set()
        for s in streams:
            s.stop()

    @property
    def _go_on(self):
        return not self.closed and time.time() < self.wanted + LINGER

    def _run(self):
        try:
            while self._go_on:
                try:
                    self._visit()
                except Trouble as e:
                    self.note, self.trouble = self.NOTES.get(e.key, "ios_again"), e.key
                    if e.key == "no_driver" and not apple_app():
                        self.note = "ios_none"
                except (OSError, ValueError, KeyError, concurrent.futures.CancelledError):
                    self.note = "ios_again"
                self._rest(3)
        finally:
            with self.lock:
                self.running, self.note = False, "ios_none"
            if time.time() < self.wanted and not self.closed:
                self.want()

    def _rest(self, seconds):
        end = time.time() + seconds
        while time.time() < end and self._go_on and not self.away and not (self.page and self.page.gone):
            time.sleep(0.05)

    def _pulse(self, page):
        """Notices within half a second that the phone was put away, before Safari freezes the page."""
        told, before = time.time(), page.carried
        while self._go_on and not page.gone and self.page is page:
            try:
                here = page.visible(1.5)
                took = time.time() - told
                if here and page.free and took > 1:
                    now = page.carried
                    page.show((now - before) / took)
                    told, before = time.time(), now
            except Trouble:                     # the page is being loaded again
                here = page.wrapped and page.target is not None
            if not here and not self.away:
                self.away = True
                self._stop("ios_away")
            elif here:
                self.away = False
            time.sleep(0.4)

    def _visit(self):
        """From the first look at the cable until the phone or the download is gone."""
        found = devices()
        if not found:
            raise Trouble("no_phone")
        lock = Lockdown(found[0])
        inspector = page = None
        try:
            self.id = hashlib.sha256(b"PinDown ios " + found[0][1].encode()).hexdigest()[:12]
            self.name = str(lock.get("DeviceName") or "iPhone")[:40]
            inspector = Inspector(lock.service("com.apple.webinspector"), mark=self.mark)
            page = Page(inspector, *inspector.find())
            proof, fresh = Proof(lock), False
            self.away = not page.visible(2)
            self.note, self.trouble = "ios_away" if self.away else "searching", ""
            self.page = page
            threading.Thread(target=self._pulse, args=(page,), daemon=True).start()
            while not page.gone and self._go_on:
                if self.away:
                    fresh = False
                    if inspector.moved(page.app, page.number):
                        return              # the next visit takes the new one
                    time.sleep(0.1)
                    continue
                try:
                    if not proof.check(page):
                        self._stop("ios_mobile" if proof.why == "mobile" else "ios_network")
                        return
                    if not fresh:               # Safari may have thrown the page out of memory meanwhile
                        if not page.free or page.js("window.__ours") != 1:
                            page.unlock()
                            page.js(f"window.__ours=1;history.replaceState(null,'','#{self.mark}'),1")
                            page.paint(*self.words)
                        page.awake()            # it lets the screen go dark again after every pause
                        fresh = True
                except Trouble as e:
                    if e.key in ("page_silent", "page_moved", "command", "script") and not page.gone:
                        fresh = False
                        self._stop("ios_away")
                        time.sleep(0.5)
                        continue
                    raise
                with self.lock:
                    if not self.away:
                        self.proved = time.time()
                self._rest(AGAIN)
        finally:
            self._stop(self.note)
            self.page = None
            if page:
                page.close()
            if inspector:
                time.sleep(0.2)
                inspector.close()
            lock.close()
