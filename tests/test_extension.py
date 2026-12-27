"""The browser extension in Playwright's own Chromium, with a stand-in for PinDown: the pop-up while PinDown is closed, the
button that starts it, what was asked for meanwhile, and the two copies (from PinDown's folder and from the store).

The copies here ask at ports of their own, so that a PinDown that runs on this computer hears nothing of the test, and the
pindown: link is never opened: the call that would open it only notes it.
Switched off: a start of the whole Chromium raises the account's BadPasswordAttempts, and a proper close does not prevent it
(the first start with a profile that has no stored result counts once). It never ran. Do not start it without the owner's
word; then: set PINDOWN_EXTENSION_TEST=1, python tests/test_extension.py"""
import base64
import http.server
import json
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import browser
from app import bridge

EXTENSION = os.path.join(os.path.dirname(HERE), "extension")
PORTS = (48741, 48742, 48743)
STORE_KEY = b"a key for the copy that stands for the one from the store"
STORE = bridge.extension_id(STORE_KEY)


class Protocol:
    """The browser's debugging protocol over its WebSocket, one question at a time."""

    def __init__(self, port, path):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=20)
        self.sock.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Key: {base64.b64encode(b'0' * 16).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        self.file, self.number = self.sock.makefile("rb"), 0
        while self.file.readline().strip():
            pass

    def ask(self, method, session=None, **params):
        self.number += 1
        d = json.dumps({"id": self.number, "method": method, "params": params, **({"sessionId": session} if session else {})}).encode()
        n = len(d)
        size = bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n)
        self.sock.sendall(b"\x81" + size + bytes(4) + d)        # a mask of zeros
        whole = b""
        while True:
            a, b = self.file.read(2)
            n = b & 127
            if n > 125:
                n = int.from_bytes(self.file.read(2 if n == 126 else 8), "big")
            whole += self.file.read(n)
            if a & 0x80:
                m, whole = json.loads(whole) if a & 15 in (0, 1) else {}, b""
                if m.get("id") == self.number:
                    if "error" in m:
                        raise RuntimeError(f"{method}: {m['error']}")
                    return m["result"]

    def run(self, session, code):
        r = self.ask("Runtime.evaluate", session, expression=code, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description") or r["exceptionDetails"]["text"])
        return r["result"].get("value")


def copy(target, key, store=False):
    """The extension as it is, but at the ports of the test; `store`: as the store would install it."""
    shutil.copytree(EXTENSION, target)
    common = os.path.join(target, "common.js")
    with open(common, encoding="utf-8") as f:
        code, n = re.subn(r"var PORTS = \[[\d, ]+\];", f"var PORTS = {list(PORTS)};", f.read())
    assert n == 1, "the ports of the extension were not replaced"
    with open(common, "w", encoding="utf-8") as f:
        f.write(code)
    with open(os.path.join(target, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    if key:
        manifest["key"] = base64.b64encode(key).decode()
    if store:
        manifest["update_url"] = "https://edge.microsoft.com/extensionwebstorebase/v1/crx"
    with open(os.path.join(target, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f)
    return target


class File(http.server.BaseHTTPRequestHandler):
    """A small download."""

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = b"x" * 2000
        self.send_response(200)
        self.send_header("Content-Type", "application/zip" if self.path.endswith(".zip") else "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ExtensionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.environ.get("PINDOWN_EXTENSION_TEST"):            # see above: it must not start by accident
            raise unittest.SkipTest("starting the whole Chromium counts as a wrong password")
        browser.whole()
        cls.dir = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.dir, True)
        folders = [copy(os.path.join(cls.dir, "folder"), None), copy(os.path.join(cls.dir, "store"), STORE_KEY, store=True)]
        cls.browser = browser.Browser("about:blank", extensions=folders)
        cls.addClassCleanup(cls.browser.close)
        cls.web = Protocol(cls.browser.port, cls.browser.path)
        cls.addClassCleanup(cls.web.sock.close)
        cls.web.ask("Browser.setDownloadBehavior", behavior="allow", downloadPath=os.path.join(cls.dir, "got"))
        site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), File)
        site.daemon_threads = True
        threading.Thread(target=site.serve_forever, daemon=True).start()
        cls.addClassCleanup(site.server_close)
        cls.addClassCleanup(site.shutdown)
        cls.site = f"http://127.0.0.1:{site.server_port}"

    def setUp(self):
        self.asked, self.servers = [], []
        store = bridge.STORE
        self.addCleanup(setattr, bridge, "STORE", store)
        bridge.STORE = ""
        for id in (bridge.EXTENSION, STORE):                        # each case begins with empty memories
            page = self.page(id)
            self.web.run(page, "chrome.storage.local.clear().then(() => chrome.storage.session.clear())")

    def tearDown(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()
        for t in self.web.ask("Target.getTargets")["targetInfos"]:
            if t["type"] == "page" and t["url"] != "about:blank":
                self.web.ask("Target.closeTarget", targetId=t["targetId"])

    # ---- helpers

    def pindown(self, take=True):
        def answer(action, data):
            if action != "ping":
                self.asked.append((action, data))
            return {"app": "PinDown", "extension": "0.0.1", "helpers": "auto", "note": "", "running": [], "devices": [], "take": take}
        server = bridge.start(answer, ports=PORTS)
        self.assertIsNotNone(server, "the ports of the test are in use")
        self.servers.append(server)

    def until(self, what, seconds=20):
        end = time.time() + seconds
        while True:
            try:
                found = what()
            except RuntimeError:                                    # the page is still loading
                found = None
            if found:
                return found
            self.assertLess(time.time(), end, "nothing happened")
            time.sleep(0.1)

    def attach(self, target):
        return self.web.ask("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]

    def page(self, id, name="popup.html"):
        page = self.attach(self.web.ask("Target.createTarget", url=f"chrome-extension://{id}/{name}")["targetId"])
        self.until(lambda: self.web.run(page, "document.readyState === 'complete' && typeof chrome.storage === 'object'"))
        return page

    def worker(self, id):
        """The background of a copy. A page of it wakes it up."""
        self.page(id)

        def there():
            return next((t["targetId"] for t in self.web.ask("Target.getTargets")["targetInfos"]
                         if t["type"] == "service_worker" and t["url"] == f"chrome-extension://{id}/background.js"), None)
        worker = self.attach(self.until(there))
        self.until(lambda: self.web.run(worker, "typeof aside === 'function'"))
        return worker

    def shown(self, page):
        return self.web.run(page, """({state: document.querySelector('#state').textContent, closed: !document.querySelector('#closed').hidden,
            start: document.querySelector('#start').textContent, off: document.querySelector('#start').disabled,
            failed: !document.querySelector('#start-failed').hidden, waiting: !document.querySelector('#waiting').hidden,
            other: !document.querySelector('#other').hidden, home: !document.querySelector('#home').hidden})""")

    # ---- PinDown is not running

    def test_the_button_starts_pindown_and_the_popup_connects(self):
        popup = self.page(bridge.EXTENSION)
        self.until(lambda: self.shown(popup)["closed"])
        self.assertEqual(self.web.run(popup, "document.querySelector('#get-program').href"), "https://github.com/ELjagi623/PinDown/releases/latest")
        self.assertFalse(self.shown(popup)["failed"])
        # The link must not reach the system: the call that would open it only notes what it got.
        self.assertTrue(self.web.run(popup, "chrome.tabs.update = async (...a) => { window.opened = a; }; chrome.tabs.update.toString().includes('window.opened')"))
        self.web.run(popup, "document.querySelector('#start').click()")
        self.assertEqual(self.web.run(popup, "window.opened.slice(1)"), [{"url": "pindown:"}])
        now = self.shown(popup)
        self.assertTrue(now["off"] and not now["failed"], now)
        self.pindown()                                              # it has started
        self.until(lambda: not self.shown(popup)["closed"], 10)
        self.assertEqual(self.web.run(popup, "getComputedStyle(document.querySelector('#closed')).display"), "none")

    def test_a_start_that_fails_is_said(self):
        popup = self.page(bridge.EXTENSION)
        self.until(lambda: self.shown(popup)["closed"])
        self.web.run(popup, "chrome.tabs.update = async () => { throw new Error('no'); }")
        self.web.run(popup, "document.querySelector('#start').click()")
        self.until(lambda: self.shown(popup)["failed"], 5)
        self.assertFalse(self.shown(popup)["off"])

    def test_what_was_asked_for_meanwhile_is_offered(self):
        worker = self.worker(bridge.EXTENSION)
        self.web.run(worker, f"keep('{self.site}/notes.zip', {{ chosen: true, referrer: '{self.site}/' }}, {{ id: 1 }})")
        self.pindown()
        popup = self.page(bridge.EXTENSION)
        self.until(lambda: self.shown(popup)["waiting"])
        self.assertEqual(self.web.run(popup, "document.querySelector('#waiting-name').textContent"), "notes.zip")
        self.web.run(popup, "document.querySelector('#waiting-get').click()")
        self.until(lambda: self.asked)
        action, data = self.asked[0]
        self.assertEqual((action, data["url"], data["chosen"]), ("download", f"{self.site}/notes.zip", True))
        self.until(lambda: not self.shown(popup)["waiting"], 5)

    # ---- two copies

    def test_the_copy_from_the_store_takes_over(self):
        folder, store = self.worker(bridge.EXTENSION), self.worker(STORE)
        self.assertEqual(self.web.run(folder, "[FROM_STORE, chrome.runtime.id === FOLDER]"), [False, True])
        self.assertTrue(self.web.run(store, "FROM_STORE"))
        self.assertIsNotNone(self.web.run(folder, "chrome.alarms.get('renew').then((a) => a || null)"))
        self.assertIsNone(self.web.run(store, "chrome.alarms.get('renew').then((a) => a || null)"))
        self.pindown()                                              # one that does not know the store's copy yet
        self.assertIsNotNone(self.web.run(folder, "ask('ping', {}, 4)"))
        self.assertIsNone(self.web.run(store, "ask('ping', {}, 4)"))
        self.assertFalse(self.web.run(folder, "aside()"))
        bridge.STORE = STORE
        for worker in (store, folder):
            self.assertIsNotNone(self.web.run(worker, "ask('ping', {}, 4)"))
        self.assertTrue(self.web.run(folder, "aside()"))
        self.assertFalse(self.web.run(store, "aside()"))
        self.assertTrue(self.web.run(folder, "rules().then((r) => r.aside)"))
        popup = self.page(bridge.EXTENSION)
        self.until(lambda: self.shown(popup)["other"])
        self.assertFalse(self.shown(popup)["home"])
        # A download of the browser is heard of by both.
        tab = self.attach(self.web.ask("Target.createTarget", url=f"{self.site}/page")["targetId"])
        self.until(lambda: self.web.run(tab, "location.pathname === '/page' && document.readyState === 'complete'"))
        self.web.run(tab, "location.href = '/file.zip'")
        self.until(lambda: self.asked)
        time.sleep(1.5)
        self.assertEqual([(a, d["url"]) for a, d in self.asked], [("download", f"{self.site}/file.zip")])


if __name__ == "__main__":
    unittest.main()
