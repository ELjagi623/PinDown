"""A small FTP server for the tests, also with TLS, and with the ways real ones fall short."""
import socket
import socketserver
import ssl
import threading
import time


class Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True

    def __init__(self, files, login=None, rest=True, limit=0, context=None, implicit=False, slow=0, sizes=True):
        """`files`: {path as bytes: data}. `login`: (name, password), else anonymous. `limit`: connections at a time."""
        self.files, self.login, self.rest, self.limit, self.sizes = files, login, rest, limit, sizes
        self.context, self.implicit, self.slow = context, implicit, slow
        self.open, self.most, self.started, self.lock = 0, 0, [], threading.Lock()     # `started`: where each RETR began
        super().__init__(("127.0.0.1", 0), _Session)
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()

    def url(self, path="", login="", scheme="ftp"):
        return f"{scheme}://{login + '@' if login else ''}127.0.0.1:{self.server_address[1]}/{path}"

    def close(self):
        self.shutdown()
        self.server_close()

    def handle_error(self, request, address):
        pass                            # curl hangs up when it has what it wants


class _Session(socketserver.BaseRequestHandler):
    def handle(self):
        server, s = self.server, self.request
        with server.lock:
            server.open += 1
            full = server.limit and server.open > server.limit
            server.most = max(server.most, min(server.open, server.limit or server.open))
        data = None
        try:
            s.settimeout(30)
            if server.implicit:
                s = server.context.wrap_socket(s, server_side=True)
            lines = s.makefile("rb")
            say = lambda text: s.sendall(text.encode() + b"\r\n")
            if full:
                return say("421 Too many connections")
            say("220 Ready")
            name, known, offset, secret = b"", False, 0, server.implicit
            while line := lines.readline():          # `lines` changes with AUTH
                word, _, rest = line.rstrip(b"\r\n").partition(b" ")
                word = word.upper()
                if word == b"AUTH" and server.context and not server.implicit:
                    say("234 Go ahead")
                    s = server.context.wrap_socket(s, server_side=True)
                    lines = s.makefile("rb")
                elif word == b"USER":
                    name = rest
                    say("331 Password, please")
                elif word == b"PASS":
                    known = not server.login or (name, rest) == tuple(x.encode() for x in server.login)
                    say("230 Welcome" if known else "530 Wrong")
                elif word == b"QUIT":
                    return say("221 Bye")
                elif not known:
                    say("530 Sign in first")
                elif word == b"PBSZ":
                    say("200 0")
                elif word == b"PROT":
                    secret = rest.upper() == b"P"
                    say("200 Done")
                elif word == b"PWD":
                    say('257 "/"')
                elif word in (b"CWD", b"TYPE", b"OPTS"):
                    say("250 Done" if word == b"CWD" else "200 Done")
                elif word in (b"SIZE", b"MDTM", b"RETR"):
                    found = server.files.get(rest.lstrip(b"/"))
                    if word == b"SIZE" and not server.sizes:
                        say("502 No")
                    elif found is None:
                        say("550 No such file")
                    elif word == b"SIZE":
                        say(f"213 {len(found)}")
                    elif word == b"MDTM":
                        say("213 20260101120000")
                    else:
                        say("150 Here it comes")
                        c, _ = data.accept()
                        if secret:
                            c = server.context.wrap_socket(c, server_side=True)
                        server.started.append(offset)
                        try:
                            for at in range(offset, len(found), 16384):
                                c.sendall(found[at:at + 16384])
                                time.sleep(server.slow)
                            if secret:
                                c = c.unwrap()
                            c.close()
                            say("226 Done")
                        except OSError:
                            c.close()
                            say("426 Cut off")
                        offset = 0
                elif word == b"REST":
                    if server.rest:
                        offset = int(rest)
                        say(f"350 From {offset}")
                    else:
                        say("502 No")
                elif word in (b"EPSV", b"PASV"):
                    if data:
                        data.close()
                    data = socket.create_server(("127.0.0.1", 0))
                    data.settimeout(10)
                    port = data.getsockname()[1]
                    say(f"229 Extended (|||{port}|)" if word == b"EPSV" else f"227 Passive (127,0,0,1,{port >> 8},{port & 255})")
                elif word == b"ABOR":
                    say("226 Aborted")
                else:
                    say("502 No")
        except (OSError, ValueError):
            pass
        finally:
            if data:
                data.close()
            with server.lock:
                server.open -= 1
