"""The other connections of this computer: a cable next to Wi-Fi, or a second Wi-Fi adapter.

The system sends everything through one of them. Networks that limit every device often limit each adapter for itself, so
the others take part in a download like another device.

The core rule: nobody downloads over a line that costs by use, and a phone that shares its connection looks like any other
adapter. So nothing is excluded here; an adapter has to prove in every point that it is a real cable or Wi-Fi connection
which costs nothing, see `doubt`. What the system does not say counts as a no. This is asked again before every connection
and every two seconds while there are any, and each of them is tied to its adapter: if that goes away, the connection ends
and does not move to another one.

All this cannot show what is behind a router: it may have a SIM card. So an adapter joins by itself only in the very network
of the main connection, where the bytes take the same line either way, see `sort`. In any other network it waits until the user
has confirmed that this is no mobile network. That counts for this network only and can be withdrawn.

Nothing here changes a setting of the computer."""
import ctypes
import hashlib
import http.client
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass

from . import core, net, web
from .wireless import Fetch

LOCAL_OK = False                # for tests
FRESH, WATCH = 2, 2             # seconds for which an answer of the system counts, and between two looks at open connections
SETTLE = 3                      # seconds until a new connection is used at all: what the system says about it may be of the one before
AGAIN, SELDOM = 5, 60           # seconds until an adapter without internet is tried again: at first, and later
PROVEN, USED = 300, 60          # seconds for which working internet counts, and in which an adapter was needed just now
CONNECT, SILENT = 6, 15         # seconds to connect, and without data
WAYS = ("1.1.1.1", "223.5.5.5")                             # some VPNs take the two halves of the internet separately
FAKE = ipaddress.ip_network("198.18.0.0/15")                # some proxy programs give every site an address from here
# iPhones give this one, Android phones did up to version 10, and Windows does when it shares its connection.
HOTSPOTS = [ipaddress.ip_network(n) for n in ("172.20.10.0/28", "192.168.42.0/24", "192.168.43.0/24", "192.168.44.0/24", "192.168.49.0/24",
                                              "192.168.137.0/24")]
SHARED = b"ANDROID_METERED"     # what every Android phone says over DHCP to those who use its connection
# Addresses that several routers share. They are the same in many networks, so they prove nothing.
STANDARD = ("00005e", "00000c07ac", "00000c9ff", "0007b4")
VIRTUAL = ("000569", "000c29", "001c14", "005056", "080027", "0a0027", "00155d", "001c42", "00163e", "525400")       # virtual machines
# Makers of chips for a network cable. A phone or a modem has a number of its own maker.
CARDS = {"8086", "10ec", "14e4", "1969", "11ab", "1d6a", "15b3", "10de", "197b", "1f0a", "1106"}
DONGLES = {"0bda", "0b95", "0424", "0a46", "9710"}
DONGLE_DRIVERS = re.compile(r"rtu\d*\w*x\d+\w*|rtl815\w*|rtux\w*|ax88\w*|axusb\w*|lan7[58]\w*|lan9[57]\w*|aqnic\w*", re.I)
PHONE_DRIVERS = re.compile(r"rndis|netaapl|appleusb|usbmbb|qcusb|hwusb|zteusb", re.I)


@dataclass
class Facts:
    """What the system says about one adapter. Empty: it does not say."""
    key: str                    # its name for the system
    index: int
    address: str = ""
    gateway: str = ""
    real: bool = False          # a device, not a program
    up: bool = False
    medium: str = ""            # "wifi" or "cable"
    bus: str = ""               # "PCI", "USB", ...; "MAC": built in
    chip: str = ""              # number of the maker, four digits
    driver: str = ""
    mac: str = ""               # twelve digits
    router: str = ""            # that of the router
    dhcp: object = None         # bytes: what the router said about the connection; "fixed": the address was typed in
    free: bool = False          # the system calls it unlimited
    profile: str = ""           # by what the system recognises this network
    title: str = ""             # and what it calls it

    @property
    def mark(self):
        return self.key, self.address, self.gateway, self.router, self.profile

    @property
    def network(self):
        """The network it is in, "" if that is not certain. Another router or another name is another network."""
        parts = self.medium, self.profile, self.router, self.gateway
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24] if all(parts) else ""

    @property
    def device(self):
        return "nic:" + hashlib.sha256(self.key.encode()).hexdigest()[:8]


def doubt(f):
    """Why this adapter must not take part, or "" if everything is proven."""
    if not f.real or f.mac[:6] in VIRTUAL or len(f.mac) != 12:
        return "virtual"
    if not f.up:
        return "off"
    if f.medium not in ("wifi", "cable"):
        return "kind"
    if PHONE_DRIVERS.search(f.driver):
        return "phone"
    if f.bus == "MAC":
        good = True
    elif f.medium == "wifi":
        good = f.bus in ("PCI", "USB", "SD")
    else:                       # a phone at the USB port is a "cable" as well
        good = f.bus == "PCI" and f.chip in CARDS or f.bus == "USB" and (f.chip in DONGLES or bool(DONGLE_DRIVERS.fullmatch(f.driver)))
    if not good:
        return "device"
    try:
        a, g = ipaddress.ip_address(f.address), ipaddress.ip_address(f.gateway)
        if a.version != 4 or a.is_link_local or a.is_loopback or g.is_unspecified:
            return "address"
    except ValueError:
        return "address"
    if any(a in n or g in n for n in HOTSPOTS):
        return "hotspot"
    if not f.dhcp or f.dhcp != "fixed" and SHARED in f.dhcp:
        return "hotspot" if f.dhcp else "dhcp"
    if len(f.router) != 12 or int(f.router[1], 16) & 2:         # phones make up an address for their hotspot
        return "router"
    return "" if f.free else "metered"


def sort(all, outs, confirmed=()):
    """(device -> Facts of the adapters that take part, the same of those that wait for the user). `outs`: the addresses with which
    this computer goes out. If that is a VPN, everything is meant to go through it. `confirmed`: networks that are not mobile."""
    ways = {next((f.key for f in all if f.address == o and f.real), None) for o in outs}
    if len(ways) != 1 or None in ways:
        return {}, {}
    main = next(f for f in all if f.key in ways)
    joins, waits, bad = {}, {}, doubt(main)
    for f in all:
        if f is main or doubt(f):
            continue
        same = f.router == main.router
        if same and bad not in ("", "device", "kind"):      # the same line as something that costs, whatever the user said
            continue
        if same and not bad and f.gateway == main.gateway and not f.router.startswith(STANDARD) or f.network and f.network in confirmed:
            joins[f.device] = f
        elif f.network:
            waits[f.device] = f
    return joins, waits


def _outs():
    """Sends nothing, only asks for the way."""
    found = set()
    for there in WAYS:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect((there, 9))
                found.add(s.getsockname()[0])
            except OSError:
                found.add("")
    return found


_routers = {}                   # (adapter, address, gateway) -> (hardware address, when it said so)


def _router(mark, ask):
    """One lost packet is no reason to send an adapter away, so an answer counts for a minute."""
    said, now = ask(), time.monotonic()
    if said:
        if len(_routers) > 50:
            _routers.clear()
        _routers[mark] = said, now
    before, when = _routers.get(mark, ("", now))
    return before if now - when < 60 else ""


# ---------------------------------------------------------------- Windows

def _call(p, number, *types):
    """Function `number` of a COM object."""
    table = ctypes.cast(ctypes.cast(p, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    return lambda *a: ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[number])(p, *a)


def _connections():
    """{adapter: (is it unlimited, number of the network, its name)} for every connection that Windows knows."""
    import uuid
    guid = lambda s: (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(s).bytes_le)
    ole, void, ref = ctypes.windll.ole32, ctypes.c_void_p, ctypes.byref
    began, found, held = ole.CoInitializeEx(None, 0), {}, []
    try:
        def new():
            held.append(void())
            return held[-1]
        manager, each = new(), new()
        if ole.CoCreateInstance(guid("dcb00c01-570f-4a9b-8d69-199fdba5723b"), None, 23, guid("dcb00000-570f-4a9b-8d69-199fdba5723b"), ref(manager)) \
                or _call(manager, 9, void)(ref(each)):
            return {}
        while True:
            one, got = new(), ctypes.c_uint32()
            if _call(each, 8, ctypes.c_uint32, void, void)(1, ref(one), ref(got)) or not got.value:
                return found
            adapter, price, cost = (ctypes.c_ubyte * 16)(), new(), ctypes.c_uint32()
            if _call(one, 12, void)(ref(adapter)):
                continue
            key = "{" + str(uuid.UUID(bytes_le=bytes(adapter))).upper() + "}"
            good = not _call(one, 0, void, void)(guid("dcb0000a-570f-4a9b-8d69-199fdba5723b"), ref(price)) \
                and not _call(price, 3, void)(ref(cost)) and cost.value == 1        # 1: unrestricted, and nothing else
            network, number, name, title = new(), (ctypes.c_ubyte * 16)(), void(), ""
            known = not _call(one, 7, void)(ref(network)) and not _call(network, 11, void)(ref(number))
            if known and not _call(network, 7, void)(ref(name)) and name.value:
                title = ctypes.wstring_at(name.value)
                ctypes.windll.oleaut32.SysFreeString(name)
            found[key] = good and found.get(key, (True,))[0], uuid.UUID(bytes_le=bytes(number)).hex if known else "", title
    finally:
        for p in reversed(held):
            if p.value:
                _call(p, 2)()
        if began in (0, 1):
            ole.CoUninitialize()


def _value(path, name, usual=None):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet" + "\\" + path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return usual


def _windows_router(address, gateway):
    """From the table of neighbours, or by asking the router itself."""
    number = lambda a: struct.unpack("<I", socket.inet_aton(a))[0]
    mac, size = (ctypes.c_ubyte * 8)(), ctypes.c_uint32(8)
    if ctypes.windll.iphlpapi.SendARP(number(gateway), number(address), mac, ctypes.byref(size)) or size.value != 6:
        return ""
    return bytes(mac[:6]).hex()


def _windows(all):
    found = []
    for d, row in web.adapters():
        n = lambda at: struct.unpack_from("<I", row, at)[0]
        key, type, flags = d.name.decode("ascii", "replace").upper(), n(1128), row.raw[1152]
        found.append(Facts(key, d.index, d.addresses.address.decode(), d.gateways.address.decode(),
                           real=bool(flags & 1 and flags & 4 and not flags & 2), up=n(1156) == 1 and n(1164) == 1 and not flags & (8 | 16),
                           medium="wifi" if type == 71 and n(1140) == 9 else "cable" if type == 6 and n(1136) == 0 and n(1140) == 14 else "",
                           mac=row.raw[1060:1060 + min(n(1056), 32)].hex()))
        found[-1].dhcp = b"" if d.dhcp else "fixed"
    # The rest takes longer, and most computers have only one connection.
    ready = [f for f in found if f.real and f.up and f.gateway not in ("", "0.0.0.0")]
    if len(ready) < 2 and not all:
        return found
    said = _connections()
    for f in ready:
        id = str(_value(r"Control\Network\{4D36E972-E325-11CE-BFC1-08002BE10318}" + f"\\{f.key}\\Connection", "PnpInstanceID", ""))
        f.bus = id.partition("\\")[0].upper()
        m = re.search(r"\\(?:VEN|VID)_([0-9A-F]{4})", id, re.I)
        f.chip, f.driver = m[1].lower() if m else "", str(_value(rf"Enum\{id}", "Service", "") if id else "")
        if f.dhcp != "fixed":
            f.dhcp = bytes(_value(rf"Services\Tcpip\Parameters\Interfaces\{f.key}", "DhcpInterfaceOptions") or b"")
        f.free, f.profile, f.title = said.get(f.key, (False, "", ""))
        f.router = _router((f.key, f.address, f.gateway), lambda: _windows_router(f.address, f.gateway))
    return found


# ---------------------------------------------------------------- Mac

def _run(*command):
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _mac_bus(name):
    """What is behind a network connection, from its parents in the registry of macOS: "USB" with the number of the maker, or
    "MAC" for what is inside the Mac or in a box at Thunderbolt."""
    kit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    base = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    thing, void = ctypes.c_uint32, ctypes.c_void_p
    kit.IOBSDNameMatching.argtypes, kit.IOBSDNameMatching.restype = [thing, thing, ctypes.c_char_p], void
    kit.IOServiceGetMatchingService.argtypes, kit.IOServiceGetMatchingService.restype = [thing, void], thing
    kit.IOObjectConformsTo.argtypes, kit.IOObjectConformsTo.restype = [thing, ctypes.c_char_p], ctypes.c_int
    kit.IORegistryEntryGetParentEntry.argtypes = [thing, ctypes.c_char_p, ctypes.POINTER(thing)]
    kit.IORegistryEntryCreateCFProperty.argtypes, kit.IORegistryEntryCreateCFProperty.restype = [thing, void, void, thing], void
    kit.IOObjectRelease.argtypes = [thing]
    base.CFStringCreateWithCString.argtypes, base.CFStringCreateWithCString.restype = [void, ctypes.c_char_p, thing], void
    base.CFNumberGetValue.argtypes, base.CFRelease.argtypes = [void, ctypes.c_long, void], [void]
    at, bus = kit.IOServiceGetMatchingService(0, kit.IOBSDNameMatching(0, 0, name.encode())), ""
    while at:
        if kit.IOObjectConformsTo(at, b"IOUSBHostDevice") or kit.IOObjectConformsTo(at, b"IOUSBDevice"):
            word, number = base.CFStringCreateWithCString(None, b"idVendor", 0x08000100), ctypes.c_int32(0)
            value = kit.IORegistryEntryCreateCFProperty(at, word, None, 0)
            if value:
                base.CFNumberGetValue(value, 3, ctypes.byref(number))
                base.CFRelease(value)
            base.CFRelease(word)
            kit.IOObjectRelease(at)
            return "USB", f"{number.value:04x}"
        bus = bus or ("MAC" if kit.IOObjectConformsTo(at, b"IOPCIDevice") else "")
        up = thing(0)
        bad = kit.IORegistryEntryGetParentEntry(at, b"IOService", ctypes.byref(up))
        kit.IOObjectRelease(at)
        at = 0 if bad else up.value
    return bus, ""


def _mac_address(text):
    parts = text.split(":")
    return "".join(p.zfill(2) for p in parts).lower() if len(parts) == 6 else ""


def _mac_read(out):
    """The adapters in the answer of `ifconfig -v`."""
    found = []
    for block in re.split(r"\n(?=\w)", out):
        get = lambda pattern: (re.search(pattern, block, re.M) or ("", ""))[1]
        name, flags = block.partition(":")[0], re.search(r"\beflags=\w+<([^>]*)>", block)
        address = get(r"^\s+inet ([\d.]+) ")
        if not address:
            continue
        said = set(flags[1].upper().split(",")) if flags else {"?"}
        kind = get(r"^\s+type: (.+?)\s*$")
        found.append(Facts(name, int(get(r"\bindex (\d+)") or 0), address, real=bool(re.fullmatch(r"en\d+", name)), up=bool(re.search(r"^\s+status: active", block, re.M)),
                           medium={"Wi-Fi": "wifi", "Ethernet": "cable"}.get(kind, ""), mac=_mac_address(get(r"^\s+ether ([0-9a-f:]+)")),
                           free=not said & {"?", "EXPENSIVE", "CONSTRAINED", "ULTRA_CONSTRAINED"}))
    return found


def _mac_dhcp(out):
    """The answer of `ipconfig getpacket`. What it does not know by name it shows as numbers."""
    return out.encode() + bytes.fromhex("".join(re.findall(r"^[0-9a-f]{4}((?:\s+[0-9a-f]{2}\b){1,16})", out, re.M)).replace(" ", "").replace("\t", ""))


def _mac_router(f):
    """From the table of neighbours. Who has not been spoken to yet is not in it, so say something."""
    for attempt in range(3):
        m = re.search(rf"\({re.escape(f.gateway)}\) at ([0-9a-f:]+) on {f.key}\b", _run("arp", "-an"))
        if m or attempt == 2:
            return _mac_address(m[1]) if m else ""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.IPPROTO_IP, 25, f.index)
                s.sendto(b"\0", (f.gateway, 9))             # the port that throws everything away
        except OSError:
            return ""
        time.sleep(0.2)


def _mac(all):
    found = _mac_read(_run("ifconfig", "-v"))
    ready = [f for f in found if f.real and f.up and f.index]
    for f in ready if len(ready) > 1 or all else ():
        m = re.search(r"gateway: ([\d.]+)", _run("route", "-n", "get", "-ifscope", f.key, "default"))
        packet = _run("ipconfig", "getpacket", f.key)
        f.gateway, f.dhcp = m[1] if m else "", _mac_dhcp(packet)
        # The name of a Wi-Fi network is only told to programs that may know where the Mac is.
        f.profile = "|".join(re.findall(r"^(?:server_identifier|domain_name|subnet_mask) \(\w+\): *(\S+)", packet, re.M))
        if f.medium == "wifi":
            f.bus = "MAC"               # nothing but the built-in one is called so
        else:
            f.bus, f.chip = _mac_bus(f.key)
        f.router = _router((f.key, f.address, f.gateway), lambda: _mac_router(f)) if f.gateway else ""
    return found


def system(all=False):
    """[Facts]. What takes longer is only asked if there is more than one connection, or with `all`."""
    return _windows(all) if core.WINDOWS else _mac(all) if sys.platform == "darwin" else []


# ---------------------------------------------------------------- connections

_hosts = {}


def addresses(host):
    """The addresses of a site if all of them are on the internet. Another network may have another device at 192.168.1.10,
    and what a proxy program makes up leads nowhere."""
    found, when = _hosts.get(host, ([], 0))
    if time.time() - when > (120 if found else 10):
        try:
            found = list(dict.fromkeys(a[4][0] for a in socket.getaddrinfo(host, 80, socket.AF_INET, socket.SOCK_STREAM)))
            if not LOCAL_OK and not all((a := ipaddress.ip_address(x)).is_global and not a.is_multicast and a not in FAKE for x in found):
                found = []
        except (OSError, ValueError, UnicodeError):
            found = []
        if len(_hosts) > 500:
            _hosts.clear()
        _hosts[host] = found, time.time()
    return found


def bound(f, there, timeout=CONNECT, hold=lambda s: None):
    """A connection that leaves through this adapter and no other one. Its address alone would do on most computers, but there are
    settings of Windows with which that is only a wish."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if core.WINDOWS:
            s.setsockopt(socket.IPPROTO_IP, 31, struct.pack("!I", f.index))         # IP_UNICAST_IF
        elif sys.platform == "darwin":
            s.setsockopt(socket.IPPROTO_IP, 25, f.index)                            # IP_BOUND_IF
        s.bind((f.address, 0))
        s.settimeout(timeout)
        hold(s)
        s.connect(there)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return s
    except BaseException:
        s.close()
        raise


def _cut(sock):
    """End a connection that another thread is using. That one closes it."""
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass


_secure, _making = None, threading.Lock()


def _context():
    global _secure
    with _making:                   # reading the certificates of the system takes a moment
        _secure = _secure or ssl.create_default_context()
        return _secure


class _Reply(io.RawIOBase):
    """One request, with its answer in the form of `curl -i`. It begins with the first read."""

    def __init__(self, way, device, url, headers):
        self.way, self.device, self.url, self.headers = way, device, url, headers
        self.over, self.socks, self.head, self.answer, self.line, self.mark = False, [], None, None, None, None

    def readable(self):
        return True

    def _hold(self, sock):
        self.socks.append(sock)
        if self.over:
            raise OSError("closed")

    def _dial(self, there):
        s = self.way.dial(self.device, *there, hold=self._hold)
        self.mark = self.way.held[s][1]
        return s

    def _ask(self):
        u = urllib.parse.urlsplit(self.url)
        secure = u.scheme.lower() == "https"
        self.line = c = http.client.HTTPSConnection(u.hostname, u.port, timeout=SILENT, context=_context()) if secure else \
            http.client.HTTPConnection(u.hostname, u.port, timeout=SILENT)
        c._create_connection = lambda there, *a: self._dial(there)
        c.connect()
        if secure:                          # it is another object now
            self._hold(c.sock)
            self.way.keep(self.device, c.sock, self.mark)
        path = urllib.parse.quote(u.path or "/", safe="%/:=&?~#+!$,;'@()*[]|") + ("?" + urllib.parse.quote(u.query, safe="%/:=&?~+!$,;'@()*[]|") if u.query else "")
        c.request("GET", path, headers=self.headers)
        self.answer = r = c.getresponse()
        lines = [f"{k}: {v}" for k, v in r.getheaders() if k.lower() != "transfer-encoding"]
        self.head = "\r\n".join([f"HTTP/1.1 {r.status} ", *lines, "", ""]).encode("latin-1", "replace")

    def readinto(self, room):
        try:
            if self.over:
                return 0
            if self.head is None:
                self._ask()
            if self.head:
                n = min(len(self.head), len(room))
                room[:n], self.head = self.head[:n], self.head[n:]
                return n
            data = self.answer.read1(len(room))             # what is there now; readinto would wait until the room is full
            room[:len(data)] = data
            return len(data)
        except (OSError, ValueError, KeyError, AttributeError, http.client.HTTPException):
            self.stop()
            return 0

    def stop(self):
        self.over = True
        for s in list(self.socks):
            _cut(s)

    def close(self):
        if not self.closed:
            self.stop()
            for x in (self.answer, self.line, *self.socks):
                try:
                    if x:
                        x.close()
                except (OSError, ValueError):
                    pass
        super().close()


class Adapters:
    """Used by downloads like the other helpers: want(), look(), info(), fits(), open(), road()."""

    names = {}                                  # nothing is added or removed by the user
    words = "Wi-Fi adapter", "Ethernet adapter"

    def __init__(self, ask=lambda confirmed: sort(system(), _outs(), confirmed), path=None):
        self.ask, self.lock = ask, threading.RLock()
        self.path, self.stamp = path or os.path.join(core.HOME, "networks.json"), None
        self.confirmed = {}                                 # network -> {"name", "kind"}: the user says that it is not mobile
        self.waits, self.asks = {}, []                      # device -> Facts of those that wait; what the window shows of them
        self.found, self.when = {}, float("-inf")           # device -> Facts of those that may take part; when that was asked
        self.proof = {}                                     # device -> what is known about its internet
        self.held, self.watching = {}, False                # open connection -> (device, mark)
        self.used, self.seen = {}, {}

    def allowed(self, fresh=FRESH):
        """device -> Facts. Whoever is not in it any more loses its connections at once."""
        with self.lock:
            if time.monotonic() - self.when >= fresh:
                try:
                    self._read()
                    found, self.waits = self.ask(set(self.confirmed))
                except Exception:                           # whatever it was: no proof
                    found, self.waits = {}, {}
                self.found, self.when = found, time.monotonic()
                self.seen.update({**found, **self.waits})
                for s, (device, mark) in list(self.held.items()):
                    if s.fileno() < 0:
                        del self.held[s]
                    elif device not in found or found[device].mark != mark:
                        _cut(s)
            return self.found

    # ---- what the user has confirmed

    def _read(self):
        """Also when it was changed by another PinDown: a confirmation that was withdrawn counts nowhere any more."""
        try:
            at = os.stat(self.path)
            stamp = at.st_mtime_ns, at.st_size
            if stamp != self.stamp:
                with open(self.path, encoding="utf-8") as f:
                    self.confirmed = {str(i): {"name": str(n["name"]), "kind": str(n["kind"])} for i, n in json.load(f).items()}
                self.stamp = stamp
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.confirmed, self.stamp = {}, None

    def _write(self, networks):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + ".new", "w", encoding="utf-8") as f:
            json.dump(networks, f, ensure_ascii=False, indent=1)
        os.replace(self.path + ".new", self.path)
        self.stamp = None

    def waiting(self):
        """The adapters that would take part if the user confirms their network: [{"id", "name", "network", "title"}]"""
        return self.asks

    def confirm(self, network):
        """The user states that this network is not a mobile network. False if the adapter is in another one by now."""
        with self.lock:
            self.allowed(0)
            f = next((f for f in self.waits.values() if f.network == network), None)
            if not f:
                return False
            try:
                self._write({**self.confirmed, network: {"name": f.title or f.gateway, "kind": f.medium}})
            except OSError:
                return False
            self.allowed(0)
        self.look()
        return True

    def withdraw(self, network):
        """Its connections end at once."""
        with self.lock:
            self._read()
            left = {i: n for i, n in self.confirmed.items() if i != network}
            try:
                self._write(left)
            except OSError:                                 # at least for now
                self.confirmed = left
            self.allowed(0)
        self.look()

    # ---- does it lead to the internet?

    def _works(self, f):
        """An adapter may be connected and lead nowhere, or to a page that asks for a login. Asked in the background."""
        now = time.monotonic()
        with self.lock:
            p = self.proof.get(f.device)
            if not p or p["mark"] != f.mark:
                p = self.proof[f.device] = {"mark": f.mark, "good": False, "next": now + SETTLE, "pause": AGAIN, "busy": False}
            # Who is at work stays: a network that is gone for a moment comes back, as with the computer itself.
            needed = p["good"] and now - self.used.get(f.device, float("-inf")) < USED
            if not p["busy"] and not needed and now >= p["next"]:
                p["busy"] = True
                threading.Thread(target=self._prove, args=(f, p), daemon=True).start()
            return p["good"]

    def _prove(self, f, p):
        good = False
        try:
            good = any(self._probe(f, *probe) for probe in net.PROBES[:3])
        finally:
            with self.lock:
                p.update(good=good, busy=False, next=time.monotonic() + (PROVEN if good else p["pause"]),
                         pause=AGAIN if good else min(p["pause"] * 2, SELDOM))

    def _probe(self, f, url, status, words):
        u = urllib.parse.urlsplit(url)
        c = http.client.HTTPConnection(u.hostname, u.port, timeout=4)
        c._create_connection = lambda there, *a: self.dial(f.device, *there, timeout=4, use=False)
        try:
            c.request("GET", u.path, headers={"User-Agent": "PinDown", "Cache-Control": "no-cache"})
            r = c.getresponse()
            body = r.read(4096)
            return r.status == status and (words in body if words else not body)
        except (OSError, ValueError, http.client.HTTPException):
            return False
        finally:
            c.close()

    # ---- used by downloads

    def want(self):
        self.look()

    def look(self):
        """([device, ...], status key)"""
        found = self.allowed()
        # A proxy is meant for everything that leaves this computer, and it decides the way itself.
        if not (found or self.waits) or net.proxy("https://www.example.com/"):
            self.asks = []
            return [], "phone_none"
        # Nothing is sent through those that wait, not even to see whether there is internet.
        self.asks = [{"id": d, "name": self.info(d)["name"], "network": f.network, "title": f.title or f.gateway} for d, f in list(self.waits.items())]
        ready = [d for d, f in sorted(found.items(), key=lambda f: (f[1].medium, f[1].index, f[0])) if self._works(f)]
        return ready, "phone_ready" if ready else "phone_none"

    def info(self, device):
        f = self.seen[device]
        same = sorted((g.index, d) for d, g in {**self.found, **self.waits}.items() if g.medium == f.medium)
        place = next((i for i, (_, d) in enumerate(same) if d == device), 0)
        return {"name": self.words[f.medium == "cable"] + (f" {place + 1}" if place else ""), "kind": "nic"}

    def fits(self, device, link, remote):
        if not re.match(r"https?://", link, re.I) or net.proxy(link):
            return False
        return bool(addresses(urllib.parse.urlsplit(link).hostname or ""))

    def open(self, device, url, lo, hi, headers=None):
        self.used[device] = time.monotonic()
        return Fetch(_Reply(self, device, url, {**(headers or {}), "Range": f"bytes={lo}-{hi}", "Connection": "close"}))

    def road(self, device):
        """For torrents, see roads.py."""
        return (lambda host, port: self._plain(device, host, port)) if device in self.allowed() else None

    def _plain(self, device, host, port):
        s = self.dial(device, host, port)
        s.settimeout(None)
        return s

    def dial(self, device, host, port, timeout=CONNECT, hold=lambda s: None, use=True):
        """A connection to an address on the internet through this adapter. Raises OSError."""
        if use:
            self.used[device] = time.monotonic()
        problem = OSError("no address")
        for at in addresses(host)[:3]:
            f = self.allowed().get(device)
            p = self.proof.get(device)
            if not f or use and not (p and p["good"] and p["mark"] == f.mark):
                raise OSError("not allowed")
            try:
                s = bound(f, (at, port), timeout, hold)
            except OSError as e:
                problem = e
                continue
            s.settimeout(SILENT)
            self.keep(device, s, f.mark)
            return s
        raise problem

    def keep(self, device, sock, mark):
        """Watch over this connection until it is closed. Raises OSError if it must not go on."""
        with self.lock:
            f = self.allowed().get(device)
            if not f or f.mark != mark:
                sock.close()
                raise OSError("not allowed any more")
            self.held[sock] = device, f.mark
            if not self.watching:
                self.watching = True
                threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        while True:
            time.sleep(WATCH)
            with self.lock:
                self.allowed(WATCH / 2)
                if not self.held:
                    self.watching = False
                    return

    def close(self):
        with self.lock:
            self.ask, self.when = lambda confirmed: ({}, {}), float("-inf")
            self.allowed()


if __name__ == "__main__":      # python -m app.adapters: what this computer says about its adapters
    outs, all = _outs(), system(all=True)
    joins, waits = sort(all, outs)
    for f in all:
        word = doubt(f) or ("joins" if f.device in joins else "waits for the user" if f.device in waits else "good")
        print(f"{f.key[:9]:<10}{'the way out, ' if f.address in outs else ''}{word}: "
              + ", ".join(f"{k}={v!r}" for k, v in vars(f).items() if k in ("real", "up", "medium", "bus", "chip", "driver", "free")))
