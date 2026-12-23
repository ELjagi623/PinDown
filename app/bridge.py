"""Listens on this computer for the PinDown browser extension.

Only the extension is answered: browsers put the sender's address in the Origin header and web pages cannot
change it. Nothing outside this computer can connect."""
import hashlib
import http.server
import json
import socketserver
import threading

PORTS = (47321, 47322, 47323)
EXTENSION = "hcbdglgebpmkckjffjfjdfbififnhjkj"
LIMIT = 1024 * 1024


def extension_id(public_key):
    """How browsers turn the key in manifest.json into the extension's address."""
    return "".join(chr(97 + int(c, 16)) for c in hashlib.sha256(public_key).hexdigest()[:32])


def start(answer, ports=PORTS):
    """Call answer(action, data) -> dict for every request; data["browser"] says who asks: "edge" or "chrome". Returns the server, or None if no port is free."""

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 40

        def log_message(self, *a):
            pass

        def _allowed(self):
            # The Host check stops web pages that point their own name at this computer.
            return self.headers.get("Origin") == f"chrome-extension://{EXTENSION}" and \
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
                self._reply(200, answer(self.path.strip("/"), data))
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
