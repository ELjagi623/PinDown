"""Checks the way over the iPhone's cable against a made-up iPhone.

The fake speaks usbmux, lockdown (with TLS), pcapd and the web inspector. Its "Safari" is a private, invisible
Chromium: the script really runs, the page really fetches from a small local server. What only a real iPhone can show
is speed, Safari's own rules, and what Apple changed lately.
Run: python tests/test_ios.py
"""
import base64
import hashlib
import http.server
import json
import os
import plistlib
import random
import re
import shutil
import socket
import ssl
import struct
import socketserver
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
import browser  # noqa: E402
from app import core, ios  # noqa: E402

DATA = random.Random(5).randbytes(6 * 1024 * 1024 + 77)
MARK = "pindown-abcd"
# Made for this test only, protects nothing.
CERT = b"""-----BEGIN CERTIFICATE-----
MIIBhjCCASugAwIBAgIUOo5heqP0Abm975VlhMEs/zGEaLMwCgYIKoZIzj0EAwIw
FzEVMBMGA1UEAwwMUGluRG93biB0ZXN0MCAXDTI2MTIyMjAyNDY0OFoYDzIxMjYx
MTI4MDI0NjQ4WjAXMRUwEwYDVQQDDAxQaW5Eb3duIHRlc3QwWTATBgcqhkjOPQIB
BggqhkjOPQMBBwNCAAQX7OMZBmxbUXYbm+9z1r2MlNxWVQ6UFZjTAMRL81ioN1g5
2wDe8B8SS49jTFQ/1U6cmaZQ7F6bRnUoKQwm9TP9o1MwUTAdBgNVHQ4EFgQUQlnz
ANle74O2RfHIMI3YiWm205gwHwYDVR0jBBgwFoAUQlnzANle74O2RfHIMI3YiWm2
05gwDwYDVR0TAQH/BAUwAwEB/zAKBggqhkjOPQQDAgNJADBGAiEAx8eQbP0/BuKi
ZgTAG8SZvG45XoGtADCaTsvQ10qi6kgCIQCzv2zImiR4Uq0yFcLbQfq+DVFNEA3D
OGIydi8cPv3FKQ==
-----END CERTIFICATE-----
"""
KEY = b"""-----BEGIN PRIVATE KEY-----
MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgUATkOGnq5Z47MrgI
f26RaEIyo7pdOlZvjZFEALDZ1muhRANCAAQX7OMZBmxbUXYbm+9z1r2MlNxWVQ6U
FZjTAMRL81ioN1g52wDe8B8SS49jTFQ/1U6cmaZQ7F6bRnUoKQwm9TP9
-----END PRIVATE KEY-----
"""


class Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    open_to_all, slow = False, 0

    def log_message(self, *a):
        pass

    def end_headers(self):
        if Site.open_to_all or not self.path.startswith("/shut"):
            self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def do_GET(self):
        code, body, more = 404, b"<!doctype html><title>x</title>", {"Content-Type": "text/html"}
        if self.path == "/trace":
            code, body = 200, b"h=x\nip=8.8.8.8\n"
        elif self.path == "/":
            code = 200
        elif self.path in ("/open", "/shut"):
            lo, hi = map(int, re.match(r"bytes=(\d+)-(\d+)$", self.headers["Range"]).groups())
            code, body = 206, DATA[lo:hi + 1]
            more = {"Content-Range": f"bytes {lo}-{hi}/{len(DATA)}", "ETag": '"v1"', "Content-Type": "application/octet-stream"}
        self.send_response(code)
        for k, v in more.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            for i in range(0, len(body), 65536):
                self.wfile.write(body[i:i + 65536])
                time.sleep(Site.slow)
        except OSError:
            pass


class Browser:
    """A private headless browser, spoken to over its debugging WebSocket."""

    def __init__(self, url):
        self.program = browser.Browser(url)
        port, pages = self.program.port, []
        for _ in range(150):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
                    pages = [p for p in json.load(r) if p["type"] == "page" and p["title"] == "x"]     # loaded
                if pages:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        path = "/" + pages[0]["webSocketDebuggerUrl"].split("/", 3)[3]
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.sock.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Key: {base64.b64encode(b'0' * 16).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        self.file = self.sock.makefile("rb")
        while self.file.readline().strip():
            pass
        self.lock, self.heard = threading.Lock(), lambda m: None
        threading.Thread(target=self._read, daemon=True).start()

    def send(self, message):
        d = json.dumps(message).encode()
        n = len(d)
        size = bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n)
        with self.lock:
            self.sock.sendall(b"\x81" + size + bytes(4) + d)        # a mask of zeros

    def _read(self):
        whole = b""
        try:
            while True:
                a, b = self.file.read(2)
                n = b & 127
                if n > 125:
                    n = int.from_bytes(self.file.read(2 if n == 126 else 8), "big")
                whole += self.file.read(n)
                if a & 0x80:
                    if a & 15 in (0, 1):
                        self.heard(json.loads(whole))
                    whole = b""
        except (OSError, ValueError):
            pass

    def close(self):
        self.sock.close()
        self.program.close()


class Phone:
    """usbmuxd and everything behind it."""

    def __init__(self, browser):
        self.browser, self.trusted, self.inspector_on, self.wrapped = browser, True, True, True
        self.interfaces, self.commands, self.open = [("en", 0)], [], []
        self.awake, self.hidden, self.pages = threading.Event(), False, ["", "#pindown-other", "#" + MARK]
        self.awake.set()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.address = self.server.getsockname()
        folder = tempfile.mkdtemp(prefix="pindown-ios-")
        names = [os.path.join(folder, n) for n in "ck"]
        for n, d in zip(names, (CERT, KEY)):
            with open(n, "wb") as f:
                f.write(d)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(*names)
        self.context.verify_mode = ssl.CERT_OPTIONAL
        self.context.load_verify_locations(cadata=CERT.decode())    # the computer must show its certificate
        shutil.rmtree(folder)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                s, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._mux, args=(s,), daemon=True).start()

    @staticmethod
    def _send(s, value, fmt=plistlib.FMT_XML):
        b = plistlib.dumps(value, fmt=fmt)
        s.sendall(struct.pack(">I", len(b)) + b)

    @staticmethod
    def _take(s):
        return plistlib.loads(ios._exactly(s, struct.unpack(">I", ios._exactly(s, 4))[0]))

    def _mux(self, s):
        try:
            size, _, kind, tag = struct.unpack("<4I", ios._exactly(s, 16))
            q = plistlib.loads(ios._exactly(s, size - 16))
            what, port = q["MessageType"], None
            if what == "ListDevices":
                a = {"DeviceList": [{"DeviceID": 4, "Properties": {"ConnectionType": "Network", "SerialNumber": "wifi"}},
                                    {"DeviceID": 5, "Properties": {"ConnectionType": "USB", "SerialNumber": "cable"}}]}
            elif what == "ReadPairRecord":
                a = {"PairRecordData": plistlib.dumps({"HostID": "H", "SystemBUID": "B", "HostCertificate": CERT, "HostPrivateKey": KEY})} \
                    if self.trusted and q["PairRecordID"] == "cable" else {"MessageType": "Result", "Number": 2}
            else:
                port = socket.ntohs(q["PortNumber"])
                a = {"MessageType": "Result", "Number": 0 if q["DeviceID"] == 5 and port in (62078, 700, 701) else 3}
            b = plistlib.dumps(a)
            s.sendall(struct.pack("<4I", 16 + len(b), 1, 8, tag) + b)
            if port and a["Number"] == 0:
                {62078: self._lockdown, 700: self._inspector, 701: self._pcap}[port](s)
        except (OSError, struct.error):
            pass
        finally:
            s.close()

    def _lockdown(self, s):
        values = {"ProductVersion": "26.1", "ProductType": "iPhone17,1", "DeviceName": "Test"}
        while True:
            q = self._take(s)
            a, what = {"Request": q["Request"]}, q["Request"]
            if what == "StartSession":
                a.update(EnableSessionSSL=True, SessionID="1")
            elif not isinstance(s, ssl.SSLSocket) or not s.getpeercert(True):
                a["Error"] = "InvalidHostID"
            elif what == "GetValue":
                a.update({"Value": values[q["Key"]]} if q["Key"] in values else {"Error": "MissingValue"})
            elif what == "StartService":
                port = {"com.apple.webinspector": 700, "com.apple.pcapd": 701 if self.interfaces else None}.get(q["Service"])
                a.update({"Port": port, "EnableServiceSSL": True} if port else {"Error": "InvalidService"})
            self._send(s, a)
            if what == "StartSession":
                s = self.context.wrap_socket(s, server_side=True)

    def _pcap(self, s):
        s = self.context.wrap_socket(s, server_side=True)
        while True:
            for name, unit in self.interfaces:
                ip = bytes([0x45]) + bytes(11) + bytes([10, 0, 0, 2]) + bytes([1, 1, 1, 1])
                head = struct.pack(">IBIBHBIII16s", 99, 2, 34, 6, unit, 1, 2, 14, 0, name.encode()).ljust(99, b"\0")
                self._send(s, head + bytes(14) + ip)
            time.sleep(0.03)

    def _inspector(self, s):
        s = self.context.wrap_socket(s, server_side=True)
        if not self.inspector_on:
            time.sleep(0.5)
            return s.close()
        lock, state = threading.Lock(), {"target": 1, "ids": {}, "who": None}
        first = random.randrange(1 << 20) * 1000            # the browser's answers to an earlier test don't fit
        self.open.append(s)

        def tell(what, **more):
            with lock:
                self._send(s, {"__selector": what, "__argument": more}, plistlib.FMT_BINARY)

        def raw(m):
            d = json.dumps(m).encode()
            base = {"WIRApplicationIdentifierKey": "PID:9", "WIRDestinationKey": state["who"]}
            if len(d) > 500_000:                            # long ones may come in pieces
                tell("_rpc_applicationSentData:", **base, WIRMessageDataKey=d[:9], WIRMessageDataTypeKey="WIRMessageDataTypeChunk")
                tell("_rpc_applicationSentData:", **base, WIRMessageDataKey=d[9:], WIRMessageDataTypeKey="WIRMessageDataTypeFinalChunk")
            else:
                tell("_rpc_applicationSentData:", **base, WIRMessageDataKey=d)

        def wrap(m):
            raw({"method": "Target.dispatchMessageFromTarget", "params": {"targetId": f"page-{state['target']}", "message": json.dumps(m)}}
                if self.wrapped else m)

        def from_browser(m):
            try:
                if "id" in m:
                    known = state["ids"].pop(m["id"], None)
                    if known and known[1] == state["target"]:
                        r = m.get("result", {})
                        if "exceptionDetails" in r:
                            r = {"result": r["result"], "wasThrown": True}
                        wrap({"id": known[0], **({"error": m["error"]} if "error" in m else {"result": r})})
                elif m["method"] == "Page.frameNavigated" and not m["params"]["frame"].get("parentId") and self.wrapped:
                    old, state["target"] = f"page-{state['target']}", state["target"] + 1       # another process takes over,
                    new = f"page-{state['target']}"                                             # as in Safari between sites
                    raw({"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": new, "type": "page", "isProvisional": True}}})
                    raw({"method": "Target.didCommitProvisionalTarget", "params": {"oldTargetId": old, "newTargetId": new}})
                    raw({"method": "Target.targetDestroyed", "params": {"targetId": old}})
            except OSError:
                pass
        self.browser.heard = from_browser
        self.browser.send({"id": 0, "method": "Page.enable"})
        while True:
            m = self._take(s)
            self.awake.wait()                               # a sleeping page answers when it wakes up
            what, a = m["__selector"], m["__argument"]
            if what == "_rpc_getConnectedApplications:":
                tell("_rpc_reportConnectedApplicationList:", WIRApplicationDictionaryKey={
                    "PID:9": {"WIRApplicationIdentifierKey": "PID:9", "WIRApplicationBundleIdentifierKey": ios.SAFARI}})
            elif what == "_rpc_forwardGetListing:":
                addresses = ["https://private.example/diary", *("https://example.com/" + p for p in self.pages)]
                tell("_rpc_applicationSentListing:", WIRApplicationIdentifierKey="PID:9", WIRListingKey={
                    str(i): {"WIRPageIdentifierKey": i, "WIRTypeKey": "WIRTypeWebPage", "WIRURLKey": u, "WIRTitleKey": "diary"}
                    for i, u in enumerate(addresses)})
            elif what == "_rpc_forwardSocketSetup:":
                assert a["WIRPageIdentifierKey"] == len(self.pages), "touched another page"
                state["who"] = a["WIRSenderKey"]
                if self.wrapped:
                    raw({"method": "Target.targetCreated", "params": {"targetInfo": {"targetId": "page-1", "type": "page"}}})
            elif what == "_rpc_forwardSocketData:":
                d = json.loads(a["WIRSocketDataKey"])
                if self.wrapped:
                    if d["method"] != "Target.sendMessageToTarget" or d["params"]["targetId"] != f"page-{state['target']}":
                        raw({"id": d["id"], "error": {"message": "Missing target for given targetId"}})
                        continue
                    raw({"id": d["id"], "result": {}})
                    d = json.loads(d["params"]["message"])
                self.commands.append((d["method"], d["params"].get("value")))
                if d["method"] == "Page.overrideSetting":
                    Site.open_to_all = d["params"].get("value") is False
                    wrap({"id": d["id"], "result": {}})
                    continue
                if self.hidden and d["params"].get("expression") == "document.visibilityState":
                    d["params"]["expression"] = "'hidden'"
                first += 1
                state["ids"][first] = d["id"], state["target"]
                self.browser.send({"id": first, "method": d["method"], "params": d["params"]})


class Quiet(http.server.ThreadingHTTPServer):
    request_queue_size = 64                     # a Mac turns away connections that do not fit in the queue
    daemon_threads = True

    def server_bind(self):                      # the usual one asks the network for this computer's name, which takes long on a Mac
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, *a):             # the browser hangs up whenever a request is stopped
        pass


class WhereThePageIs(unittest.TestCase):
    """What the inspector reports, said by hand: no browser is needed."""
    VIEW = "com.apple.SafariViewService"            # over the Camera and the code scanner

    def setUp(self):
        here, self.there = socket.socketpair()
        self.addCleanup(self.there.close)
        self.inspector = ios.Inspector(here, mark=MARK)
        self.addCleanup(self.inspector.close)

    def app(self, app, bundle, active, *pages):
        """`pages`: (number, end of the address)."""
        for what, more in (("_rpc_applicationUpdated:", {"WIRApplicationBundleIdentifierKey": bundle, "WIRIsApplicationActiveKey": active}),
                           ("_rpc_applicationSentListing:", {"WIRListingKey": {str(n): {"WIRPageIdentifierKey": n, "WIRTypeKey": "WIRTypeWebPage",
                                                             "WIRURLKey": "https://example.com/" + end} for n, end in pages}})):
            self.inspector._message({"__selector": what, "__argument": {"WIRApplicationIdentifierKey": app, **more}})

    def test_not_in_safari(self):
        self.app("PID:7", self.VIEW, 2, (1, "#" + MARK))
        self.assertEqual(self.inspector.find(1), ("PID:7", 1))

    def test_which_of_several(self):
        self.app("PID:1", ios.SAFARI, 0, (3, "#" + MARK), (5, "#" + MARK))
        self.assertEqual(self.inspector.find(1), ("PID:1", 5))           # the one opened last
        self.assertFalse(self.inspector.moved("PID:1", 5))
        self.app("PID:7", self.VIEW, 2, (1, "#" + MARK))                 # the code is scanned again
        self.assertTrue(self.inspector.moved("PID:1", 5))
        self.assertEqual(self.inspector.find(1), ("PID:7", 1))
        self.assertFalse(self.inspector.moved("PID:7", 1))
        self.app("PID:7", self.VIEW, 0, (1, "#" + MARK))                 # the phone is locked
        self.assertFalse(self.inspector.moved("PID:7", 1))
        self.app("PID:1", ios.SAFARI, 2, (6, ""))                        # typed in: the page with the code comes first
        self.app("PID:7", self.VIEW, 0, (1, "#" + MARK))
        self.assertEqual(self.inspector.find(1), ("PID:7", 1))


class Cable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Quiet(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        port = cls.server.server_address[1]
        cls.home, cls.site = f"http://127.0.0.1:{port}/", f"http://localhost:{port}"
        cls.browser = Browser(cls.home)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.server.shutdown()

    def setUp(self):
        self.phone = Phone(self.browser)
        ios.MUX = self.phone.address
        Site.open_to_all, Site.slow = False, 0
        ios.Proof.ASK4, ios.Proof.ASK6 = self.site + "/trace", "http://127.0.0.1:9/none"
        ios.metered = lambda: False
        self.rest = []

    def tearDown(self):
        self.phone.awake.set()
        for r in reversed(self.rest):
            r.close()
        self.phone.server.close()

    def page(self):
        self.lock = ios.Lockdown(ios.devices()[0])
        self.rest.append(self.lock)
        self.inspector = ios.Inspector(self.lock.service("com.apple.webinspector"), mark=MARK)
        self.rest.append(self.inspector)
        page = ios.Page(self.inspector, *self.inspector.find())
        self.rest.append(page)
        return page

    def read(self, stream):
        out = ios.Fetch(stream).stdout
        code, headers = core._read_head(out)
        return code, headers, out.read()

    def test_whole_way(self):
        page = self.page()
        self.assertTrue(page.wrapped)
        self.assertEqual(self.lock.get("ProductVersion"), "26.1")
        self.assertIsNone(self.lock.get("SIMStatus"))
        self.assertNotIn("private", repr(vars(self.inspector)))         # other pages leave no trace
        self.assertNotIn("diary", repr(vars(self.inspector)))
        for step, bite, flight in ((65536, 262144, 6), (262144, 1 << 20, 4)):
            page.step, page.bite, page.flight = step, bite, flight
            code, _, data = self.read(page.generate(5_000_001, 3))
            self.assertEqual((code, data == ios.fake(3, 5_000_001)), (206, True))
        lo, hi = 1000, len(DATA) - 5
        code, headers, data = self.read(page.fetch(self.site + "/open", lo, hi, len(DATA)))
        self.assertEqual(headers["content-range"], f"bytes {lo}-{hi}/{len(DATA)}")
        self.assertEqual(hashlib.sha256(data).digest(), hashlib.sha256(DATA[lo:hi + 1]).digest())
        # Several at once, as a download does it.
        cut = [(i * 700_000, min(len(DATA), (i + 1) * 700_000) - 1) for i in range(9)]
        streams, got = [page.fetch(self.site + "/open", a, b, len(DATA)) for a, b in cut], [None] * 9
        threads = [threading.Thread(target=lambda i=i, s=s: got.__setitem__(i, self.read(s)[2])) for i, s in enumerate(streams)]
        [t.start() for t in threads], [t.join(20) for t in threads]
        self.assertTrue(b"".join(got) == DATA)
        # Stopped half way: the page forgets the request.
        s = page.fetch(self.site + "/open", 0, len(DATA) - 1, len(DATA))
        ios.Fetch(s).stdout.read(1000)
        s.stop()
        time.sleep(0.3)
        self.assertEqual(page.js("__pd.jobs.size"), 0)

    def test_sites_that_say_no(self):
        page, url = self.page(), self.site + "/shut"
        self.assertEqual(self.read(page.fetch(url, 0, 99, len(DATA)))[2], b"")
        page.move_to(url)
        code, _, data = self.read(page.fetch(url, 10, 300_000, len(DATA)))
        self.assertEqual((code, data == DATA[10:300_001]), (206, True))
        page.go(self.home)
        page.unlock()
        code, _, data = self.read(page.fetch(url, 10, 300_000, len(DATA)))
        self.assertEqual((code, data == DATA[10:300_001]), (206, True))
        page.close()                                                    # leaving puts the limits back
        self.assertEqual([v for m, v in self.phone.commands if m == "Page.overrideSetting"], [False, None])

    def test_no_mobile_data(self):
        page = self.page()
        proof = ios.Proof(self.lock)
        self.assertTrue(proof.check(page), proof.why)
        for interfaces, why in (([("en", 0), ("pdp_ip", 0)], "mobile"), ([("en0", 0), ("pdp_ip0", 0)], "mobile"), ([("en", 3)], "unclear"),
                                ([("en", 0), ("new", 0)], "unclear"), ([("", 0)], "unclear"), ([], "unclear")):
            self.phone.interfaces = interfaces
            before = len(self.phone.commands)
            self.assertFalse(proof.check(page))
            self.assertEqual(proof.why, why)
            if why == "mobile":
                self.assertEqual(len(self.phone.commands), before)      # not even the check itself was sent
        self.phone.interfaces = [("en", 0)]
        with unittest.mock.patch.object(ios.Proof, "mine", lambda self, url: "ip=9.9.9.9\n"):
            self.assertFalse(proof.check(page))
            self.assertEqual(proof.why, "other_line")

    def helper(self):
        old, ios.AGAIN = ios.AGAIN, 0.5
        self.addCleanup(setattr, ios, "AGAIN", old)
        helper = ios.Cable(MARK)
        self.rest.append(helper)
        self.assertEqual(helper.look(), ([], "ios_none"))
        helper.want(60)
        return helper, self.until(helper, True)[0]

    def until(self, helper, ready, seconds=15):
        end = time.time() + seconds
        while bool(helper.look()[0]) != ready and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(bool(helper.look()[0]), ready, helper.look())
        return helper.look()[0]

    def test_helper(self):
        helper, device = self.helper()
        self.assertEqual((device[:4], helper.look()[1]), ("ios:", "phone_ready"))
        self.assertNotIn("cable", device)                               # the serial number stays here
        self.assertTrue(helper.fits(device, "https://a.example/x", None))
        self.assertFalse(helper.fits(device, "http://a.example/x", None))
        p = helper.open(device, self.site + "/shut", 5, 500_000)
        self.assertEqual(core._read_head(p.stdout)[0], 206)
        self.assertTrue(p.stdout.read() == DATA[5:500_001])
        # Mobile data comes on in the middle: everything stops, and nothing new begins.
        Site.slow = 0.1
        p = helper.open(device, self.site + "/shut", 0, len(DATA) - 1)
        core._read_head(p.stdout)
        self.phone.interfaces = [("en", 0), ("pdp_ip", 0)]
        self.assertLess(len(p.stdout.read()), len(DATA))
        self.assertEqual(helper.look(), ([], "ios_mobile"))
        self.assertEqual(helper.open(device, self.site + "/shut", 0, 99).stdout.read(), b"")

    def test_phone_put_away(self):
        helper, device = self.helper()
        Site.slow = 0.1
        for sleep in (True, False):                                     # the page freezes; it is only covered
            p = helper.open(device, self.site + "/shut", 0, len(DATA) - 1)
            self.assertEqual(core._read_head(p.stdout)[0], 206)
            began = time.time()
            self.phone.awake.clear() if sleep else setattr(self.phone, "hidden", True)
            self.assertLess(len(p.stdout.read()), len(DATA))            # the piece comes back soon
            self.assertLess(time.time() - began, 4)
            self.until(helper, False)
            self.assertEqual(helper.look()[1], "ios_away")
            self.phone.awake.set()
            self.phone.hidden = False
            device = self.until(helper, True)[0]
        Site.slow = 0
        p = helper.open(device, self.site + "/shut", 0, len(DATA) - 1)
        core._read_head(p.stdout)
        self.assertTrue(p.stdout.read() == DATA)

    def download(self, helper, meanwhile=None, mode="always"):
        """The real download engine, with this phone as the only helper."""
        folder = tempfile.mkdtemp(prefix="pindown-ios-")
        self.addCleanup(shutil.rmtree, folder, True)
        old = core.helpers[:], core.find_phones, helper.fits
        core.helpers[:], core.find_phones = [helper], lambda: ([], "phone_none")
        helper.fits = lambda d, link, remote: old[2](d, link, remote) or helper.ready      # the test site has no https
        try:
            job = core.Download([core.RemoteFile(self.site + "/open", "x.bin", len(DATA), etag='"v1"')], folder, mode)
            job.start()
            end, told = time.time() + 60, False
            while job.thread.is_alive() and time.time() < end:
                s = job.snapshot()
                if meanwhile and not told and any(k.startswith("ios:") and v > 300_000 for k, v in s["bytes"].items()):
                    told = True
                    meanwhile()
                time.sleep(0.05)
            self.assertFalse(job.thread.is_alive(), "the download hangs")
            self.assertIsNone(job.error, job.error and (job.error.key, job.error.values))
            self.assertEqual(told, bool(meanwhile))
            with open(os.path.join(folder, "x.bin"), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).digest(), hashlib.sha256(DATA).digest())
            return job.snapshot()
        finally:
            core.helpers[:], core.find_phones, helper.fits = old

    def test_in_a_real_download(self):
        Site.open_to_all, Site.slow = True, 0.25
        helper, device = self.helper()
        by = self.download(helper)["by"]
        self.assertGreater(by.get(device, 0), 500_000, by)
        self.assertEqual(sum(by.values()), len(DATA))
        self.assertEqual(core.about(device)["kind"], "ios")

    def test_trouble_in_a_real_download(self):
        Site.open_to_all, Site.slow = True, 0.25
        helper, device = self.helper()
        self.download(helper, lambda: setattr(self.phone, "interfaces", [("en", 0), ("pdp_ip", 0)]))
        end = time.time() + 4                       # the file may be finished before this is noticed
        while helper.look()[0] and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(helper.look(), ([], "ios_mobile"))             # mobile data came on: it stopped, the file is whole
        self.phone.interfaces = [("en", 0)]
        helper.want(60)
        self.until(helper, True)
        self.download(helper, lambda: [s.shutdown(socket.SHUT_RDWR) for s in self.phone.open])    # the cable is pulled

    def test_costs_nothing_without_need(self):
        asked, old = [], ios._mux
        with unittest.mock.patch.object(ios, "_mux", lambda *a, **k: asked.append(1) or old(*a, **k)):
            helper = ios.Cable(MARK)
            self.rest.append(helper)
            helpers, core.helpers[:] = core.helpers[:], [helper]
            phones, core.find_phones = core.find_phones, lambda: ([], "phone_none")
            try:
                before = threading.active_count()
                for _ in range(5):
                    self.assertEqual(core.find_devices(), ([], "phone_none"))
                time.sleep(0.3)
                self.assertEqual((asked, threading.active_count() > before, helper.running), ([], False, False))
                Site.open_to_all = True
                self.download(helper, mode="auto")                      # over in a moment: nobody is called
                self.assertEqual(asked, [])
            finally:
                core.helpers[:], core.find_phones = helpers, phones

    def test_steps(self):
        helper = ios.Cable(MARK)
        self.rest.append(helper)
        self.assertEqual(helper.done(), [])
        for set_up, steps in ((lambda: setattr(ios, "MUX", ("127.0.0.1", 9)), 0), (lambda: (setattr(ios, "MUX", self.phone.address), setattr(self.phone, "trusted", False)), 1),
                              (lambda: (setattr(self.phone, "trusted", True), setattr(self.phone, "inspector_on", False)), 2),
                              (lambda: (setattr(self.phone, "inspector_on", True), setattr(self.phone, "pages", ["#pindown-other"])), 3),
                              (lambda: (setattr(self.phone, "pages", ["#" + MARK]), setattr(self.phone, "interfaces", [("en", 0), ("pdp_ip", 0)])), 4),
                              (lambda: setattr(self.phone, "interfaces", [("en", 0)]), 5)):
            set_up()
            end = time.time() + 15
            helper.want(20)
            while (len(helper.done()) != steps or not (helper.trouble or steps > 3)) and time.time() < end:
                time.sleep(0.05)
            self.assertEqual(helper.done(), ["app", "trust", "inspector", "page", "wifi"][:steps], (helper.note, helper.trouble))

    def test_which_page(self):
        self.phone.pages = ["#pindown-other", ""]                       # typed in, without the code
        self.page()
        self.phone.pages = ["#pindown-other"]
        lock = ios.Lockdown(ios.devices()[0])
        self.rest.append(lock)
        inspector = ios.Inspector(lock.service("com.apple.webinspector"), mark=MARK)
        self.rest.append(inspector)
        with self.assertRaises(ios.Trouble) as c:
            inspector.find(1)
        self.assertEqual(c.exception.key, "no_page")

    def test_old_phone(self):
        self.phone.wrapped = False
        page = self.page()
        self.assertFalse(page.wrapped)
        self.assertTrue(self.read(page.fetch(self.site + "/open", 5, 400_000, len(DATA)))[2] == DATA[5:400_001])

    def test_cable_pulled(self):
        page = self.page()
        s = page.fetch(self.site + "/open", 0, len(DATA) - 1, len(DATA))
        ios.Fetch(s).stdout.read(1000)
        self.phone.open[-1].shutdown(socket.SHUT_RDWR)
        end = time.time() + 3
        while not page.gone and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(page.gone)
        with self.assertRaises(ios.Trouble):
            page.js("1")

    def test_plain_words_for_problems(self):
        def key(f):
            with self.assertRaises(ios.Trouble) as c:
                f()
            return c.exception.key
        self.phone.trusted = False
        self.assertEqual(key(self.page), "not_trusted")
        self.phone.trusted, self.phone.inspector_on = True, False
        self.assertEqual(key(self.page), "inspector_off")
        ios.MUX = ("127.0.0.1", 9)
        self.assertEqual(key(ios.devices), "no_driver")


if __name__ == "__main__":
    unittest.main(verbosity=2, warnings="ignore")
