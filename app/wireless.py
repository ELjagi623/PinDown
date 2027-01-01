"""Phones that help through the PinDown app for Android: over the cable, over the network both are in, or by radio.

* On the cable the app is reached through adb, which touches no radio.
* In the same network, where devices may talk to each other, the computer asks and the phone answers. That is an ordinary
  part of PinDown. It always is the computer that connects, so no firewall is in the way.
* Many schools and hotels keep the devices in their network apart. The cable works there. As an experiment, which the user
  has to switch on (`switch`), the computer can also call over Bluetooth and open a private network for the phone, next to
  its normal Wi-Fi. That makes some Wi-Fi cards change channels all the time, which slows down the computer's own
  connection. Whoever gains nothing from it is left alone for a long while.

In every case the phone downloads over its own Wi-Fi connection, never over mobile data (Wifi.java).

Every phone has its own pairing code. It is given over the cable, typed in, or agreed upon: both show the same six digits,
as when two computers are paired (peers.py, Meeting.java). Requests are encrypted and every block of data carries a check
value (Link.java). In the other direction, links shared to PinDown on the phone come here: `on_link`."""
import hashlib
import hmac
import io
import ipaddress
import json
import os
import platform
import re
import secrets
import select
import socket
import struct
import sys
import threading
import time
import urllib.parse

from . import core, seal, update

PORT = 47330
APP = "app.pindown"
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
APART = 4               # seconds without an answer on the network before the private one is opened
LINGER = 25             # seconds to stay connected after the last download
NEAR = 10               # seconds between looks at the phones in this network while somebody watches; a look wakes no phone
FAR = 60                # and otherwise
DECIDE = 90             # seconds to compare the digits
PROOF, WORTH = 12, 1e6  # after so many seconds a phone without a cable has to bring this many bytes per second
QUIET = 1800            # otherwise the radios stay quiet for half an hour
LOOK, PASSWORD = 1, 2   # what is open for the phone, see Direct.java
LINKS, PAIRED, LOW, NO_WIFI, METERED = 1, 2, 3, 4, 5        # what a phone signals, see Post.java
NO = ("", "low", "none", "metered", "off")      # why a phone does not help, in the answer to a look, see HelpService.java
REFUSED = {"low": "phone_low", "none": "phone_no_wifi", "metered": "phone_metered", "off": "phone_off",
           LOW: "phone_low", NO_WIFI: "phone_no_wifi", METERED: "phone_metered"}
BAND = 1                # 2.4 GHz: phones can use it next to their 5 GHz Wi-Fi, without switching to and fro
SPOT = "192.168.137.1"  # this computer in its own hotspot
HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native")


def _mac(key, *parts):
    m = hmac.new(key, digestmod=hashlib.sha256)
    for p in parts:
        m.update(p)
    return m.digest()


def _cipher(key, number, data):
    pad = b"".join(_mac(key, struct.pack(">Q", number), struct.pack(">Q", i)) for i in range((len(data) + 31) // 32))
    return bytes(a ^ b for a, b in zip(data, pad))


def _new_code():
    return "".join(secrets.choice(LETTERS) for _ in range(16))


class Keys:
    """Everything two paired devices share comes from the pairing code (Keys.java does the same)."""

    def __init__(self, code):
        if len(code) != 16 or set(code) - set(LETTERS):
            raise ValueError("code")
        self.code = code
        self.key = hashlib.sha256(b"PinDown pair " + code.encode("ascii")).digest()
        self.id = _mac(self.key, b"id")[:4]

    def pretty(self):
        return "-".join(self.code[i:i + 4] for i in range(0, 16, 4))

    def call(self, how, secret):
        """The Bluetooth signal for this phone. Nobody else can read the secret of the private network from it."""
        name = b""
        for c in socket.gethostname():          # whole characters, because long names get cut on the way
            if len(name + c.encode()) > 24:
                break
            name += c.encode()
        return b"PD" + self.id + bytes([how]) + _mac(self.key, b"name", name)[:4] + bytes(a ^ b for a, b in zip(secret, _mac(self.key, b"network")))


def network(secret):
    """Name and password of the private network."""
    return "DIRECT-PD-" + _mac(secret, b"id")[:4].hex(), "".join(LETTERS[b & 31] for b in _mac(secret, b"wifi")[:24])


# ---------------------------------------------------------------- talking to a phone

class _Wire:
    """Bluetooth that behaves like a socket."""

    def __init__(self, wire):
        self.wire, self.rest = wire, b""

    def sendall(self, data):
        from System import Array, Byte
        self.wire.Write(Array[Byte](data))

    def recv_into(self, room):
        self.rest = self.rest or bytes(self.wire.Read())
        n = min(len(room), len(self.rest))
        room[:n], self.rest = self.rest[:n], self.rest[n:]
        return n

    def shutdown(self, _):
        pass

    def close(self):
        self.wire.Dispose()


class Line:
    """A connection on which both sides have to prove that they know the pairing code."""

    def __init__(self, keys, sock):
        self.keys, self.sock, self.reads, self.sent = keys, sock, 0, 0
        hello = b"PND1" + keys.id + secrets.token_bytes(16)
        sock.sendall(hello)
        now = _mac(keys.key, hello, bytes(self._exactly(16)))
        self.reply, self.reply_check = _mac(now, b"reply"), _mac(now, b"reply check")
        self.request, self.request_check = _mac(now, b"request"), _mac(now, b"request check")
        self.now, self.lock, self.ours, self.theirs = now, threading.Lock(), None, None       # the last two: ciphers for files
        self.over = threading.Event()

    def _exactly(self, n):
        data, got = bytearray(n), 0
        view = memoryview(data)
        while got < n:
            _until_there(self.sock)
            k = self.sock.recv_into(view[got:])
            if not k:
                raise OSError("closed")
            got += k
        return data

    def send(self, request):
        with self.lock:
            self._put(b"J", _cipher(self.request, self.sent, json.dumps(request).encode()))

    say = send

    def pour(self, data):
        """A piece of a file for the phone, see moves.py."""
        with self.lock:
            self.ours = self.ours or seal.Stream(_mac(self.now, b"request file"))
            self._put(b"F", self.ours(self.sent, data))

    def _put(self, kind, data):
        head = kind + struct.pack(">I", len(data))
        self.sock.sendall(b"".join((head, data, _mac(self.request_check, struct.pack(">Q", self.sent), head, data)[:16])))
        self.sent += 1

    def message(self):
        """The next (type, data) from the phone."""
        head = bytes(self._exactly(5))
        n = struct.unpack(">I", head[1:])[0]
        if n > 1 << 20:
            raise OSError("bad message")
        data = self._exactly(n + 16)
        view = memoryview(data)
        if not hmac.compare_digest(_mac(self.reply_check, struct.pack(">Q", self.reads), head, view[:n])[:16], view[n:]):
            raise OSError("bad check")
        self.reads += 1
        if head[:1] == b"F":
            self.theirs = self.theirs or seal.Stream(_mac(self.now, b"reply file"))
            return b"F", self.theirs(self.reads - 1, view[:n])
        return head[:1], _cipher(self.reply, self.reads - 1, bytes(view[:n])) if head[:1] == b"J" else view[:n]

    def read(self):
        """The next (kind, data); a dict for J. The same as in peers.py."""
        kind, data = self.message()
        if kind != b"J":
            return kind, data
        what = json.loads(data)
        if not isinstance(what, dict):
            raise OSError("bad message")
        return kind, what

    def hear(self):
        kind, what = self.read()
        if kind != b"J":
            raise OSError("bad message")
        return what

    def close(self):
        self.over.set()
        _hang_up(self.sock)

    def ask(self, request):
        self.send(request)
        kind, data = self.message()
        if kind != b"J":
            raise OSError("bad message")
        return json.loads(data)


class Channel(io.RawIOBase):
    """A part of a file, through a phone. Reads like the output of `curl -i`; connects on the first read."""

    def __init__(self, keys, address, request, count=None):
        super().__init__()
        self.count = count                  # told about every block that arrives
        self.keys, self.address, self.request = keys, address, request
        self.sock, self.line, self.rest, self.over = None, None, memoryview(b""), False
        self.lock = threading.Lock()

    def readable(self):
        return True

    def _connect(self):
        self.request["at"] = _addresses(self.request["url"])
        s = _connect(self.address, 6)
        with self.lock:
            if self.over:
                s.close()
                raise OSError("closed")
            self.sock = s
        s.settimeout(25)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.line = Line(self.keys, s)
        self.line.send(self.request)

    def readinto(self, room):
        try:
            if not self.line and not self.over:
                self._connect()
            while not self.rest:
                if self.over:
                    return 0
                kind, data = self.line.message()
                if kind == b"E":
                    return 0
                if self.count and kind == b"D":
                    self.count(len(data))
                if kind == b"J":
                    r = json.loads(data)
                    if not r.get("code"):
                        return 0
                    lines = [f"HTTP/1.1 {int(r['code'])} -", *(f"{k}: {v}" for k, v in (r.get("headers") or {}).items())]
                    data = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")
                self.rest = memoryview(data)
        except (OSError, ValueError, AttributeError, TypeError):    # to the download this is a lost connection
            return 0
        n = min(len(room), len(self.rest))
        room[:n] = self.rest[:n]
        self.rest = self.rest[n:]
        return n

    def stop(self):
        with self.lock:
            self.over = True
            s = self.sock
        _hang_up(s)


def _connect(address, seconds):
    return socket.create_connection(_where(address), seconds)


def _where(address):
    host, _, port = address.partition(":")
    return host, int(port or PORT)


def _until_there(sock):
    """Wait until there is something to read. A Mac does not wake a thread that waits with a time limit when another one
    closes the connection: it would only notice at the end of that time. So look up twice a second."""
    if sys.platform != "darwin" or not sock.gettimeout():
        return
    end = time.monotonic() + sock.gettimeout()
    while time.monotonic() < end:
        number, p = sock.fileno(), select.poll()
        if number < 0:
            raise OSError("closed")
        p.register(number, select.POLLIN)
        if p.poll(500):
            return
    raise TimeoutError("timed out")


def _hang_up(sock):
    for end in (lambda: sock.shutdown(socket.SHUT_RDWR), lambda: sock.close()):
        try:
            end()
        except Exception:
            pass


class Fetch:
    """Looks like the subprocess the download engine expects."""

    def __init__(self, channel):
        self.channel = channel
        self.stdout = io.BufferedReader(channel, 262144)

    def poll(self):
        return 0 if self.channel.over else None

    def kill(self):
        self.channel.stop()

    def wait(self, timeout=None):
        self.channel.stop()
        return 0


_hosts = {}


def _addresses(url):
    """Where the link leads, for phones that cannot look it up themselves (a VPN app may prevent it)."""
    host = urllib.parse.urlsplit(url).hostname or ""
    found, when = _hosts.get(host, ([], 0))
    if time.time() - when > 300:
        try:
            found = list(dict.fromkeys(a[4][0] for a in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))
            found = [a for a in found if ipaddress.ip_address(a.split("%")[0]).is_global][:6]
        except (OSError, ValueError):
            found = []
        _hosts[host] = found, time.time()
    return found


def _agree(sock):
    """The computer's half of the pairing with digits, the same as between two computers (peers.py): it commits to its key
    before it sees the phone's, so nobody in between can choose the digits. Returns (keys, digits)."""
    from .peers import _x25519
    mine = secrets.token_bytes(32)
    opened = _x25519(mine) + secrets.token_bytes(16)
    sock.sendall(b"PNDP" + hashlib.sha256(b"PinDown commit" + opened).digest())
    theirs = b""
    while len(theirs) < 48:
        got = sock.recv(48 - len(theirs))
        if not got:
            raise OSError("closed")
        theirs += got
    if theirs == bytes(48):
        raise core.UserError("phone_closed")
    sock.sendall(opened)
    shared = _x25519(mine, theirs[:32])
    if not any(shared):
        raise OSError("bad key")
    base = _mac(hashlib.sha256(b"PinDown pair 2" + shared).digest(), opened, theirs)
    code = "".join(LETTERS[b & 31] for b in _mac(base, b"code")[:16])
    return Keys(code), "%06d" % (int.from_bytes(_mac(base, b"digits")[:8], "big") % 1000000)


# ---------------------------------------------------------------- the helper

class Wireless:
    """`want()` calls the phones; `look()` says who answered. Without a paired phone it does nothing."""

    def __init__(self, path=None):
        self.path = path or os.path.join(core.HOME, "phone.json")
        self.lock, self.loading = threading.RLock(), threading.Lock()
        self.wanted = 0.0                   # until when somebody needs the phones
        self.since = 0.0
        self.here = {}                      # phone id -> {"address", "seen", "asked", "until", "no"}; `until`: when it counts as gone
        self.cables = {}                    # phone id -> {"serial", "address", "no"} for phones on the cable
        self.asked_cable = {}               # serial -> (phone id or "", when)
        self.removed = set()                # ids of phones the user has taken away: they are not paired again by themselves
        self.installing = threading.Lock()  # one pairing over the cable at a time
        self.renewed = set()                # serials that were given a newer app, or refused it
        self.on, self.quiet = False, 0.0    # may the radios be used? Not before this time.
        self.got, self.first = 0, None      # what came by radio since when, to see if it is worth it
        self.told = {}                      # phone id -> (what it signalled, when)
        self.greeting = set()               # who is being talked to right now
        self.note = "searching"
        self.watched = 0.0                  # when somebody last looked at the list of devices
        self.looked, self.silent = 0.0, 0   # the last look at the phones in this network; how many in a row found nobody
        self.found = {}                     # phones that wait to be paired: id -> {"address", "name", "seen"}
        self.meeting, self.choice = None, threading.Event()         # a pairing with digits, as in peers.py
        self.running = self.listening = self.closed = False
        self.sheet = 0.0                    # when the code was last on the screen
        self.callback, self.taken = None, []
        self.on_files = None                # called with a device that has files for this computer, see moves.py
        self.takes = {}                     # phone id -> can its app receive files? Older ones cannot.
        self.boards = {}                    # phone id -> how much it wants to know about the downloads, None: an older app; see board.py
        self.sees = lambda: False           # may phones see the downloads of this computer?
        self.air = None
        self.password_works = True
        self.phones, self.open_ = {}, False             # phone id -> {"name", "code", "apart"}; left a hotspot open?
        self.next, self.secret = Keys(_new_code()), secrets.token_bytes(10)
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            phones = {str(i): dict(p) for i, p in saved["phones"].items() if Keys(p["code"])}
            self.next, self.secret, self.phones = Keys(saved["next"]), bytes.fromhex(saved["secret"])[:10], phones
            self.open_, self.on = bool(saved.get("open")), saved.get("on") is True
            self.removed = {str(i) for i in saved.get("removed") or ()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def _save(self):
        with self.lock:
            data = {"next": self.next.code, "secret": self.secret.hex(), "phones": self.phones, "open": self.open_, "on": self.on,
                    "removed": sorted(self.removed)}
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path + ".new", "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(self.path + ".new", self.path)
            except OSError:
                pass

    @property
    def names(self):
        with self.lock:
            return {i: p["name"] for i, p in self.phones.items()}

    @property
    def keys(self):
        """The code for the next phone. While the sheet with it is open, that phone is called as well."""
        self.sheet = time.time()
        return self.next

    def forget(self, device=None):
        """Unpair one phone, or all. Its code is worth nothing from now on, and the private network gets a new password."""
        with self.lock:
            for i in [device.split(":")[-1]] if device else list(self.phones):
                p, there = self.phones.pop(i, None), self.cables.get(i) or self.here.get(i)
                self.here.pop(i, None)
                if p:
                    self.removed.add(i)
                if p and there:
                    threading.Thread(target=self._once, args=(Keys(p["code"]), there["address"], {"do": "bye"}), daemon=True).start()
            self.secret = secrets.token_bytes(10)
        self._save()

    def switch(self, on):
        """The user's choice: may the radios be used where the network keeps the devices apart?"""
        self.on, self.quiet = bool(on), 0.0
        self._save()

    def enough(self):
        """The private network brought nothing: close it at once, and do not disturb the computer's Wi-Fi again for a while."""
        self.quiet = time.time() + QUIET

    @property
    def radio(self):
        return self.on and time.time() >= self.quiet

    # ---- used by downloads

    def want(self, seconds=8):
        """Keep the phones around for some seconds. Call again to stay connected."""
        with self.lock:
            now = time.time()
            if not self.phones and now - self.sheet > 5:
                return
            if now > self.wanted + LINGER:
                self.since = now
            self.wanted = max(self.wanted, now + seconds)
            if not self.running and not self.closed:
                self.running = True
                threading.Thread(target=self._run, daemon=True).start()

    def look(self):
        """([device, ...], status key)"""
        with self.lock:
            if not self.phones:
                return [], "phone_none"
            now = time.time()
            there = {**{i: p for i, p in self.here.items() if p["until"] > now}, **self.cables}         # the cable is better
            fit = ["air:" + i for i, p in there.items() if not p["no"] and i in self.phones]
            why = [p["no"] for p in there.values() if p["no"]] + [w for w, t in self.told.values() if time.time() - t < 60]
        if fit:
            return fit, "phone_ready"
        return [], next((REFUSED[w] for w in why if w in REFUSED), "phone_no_gain" if self.on and now < self.quiet else self.note)

    def status(self, id):
        """One key: how is this paired phone?"""
        with self.lock:
            p = self.cables.get(id) or self.here.get(id)
            if p and (id in self.cables or p["until"] > time.time()):
                return "searching" if p["no"] == "wait" else REFUSED.get(p["no"], "phone_ready")
            what, when = self.told.get(id, (0, 0))
            return REFUSED[what] if time.time() - when < 60 else "searching" if self.note == "searching" else "phone_away"

    def info(self, device):
        id = device[4:]
        return {"name": self.names.get(id, "Android"), "kind": "usb" if id in self.cables else "air", "phone_id": id}

    def fits(self, device, link, remote):
        return link.lower().startswith(("http://", "https://"))

    def open(self, device, url, lo, hi, headers=None):
        with self.lock:
            id = device[4:]
            cable = id in self.cables
            there, phone = self.cables.get(id) or self.here.get(id), self.phones.get(id)
        request = {"do": "fetch", "url": url, "lo": lo, "hi": hi, "headers": {k: v for k, v in (headers or {}).items() if k.lower() != "cookie"}}
        return Fetch(Channel(Keys(phone["code"]) if phone else self.next, there["address"] if there else "", request, self._arrived if there and _spot(there["address"]) else None))

    def road(self, device):
        """For torrents, see roads.py. Only a phone on the cable can do that: the app itself has no such road."""
        with self.lock:
            serial = (self.cables.get(device[4:]) or {}).get("serial")
        if serial and getattr(core, "plugged", {}).get(serial) == "phone_ready":
            from . import roads
            return roads.phone(serial)

    def there(self, id):
        """Can files be sent to this phone right now? Whether it may download does not matter for that."""
        with self.lock:
            p = self.here.get(id)
            return id in self.cables or bool(p) and p["until"] > time.time()

    def line(self, id, seconds=30):
        """A connection to this phone for files, over the cable if there is one. Raises OSError if it is not here."""
        with self.lock:
            there, phone = self.cables.get(id) or self.here.get(id), self.phones.get(id)
        if not there or not phone:
            raise OSError("away")
        if "serial" in there:
            self._rouse(there["serial"])
        sock = _connect(there["address"], 6)
        try:
            sock.settimeout(seconds)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            line = Line(Keys(phone["code"]), sock)
            if self.takes.get(id) is None:
                info = line.ask(self._hello())
                self.takes[id], self.boards[id] = info.get("files") is True, _look(info)
            if "serial" in there:
                threading.Thread(target=self._keep_up, args=(line, there["serial"]), daemon=True).start()
            return line
        except BaseException:
            _hang_up(sock)
            raise

    def _hello(self):
        return {"do": "hello", "name": platform.node(), "radio": self.on, "board": bool(self.sees())}

    def call(self, id):
        """See whether this phone is where it was last."""
        with self.lock:
            phone = self.phones.get(id) or {}
        if phone.get("address") and not _spot(phone["address"]):
            self._greet(Keys(phone["code"]), phone["address"])

    @staticmethod
    def _rouse(serial):
        core.adb("-s", serial, "shell", f"am broadcast -n {APP}/.Pair", timeout=8)

    def _keep_up(self, line, serial):
        """Samsung freezes an app in the background after some seconds, whatever locks it holds. What comes in by Wi-Fi
        wakes it again, but what comes through the cable does not. A broadcast does."""
        while not line.over.wait(3):
            self._rouse(serial)

    def begin(self, device, title):
        """Show on the phone that it begins to download."""
        with self.lock:
            there, phone = self.cables.get(device[4:]) or self.here.get(device[4:]), self.phones.get(device[4:])
        if there and phone:
            self._once(Keys(phone["code"]), there["address"], {"do": "begin", "title": title[:200], "name": platform.node()})

    def _arrived(self, n):
        """Over the private network."""
        self.got += n
        self.first = self.first or time.time()

    def close(self):
        self.closed, self.wanted = True, 0
        end = time.time() + 10              # a hotspot must not stay behind
        while (self.running or self.listening) and time.time() < end:
            time.sleep(0.05)

    # ---- links from the phone

    def on_link(self, callback):
        """callback(url, name of the phone) for everything shared to PinDown on a phone."""
        self.callback = callback
        if not self.listening and not self.closed:
            self.listening = True
            threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        """Looks in on the phones on the cable, and hears those nearby. For that the computer sends nothing."""
        air, tried, n, listening, near = None, {}, 0, False, _Ear()
        try:
            while not self.closed:
                time.sleep(1)
                n += 1
                if n % 2:
                    self._cables()
                try:
                    self._look_near(near)
                except (OSError, ValueError):           # the network has just gone
                    pass
                # Switched off means no radio at all.
                wanted = self.on and (self.phones or time.time() - self.sheet < 5)
                air = air or wanted and self._native()
                if not air or not wanted:
                    if air and listening:
                        listening = air.StopListening()
                    continue
                listening = True
                air.Listen()                    # again and again: Bluetooth may be switched off and on
                for line in list(air.Heard()):
                    id, what, address, kind = line.split()
                    phone, keys = next(((i, k) for i, k in self._everybody() if k.id.hex() == id), (None, None))
                    if not keys:
                        continue
                    if int(what) in (LOW, NO_WIFI, METERED):
                        self.told[phone] = int(what), time.time()
                    elif time.time() > tried.get(id, 0) and id not in self.greeting:
                        tried[id] = time.time() + 4
                        self.greeting.add(id)
                        threading.Thread(target=self._by_bluetooth, args=(keys, int(address), int(kind)), daemon=True).start()
        finally:
            near.close()
            if air:
                air.StopListening()
            for id in list(self.cables):
                self._unplug(id)
            self.listening = False

    def _by_bluetooth(self, keys, address, kind):
        sock = None
        try:
            from PinDown import Wire
            sock = _Wire(Wire(address, kind))
            self._talk(keys, Line(keys, sock), None)
        except Exception:                       # .NET has its own; the phone keeps signalling, so there is a next time
            pass
        finally:
            if sock:
                sock.close()
            self.greeting.discard(keys.id.hex())

    def _links(self, line):
        """Fetch what was shared, then tell the phone that it arrived."""
        r = line.ask({"do": "links"})
        for link in r.get("links") or []:
            mark = (str(r.get("id")), int(link["n"]), str(link["url"]))
            if mark not in self.taken and self.callback:        # the phone may not have heard that we have it
                self.taken = [*self.taken[-99:], mark]
                self.callback(mark[2], str(r.get("name") or "Android")[:40])
        if self.callback and r.get("links"):
            line.ask({"do": "took", "n": [int(x["n"]) for x in r["links"]]})

    # ---- phones in the same network

    def _look_near(self, ear):
        """Is a paired phone here, and does it have something for us? An answer to this costs the phone next to nothing, so the
        user can see who is there before anything is downloaded. With the sheet open it also finds phones that wait to be paired."""
        now = time.time()
        for a, data in ear.heard():
            self._heard_near(a, data, ear, now)
        with self.lock:
            open_, seen = now - self.sheet < 5, now - self.watched < 5
            phones = [(i, Keys(p["code"]), p.get("address")) for i, p in self.phones.items() if i not in self.cables]
            pause = 2 if open_ or seen and self.silent < 3 else NEAR if seen and self.silent < 6 else NEAR * 3 if seen else FAR
            if now - self.looked < pause or not (phones or open_) or self.running and not open_:
                return
            if phones and self.silent > 1 and self.note == "searching" and not self.running:
                self.note = "phone_away"
            self.looked, self.silent = now, self.silent + 1
        ear.look([k for _, k, _ in phones], {a for _, _, a in phones if a}, open_)

    def _heard_near(self, address, data, ear, now):
        if data[:4] == b"PD=4" and data[4:12] == ear.ring and now - self.sheet < 5 and len(self.found) < 20:
            try:
                d = json.loads(data[12:])
                id = "".join(c for c in str(d["id"]) if c.isalnum())[:16]
                self.found[id] = {"address": address, "name": _clean(d.get("name")), "seen": now}
            except (ValueError, KeyError, TypeError):
                pass
            return
        for i, k in self._everybody():
            if not i:
                continue
            if data[:4] == b"PD!3" and len(data) == 36 and hmac.compare_digest(_mac(k.key, b"knock", data[4:20])[:16], data[20:]):
                self._greet(k, address)                     # it has a link for us
                return
            q = next((q for code, _, q in ear.questions if code == k.code and len(data) == 22 and data[:4] == b"PD:3"
                      and hmac.compare_digest(_mac(k.key, b"there", q, data[20:])[:16], data[4:20])), None)
            if not q:
                continue
            with self.lock:
                self.silent, old = 0, self.here.get(i)
                self.here[i] = {"address": address, "seen": now, "asked": old["asked"] if old else 0.0, "until": now + 2.5 * FAR,
                                "no": NO[data[20]] if data[20] < len(NO) else "off"}
                self.told.pop(i, None)
                if self.phones[i].get("address") != address:
                    self.phones[i]["address"] = address
                    self._save()
            if data[21]:
                self._greet(k, address)
            return

    def nearby(self):
        """Asked every second while the sheet shows the page for Android: which phones wait to be paired, and how does it go?
        The same words as `Peers.nearby`."""
        now = time.time()
        with self.lock:
            if now - self.sheet > 5:
                self.found, self.opened = {}, now
            self.sheet = now
            found = [{"address": f["address"], "name": f["name"], "kind": "android"} for i, f in sorted(self.found.items(), key=lambda f: f[1]["name"])
                     if now - f["seen"] < 7]
        places = _places()
        self.want()                             # so that a phone that was just given the code is found
        return {"name": "", "found": found, "pairing": dict(self.meeting) if self.meeting else None, "note": "" if places else "web_offline",
                "address": "", "code": self.next.pretty(), "long": now - self.opened > 20}

    opened = 0.0

    def nearby_end(self):
        self.sheet = 0.0
        self.answer(False)
        if self.meeting and self.meeting["state"] in ("done", "failed"):
            self.meeting = None

    def ask(self, address):
        """Pair with a phone that `nearby` has found, or one at an address the user typed."""
        address = str(address).strip()
        with self.lock:
            if not re.fullmatch(r"[\w.-]+(:\d{1,5})?", address, re.A) or self.meeting and self.meeting["state"] in ("busy", "code", "wait"):
                return False
            self.choice = threading.Event()
            self.meeting = {"state": "busy", "name": "", "kind": "android", "code": ""}
        threading.Thread(target=self._pair, args=(address,), daemon=True).start()
        return True

    def answer(self, yes):
        """The user has compared the digits."""
        m = self.meeting
        if m and m["state"] == "code":
            m["state"] = "wait" if yes else "failed"
            self.choice.set()

    def _pair(self, address):
        sock, mine = None, self.meeting
        fail = lambda note: mine.update(state="failed", note=note)
        try:
            try:
                sock = _connect(address, 5)
            except (OSError, ValueError):
                return fail("phone_unreachable")
            sock.settimeout(10)
            keys, digits = _agree(sock)
            line = Line(keys, sock)
            who = line.ask({"do": "pair", "name": platform.node()})
            id, name = "".join(c for c in str(who["id"]) if c.isalnum())[:16], _clean(who.get("name"))
            if not id:
                raise ValueError("id")
            mine.update(name=name, code=digits, state="code")
            theirs, turn = [], threading.Event()
            sock.settimeout(DECIDE + 5)

            def listen():
                try:
                    kind, data = line.message()
                    theirs.append(kind == b"J" and json.loads(data).get("yes") is True)
                except (OSError, ValueError, AttributeError):
                    theirs.append(None)
                turn.set()
            threading.Thread(target=listen, daemon=True).start()
            end, said = time.time() + DECIDE, False
            while time.time() < end and not self.closed:
                if self.choice.is_set() and not said:
                    said = True
                    line.send({"do": "yes" if mine["state"] == "wait" else "no"})
                    if mine["state"] != "wait":
                        return fail("")
                if turn.is_set() and not theirs[0]:
                    return fail("peer_failed" if theirs[0] is None else "peer_refused")
                if said and turn.is_set():
                    sock.settimeout(8)
                    kind, data = line.message()             # it has written the code down
                    if kind != b"J" or json.loads(data).get("done") is not True:
                        return fail("peer_failed")
                    now = time.time()
                    with self.lock:
                        self.phones[id] = {"name": name, "code": keys.code, "address": address}
                        self.removed.discard(id)
                        self.here[id] = {"address": address, "seen": now, "asked": now, "until": now + FAR, "no": ""}
                        self.found.pop(id, None)
                    self._save()
                    mine.update(state="done")
                    return
                time.sleep(0.05)
            fail("peer_failed")
        except core.UserError as e:
            fail(e.key)
        except (OSError, ValueError, KeyError, TypeError):
            fail("peer_failed")
        finally:
            _hang_up(sock)

    # ---- phones on the cable

    def _cables(self):
        """Reach the app on every paired phone that core sees on the cable, and pair those that have it but are not."""
        plugged = {s for s, note in dict(getattr(core, "plugged", {})).items() if note != "phone_unauthorized"}
        for id, c in list(self.cables.items()):
            if c["serial"] not in plugged or id not in self.phones or time.time() - c["seen"] > 12:
                self._unplug(id)
        for s in plugged - {c["serial"] for c in self.cables.values()}:
            id, when = self.asked_cable.get(s, ("", 0))
            # The question also wakes a sleeping app.
            if time.time() - when > (5 if id in self.phones else 300 if id in self.removed else 30):
                m = re.search(r'data="id:(\w+)', core.adb("-s", s, "shell", f"am broadcast -n {APP}/.Pair", timeout=8))
                self.asked_cable[s] = id, _ = m.group(1) if m else "", time.time()
                if id and id not in self.phones and id not in self.removed:
                    self._adopt(s)
                if id in self.phones:
                    port = core.adb("-s", s, "forward", "tcp:0", f"tcp:{PORT}", timeout=8).strip()
                    if port.isdigit():
                        self.cables[id] = {"serial": s, "address": f"127.0.0.1:{port}", "seen": time.time(), "no": "wait"}
        for id, c in list(self.cables.items()):
            if id in self.phones:
                self._greet(Keys(self.phones[id]["code"]), c["address"])

    def _unplug(self, id):
        c = self.cables.pop(id, None)
        if c:
            core.adb("-s", c["serial"], "forward", "--remove", "tcp:" + c["address"].split(":")[1], timeout=5)

    # ---- finding the phones

    def _everybody(self):
        """[(phone id or None, keys), ...]. None: whoever gets the code that is on the screen."""
        with self.lock:
            return [(i, Keys(p["code"])) for i, p in self.phones.items()] + ([(None, self.next)] if time.time() - self.sheet < 5 else [])

    def _native(self):
        """The part that speaks to the radios, or False. Loading it takes a second, so `look` must not wait for this lock."""
        with self.loading:
            if self.air is None:
                air = False
                if core.WINDOWS:
                    try:
                        core.load_dotnet().AddReference(os.path.join(HERE, "PinDown.Native.dll"))
                        from PinDown import Air as air
                        if self.open_:              # PinDown ended without closing its hotspot
                            air.CloseLeftover()
                            self.open_ = False
                            self._save()
                    except Exception:               # older Windows, or started from source without building it
                        air = False
                self.air = air
            return self.air

    def _call(self, keys, how):
        """Signal to these phones; nothing changes for those already being called."""
        calls = [k.call(how, self.secret) for k in keys[:5]]
        if calls != self.calls:
            self.calls = calls
            if self.air:
                from System import Array, Byte
                self.air.StopSignals()
                for c in calls:
                    self.air.Signal(Array[Byte](c))

    def _open_network(self, air, secret):
        """Open what the phone can join. Returns what the signal has to say."""
        name, password = network(secret)
        if self.password_works:
            if air.SpotState == "off":
                self.open_ = True
                self._save()
                air.OpenSpot(name, password, BAND)
            if air.SpotState == "on":
                return PASSWORD
            if air.SpotState == "starting":
                return 0
            self.password_works = False         # not on this computer
            air.CloseSpot()
        air.OpenNet(name, password)
        return LOOK if air.NetState == "Started" else 0

    def _close_network(self, air):
        air.CloseNet()
        air.CloseSpot()
        if self.open_:
            self.open_ = False
            self._save()

    def _run(self):
        air, ear, self.calls = None, _Ear(), []
        alone, asked, opened, secret, strangers, began, dialed = {}, 0.0, 0.0, self.secret, {}, time.time(), 0.0
        self.first, self.got = None, 0
        try:
            while not self.closed and time.time() < self.wanted + LINGER:
                now = time.time()
                if self.first and now - self.first > PROOF:
                    if self.got / (now - self.first) < WORTH:
                        self.enough()
                    self.first, self.got = None, 0
                if self.radio:
                    air = air or self._native()
                elif air:                           # switched off, or it was not worth it
                    self._call([], 0)
                    self._close_network(air)
                    air, opened = None, 0.0
                    with self.lock:
                        self.here = {i: p for i, p in self.here.items() if not _spot(p["address"])}
                everybody = self._everybody()
                missing = [(i, k) for i, k in everybody if i not in self.here and i not in self.cables]
                if secret != self.secret:           # a phone was forgotten: it must not get in again
                    if air:
                        self._close_network(air)
                    opened, secret = 0.0, self.secret
                if missing and now < self.wanted:
                    self.note = "searching" if now - self.since < 40 else "phone_away"
                    for i, k in missing:
                        alone.setdefault(k.code, now)
                    where = _region(air)
                    apart = any(now - alone[k.code] > (1.5 if i and self.phones.get(i, {}).get("apart") == where else APART) for i, k in missing)
                    how = 0
                    if air and (apart or opened):
                        opened = opened or now
                        how = self._open_network(air, secret)
                        if how == PASSWORD and now - opened > 30 and not self.here:     # the old way may work for this phone
                            self.password_works, opened = False, now
                    self._call([k for _, k in missing] if air else [], how)
                    if now - asked > (1 if now - began < 30 or air else 5):
                        asked = now
                        ear.ask([k for _, k in missing], air, {self.phones.get(i, {}).get("address") for i, _ in missing} - {None})
                    if now - dialed > 15:           # some networks lose the questions, but not a connection to where it was last
                        dialed = now
                        for i, k in missing:
                            if i and self.phones.get(i, {}).get("address"):
                                self._greet(k, self.phones[i]["address"])
                else:
                    self._call([], 0)
                for i, k in everybody:
                    if i in self.here:
                        alone.pop(k.code, None)
                found = ear.answers()                               # address -> code
                if air:
                    for a in list(air.Joined()):
                        if a in found or any(p["address"] == a for p in self.here.values()):
                            strangers.pop(a, None)
                            continue
                        if now - strangers.setdefault(a, now) > 20:     # not one of ours
                            air.Drop(a)
                        for _, k in missing:
                            self._greet(k, a)
                for a, code in found.items():
                    k = next((k for i, k in missing if k.code == code), None)
                    if k:
                        self._greet(k, a)
                for i, p in list(self.here.items()):
                    if now - p["asked"] > 4 and i in self.phones:
                        p["asked"] = now
                        self._greet(Keys(self.phones[i]["code"]), p["address"])
                    if now > p["until"] or i not in self.phones:
                        self.here.pop(i, None)
                time.sleep(0.3)
        finally:
            ear.close()
            self._call([], 0)
            if air:
                self._close_network(air)
            with self.lock:
                for p in self.here.values():        # still in this network, as far as we know; `_look_near` goes on asking
                    p["until"] = max(p["until"], time.time() + 1.5 * FAR)
                self.here = {i: p for i, p in self.here.items() if not _spot(p["address"])}
                self.running, self.note, self.looked = False, "searching" if self.here else "phone_away", 0.0
            if time.time() < self.wanted and not self.closed:       # wanted again at the last moment
                self.want()

    def _greet(self, keys, address):
        """In a thread of its own: a phone that does not answer must not keep the others waiting."""
        mark = keys.code + address
        if mark not in self.greeting:
            self.greeting.add(mark)
            threading.Thread(target=self._meet, args=(keys, address, mark), daemon=True).start()

    def _meet(self, keys, address, mark):
        sock = None
        try:
            sock = _connect(address, 5)
            sock.settimeout(8)
            self._talk(keys, Line(keys, sock), address)
        except (OSError, ValueError, KeyError, TypeError) as e:
            for c in list(self.cables.values()):            # plugged out and in again, or adb has started anew: set it up afresh
                if c["address"] == address and isinstance(e, ConnectionRefusedError):
                    c["seen"] = 0
            for p in list(self.here.values()):
                if p["address"] == address:                 # it answered in the last seconds: once may be bad luck
                    p["until"] = min(p["until"], p["seen"] + 14)
        finally:
            _hang_up(sock)
            self.greeting.discard(mark)

    def _once(self, keys, address, request):
        sock = None
        try:
            sock = _connect(address, 5)
            sock.settimeout(8)
            Line(keys, sock).ask(request)
        except (OSError, ValueError):
            pass
        finally:
            _hang_up(sock)

    def _talk(self, keys, line, address):
        """The phone has proven that it knows the code. Who is it, and how is it?"""
        info = line.ask(self._hello())
        id = "".join(c for c in str(info["id"]) if c.isalnum())[:16]
        name = _clean(info.get("name"))
        with self.lock:
            old, before = self.phones.get(id), dict(self.phones.get(id) or {})
            if keys.code == self.next.code:                     # a new phone, or a known one that was paired again
                self.phones[id] = {"name": name, "code": keys.code}
                self.removed.discard(id)
                self.next = Keys(_new_code())
                self.meeting = {"state": "done", "name": name, "kind": "android", "code": ""}        # the sheet says so
            elif not old or old["code"] != keys.code:           # a copy of the code on another phone
                return
            p = self.phones[id]
            p["name"] = name
            cable = self.cables.get(id)
            if cable and cable["address"] == address:
                cable.update(seen=time.time(), no=str(info.get("no") or ""))
            elif address:
                p["address"] = address
                p["apart"] = _region(self.air) if self.air and _spot(address) else ""
                now = time.time()
                self.here[id] = {"address": address, "seen": now, "asked": now, "until": now + (14 if self.running else 2.5 * FAR),
                                 "no": str(info.get("no") or "")}
                self.told.pop(id, None)
            self.takes[id], self.boards[id] = info.get("files") is True, _look(info)
            if p != before:
                self._save()
            old_app = cable if cable and cable["address"] == address and _number(info.get("app")) < update.code() else None
        if old_app and old_app["serial"] not in self.renewed and not core.together:
            self.renewed.add(old_app["serial"])
            threading.Thread(target=self._renew, args=(old_app["serial"],), daemon=True).start()
        if info.get("links") and self.callback:
            self._links(line)
        if info.get("giving") and self.on_files and address:            # too much for Bluetooth
            self.on_files("air:" + id)

    # ---- putting the app on a phone that is connected by cable

    def _renew(self, serial):
        """The app on a paired phone is older than the one that came with this program. It starts again by itself."""
        apk = os.path.join(HERE, "PinDown.apk")
        if os.path.exists(apk):
            core.adb("-s", serial, "install", "-r", "-g", apk, timeout=120)

    def _adopt(self, serial):
        """A phone on the cable has the app but is not paired: pair it over the cable without asking; on the phone the user
        has allowed this computer in already. Not while something is downloaded: the phone helps through its own curl then,
        and would be interrupted."""
        if core.together or not self.installing.acquire(blocking=False):
            return
        try:
            # Android lets an app that is not in front start working only if it is exempt from saving power.
            core.adb("-s", serial, "shell", f"dumpsys deviceidle whitelist +{APP}", timeout=8)
            self._pair_cable(serial)
        finally:
            self.installing.release()

    def _pair_cable(self, serial):
        """Give the app on this phone a code through the cable. False if it did not take it."""
        code = _new_code()
        radio = "true" if self.on else "false"          # otherwise the app switches Bluetooth on
        m = re.search(r"paired id:(\w+)", core.adb("-s", serial, "shell", f"am broadcast -n {APP}/.Pair --es code {code} --ez radio {radio}"))
        if not m:
            return False
        name = core.adb("-s", serial, "shell", "settings get global device_name; getprop ro.product.model").strip().splitlines()
        with self.lock:
            self.phones[m.group(1)] = {"name": next((n.strip()[:40] for n in name if n.strip() not in ("", "null")), "Android"), "code": code}
            self.removed.discard(m.group(1))
            self.asked_cable.pop(serial, None)
        self._save()
        core.forget_phone(serial)                       # from now on the app helps, not the phone's curl
        return True

    def install(self, serial):
        with self.installing:
            self._install(serial)

    def _install(self, serial):
        apk = os.path.join(HERE, "PinDown.apk")
        if not os.path.exists(apk):
            raise core.UserError("app_missing")
        out = core.adb("-s", serial, "install", "-r", "-g", apk, timeout=120)
        if "Success" not in out:            # Xiaomi and others have a switch of their own for this
            raise core.UserError("app_blocked" if re.search("USER_RESTRICTED|ABORTED", out) else "app_refused")
        # Android otherwise puts background apps to sleep after a while. Some phones also silence a new app's notification.
        core.adb("-s", serial, "shell", f"dumpsys deviceidle whitelist +{APP}; "
                 f"cmd appops set {APP} POST_NOTIFICATION allow; am start -n {APP}/.MainActivity")
        time.sleep(1.5)                         # a new app has to be opened once before it may receive anything
        if not self._pair_cable(serial):
            raise core.UserError("app_refused")


def _look(info):
    n = info.get("board")
    return n if isinstance(n, int) and not isinstance(n, bool) else None


def _number(v):
    return v if isinstance(v, int) else 0


def _region(air):
    """Roughly, which network is this computer in? Whether devices are kept apart there is worth remembering."""
    mine = [a.split()[0] for a in air.Addresses()] if air else []
    return next((a.rsplit(".", 2)[0] for a in mine if a != SPOT), "")


def _spot(address):
    """Is this in the private network?"""
    return address.startswith("192.168.137.")


def _clean(name):
    return re.sub(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", str(name or "")).strip()[:40] or "Android"


def _places():
    """{own address: where a question reaches everybody}, for the networks a phone can be in as well"""
    from . import web
    return {n.address: str(n.network.broadcast_address) for n in web.networks()}


class _Ear:
    """Asks on every network this computer is in whether a phone can be reached there."""

    def __init__(self):
        self.socks, self.questions, self.round = {}, [], 0      # questions: [(code, key, question)], the newest first
        self.ring = b""                         # the last question to phones that nobody has paired yet

    def _places(self, air):
        """{own address: where a question reaches everybody}"""
        if air:
            return {a.split()[0]: a.split()[1] for a in air.Addresses()}
        return _places()

    def _tune(self, places):
        for a in set(self.socks) - set(places):
            self.socks.pop(a).close()
        for a in places:
            if a not in self.socks:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((a, 0))
                    s.setblocking(False)
                    self.socks[a] = s
                except OSError:                 # this address has just gone
                    s.close()

    def look(self, keys, last, strangers):
        """A light question: the phone answers how it is and goes on sleeping. It has another length than that of `ask`, because
        older apps would take it for one. `strangers`: also ask for phones that wait to be paired."""
        places = self._places(None)
        self._tune(places)
        all = []
        for k in keys:
            q = b"PD?3" + k.id + secrets.token_bytes(16)
            self.questions = [(k.code, k.key, q), *self.questions[:19]]
            all.append(q + _mac(k.key, q)[:16] + b"\0")
        if strangers:
            self.ring = secrets.token_bytes(8)
            all.append(b"PD?4" + self.ring)
        for a, s in self.socks.items():
            for q in all:
                for there in {places[a], *(last if q[:4] == b"PD?3" else ())}:
                    try:
                        s.sendto(q, _where(there))
                    except OSError:
                        pass

    def heard(self):
        """[(address, data), ...]"""
        found = []
        for s in self.socks.values():
            for _ in range(400):
                try:
                    data, who = s.recvfrom(512)
                    found.append((who[0] if who[1] == PORT else f"{who[0]}:{who[1]}", data))
                except ConnectionError:             # Windows reports "nobody there" for an earlier question like this
                    continue
                except OSError:
                    break
        return found

    def ask(self, keys, air, last):
        """`last`: where the phones were the last time. A sleeping phone hears this better than a call to everybody."""
        places = self._places(air)
        self.round += 1
        self._tune(places)
        for k in keys:
            q = b"PD?1" + k.id + secrets.token_bytes(16)
            self.questions = [(k.code, k.key, q), *self.questions[:19]]
            q += _mac(k.key, q)[:16]
            for a, everybody in places.items():
                # In our own small network everybody can be asked one by one, which also reaches a phone whose screen is off.
                one_by_one = [f"192.168.137.{i}" for i in range(2, 255)] if a == SPOT and self.round % 2 else []
                near = [x for x in last if x.rsplit(".", 1)[0] == a.rsplit(".", 1)[0] or a != SPOT and not x.startswith("192.168.137.")]
                for there in [everybody, *near, *one_by_one] if a in self.socks else ():
                    try:
                        self.socks[a].sendto(q, _where(there))
                    except OSError:
                        pass

    def answers(self):
        """{address: code of the phone there}"""
        found = {}
        for s in self.socks.values():
            for _ in range(400):
                try:
                    data, who = s.recvfrom(64)
                except ConnectionError:             # Windows reports "nobody there" for an earlier question like this
                    continue
                except OSError:
                    break
                for code, key, q in self.questions:
                    if hmac.compare_digest(data, _mac(key, b"here", q)[:16]):
                        found[who[0]] = code
        return found

    def close(self):
        for s in self.socks.values():
            s.close()
        self.socks = {}
