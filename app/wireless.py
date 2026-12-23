"""Phones that help through the PinDown app for Android: over the cable, or without one.

On the cable the app is reached through adb, which touches no radio. Without a cable the phone is only called when the
user has switched that on (`switch`): a private network makes the computer's Wi-Fi card change channels all the time on
some networks, which slows down its own connection. Whoever gains nothing from it is left alone for a long while.

Without a cable the computer calls (over Bluetooth and, where devices may talk to each other, over the network), the phone answers.
If the router keeps the two apart, as in many schools and hotels, the computer opens a private network for the phone,
next to its normal Wi-Fi. The phone still downloads over its own Wi-Fi connection, never over mobile data (Wifi.java).

Every phone has its own pairing code. Requests are encrypted and every block of data carries a check value (Link.java).
In the other direction, links shared to PinDown on the phone come here: `on_link`."""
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

from . import core, update

PORT = 47330
APP = "app.pindown"
LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
APART = 4               # seconds without an answer on the network before the private one is opened
LINGER = 25             # seconds to stay connected after the last download
PROOF, WORTH = 12, 1e6  # after so many seconds a phone without a cable has to bring this many bytes per second
QUIET = 1800            # otherwise the radios stay quiet for half an hour
LOOK, PASSWORD = 1, 2   # what is open for the phone, see Direct.java
LINKS, PAIRED, LOW, NO_WIFI, METERED = 1, 2, 3, 4, 5        # what a phone signals, see Post.java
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
        data = _cipher(self.request, self.sent, json.dumps(request).encode())
        head = b"J" + struct.pack(">I", len(data))
        self.sock.sendall(head + data + _mac(self.request_check, struct.pack(">Q", self.sent), head, data)[:16])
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
        return head[:1], _cipher(self.reply, self.reads - 1, bytes(view[:n])) if head[:1] == b"J" else view[:n]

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
    host, _, port = address.partition(":")
    return socket.create_connection((host, int(port or PORT)), seconds)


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


# ---------------------------------------------------------------- the helper

class Wireless:
    """`want()` calls the phones; `look()` says who answered. Without a paired phone it does nothing."""

    def __init__(self, path=None):
        self.path = path or os.path.join(core.HOME, "phone.json")
        self.lock, self.loading = threading.RLock(), threading.Lock()
        self.wanted = 0.0                   # until when somebody needs the phones
        self.since = 0.0
        self.here = {}                      # phone id -> {"address", "seen", "asked", "no"}
        self.cables = {}                    # phone id -> {"serial", "address", "no"} for phones on the cable
        self.asked_cable = {}               # serial -> (phone id or "", when)
        self.renewed = set()                # serials that were given a newer app, or refused it
        self.on, self.quiet = False, 0.0    # may phones be called without a cable? Not before this time.
        self.got, self.first = 0, None      # what came without a cable since when, to see if it is worth it
        self.told = {}                      # phone id -> (what it signalled, when)
        self.greeting = set()               # who is being talked to right now
        self.note = "phone_paired"
        self.running = self.listening = self.closed = False
        self.sheet = 0.0                    # when the code was last on the screen
        self.callback, self.taken = None, []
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
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def _save(self):
        with self.lock:
            data = {"next": self.next.code, "secret": self.secret.hex(), "phones": self.phones, "open": self.open_, "on": self.on}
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
        """The code for the next phone. While it is on the screen, that phone is called as well."""
        self.sheet = time.time()
        return self.next

    def forget(self, device=None):
        """Unpair one phone, or all. Its code is worth nothing from now on, and the private network gets a new password."""
        with self.lock:
            for i in [device.split(":")[-1]] if device else list(self.phones):
                p, there = self.phones.pop(i, None), self.cables.get(i) or self.here.get(i)
                self.here.pop(i, None)
                if p and there:
                    threading.Thread(target=self._once, args=(Keys(p["code"]), there["address"], {"do": "bye"}), daemon=True).start()
            self.secret = secrets.token_bytes(10)
        self._save()

    def switch(self, on):
        """The user's choice: may phones help without a cable?"""
        self.on, self.quiet = bool(on), 0.0
        if not on:
            self.wanted = 0.0 - LINGER
        self._save()

    def enough(self):
        """It brought nothing: leave at once, and do not disturb the computer's Wi-Fi again for a while."""
        self.quiet, self.wanted = time.time() + QUIET, 0.0 - LINGER

    # ---- used by downloads

    def want(self, seconds=8):
        """Keep the phones around for some seconds. Call again to stay connected."""
        with self.lock:
            now = time.time()
            if not self.on or now < self.quiet:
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
            there = {**self.here, **self.cables}            # the cable is better
            fit = ["air:" + i for i, p in there.items() if not p["no"] and i in self.phones]
            why = [p["no"] for p in there.values() if p["no"]] + [w for w, t in self.told.values() if time.time() - t < 60]
        if fit:
            return fit, "phone_ready"
        return [], next((REFUSED[w] for w in why if w in REFUSED), "phone_cable" if not self.on else
                        "phone_no_gain" if time.time() < self.quiet else self.note)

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
        return Fetch(Channel(Keys(phone["code"]) if phone else self.next, there["address"] if there else "", request, None if cable else self._arrived))

    def road(self, device):
        """For torrents, see roads.py. Only a phone on the cable can do that: the app itself has no such road."""
        with self.lock:
            serial = (self.cables.get(device[4:]) or {}).get("serial")
        if serial and getattr(core, "plugged", {}).get(serial) == "phone_ready":
            from . import roads
            return roads.phone(serial)

    def begin(self, device, title):
        """Show on the phone that it begins to download."""
        with self.lock:
            there, phone = self.cables.get(device[4:]) or self.here.get(device[4:]), self.phones.get(device[4:])
        if there and phone:
            self._once(Keys(phone["code"]), there["address"], {"do": "begin", "title": title[:200], "name": platform.node()})

    def _arrived(self, n):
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
        air, tried, n, listening = self._native(), {}, 0, False
        try:
            while not self.closed:
                time.sleep(1)
                n += 1
                if n % 2:
                    self._cables()
                # Switched off means no radio at all. Only the sheet with the pairing code listens, while it is open.
                if not air or not (self.on and self.phones or time.time() - self.sheet < 5):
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

    # ---- phones on the cable

    def _cables(self):
        """Reach the app on every paired phone that core sees on the cable."""
        plugged = {s for s, note in dict(getattr(core, "plugged", {})).items() if note != "phone_unauthorized"}
        for id, c in list(self.cables.items()):
            if c["serial"] not in plugged or id not in self.phones or time.time() - c["seen"] > 12:
                self._unplug(id)
        for s in plugged - {c["serial"] for c in self.cables.values()}:
            id, when = self.asked_cable.get(s, ("", 0))
            if time.time() - when > (5 if id in self.phones else 300):      # the question also wakes a sleeping app
                m = re.search(r'data="id:(\w+)', core.adb("-s", s, "shell", f"am broadcast -n {APP}/.Pair", timeout=8))
                self.asked_cable[s] = id, _ = m.group(1) if m else "", time.time()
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
                        with core.dotnet:
                            import clr
                            clr.AddReference(os.path.join(HERE, "PinDown.Native.dll"))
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
        air, ear, self.calls = self._native(), _Ear(), []
        alone, asked, opened, secret, strangers = {}, 0.0, 0.0, self.secret, {}
        self.first, self.got = None, 0
        try:
            while not self.closed and time.time() < self.wanted + LINGER:
                now = time.time()
                if self.first and now - self.first > PROOF:
                    if self.got / (now - self.first) < WORTH:
                        self.enough()
                        break
                    self.first, self.got = None, 0
                everybody = self._everybody()
                missing = [(i, k) for i, k in everybody if i not in self.here]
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
                    self._call([k for _, k in missing], how)
                    if now - asked > 1:
                        asked = now
                        ear.ask([k for _, k in missing], air, {self.phones.get(i, {}).get("address") for i, _ in missing} - {None})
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
                    if now - p["seen"] > 14 or i not in self.phones:
                        self.here.pop(i, None)
                time.sleep(0.3)
        finally:
            ear.close()
            self._call([], 0)
            if air:
                self._close_network(air)
            with self.lock:
                self.here, self.running, self.note = {}, False, "phone_paired"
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
        info = line.ask({"do": "hello", "name": platform.node()})
        id = "".join(c for c in str(info["id"]) if c.isalnum())[:16]
        name = str(info.get("name") or "Android")[:40]
        with self.lock:
            old, before = self.phones.get(id), dict(self.phones.get(id) or {})
            if keys.code == self.next.code:                     # a new phone, or a known one that was paired again
                self.phones[id] = {"name": name, "code": keys.code}
                self.next = Keys(_new_code())
            elif not old or old["code"] != keys.code:           # a copy of the code on another phone
                return
            p = self.phones[id]
            p["name"] = name
            cable = self.cables.get(id)
            if cable and cable["address"] == address:
                cable.update(seen=time.time(), no=str(info.get("no") or ""))
            elif address:
                p["address"] = address
                p["apart"] = _region(self.air) if self.air and address.startswith("192.168.137.") else ""
                now = time.time()
                self.here[id] = {"address": address, "seen": now, "asked": now, "no": str(info.get("no") or "")}
                self.told.pop(id, None)
            if p != before:
                self._save()
            old_app = cable if cable and cable["address"] == address and _number(info.get("app")) < update.code() else None
        if old_app and old_app["serial"] not in self.renewed and not core.together:
            self.renewed.add(old_app["serial"])
            threading.Thread(target=self._renew, args=(old_app["serial"],), daemon=True).start()
        if info.get("links") and self.callback:
            self._links(line)

    # ---- putting the app on a phone that is connected by cable

    def _renew(self, serial):
        """The app on a paired phone is older than the one that came with this program. It starts again by itself."""
        apk = os.path.join(HERE, "PinDown.apk")
        if os.path.exists(apk):
            core.adb("-s", serial, "install", "-r", "-g", apk, timeout=120)

    def install(self, serial):
        apk = os.path.join(HERE, "PinDown.apk")
        if not os.path.exists(apk):
            raise core.UserError("app_missing")
        out = core.adb("-s", serial, "install", "-r", "-g", apk, timeout=120)
        if "Success" not in out:
            raise core.UserError("app_refused")
        # Android otherwise puts background apps to sleep after a while. Some phones also silence a new app's notification.
        core.adb("-s", serial, "shell", f"dumpsys deviceidle whitelist +{APP}; "
                 f"cmd appops set {APP} POST_NOTIFICATION allow; am start -n {APP}/.MainActivity")
        time.sleep(1.5)                         # a new app has to be opened once before it may receive anything
        code = _new_code()
        m = re.search(r"paired id:(\w+)", core.adb("-s", serial, "shell", f"am broadcast -n {APP}/.Pair --es code {code}"))
        if not m:
            raise core.UserError("app_refused")
        name = core.adb("-s", serial, "shell", "settings get global device_name; getprop ro.product.model").strip().splitlines()
        with self.lock:
            self.phones[m.group(1)] = {"name": next((n.strip()[:40] for n in name if n.strip() not in ("", "null")), "Android"), "code": code}
            self.asked_cable.pop(serial, None)
        self._save()


def _number(v):
    return v if isinstance(v, int) else 0


def _region(air):
    """Roughly, which network is this computer in? Whether devices are kept apart there is worth remembering."""
    mine = [a.split()[0] for a in air.Addresses()] if air else []
    return next((a.rsplit(".", 2)[0] for a in mine if a != SPOT), "")


class _Ear:
    """Asks on every network this computer is in whether a phone can be reached there."""

    def __init__(self):
        self.socks, self.questions, self.round = {}, [], 0      # questions: [(code, key, question)], the newest first

    def _places(self, air):
        """{own address: where a question reaches everybody}"""
        if air:
            return {a.split()[0]: a.split()[1] for a in air.Addresses()}
        if sys.platform == "darwin":            # looking up its own name takes long there
            from . import mac
            return {a: "255.255.255.255" for a, _ in mac.networks()}
        try:
            return {a: "255.255.255.255" for a in socket.gethostbyname_ex(socket.gethostname())[2] if not a.startswith(("127.", "169.254."))}
        except OSError:
            return {}

    def ask(self, keys, air, last):
        """`last`: where the phones were the last time. A sleeping phone hears this better than a call to everybody."""
        places = self._places(air)
        self.round += 1
        for a in set(self.socks) - set(places):
            self.socks.pop(a).close()
        for k in keys:
            q = b"PD?1" + k.id + secrets.token_bytes(16)
            self.questions = [(k.code, k.key, q), *self.questions[:19]]
            q += _mac(k.key, q)[:16]
            for a, everybody in places.items():
                # In our own small network everybody can be asked one by one, which also reaches a phone whose screen is off.
                one_by_one = [f"192.168.137.{i}" for i in range(2, 255)] if a == SPOT and self.round % 2 else []
                near = [x for x in last if x.rsplit(".", 1)[0] == a.rsplit(".", 1)[0] or a != SPOT and not x.startswith("192.168.137.")]
                try:
                    if a not in self.socks:
                        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        s.bind((a, 0))
                        s.setblocking(False)
                        self.socks[a] = s
                    for there in [everybody, *near, *one_by_one]:
                        self.socks[a].sendto(q, (there, PORT))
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
