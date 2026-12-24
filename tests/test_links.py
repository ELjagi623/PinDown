"""Links as people paste them: other alphabets, names and passwords, pages that stand for files. And how the work is shared out.
Run: python tests/test_links.py"""
import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_core as T  # noqa: E402
from app import core, links, manager, sites  # noqa: E402

NAME = "讲义 第一章.pdf"
SMALL = b'{"a": 1}' * 100
GIT = hashlib.sha1(b"blob %d\0" % len(SMALL) + SMALL).hexdigest()
SHA = hashlib.sha256(SMALL).hexdigest()


class Site(T.Site):
    seen, busy, most, limited = [], 0, 0, False

    def send_raw(self, code, lines, body=b""):
        self.wfile.write(b"HTTP/1.1 %d X\r\n" % code + b"".join(x + b"\r\n" for x in lines) + b"Content-Length: %d\r\n\r\n" % len(body) + body)

    def do_GET(self):
        path = urllib.parse.unquote(self.path.split("?")[0])
        Site.seen.append((self.path, self.headers.get("Authorization"), self.headers.get("Host")))
        named = lambda value: self.send_raw(200, [b"Content-Disposition: " + value], T.DATA)
        if path == "/文件.zip" or path.startswith("/show/"):
            self.path = "/file.bin"
            return super().do_GET()
        if path == "/to-utf8":
            return self.send_raw(302, ["Location: /文件.zip".encode()])
        if path == "/to-gbk":
            return self.send_raw(302, ["Location: /课件.zip".encode("gbk")])
        if self.path == "/%BF%CE%BC%FE.zip":                    # the bytes must arrive as they were sent
            self.path = "/file.bin"
            return super().do_GET()
        if path == "/away":
            return self.reply(302, Location=f"http://localhost:{self.server.server_port}/file.bin")
        if path == "/raw8":
            return named(f'attachment; filename="{NAME}"'.encode())
        if path == "/gbk":
            return named(f'attachment; filename="{NAME}"'.encode("gbk"))
        if path == "/percent":
            return named(f'attachment; filename="{urllib.parse.quote(NAME)}"'.encode())
        if path == "/star":
            return named(f"attachment; filename=x.pdf; filename*=UTF-8''{urllib.parse.quote(NAME)}".encode())
        if path == "/locked.bin":
            if self.headers.get("Authorization") != "Basic " + base64.b64encode("王:p@ss:1".encode()).decode():
                return self.reply(401, WWW_Authenticate="Basic realm=x")
            self.path = "/file.bin"
            return super().do_GET()
        if path.startswith("/small/"):
            with T.Site.gate:
                Site.busy += 1
                Site.most = max(Site.most, Site.busy)
            time.sleep(0.1)
            with T.Site.gate:
                Site.busy -= 1
            return self.reply(200, SMALL)
        if path.startswith("/api/v1/models/o/m/"):
            return self.reply(200, json.dumps({"Code": 200, "Data": {"Files": [
                {"Path": "sub", "Type": "tree", "Size": 0},
                {"Path": "sub/config.json", "Type": "blob", "Size": len(SMALL), "Sha256": SHA, "IsLFS": False},
                {"Path": "权重.gguf", "Type": "blob", "Size": len(T.DATA), "Sha256": T.SHA, "IsLFS": True}]}}).encode())
        if path == "/models/o/m/resolve/master/sub/config.json":        # a part is sent as if it were everything
            return self.reply(200, SMALL[:1] if self.headers.get("Range") == "bytes=0-0" else SMALL)
        if path == "/models/o/m/resolve/master/权重.gguf":
            self.path = "/file.bin"
            return super().do_GET()
        if path.startswith("/repos/o/r/releases"):
            if Site.limited:
                return self.reply(403)
            if path.endswith("/none"):
                return self.reply(404)
            return self.reply(200, json.dumps({"tag_name": "v1/β", "assets": [
                {"name": n, "size": len(T.DATA), "digest": "sha256:" + T.SHA, "browser_download_url": f"{BASE}/o/r/releases/download/v1/{n}"}
                for n in ("tool-win.zip", "tool-mac.dmg")]}).encode())
        if path == "/o/r/releases/expanded_assets/v1":
            return self.reply(200, b'<a href="/o/r/releases/download/v1/tool-win.zip">x</a><a href="/o/r/releases/download/v1/tool-mac.dmg">y</a>')
        if path.startswith("/o/r/releases/download/v1/"):
            self.path = "/file.bin"
            return super().do_GET()
        return super().do_GET()


server = T.Quiet(("127.0.0.1", 0), Site)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"


class Texts(unittest.TestCase):
    def test_addresses(self):
        for given, sent in (("http://x.com/文件 1.zip?名=值#片", "http://x.com/%E6%96%87%E4%BB%B6%201.zip?%E5%90%8D=%E5%80%BC#%E7%89%87"),
                            ("https://bücher.example/a%20b?x=%2F|", "https://xn--bcher-kva.example/a%20b?x=%2F|"),
                            ("https://例子。测试:81/a", "https://xn--fsqu00a.xn--0zwm56d:81/a"), ("https://STRASSE.de/ß", "https://STRASSE.de/%C3%9F"),
                            ("http://[::1]:80/x", "http://[::1]:80/x"), ("HTTPS://x.com?a=1", "https://x.com/?a=1"), ("https://x.com", "https://x.com")):
            self.assertEqual(links.split(given), (sent, None))
        self.assertEqual(links.split("https://me%40x:p@ss:1@x.com/f"), ("https://x.com/f", ("me@x", "p@ss:1")))
        for bad in ("https:///x", "https://a b/x", "https://x.com\u2100.evil.com/", "https://x.com:99999/", "ftp://x.com/a", "https://x.com:a/"):
            with self.assertRaises(ValueError, msg=bad):
                links.split(bad)
        self.assertEqual(links.redirect("http://x.com/a/b", "c 1.zip"), "http://x.com/a/c%201.zip")
        self.assertEqual(links.hidden("https://u:p@x.com/a@b"), "https://x.com/a@b")

    def test_without_https(self):
        both = lambda x: [a for a, _ in links.candidates(x)]
        self.assertEqual(both("example.com/file.zip"), ["https://example.com/file.zip", "http://example.com/file.zip"])
        self.assertEqual(both("192.168.1.5:8000/讲.zip"), ["http://192.168.1.5:8000/%E8%AE%B2.zip", "https://192.168.1.5:8000/%E8%AE%B2.zip"])
        self.assertEqual(both("thunder://" + base64.b64encode("AAhttp://x.com/课.zipZZ".encode("gbk")).decode()), ["http://x.com/%E8%AF%BE.zip"])
        for bad in ("hello", "and/or", "setup.exe", "a.b", "file:///c:/x", "", "x.com"):
            with self.assertRaises(ValueError, msg=bad):
                links.candidates(bad)

    def test_what_other_managers_wrap(self):
        thunder = lambda x, code="utf-8": "thunder://" + base64.b64encode(("AA" + x + "ZZ").encode(code)).decode()
        magnet, ed2k = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=课", "ed2k://|file|课.mkv|1|" + "A" * 32 + "|/"
        for inside in ("http://x.com/a.zip", "ftp://me:pw@x.com:4233/阳光.mkv", "https://x.com/课.torrent", magnet, ed2k, "x.com/a.zip"):
            for code in ("utf-8", "gbk"):
                self.assertEqual(links.unwrap(thunder(inside, code)), inside)
                self.assertEqual(links.unwrap(" " + thunder(inside, code).replace("=", "%3D").replace("thunder", "Thunder") + "/ "), inside)
            self.assertEqual(links.unwrap(thunder(inside).rstrip("=")), inside)
            self.assertEqual(links.unwrap(thunder(thunder(inside))), inside, "wrapped twice")
            self.assertEqual(links.unwrap("flashget://" + base64.b64encode(f"[FLASHGET]{inside}[FLASHGET]".encode("gbk")).decode() + "&abc"), inside)
            self.assertEqual(links.unwrap("qqdl://" + base64.b64encode(inside.encode("gbk")).decode()), inside)
            self.assertEqual(core.links_in("下载：" + thunder(inside) + " 谢谢"), [inside])
            self.assertEqual(core.links_in(thunder(inside, "gbk") + "\nhttps://x.com/b"), [inside, "https://x.com/b"])
        self.assertEqual(links.unwrap(thunder("http://x.com/[01-12].rar")), "http://x.com/%5B01-12%5D.rar", "one file, not twelve")
        # Nothing on this computer or in its network, and nothing that is no link.
        for bad in ("C:\\a.torrent", "\\\\server\\share\\a.torrent", "file:///c:/a.torrent", "/etc/a.torrent", "javascript:alert(1)", "hello", ""):
            self.assertEqual(links.unwrap(thunder(bad)), thunder(bad))
            with self.assertRaises(core.UserError) as c:
                core.look_up(thunder(bad))
            self.assertEqual(c.exception.key, "bad_link")
        for plain in ("thunder://!!!", "http://x.com/thunder://a", magnet, "x"):
            self.assertEqual(links.unwrap(plain), plain)
        with self.assertRaises(core.UserError) as c:
            core.look_up(thunder(ed2k))
        self.assertEqual(c.exception.key, "not_web")
        self.assertEqual(core.find_link(thunder("ftp://x.com/a")), "ftp://x.com/a")

    def test_names(self):
        name = lambda b: links.header_name(b.decode("latin-1"))
        for raw in (NAME.encode(), NAME.encode("gbk"), urllib.parse.quote(NAME).encode(), urllib.parse.quote(NAME.encode("gbk")).encode(),
                    b"=?UTF-8?B?" + base64.b64encode(NAME.encode()) + b"?="):
            self.assertEqual(name(b'attachment;filename="' + raw + b'"'), NAME)
        self.assertEqual(name("attachment; filename=\"x\"; filename*=GBK''".encode() + urllib.parse.quote(NAME.encode("gbk")).encode()), NAME)
        for western in ("Übung.pdf", "café.pdf", "naïve crème brûlée.pdf", "résumé.pdf"):
            self.assertEqual(name(f'attachment; filename="{western}"'.encode("latin-1")), western)
        self.assertEqual([name(x) for x in (b"attachment", b"inline; filename=a b.pdf ; size=3", b'attachment; filename="a;\\"b.pdf"')],
                         [None, "a b.pdf", 'a;"b.pdf'])
        self.assertEqual(links.path_name("http://x.com/%BD%B2%D2%E5.pdf?a=/b"), "讲义.pdf")
        self.assertEqual(core.safe_path("photo\u202efdp.exe"), "photofdp.exe")
        self.assertTrue(core.safe_path("长" * 300 + ".pdf").endswith("长.pdf"))

    def test_what_is_picked_from_a_text(self):
        for text, found in {
            "https://x.com/讲义（第一章）.pdf": ["https://x.com/讲义（第一章）.pdf"], "https://x.com/a.zip下载后解压": ["https://x.com/a.zip"],
            "链接：https://x.com/a.zip，密码1234": ["https://x.com/a.zip"], "https://x.com/my file.zip": ["https://x.com/my%20file.zip"],
            "x.com/a.zip\nhttps://x.com/b": ["x.com/a.zip", "https://x.com/b"], "either/or": [], "see x.com": [],
            "https://x.com/a.zip and b.zip": ["https://x.com/a.zip"], "hf-mirror.com/a/b": ["hf-mirror.com/a/b"],
        }.items():
            self.assertEqual(core.links_in(text), found, text)
        for text, offered in {"https://github.com/o/r/releases/tag/v1": True, "https://modelscope.cn/models/a/b": True, "x.com/a.zip": False,
                              "https://drive.google.com/file/d/0B7EVK8r0v71pZjFTYXZ/view": True, "https://github.com/o/r": False,
                              "https://pan.baidu.com/s/1abc": False, "https://x.com/讲义（第一章）.pdf": True, "hf-mirror.com/a/b": True}.items():
            self.assertEqual(core.find_link(text) is not None, offered, text)

    def test_pages_that_stand_for_a_file(self):
        drive = "https://drive.usercontent.google.com/download?id=0B7EVK8r0v71pZjFTYXZ&export=download&confirm=t"
        for page, file in {
            "https://drive.google.com/file/d/0B7EVK8r0v71pZjFTYXZ/view?usp=sharing": drive, "https://drive.google.com/open?id=0B7EVK8r0v71pZjFTYXZ": drive,
            "https://drive.google.com/uc?export=download&id=0B7EVK8r0v71pZjFTYXZ": drive, drive: drive,
            "https://www.dropbox.com/scl/fi/x/a.pdf?rlkey=1&dl=0": "https://www.dropbox.com/scl/fi/x/a.pdf?rlkey=1&dl=1",
            "https://docs.google.com/presentation/d/1234567890abcdefghijkl/edit": "https://docs.google.com/presentation/d/1234567890abcdefghijkl/export/pptx",
            "https://github.com/o/r/blob/main/a.zip": "https://github.com/o/r/raw/main/a.zip", "https://x.com/blob/a": "https://x.com/blob/a",
            "https://git.uni.edu/g/p/-/blob/main/a.pdf": "https://git.uni.edu/g/p/-/raw/main/a.pdf",
        }.items():
            self.assertEqual(sites.better(page), file)
        self.assertEqual([sites.page(f"https://{h}/x") for h in ("pan.baidu.com", "www.bilibili.com", "v.qq.com", "notpan.baidu.com.x.com", "x.com")],
                         ["cloud_page", "no_video_site", "video_page", None, None])

    def test_a_password_stays_with_its_site(self):
        v = core.Visitor()
        v.sign_in("https://a.com:8443/x", ("u", "p"))
        for url, sent in (("https://a.com:8443/y", True), ("https://a.com/y", False), ("http://a.com:8443/y", False), ("https://b.a.com:8443/", False)):
            self.assertEqual("Authorization" in v.headers(url), sent, url)
        self.assertNotIn("Authorization", v.headers("https://a.com:8443/y", cookies=False))
        self.assertEqual(core.Visitor(referer="https://u:p@a.com/x").referer, "https://a.com/x")


class Downloads(T.Tests):
    """Only our own tests are run, see load_tests below."""

    def setUp(self):
        super().setUp()
        self.phones = []
        core.range_command = lambda d, *a: T._real_range("pc", *a)
        Site.seen, Site.busy, Site.most, Site.limited = [], 0, 0, False
        for thing, name, value in ((core, "GITHUB_API", BASE), (sites, "RELEASES_WEB", BASE), (sites, "SCOPE_WEB", BASE)):
            p = mock.patch.object(thing, name, value)
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, link, mode="off"):
        files = core.look_up(link)[1]
        d = core.Download(files, self.dir, mode)
        d.start()
        d.thread.join(60)
        self.assertEqual((d.stage, d.error), ("finished", None))
        with open(d.entries[0].target, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), T.SHA)
        return d

    def test_other_alphabets(self):
        for link, name in (("/文件.zip", "文件.zip"), ("/to-utf8", "文件.zip"), ("/to-gbk", "课件.zip"), ("/raw8", NAME), ("/gbk", NAME),
                           ("/percent", NAME), ("/star", NAME)):
            d = self.fetch(BASE + link)
            self.assertEqual(os.path.basename(d.entries[0].remote.path), name, link)

    def test_password(self):
        commands, helper = [], self.Helper("air:one")
        core.helpers[:] = [helper]
        core.range_command = lambda d, *a: (commands.append(T._real_range("pc", *a)), commands[-1])[1]
        secret = BASE.replace("//", "//%E7%8E%8B:p%40ss%3A1@")
        with self.assertRaises(core.UserError) as e:
            core.look_up(BASE + "/locked.bin")
        self.assertEqual(e.exception.key, "password_missing")
        with self.assertRaises(core.UserError) as e:
            core.look_up(BASE.replace("//", "//a:b@") + "/locked.bin")
        self.assertEqual(e.exception.key, "password_wrong")
        T.Site.slow = 0.01
        d = self.fetch(secret + "/locked.bin", "always")
        self.assertTrue(d.entries[0].remote.private)
        self.assertEqual(helper.opened, [])
        self.assertTrue(commands)
        self.assertNotRegex(str(commands), "Basic|p@ss|p%40ss|Authorization")
        Site.seen = []
        self.fetch(secret + "/away")
        self.assertEqual({a for _, a, host in Site.seen if host.startswith("localhost")}, {None}, "not to another place")

    def test_the_list_never_holds_the_password(self):
        settings = {"folder": self.dir, "sort": "off", "at_once": "3", "helpers": "off", "limit": "0"}
        with mock.patch.object(core, "HOME", os.path.join(self.dir, "home")):
            m = manager.Manager(settings)
            link = BASE.replace("//", "//王:p%40ss%3A1@") + "/locked.bin"
            T.Site.slow = 0.005
            m.look_up(link)
            t = m.add(link)
            self.assertEqual((t["link"], m.same(link)["id"], m.listed(BASE + "/locked.bin")), (BASE + "/locked.bin", t["id"], "active"))
            end = time.time() + 40
            while t["status"] not in ("finished", "error") and time.time() < end:
                time.sleep(0.1)
            self.assertEqual((t["status"], t["error"], m.listed(link)), ("finished", None, "finished"))
            m.close()
            with open(m.path, encoding="utf-8") as f:
                self.assertNotRegex(f.read(), "p@ss|p%40ss|Basic")

    def test_small_files_come_several_at_a_time(self):
        files = [core.RemoteFile(f"{BASE}/small/{i}", f"{i}.json", len(SMALL), git_sha1=GIT, ranges=False) for i in range(40)]
        files.append(core.look_up(BASE + "/file.bin")[1][0])
        d = core.Download(files, self.dir, "off")
        d.start()
        d.thread.join(30)
        self.assertEqual((d.stage, d.error, d.checked), ("finished", None, 40))
        self.assertTrue(4 <= Site.most <= core.SMALL, Site.most)
        self.assertEqual(d.snapshot()["done"], d.total)
        files = [core.RemoteFile(f"{BASE}/small/{i}", f"bad{i}.json", len(SMALL), git_sha1=GIT if i else "0" * 40, ranges=False) for i in range(3)]
        d = core.Download(files, self.dir, "off")
        d.start()
        d.thread.join(30)
        self.assertEqual((d.stage, d.error.key), ("error", "bad_checksum"))

    def test_modelscope(self):
        page = "https://modelscope.cn/models/o/m"
        sub, files = core.look_up(page + "/files")
        self.assertEqual((sub, [(f.path, f.ranges, bool(f.sha256)) for f in files]),
                         ("o_m", [(os.path.join("sub", "config.json"), False, True), ("权重.gguf", True, True)]))
        d = core.Download(files, self.dir, "off")
        d.start()
        d.thread.join(30)
        self.assertEqual((d.stage, d.error, d.checked), ("finished", None, 2))
        for one in ("/file/view/master/权重.gguf?status=2", "/resolve/master/权重.gguf", "/file/view/master?fileName=权重.gguf"):
            sub, (f,) = core.look_up(page + one)
            self.assertEqual((sub, f.path, f.sha256, f.identity), ("", "权重.gguf", T.SHA, '"v1"'))
        self.assertEqual(core.look_up(page + "/resolve/master/sub/config.json")[1][0].size, len(SMALL))

    def test_github_release(self):
        for page in ("/releases", "/releases/latest", "/releases/tag/v1"):
            address, sub, files = core.locate("github.com/o/r" + page)
            self.assertEqual((address, sub, [f.path for f in files]),
                             ("https://github.com/o/r/releases/tag/v1%2F%CE%B2", "r v1-β", ["tool-win.zip", "tool-mac.dmg"]))
        ids = [f.identity for f in files]
        Site.limited = True                         # the page has the same files, so a download goes on
        address, sub, files = core.locate("https://github.com/o/r/releases/tag/v1")
        self.assertEqual((sub, [f.path for f in files], [f.identity for f in files]), ("r v1", ["tool-win.zip", "tool-mac.dmg"], ids))
        self.assertTrue(all(f.release for f in files))

    def test_a_chosen_file_of_a_release_is_an_ordinary_download(self):
        settings = {"folder": self.dir, "sort": "on", "at_once": "3", "helpers": "off", "limit": "0"}
        with mock.patch.object(core, "HOME", os.path.join(self.dir, "home")):
            m = manager.Manager(settings)
            self.addCleanup(m.close)
            page = "https://github.com/o/r/releases/latest"
            m.look_up(page)
            one = m.add(page, picks=[0])
            both = m.add(page, picks=[0, 1])
            self.assertEqual((one["link"], one["title"], one["folder"], one["category"]),
                             (BASE + "/o/r/releases/download/v1/tool-win.zip", "tool-win.zip", os.path.join(self.dir, "Compressed"), "compressed"))
            self.assertEqual((both["link"], both["title"], both["folder"] == os.path.join(self.dir, "o_r")),
                             ("https://github.com/o/r/releases/tag/v1%2F%CE%B2", "r v1-β", False))

    # ---- how the work is shared out

    def test_nothing_is_fetched_twice(self):
        T.Site.line, self.phones = 1_500_000, ["fake"]
        d = self.fetch(BASE + "/file.bin", "always")
        twice = sum(d.bytes.values()) - len(T.DATA)
        self.assertLess(twice, len(T.DATA) * 0.03, twice)
        self.assertGreater(d.useful.get("fake", 0), 0)

    def test_connections_that_begin_late_are_given_time(self):
        """On a busy computer or a distant site it takes a while until anything comes. More connections would only make that worse."""
        T.Site.line, T.Site.delay = 1_500_000, 1
        d = self.fetch(BASE + "/file.bin")
        self.assertLess(d.next_id, 13)
        self.assertLess(sum(d.bytes.values()) - len(T.DATA), len(T.DATA) * 0.03)

    def test_the_end_does_not_wait_for_a_slow_device(self):
        """The other device gets stuck in the middle of its pieces. What it had to do is shared out, in smaller pieces."""
        class Stuck:
            def __init__(self, p):
                self.p, self.left, self.stdout = p, 100_000, self
                self.poll, self.kill, self.wait = p.poll, p.kill, p.wait
                self.readline, self.close = p.stdout.readline, p.stdout.close
            def read1(self, n):
                if self.left <= 0:
                    self.p.wait()
                    return b""
                data = self.p.stdout.read1(min(n, self.left))
                self.left -= len(data)
                return data
        core.helpers[:] = [self.Helper("air:slow", trick=Stuck)]
        T.Site.slow, core.PIECE_MIN = 0.01, 1024 * 1024
        self.addCleanup(setattr, core, "PIECE_MIN", 256 * 1024)
        with mock.patch.object(core, "PIECE_MAX", 1024 * 1024):
            began = time.time()
            d = self.fetch(BASE + "/file.bin", "always")
        self.assertLess(time.time() - began, 20)
        self.assertLess(d.entries[0].piece, 1024 * 1024)
        self.assertLess(sum(d.bytes.values()) - len(T.DATA), 600_000)

    def test_cutting_pieces_keeps_every_byte_in_its_place(self):
        d = core.Download([core.RemoteFile("x", "f", 10 * 1024 * 1024 - 5, etag="e")], self.dir, "off")
        e = d.entries[0]
        e._cut(1024 * 1024)
        d.free = {e: set(range(10)) - {0, 3, 4, 6}}
        e.done, e.have, d.base = {0}, {2: 300_000, 4: 70_000}, 1024 * 1024
        jobs = {1: (3, 5, 500_000), 2: (4, 4, 65_536), 3: (6, 9, 0), 4: (4, 4, 200_000)}
        for i, (n, last, got) in jobs.items():
            d.jobs[i] = core._Job(i, e, n, last)
            d.active.setdefault((e, n), {})[i] = got
        before, where = d.snapshot()["done"], {i: (n * 1024 * 1024 + got, e.bounds(last)[1]) for i, (n, last, got) in jobs.items()}
        self.assertTrue(d._refine(e, 64 * 1024))
        self.assertEqual((e.piece, e.count, d.snapshot()["done"]), (65536, 160, before))
        for i, (at, end) in where.items():
            j = d.jobs[i]
            self.assertEqual(e.bounds(j.last)[1], end)
            if j.n not in e.done:
                self.assertEqual(j.n * e.piece + d.active[(e, j.n)][i], at)
        moving = {n for (_, n) in d.active}
        self.assertEqual(set(range(160)), e.done | d.free[e] | moving)
        self.assertFalse(e.done & d.free[e] or e.done & moving or d.free[e] & moving)
        self.assertEqual({n: got for n, got in e.have.items()}, {36: 300_000 - 4 * 65536})
        self.assertFalse(d._refine(e, 1000), "small enough")

    def test_a_download_with_smaller_or_older_pieces_goes_on(self):
        for piece in (64 * 1024, 300_001):          # cut at the end last time; an odd size of an earlier version
            entry = core._Entry(core.look_up(BASE + "/file.bin")[1][0], self.dir)
            entry._cut(piece)
            with open(entry.part, "wb") as f:
                f.write(T.DATA[:3 * piece])
                f.truncate(len(T.DATA))
            entry.done = {0, 1, 2}
            entry.save()
            d = self.fetch(BASE + "/file.bin")
            again = sum(d.bytes.values()) - (len(T.DATA) - 3 * piece)       # a little more when work was taken off somebody
            self.assertTrue(0 <= again < piece / 2, again)
            os.remove(os.path.join(self.dir, "file.bin"))


def load_tests(loader, tests, pattern):
    own = [Downloads(n) for n in vars(Downloads) if n.startswith("test_")]
    return unittest.TestSuite([*loader.loadTestsFromTestCase(Texts), *own])


if __name__ == "__main__":
    unittest.main()
