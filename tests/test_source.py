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


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(core.limit.set, 0)

    def make(self, *rates):
        s = Setting(*rates)
        self.addCleanup(s.close)
        return s

    def wheel(self, size, *rates):
        s, big = self.make(*rates), Big(size)
        Site.files["files.pythonhosted.org", WHEEL] = big
        return s, big

    # ------------------------------------------------------------ large files

    def test_one_connection_takes_all_devices(self):
        s, big = self.wheel(40 * M, 4e6, 4e6, 4e6)
        took, sum, got = pull(s, FILE)
        self.assertEqual((sum, got), (digest(big), big.size))
        self.assertLess(took, big.size / 4e6 * 0.55)
        self.assertTrue(all(n > 5 * M for n in s.source.shares().values()), s.source.shares())

    def test_a_device_leaves_and_the_program_sees_nothing(self):
        s, big = self.wheel(30 * M, 4e6, 4e6)
        _, sum, got = pull(s, FILE, on=lambda n: n > 8 * M and not s.lines[1].gone and s.lines[1].leave())
        self.assertEqual((sum, got), (digest(big), big.size))
        self.assertGreater(s.source.total, big.size - M)

    def test_a_slow_device_does_not_hold_up_the_end(self):
        s, big = self.wheel(24 * M, 6e6, 6e6)
        s.source.ways["pc"].rate = 1
        s.lines[1].limiter.set(6e6)
        slowed = []

        def slower(n):
            if n > 6 * M and not slowed:
                slowed.append(1)
                s.lines[1].limiter.set(5e4)             # its parts would take twenty seconds and more
        took, sum, _ = pull(s, FILE, on=slower)
        self.assertEqual(sum, digest(big))
        self.assertLess(took, 13)

    def test_a_source_that_hangs_up(self):
        s, big = self.wheel(12 * M, 0)
        cut = []

        def act(h):
            m = re.fullmatch(r"bytes=(\d+)-(\d+)", h.headers["Range"])
            if len(cut) < 4:
                cut.append(1)
                h.send_response(206)
                h.send_header("ETag", Site.tag)
                h.send_header("Content-Range", f"bytes {m[1]}-{min(int(m[2]), big.size - 1)}/{big.size}")
                h.send_header("Content-Length", str(min(int(m[2]) + 1, big.size) - int(m[1])))
                h.end_headers()
                h.wfile.write(big.read(int(m[1]), int(m[1]) + 5000))
                h.close_connection = True
                h.connection.shutdown(2)
            else:
                h.serve(big)
        Site.answers["files.pythonhosted.org", WHEEL] = act
        self.assertEqual(pull(s, FILE)[1], digest(big))

    def test_incomplete_is_never_whole(self):
        """The source is gone for good. The program must notice."""
        s, big = self.wheel(20 * M, 0)
        gone = []

        def act(h):
            if gone:
                h.close_connection = True
                h.connection.shutdown(2)
            else:
                h.serve(big)
        Site.answers["files.pythonhosted.org", WHEEL] = act
        r = s.ask(FILE, raw=True)
        self.assertEqual((r.status, r.headers["Content-Length"]), (200, str(big.size)))
        got = len(r.read(M))
        gone.append(1)
        for x in s.lines[0].socks:
            T._hang_up(x)
        with self.assertRaises((http.client.IncompleteRead, OSError)), mock.patch.object(S, "TRIES", 2):
            while data := r.read(M):                # read(n) alone says nothing about what is missing
                got += len(data)
            if got < big.size:
                raise http.client.IncompleteRead(b"")
        self.assertLess(got, big.size)

    def test_a_file_that_changes_in_the_middle_is_not_mixed(self):
        s, big = self.wheel(24 * M, 6e6)
        r = s.ask(FILE, raw=True)
        got = len(r.read(M))
        Site.tag = '"two"'
        with mock.patch.object(S, "TRIES", 2):
            while data := r.read(M):
                got += len(data)
        self.assertLess(got, big.size)

    def test_resume(self):
        s, big = self.wheel(12 * M, 0, 0)
        for lo in (1, 5 * M + 17, big.size - 9):
            r = s.ask(FILE, Range=f"bytes={lo}-")
            self.assertEqual((r.status, r.headers["Content-Range"], r.data), (206, f"bytes {lo}-{big.size - 1}/{big.size}", _all(big)[lo:]))
        r = s.ask(FILE, Range=f"bytes=100-{9 * M}")
        self.assertEqual((r.status, r.headers["Content-Range"], r.data), (206, f"bytes 100-{9 * M}/{big.size}", _all(big)[100:9 * M + 1]))
        for span in ("bytes=-500", "bytes=10-19"):
            r = s.ask(FILE, Range=span)
            self.assertEqual((r.status, r.data), (206, _all(big)[-500:] if "-500" in span else _all(big)[10:20]))
        r = s.ask(FILE, Range=f"bytes={big.size}-")
        self.assertEqual((r.status, r.headers["Content-Range"]), (416, f"bytes */{big.size}"))

    def test_more_than_four_gigabytes(self):
        s, big = self.wheel((5 << 30) + 12345, 0, 0)
        self.assertEqual(s.ask(FILE, "HEAD").headers["Content-Length"], str(big.size))
        lo = (5 << 30) - 20 * M
        _, sum, got = pull(s, FILE, start=lo)
        self.assertEqual((got, sum), (big.size - lo, digest(big, lo)))

    def test_a_slow_program_does_not_fill_the_memory(self):
        s, big = self.wheel(60 * M, 0, 0)
        most = []
        with mock.patch.object(S, "ROOM", 12 * M):
            files, real = [], S._File.__init__

            def init(f, *a):
                files.append(f)
                real(f, *a)
            with mock.patch.object(S._File, "__init__", init):
                _, sum, _ = pull(s, FILE, pace=20e6, on=lambda n: most.append(sum_(len(c) for f in files for p in list(f.parts) for c in list(p.chunks))))
        self.assertEqual(sum, digest(big))
        self.assertLess(max(most), 13 * M)
        self.assertGreater(max(most), 4 * M)

    def test_a_program_that_hangs_up(self):
        s, big = self.wheel(200 * M, 8e6, 8e6)
        r = s.ask(FILE, raw=True)
        r.read(3 * M)
        r.close()
        r.owner.close()
        end = time.monotonic() + 12
        while time.monotonic() < end and (s.source.files or any(w.busy for w in s.source.ways.values())):
            time.sleep(0.1)
        self.assertEqual((s.source.files, [(w.busy, w.due) for w in s.source.ways.values()]), ({}, [(0, 0), (0, 0)]))
        before = s.source.total
        time.sleep(1)
        self.assertEqual(s.source.total, before, "it goes on for nobody")

    def test_the_limit_counts(self):
        s, big = self.wheel(16 * M, 0, 0)
        core.limit.set(4e6)
        took, sum, _ = pull(s, FILE)
        self.assertEqual(sum, digest(big))
        self.assertTrue(3.3 < took < 6, took)

    def test_many_small_files_are_shared(self):
        s = self.make(3e6, 3e6)
        for i in range(40):
            Site.files["files.pythonhosted.org", f"/packages/{i}.whl"] = b"%d" % (i % 10) * 400000
        bad = []

        def work(k):
            for i in range(k, 40, 8):
                r = s.ask(f"/files.pythonhosted.org/packages/{i}.whl")
                if r.data != b"%d" % (i % 10) * 400000:
                    bad.append(i)
        threads = [threading.Thread(target=work, args=(k,)) for k in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(bad, [])
        self.assertTrue(all(n > 5 * M for n in s.source.shares().values()), s.source.shares())
        self.assertEqual([(w.busy, w.due) for w in s.source.ways.values()], [(0, 0), (0, 0)])

    # ------------------------------------------------------------ what the sources say

    def test_small_and_empty_files_and_what_is_not_there(self):
        s = self.make(0, 0)
        Site.files["files.pythonhosted.org", "/packages/a.whl"], Site.files["files.pythonhosted.org", "/packages/b.whl"] = b"abc", b""
        for name, data in (("a", b"abc"), ("b", b"")):
            for i in range(3):
                r = s.ask(f"/files.pythonhosted.org/packages/{name}.whl")
                self.assertEqual((r.status, r.data, r.headers["Content-Length"], r.headers["ETag"]), (200, data, str(len(data)), '"one"'))
        self.assertEqual(s.ask("/files.pythonhosted.org/packages/a.whl", If_None_Match='"one"').status, 304)
        self.assertEqual((r := s.ask("/files.pythonhosted.org/packages/c.whl")).status, 404)
        self.assertEqual(r.data, b"nothing here")
        self.assertEqual([w.row for w in s.source.ways.values()], [0, 0])

    def test_lists_of_packages(self):
        s = self.make(0)
        here, sum = s.source.base, "0f" * 32
        page = f'<a href="https://files.pythonhosted.org/packages/x-1.whl#sha256={sum}">x</a> <a href="../../packages/y-1.whl#sha256={sum}">y</a>' \
               f'<a href="/whl/z-1.whl#sha256={sum}">z</a><a href="https://example.com/packages/w.whl">w</a><a href="https://pypi.org/account/">me</a>'
        want = page.replace("https://files.pythonhosted.org/", here + "files.pythonhosted.org/").replace('"/whl/', f'"{here}download.pytorch.org/whl/')
        for packed in (False, True):
            Site.answers["download.pytorch.org", "/whl/cu130/x/"] = lambda h, packed=packed: \
                h.send(200, gzip.compress(page.encode()) if packed else page.encode(), content_type="text/html", ETag='"p"', **{"content-encoding": "gzip"} if packed else {})
            r = s.ask("/download.pytorch.org/whl/cu130/x/")
            self.assertEqual((r.status, r.data.decode(), r.headers["ETag"], r.headers["Content-Encoding"]), (200, want, '"p"', None))
        data = {"files": [{"url": "https://files.pythonhosted.org/packages/x-1.whl", "hashes": {"sha256": sum}}, {"url": "../../packages/y.whl", "hashes": {"sha256": sum}}]}
        Site.answers["pypi.org", "/simple/x/"] = lambda h: h.send(200, json.dumps(data).encode(), Content_Type="application/vnd.pypi.simple.v1+json")
        r = s.ask("/pypi.org/simple/x/")
        self.assertEqual(json.loads(r.data), json.loads(json.dumps(data).replace("https://", here)))
        self.assertEqual(r.headers["Content-Type"], "application/vnd.pypi.simple.v1+json")

    def test_a_list_that_is_cut_off(self):
        s = self.make(0)

        def act(h):
            h.send_response(200)
            h.send_header("Content-Type", "text/html")
            h.send_header("Content-Length", "1000")
            h.end_headers()
            h.wfile.write(b"<a href=")
            h.close_connection = True
        Site.answers["pypi.org", "/simple/x/"] = act
        with self.assertRaises((http.client.HTTPException, OSError)):
            s.ask("/pypi.org/simple/x/")

    def test_packages_of_npm_keep_their_addresses(self):
        """npm turns them into ours by itself; what is in its lock file stays as it is without PinDown."""
        s = self.make(0)
        doc = json.dumps({"dist": {"tarball": "https://registry.npmjs.org/p/-/p-1.tgz", "integrity": "sha512-x"}}).encode()
        Site.answers["registry.npmjs.org", "/p"] = lambda h: h.send(200, doc, Content_Type="application/json")
        self.assertEqual(s.ask("/registry.npmjs.org/p").data, doc)

    def model(self, data, token=None):
        """A file as Hugging Face has it: the repository leads to a store, with an address that is signed."""
        self.signs = ["1"]
        head = {"X_Repo_Commit": "c" * 40, "X_Linked_Size": str(data.size), "X_Linked_ETag": '"sum"', "X_Xet_Hash": "a" * 64, "Access_Control_Allow_Origin": "*",
                "Link": '<https://huggingface.co/api/models/a/b/xet-read-token/c>; rel="xet-auth"'}

        def repository(h):
            if token and h.headers.get("Authorization") != token:
                return h.send(401, b"no", X_Error_Code="GatedRepo")
            h.send(302, b"", Location=f"https://cas-bridge.xethub.hf.co/x?sign={self.signs[-1]}", **head)
        Site.answers["huggingface.co", "/a/b/resolve/main/m.safetensors"] = repository
        Site.files["cas-bridge.xethub.hf.co", "/x?sign=1"] = data

    MODEL = "/huggingface.co/a/b/resolve/main/m.safetensors"

    def test_hugging_face(self):
        s, big = self.make(6e6, 6e6), Big(12 * M)
        self.model(big, "Bearer secret")
        r = s.ask(self.MODEL, "HEAD", Authorization="Bearer secret")
        self.assertEqual((r.status, r.headers["Content-Length"], r.headers["X-Linked-ETag"], r.headers["X-Repo-Commit"]), (200, str(big.size), '"sum"', "c" * 40))
        for name in ("Location", "X-Xet-Hash", "Link", "Access-Control-Allow-Origin"):
            self.assertIsNone(r.headers[name], name)
        r = s.ask(self.MODEL, Authorization="Bearer secret")
        self.assertEqual((r.status, r.data, r.headers["X-Repo-Commit"], r.headers["X-Linked-ETag"]), (200, _all(big), "c" * 40, '"sum"'))
        self.assertGreater(s.source.shares()["d1"], 2 * M)
        self.assertEqual({h for h, _, _, token in Site.seen if token}, {"huggingface.co"})
        self.assertEqual(s.ask(self.MODEL).headers["X-Error-Code"], "GatedRepo")

    def test_what_needs_the_token_to_the_end_stays_here(self):
        s, big = self.make(0, 0), Big(12 * M)
        Site.files["huggingface.co", "/a/b/resolve/main/m.safetensors"] = big
        r = s.ask(self.MODEL, Authorization="Bearer secret")
        self.assertEqual(r.data, _all(big))
        self.assertEqual((s.lines[1].count, s.source.shares().get("d1", 0)), (0, 0))
        self.assertGreater(len(Site.seen), 2)
        self.assertEqual({token for _, _, _, token in Site.seen}, {"Bearer secret"})

    def test_others_never_get_the_token(self):
        s = self.make(0)
        Site.files["hf-mirror.com", "/a/b/resolve/main/c.json"] = Site.files["pypi.org", "/simple/x"] = Site.files["registry.npmjs.org", "/x"] = b"{}"
        for path in ("/hf-mirror.com/a/b/resolve/main/c.json", "/pypi.org/simple/x", "/registry.npmjs.org/x"):
            self.assertEqual(s.ask(path, Authorization="Bearer secret", Cookie="a=b").status, 200)
        self.assertEqual({token for _, _, _, token in Site.seen}, {None})

    def test_an_address_that_runs_out(self):
        s, big = self.make(8e6, 8e6), Big(40 * M)
        self.model(big)

        def expire(n):
            if n > 8 * M and len(self.signs) < 2:
                self.signs.append("2")
                Site.files["cas-bridge.xethub.hf.co", "/x?sign=2"] = Site.files.pop(("cas-bridge.xethub.hf.co", "/x?sign=1"))
        _, sum, got = pull(s, self.MODEL, on=expire)
        self.assertEqual((got, sum), (big.size, digest(big)))

    def test_the_next_page_of_a_list(self):
        s = self.make(0)
        Site.answers["huggingface.co", "/api/models/a/b/tree/main"] = lambda h: h.send(200, b"[]", Link='<https://huggingface.co/api/models/a/b/tree/main?cursor=x>; rel="next"')
        self.assertEqual(s.ask("/huggingface.co/api/models/a/b/tree/main").headers["Link"], f'<{s.source.base}huggingface.co/api/models/a/b/tree/main?cursor=x>; rel="next"')

    def test_a_source_that_sends_elsewhere(self):
        """The program goes there by itself."""
        s = self.make(0)
        Site.answers["registry.npmjs.org", "/x.tgz"] = lambda h: h.send(302, b"", Location="https://example.com/x.tgz")
        r = s.ask("/registry.npmjs.org/x.tgz")
        self.assertEqual((r.status, r.headers["Location"]), (302, "https://example.com/x.tgz"))

    def test_an_answer_without_a_length(self):
        s = self.make(0)

        def act(h):
            h.send_response(200)
            h.send_header("Transfer-Encoding", "chunked")
            h.end_headers()
            h.wfile.write(b"5\r\nhello\r\n0\r\n\r\n")
        Site.answers["huggingface.co", "/api/models"] = act
        self.assertEqual(s.ask("/huggingface.co/api/models").data, b"hello")

    # ------------------------------------------------------------ who may come in

    def test_only_these_sources(self):
        for path in ("/example.com/simple/", "/pypi.org/account/login/", "/huggingface.co/login", "/huggingface.co/a/b", "/mirrors.aliyun.com/ubuntu/x.iso", "/", "//pypi.org/simple/",
                     "/pypi.org/simple/../account/", "/pypi.org/simple/%2e%2e/account/", "/pypi.org/simple/..%5Caccount", "https://pypi.org/simple/", "pypi.org:443", "/127.0.0.1/simple/"):
            self.assertIsNone(S.place(path), path)
        for path in ("/pypi.org/simple/x/", "/PyPI.org/simple/x/", "/huggingface.co/gpt2/resolve/main/a.json", "/huggingface.co/datasets/a/b/resolve/refs%2Fpr%2F1/x..y", "/huggingface.co/api/models/x"):
            self.assertTrue(S.place(path), path)

    def test_web_pages_reach_nothing(self):
        s = self.make(0)
        Site.files["pypi.org", "/simple/x"] = b"x"
        for headers in ({"Host": "example.com"}, {"Host": f"example.com:{s.source.port}"}, {"Origin": "https://example.com"}, {"Referer": "https://example.com/"},
                        {"Sec_Fetch_Site": "cross-site"}):
            self.assertEqual(s.ask("/pypi.org/simple/x", **headers).status, 403, headers)
        self.assertEqual(Site.seen, [])
        r = s.ask("/pypi.org/simple/x", Sec_Fetch_Mode="cors", Referer="install x")         # what Node and npm send
        self.assertEqual((r.status, r.headers["Cross-Origin-Resource-Policy"]), (200, "same-origin"))

    def test_only_downloads(self):
        s = self.make(0)
        for method, path in (("PUT", "/registry.npmjs.org/x"), ("POST", "/huggingface.co/api/repos/create"), ("DELETE", "/huggingface.co/api/repos/delete"), ("CONNECT", "pypi.org:443")):
            r = s.ask(path, method, b"x" * 300000 if method in ("PUT", "POST") else None)
            self.assertEqual(r.status, 403, method)
            self.assertIn("only for downloads", r.headers["X-Error-Message"])
        self.assertEqual(Site.seen, [])
        r = s.ask("/huggingface.co/api/models/a/b/paths-info/main", "POST", b'{"paths": ["x"]}')
        self.assertEqual((r.status, r.data), (200, b'{"paths": ["x"]}'))

    def test_a_question_that_is_sent_on(self):
        """What hf-mirror.com does outside China."""
        s, got = self.make(0), []
        path = "/api/models/a/b/paths-info/main"
        Site.answers["hf-mirror.com", path] = lambda h: h.send(308, b"", Location="https://huggingface.co" + path)
        real = Site.do_POST

        def post(h):
            if act := Site.answers.get((h.headers["Host"], h.path)):
                h.rfile.read(int(h.headers["Content-Length"]))
                return act(h)
            got.append((h.headers["Host"], h.headers["Content-Type"], h.headers["Authorization"]))
            real(h)
        with mock.patch.object(Site, "do_POST", post):
            r = s.ask("/hf-mirror.com" + path, "POST", b"{}", Content_Type="application/json", Authorization="Bearer secret")
        self.assertEqual((r.status, r.data, got), (200, b"{}", [("huggingface.co", "application/json", None)]))

    def test_only_this_computer_can_reach_it(self):
        self.assertEqual(self.make(0).source.door.getsockname()[0], "127.0.0.1")

    def test_the_real_sources_are_asked_with_encryption(self):
        s = S.Source(ports=(0,))
        self.addCleanup(s.close)
        for host in S.SITES:
            self.assertEqual(S._Ask(s, "GET", host, "/x", {}).asked[1], 443)

    def test_a_source_that_cannot_be_reached(self):
        s = self.make(0)
        G.direct = lambda host, port: (_ for _ in ()).throw(OSError("no"))
        self.assertEqual(s.ask("/pypi.org/simple/x/").status, 502)


class OthersTests(unittest.TestCase):
    """The switch."""

    def make(self):
        self.mode = "auto"
        o = S.Others(lambda: self.mode)
        self.addCleanup(o.close)
        return o

    def test_it_is_open_only_when_it_is_wanted(self):
        o = self.make()
        self.mode = ""
        o.step()
        self.assertEqual(o.state()["port"], 0)
        self.mode = "auto"
        o.step()
        port = o.state()["port"]
        self.assertGreater(port, 0)
        self.assertFalse(o.active() or o.needed() or o.busy())
        o.gate.files[1] = {"name": "x.whl", "program": "pip", "size": 9 * M, "sent": M}
        self.mode = ""
        o.step()
        self.assertEqual((o.state()["port"], o.needed()), (port, True), "a program still downloads")
        o.gate.files.clear()
        o.step()
        self.assertEqual(o.state()["port"], 0)
        with self.assertRaises(OSError):
            T.socket.create_connection(("127.0.0.1", port), 3)

    def test_what_the_window_shows(self):
        o = self.make()
        o.step()
        g = o.gate
        g.files[1] = {"name": "torch.whl", "program": "pip", "size": 100 * M, "sent": 0}
        with mock.patch.object(core, "find_devices", lambda want=False: ([], "phone_none")):
            for i in range(3):
                g.files[1]["sent"] += 5 * M
                g._came(g.ways["pc"], "x", 5 * M)
                o._measure(o_now := time.monotonic() + i)
                g.came = o_now
            o.step()
        s = o.state()
        self.assertTrue(s["active"] and s["needed"] and s["speed"] > 0, s)
        self.assertEqual((s["title"], s["program"], s["size"], s["done"]), ("torch.whl", "pip", 100 * M, 15 * M))
        self.assertTrue(o.busy())

    def test_other_devices_are_left_alone_for_little(self):
        o = self.make()
        o.step()
        o.gate.files[1] = {"name": "x.whl", "program": "pip", "size": 9000, "sent": 0}
        o.gate._came(o.gate.ways["pc"], "x", 9000)
        o.step()
        self.assertFalse(o.began)

    def test_devices_that_are_switched_off(self):
        o = self.make()
        o.ways = {"d1": lambda host, port: None}
        o.step()
        self.assertEqual(list(o.gate.ask()), ["d1"])
        self.mode = "off"
        o.step()
        self.assertEqual(list(o.gate.ask()), [])

    def test_a_command_that_was_copied_is_no_link_to_offer(self):
        for link in ("http://127.0.0.1:48710/pypi.org/simple", "http://localhost:48710/huggingface.co"):
            self.assertTrue(S.Others.ours(link))
        for link in ("http://127.0.0.1:8000/file.zip", "https://pypi.org/simple", "http://example.com/pypi.org/x"):
            self.assertFalse(S.Others.ours(link))


sum_ = sum


def _all(big):
    return b"".join(big.read(lo, big.size) for lo in range(0, big.size, M))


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
