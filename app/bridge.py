"""Listens on this computer for the PinDown browser extension.

Only the extension is answered: browsers put the sender's address in the Origin header and web pages cannot
change it. Nothing outside this computer can connect."""
import concurrent.futures
import hashlib
import http.server
import json
import socketserver
import threading
import time

PORTS = (47321, 47322, 47323)
# The addresses of the extension. EXTENSION: the copy that PinDown brings along, from the key in its manifest.
# STORE: the copy from Microsoft Edge Add-ons, to which the store gives an address of its own. Its ID belongs here and
# nowhere else; while it is empty, there is no such copy. (The page of the store for the guide: guide.STORE.)
EXTENSION = "hcbdglgebpmkckjffjfjdfbififnhjkj"
STORE = ""
LIMIT = 1024 * 1024
TWICE = 30                      # seconds in which the other copy of the extension may still ask about the same download


def extension_id(public_key):
    """How browsers turn the key in manifest.json into the extension's address."""
    return "".join(chr(97 + int(c, 16)) for c in hashlib.sha256(public_key).hexdigest()[:32])


def origins():
    return {f"chrome-extension://{i}" for i in (EXTENSION, STORE) if i}


def once(answer):
    """Both copies can be installed in one browser, and both then hear of a download. The one that asks second about an
    address gets the answer that the first one got, so that PinDown takes the file once; what either asks after that is a
    new download. Returns ask(who, action, data)."""
    lock, seen = threading.Lock(), {}           # (browser, address): (who asked, when, its answer)

    def ask(who, action, data):
        url = data.get("url")
        if action != "download" or not isinstance(url, str):
            return answer(action, data)
        key, now = (data.get("browser"), url), time.monotonic()
        with lock:
            for k in [k for k, (_, when, f) in seen.items() if now - when > TWICE and f.done()]:
                del seen[k]
            first = seen.get(key)
            if not first or first[0] == who:
                first, mine = None, concurrent.futures.Future()
                seen[key] = who, now, mine
            else:
                del seen[key]                   # both have been here
        if first:
            return first[2].result(40)          # it may still be asking the user
        try:
            mine.set_result(answer(action, data))
        except Exception as e:
            mine.set_exception(e)
        return mine.result()
    return ask


def start(answer, ports=PORTS):
    """Call answer(action, data) -> dict for every request; data["browser"] says who asks: "edge" or "chrome". Returns the server, or None if no port is free."""

    ask = once(answer)

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 40

        def log_message(self, *a):
            pass

        def _allowed(self):
            # The Host check stops web pages that point their own name at this computer.
            return self.headers.get("Origin") in origins() and \
                self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def _reply(self, code, data=None):
            body = json.dumps(data).encode() if data is not None else b""
            self.send_response(code)
            if self._allowed():
                self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def do_OPTIONS(self):
            self._reply(204 if self._allowed() else 403)

        def do_POST(self):
            size = self.headers.get("Content-Length") or ""
            if not self._allowed() or not size.isdigit() or int(size) > LIMIT:
                return self._reply(403)
            try:
                data = json.loads(self.rfile.read(int(size)) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError
                data["browser"] = "edge" if "Edg/" in (self.headers.get("User-Agent") or "") else "chrome"
            except (ValueError, OSError):
                return self._reply(400)
            try:
                action = self.path.strip("/")
                reply = ask(self.headers["Origin"], action, data)
                if action == "ping":        # the copy in the folder makes way for the one from the store, if that is there
                    reply = {**reply, "store": STORE}
                self._reply(200, reply)
            except Exception:                   # the browser then simply downloads by itself
                self._reply(500, {"take": False})

    class Server(http.server.ThreadingHTTPServer):
        request_queue_size = 64                     # a Mac turns away connections that do not fit in the queue
        daemon_threads = True
        allow_reuse_address = False

        def server_bind(self):                  # the usual one asks the network for this computer's name, which takes long on a Mac
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

        def handle_error(self, *a):
            pass

    for port in ports:
        try:
            server = Server(("127.0.0.1", port), Handler)
        except OSError:
            continue
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
    return None
