"""FTP and FTPS through curl, in the shape the download expects from a web server: a range of a file comes out as
"206" with its bytes. Only this computer fetches such files.

ftp:// is not encrypted. ftps:// is encrypted from the start (port 990 if none is given); with port 21 it asks for
encryption on the ordinary port (explicit FTPS)."""
import base64
import email.utils
import re
import subprocess
import urllib.parse

from . import links, net
from .net import UserError

CONNECTIONS = 4             # servers often allow only a few from one address
OPTIONS = []                # more for curl; the tests use it to accept their own certificate
_straight = set()           # servers that could only be reached without the proxy of the system


def is_ftp(url):
    return url[:6].lower().startswith(("ftp:", "ftps:"))


def _login(visitor, url):
    """(name, password) as curl's configuration takes them, or None."""
    header = visitor.password(url) if visitor else ""
    if not header:
        from . import core
        known = core.sites.login(url)
        return ":".join(known) if known else None
    return base64.b64decode(header[6:]).decode("utf-8", "replace")


def _command(url, login, more, direct=False):
    """(command, what it reads from its input). The password is never in the command, which others can see."""
    from . import core
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower()
    way, secret = ["--noproxy", "*"], []
    if not direct and host not in _straight and net.proxy("ftp://" + p.netloc):
        way, secret = net.curl("ftp://" + p.netloc)
        way = [*way, "--proxytunnel"]           # an HTTP proxy has to pass the connection through as it is
    if p.scheme == "ftps" and p.port == 21:
        url, way = "ftp:" + url[5:], [*way, "--ssl-reqd"]
    if login:
        quoted = login.replace("\\", "\\\\").replace('"', '\\"')
        secret = [*secret, f'user = "{quoted}"']
    command = [core.CURL, "-q", "-s", "-g", "--connect-timeout", "10", "--speed-limit", "2000", "--speed-time", "20",
               "-w", "%{stderr}%{response_code}", *way, *OPTIONS, *(["-K", "-"] if secret else []), *more, url]
    return command, "".join(line + "\n" for line in secret).encode("utf-8")


def _start(url, login, more, direct=False):
    from . import core
    command, secret = _command(url, login, more, direct)
    try:
        p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=core.NO_WINDOW,
                             stdin=subprocess.PIPE if secret else subprocess.DEVNULL)
        if secret:
            p.stdin.write(secret)
            p.stdin.close()
    except OSError:
        raise UserError("no_connection")
    return p


def _said(p):
    """(curl's exit code, the last answer of the server) of a curl that has ended or is about to."""
    try:
        words = p.stderr.read()
        code = p.wait(30)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 28, 0
    found = re.search(rb"(\d{3})\s*$", words)
    return code, int(found[1]) if found else 0


def _error(exit, answer, login):
    if answer == 421:
        return UserError("too_many")
    if exit == 67 or answer in (530, 332):
        return UserError("password_wrong" if login else "ftp_password_missing")
    if exit in (9, 19, 78) or answer == 550:
        return UserError("not_found")
    if exit in (35, 51, 58, 60, 64, 77, 83, 90, 91):
        return UserError("ftp_encryption")
    if answer >= 400:
        return UserError("site_error", code=answer)
    return UserError("no_connection")


def _ask(url, login, more):
    """What curl wrote. Raises UserError. Where the proxy of the system does not let FTP through, it goes without."""
    host = urllib.parse.urlsplit(url).netloc.lower()
    for direct in (False, True):
        p = _start(url, login, more, direct)
        try:
            out = p.stdout.read(65536)
        finally:
            exit, answer = _said(p)
            p.stdout.close()
            p.stderr.close()
        if not exit:
            if direct:
                _straight.add(host)
            return out
        error = _error(exit, answer, login)
        if direct or error.key != "no_connection" or net.mode != "system" or not net.proxy("ftp://" + host):
            raise error


def _gbk(url):
    """The same address for a server that knows Chinese names in GBK only, or None."""
    def again(m):
        try:
            return urllib.parse.quote(urllib.parse.unquote_to_bytes(m[0]).decode("utf-8").encode("gbk"))
        except UnicodeError:
            return m[0]
    other = re.sub(r"(?:%[89A-Fa-f][0-9A-Fa-f])+", again, url)
    return other if other != url else None


def look_up(url, visitor=None):
    """(address, "", [RemoteFile]) as `core.locate` returns it."""
    from . import core
    if urllib.parse.urlsplit(url).path.endswith("/") or not urllib.parse.urlsplit(url).path:
        raise UserError("ftp_folder")
    login = _login(visitor, url)
    try:
        head = _ask(url, login, ["-I"])
    except UserError as e:
        other = e.key == "not_found" and _gbk(url)
        if not other:
            raise
        if visitor and login:
            visitor.sign_in(other, tuple(login.split(":", 1)))
        url, head = other, _ask(other, login, ["-I"])
    head = head.decode("latin-1")
    found = re.search(r"^Content-Length: *(\d+)", head, re.I | re.M)
    size = int(found[1]) if found else -1
    changed = re.search(r"^Last-Modified: *(.+?)\r?$", head, re.I | re.M)
    try:
        changed = int(email.utils.parsedate_to_datetime(changed[1]).timestamp()) if changed else 0
    except (ValueError, TypeError):
        changed = 0
    ranges = False
    if size > 1:
        try:                        # only a server that can begin anywhere is able to send parts
            ranges = len(_ask(url, login, ["-r", "1-1"])) == 1
        except UserError as e:
            if e.key not in ("site_error", "no_connection", "not_found"):
                raise
    elif size < 0:                  # no size: is it a file at all?
        _ask(url, login, ["-r", "0-0"])
    f = core.RemoteFile(url, core.os.path.basename(core.safe_path(links.path_name(url))), size, ranges=ranges, visitor=visitor)
    if changed:
        f.mark = f"ftp {size} {changed}"
    return url, "", [f]


class _Answer:
    """A running curl that looks like `curl -i` at a web server."""

    def __init__(self, p, head):
        self.process, self.head, self.first, self.begun = p, head, b"", False
        self.lines, self.stdout = [], self

    def _begin(self):
        self.begun = True
        self.first = self.process.stdout.read1(262144)
        if self.first:
            self.lines = [b"HTTP/1.1 206 Partial Content\r\n", self.head, b"\r\n"]
            return
        exit, answer = _said(self.process)
        status = {"too_many": 429, "password_wrong": 401, "ftp_password_missing": 401, "not_found": 404}.get(
            _error(exit, answer, True).key)
        if status:
            self.lines = [f"HTTP/1.1 {status} Refused\r\n".encode(), b"\r\n"]

    def readline(self, limit=-1):
        if not self.begun:
            self._begin()
        return self.lines.pop(0) if self.lines else b""

    def read1(self, n=-1):
        if self.first:
            data, self.first = self.first[:n], self.first[n:]
            return data
        return self.process.stdout.read1(n)

    def read(self, n=-1):
        out = b""
        while n < 0 or len(out) < n:
            data = self.read1(262144 if n < 0 else n - len(out))
            if not data:
                break
            out += data
        return out

    def close(self):
        self.process.stdout.close()

    def poll(self):
        return self.process.poll()

    def kill(self):
        self.process.kill()

    def wait(self, timeout=None):
        code = self.process.wait(timeout)
        self.process.stderr.close()
        return code


def open_range(remote, link, lo, hi):
    p = _start(link, _login(remote.visitor, link), ["-r", f"{lo}-{hi}"])
    return _Answer(p, f"Content-Range: bytes {lo}-{hi}/{remote.size}\r\n".encode())


class Whole:
    """The whole file, for a server that cannot send parts: like the response of `core.follow`."""

    def __init__(self, remote):
        url = remote.page_url
        self.login = _login(remote.visitor, url)
        self.process, self.headers = _start(url, self.login, []), {}
        self.first = self.process.stdout.read1(262144)
        self.status, self.done = 200, False
        if not self.first:
            exit, answer = _said(self.process)
            self.done = True
            if exit:
                error = _error(exit, answer, self.login)
                self.__exit__()
                raise error

    def read1(self, n=-1):
        if self.first:
            data, self.first = self.first[:n], self.first[n:]
            return data
        data = b"" if self.done else self.process.stdout.read1(n)
        if not data and not self.done:
            self.done = True
            if _said(self.process)[0]:
                raise UserError("no_connection")
        return data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        if self.process.poll() is None:
            self.process.kill()
        self.process.stdout.close()
        self.process.stderr.close()
        self.process.wait()
