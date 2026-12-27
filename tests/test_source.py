"""Programs that download through the local source. The sources and the other devices are only imitated; each device has a line of its
own with a limit.
Run: python tests/test_source.py            the tests
     python tests/test_source.py measure    how much faster it becomes (about two minutes)"""
import gzip
import hashlib
import http.client
import json
import re
import sys
import threading
import time
import unittest
from unittest import mock

import test_gate as T
from app import core, gate as G, source as S

M = 1 << 20


class Big:
    """A file of any size that need not be kept anywhere: 1 MB that repeats, with the number of the MB at its beginning."""

    def __init__(self, size):
        self.size = size

    def read(self, lo, hi):
        n, at = divmod(lo, M)
        block = b"%016d" % n + T.SEED[16:M]
        return block[at:min(M, at + hi - lo)]


class Site(T.http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    files, seen, answers = {}, [], {}       # (host, path) -> Big or bytes; (host, path, Range, Authorization); (host, path) -> what to do instead
    tag, delay = '"one"', 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.seen.append((self.headers["Host"], self.path, "POST", body))
        self.send(200, body)

    def send(self, status, body=b"", **headers):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        if status != 304:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        time.sleep(self.delay)
        host = self.headers["Host"].partition(":")[0]
        self.seen.append((host, self.path, self.headers.get("Range"), self.headers.get("Authorization")))
        if act := self.answers.get((host, self.path)):
            return act(self)
        data = self.files.get((host, self.path))
        if data is None:
            return self.send(404, b"nothing here")
        if self.headers.get("If-None-Match") == self.tag:
            return self.send(304, ETag=self.tag)
        self.serve(data)

    do_HEAD = do_GET

    def serve(self, data, **headers):
        size = data.size if isinstance(data, Big) else len(data)
        lo, hi, m = 0, size, re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m:
            lo, hi = (int(m[1]), min(int(m[2]) + 1 if m[2] else size, size)) if m[1] else (max(size - int(m[2]), 0), size)
            if lo >= size:
                return self.send(416, Content_Range=f"bytes */{size}")
        self.send_response(206 if m else 200)
        if m:
            self.send_header("Content-Range", f"bytes {lo}-{hi - 1}/{size}")
        for k, v in {"ETag": self.tag, "Content-Length": str(hi - lo), "Content-Type": "application/octet-stream", "Accept-Ranges": "bytes", **headers}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        if self.command == "HEAD":
            return
        while lo < hi:
            piece = data.read(lo, hi) if isinstance(data, Big) else data[lo:hi]
            self.wfile.write(piece)
            lo += len(piece)


class Setting:
    """The sources on one server, this computer and other devices, each with its line, and the local source."""

    def __init__(self, *rates):
        Site.files, Site.seen, Site.answers, Site.tag, Site.delay = {}, [], {}, '"one"', 0
        self.server = T.Server(("127.0.0.1", 0), Site)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.lines = [T.Line(r) for r in rates]
        G.direct = lambda host, port: self.lines[0].road("127.0.0.1", self.server.server_port)
        G.addresses = lambda host: ["127.0.0.1"]
        self.source = S.Source(lambda: {f"d{i}": line.road for i, line in enumerate(self.lines) if i and not line.gone}, (0,))
        self.source.ports = _All(self.server.server_port)

    def close(self):
        self.source.close()
        for line in self.lines:
            line.leave()
        self.server.shutdown()
        self.server.server_close()

    def ask(self, path, method="GET", body=None, raw=False, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.source.port, timeout=30)
        c.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse()
        if raw:
            r.owner = c
            return r
        data = r.read()
        c.close()
        r.data = data
        return r


class _All(dict):
    def get(self, key, usual=None):
        return dict.__getitem__(self, 0)

    def __init__(self, port):
        super().__init__({0: port})


def pull(setting, path, alone=False, pace=0, start=0, on=lambda n: None):
    """One connection, as these programs have it. (seconds, digest, status)"""
    host, _, rest = path[1:].partition("/")
    c = http.client.HTTPConnection("127.0.0.1", setting.source.port, timeout=30)
    if alone:
        c.sock = setting.lines[0].road("127.0.0.1", setting.server.server_port)
    began, digest, got = time.perf_counter(), hashlib.sha256(), 0
    c.request("GET", "/" + rest if alone else path, headers={**({"Host": host} if alone else {}), **({"Range": f"bytes={start}-"} if start else {})})
    r = c.getresponse()
    while data := r.read(262144):
        digest.update(data)
        got += len(data)
        on(got)
        if pace:
            time.sleep(len(data) / pace)
    c.close()
    return time.perf_counter() - began, digest.hexdigest(), got


def digest(big, lo=0):
    h = hashlib.sha256()
    while lo < big.size:
        piece = big.read(lo, big.size)
        h.update(piece)
        lo += len(piece)
    return h.hexdigest()


WHEEL = "/packages/ab/cd/torch-2.9.0-cp313-cp313-win_amd64.whl"
FILE = "/files.pythonhosted.org" + WHEEL


def measure():
    for rates in ((5,), (5, 5), (5, 5, 5), (5, 2, 1), (2, 5, 5), (0,), (0, 0)):
        size = 80 if any(rates) else 1500
        speed = {}
        for alone in (True, False):
            s = Setting(*(r * 1e6 for r in rates))
            Site.files["files.pythonhosted.org", WHEEL] = big = Big(size * M)
            took, sum, got = pull(s, FILE, alone)
            assert sum == digest(big), got
            speed[alone] = size * M / took / 1e6
            shares = {d: n // M for d, n in s.source.shares().items()}
            s.close()
        print(f"{' + '.join(map(str, rates))} MB/s: {speed[True]:.1f} without, {speed[False]:.1f} with, x {speed[False] / speed[True]:.2f}  {shares}", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["measure"]:
        measure()
    else:
        unittest.main()
