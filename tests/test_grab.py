"""Checks the walk through a website, its copy for reading without a network, contents of a remote ZIP archive, counters in
addresses, and lists of links as files.  Run: python tests/test_grab.py"""
import io
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import zipfile

import test_core as T
from app import core, grab, kinds, links, lists, peek

pack = io.BytesIO()
with zipfile.ZipFile(pack, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("课件/第一讲.pdf", os.urandom(300_000))
    z.writestr("notes.txt", "x" * 5000)
    z.writestr("folder/", "")
ZIP = pack.getvalue()

PAGES = {
    "/course/": '<title>Course</title><a href="week1.html">1</a> <a href=week2.html>2</a> <a href="/other/">up</a> <a href="slides.pdf">s</a>'
                '<a href="https://elsewhere.invalid/x.pdf">far</a><a href="/logout">out</a><img src="img/logo.png" srcset="img/a.png 1x, img/b.png 2x">'
                '<link rel=stylesheet href="style.css"><div style="background:url(\'img/bg.jpg\')"></div>',
    "/course/week1.html": '<a href="deep/more.html">more</a><a href="data/set%201.zip?v=2">set</a><a href="week2.html#part">2</a><a href="get.php?id=7">get</a>',
    "/course/week2.html": '<a href="./">back</a><a href="exam.docx">exam</a>',
    "/course/deep/more.html": '<a href="last.pdf">last</a><a href="end.html">end</a>',
    "/course/deep/end.html": '<a href="hidden.pdf">x</a>',
    "/other/": '<a href="secret.pdf">x</a>',
    "/logout": "bye",
}


class Web(T.Site):
    asked = []

    def do_GET(self):
        Web.asked.append(self.path)
        path = self.path.split("?")[0]
        if path in PAGES:
            return self.reply(200, PAGES[path].encode(), Content_Type="text/html; charset=utf-8")
        if path == "/course/get.php":
            return self.reply(200, b"%PDF" * 100, Content_Type="application/pdf", Content_Disposition='attachment; filename="seven.pdf"')
        if path == "/pack.zip":
            m = re.match(r"bytes=(\d+)-(\d+)$", self.headers.get("Range") or "")
            lo, hi = (int(m[1]), min(int(m[2]), len(ZIP) - 1)) if m else (0, len(ZIP) - 1)
            return self.reply(206 if m else 200, ZIP[lo:hi + 1], **({"Content_Range": f"bytes {lo}-{hi}/{len(ZIP)}"} if m else {}))
        if path == "/course/style.css":
            return self.reply(200, b"@import 'deep.css'; body{background:url(img/bg.jpg)}", Content_Type="text/css")
        if path == "/course/deep.css":
            return self.reply(200, b"p{}", Content_Type="text/css")
        if re.search(r"\.(pdf|zip|docx|png|jpg|css)$", path):
            size = 500 if path.endswith("exam.docx") else 3000
            m = re.match(r"bytes=(\d+)-(\d*)$", self.headers.get("Range") or "")
            lo, hi = (int(m[1]), min(int(m[2] or size), size - 1)) if m else (0, size - 1)
            return self.reply(206 if m else 200, b"x" * (hi - lo + 1), **({"Content_Range": f"bytes {lo}-{hi}/{size}"} if m else {}))
        self.reply(404)


server = T.Quiet(("127.0.0.1", 0), Web)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"


class GrabTests(unittest.TestCase):
    def setUp(self):
        Web.asked = []
        kinds.usual = kinds.Kinds()

    def walk(self, **more):
        g = grab.Grab({"start": BASE + "/course/", **more})
        g.thread.join(30)
        self.assertTrue(g.done)
        self.names = sorted(f["name"] for f in g.files.values())
        return g

    def test_levels(self):
        self.walk(levels="0", types="pdf", same_site="on")
        self.assertEqual((self.names, len(Web.asked)), (["slides.pdf"], 1))
        self.walk(levels="1", types="documents compressed")
        self.assertEqual(self.names, ["exam.docx", "set 1.zip", "slides.pdf", "x.pdf"])
        self.walk(levels="2", types="pdf", same_site="on")
        self.assertEqual(self.names, ["last.pdf", "seven.pdf", "slides.pdf"])
        self.walk(levels="9", types="pdf", same_site="on")
        self.assertIn("hidden.pdf", self.names)

    def test_it_stays_below_the_first_page_and_does_not_sign_out(self):
        self.walk(levels="5")
        self.assertFalse([p for p in Web.asked if p.startswith(("/other", "/logout"))])
        self.walk(levels="5", above="on", types="pdf")
        self.assertIn("secret.pdf", self.names)
        self.assertNotIn("/logout", Web.asked)

    def test_filters(self):
        self.walk(levels="9", types="pdf", names="*last*", same_site="on")
        self.assertEqual(self.names, ["last.pdf"])
        self.walk(levels="9", types="pdf docx", same_site="on", without="slides.pdf", pages_without="*/deep/*")
        self.assertEqual(self.names, ["exam.docx", "seven.pdf"])
        self.walk(levels="1", types="documents", smallest="0.001", same_site="on")
        self.assertEqual(self.names, ["slides.pdf"])
        self.walk(levels="0", types="pictures")
        self.assertEqual(self.names, ["a.png", "b.png", "bg.jpg", "logo.png"])

    def test_a_site_that_does_not_answer(self):
        self.assertEqual(self.walk(start=BASE + "/nothing/").error["key"], "not_found")

    def test_a_copy(self):
        g = self.walk(levels="1", copy="on")
        with tempfile.TemporaryDirectory() as d:
            large = []
            g.LARGE = 2000
            first = g.save(d, lambda f, path: large.append((f["name"], os.path.relpath(path, d))))
            self.assertEqual(os.path.relpath(first, d), os.path.join("127.0.0.1", "course", "index.html"))
            with open(first, encoding="utf-8") as f:
                text = f.read()
            self.assertIn('<a href="week1.html">', text)
            self.assertIn('href="week2.html"', text)
            self.assertIn(f'<a href="{BASE}/other/">', text)            # not fetched, so it leads to the internet
            self.assertIn('srcset="img/a.png 1x, img/b.png 2x"', text)
            self.assertIn("url('img/bg.jpg')", text)
            self.assertIn('<meta charset="utf-8">', text) if "<head" in text else None
            with open(os.path.join(d, "127.0.0.1", "course", "week1.html"), encoding="utf-8") as f:
                text = f.read()
            self.assertIn('href="week2.html#part"', text)
            self.assertRegex(text, r'href="data/set%201%20[0-9a-f]{8}\.zip"')
            self.assertTrue(set(map(g.place, g.files)) >= {os.path.join("127.0.0.1", "course", "style.css"), os.path.join("127.0.0.1", "course", "img", "bg.jpg")})
            self.assertIn(("bg.jpg", os.path.join("127.0.0.1", "course", "img", "bg.jpg")), large)
            self.assertTrue(os.path.isfile(os.path.join(d, "127.0.0.1", "course", "deep.css")), "named in the style sheet only")

    def test_nothing_gets_out_of_the_folder(self):
        for url in ("http://a/../../x.exe", "http://a/%2e%2e/%2e%2e/x.exe", "http://a/c:/x", "http://a/..%5c..%5cx"):
            path = grab.Grab.place(url)
            self.assertFalse(os.path.isabs(path) or ".." in path.split(os.sep) or ":" in path, path)

    def test_projects(self):
        with tempfile.TemporaryDirectory() as d:
            p = grab.Projects(os.path.join(d, "grabs.json"))
            p.put({"name": "Course", "start": "https://me:word@example.com/", "levels": 2})
            again = grab.Projects(p.path).all
            self.assertEqual((again[0]["start"], again[0]["levels"]), ("https://example.com/", "2"))
            p.remove("Course")
            self.assertEqual(grab.Projects(p.path).all, [])


class ListTests(unittest.TestCase):
    def test_contents_of_a_zip_that_is_not_here(self):
        f = core.look_up(BASE + "/pack.zip")[1][0]
        self.assertTrue(peek.possible(f))
        Web.asked = []
        said = peek.contents(f)
        self.assertEqual(([(x["name"], x["size"]) for x in said["files"]], said["count"]), ([("课件/第一讲.pdf", 300000), ("notes.txt", 5000)], 2))
        self.assertLessEqual(len(Web.asked), 3)
        g = core.look_up(BASE + "/course/data/set%201.zip")[1][0]
        with self.assertRaises(core.UserError):
            peek.contents(g)

    def test_counters(self):
        many = links.expand("https://a.org/f[001-100].zip")
        self.assertEqual((len(many), many[0], many[-1]), (100, "https://a.org/f001.zip", "https://a.org/f100.zip"))
        self.assertEqual(links.expand("a[1-3][a-b]"), ["a1a", "a1b", "a2a", "a2b", "a3a", "a3b"])
        self.assertEqual(links.expand("a[10-0:5]"), ["a10", "a5", "a0"])
        self.assertEqual(len(links.expand("a[1-999999999][1-999999999]")), 501)
        for same in ("http://[::1]/a", "https://a.org/a[1].zip", "https://a.org/[a-Z]"):
            self.assertEqual(links.expand(same), [same])
        self.assertEqual(core.links_in("https://a.org/f[1-3].zip"), [f"https://a.org/f{n}.zip" for n in (1, 2, 3)])

    def test_lists_as_files(self):
        tasks = [{"link": "https://me:word@a.org/a.zip", "page": "https://a.org/"}, {"link": "", "page": ""}, {"link": "https://b.org/b?x=1", "page": ""}]
        with tempfile.TemporaryDirectory() as d:
            for name, page in (("list.ef2", "https://a.org/"), ("list.txt", "")):
                path = os.path.join(d, name)
                self.assertEqual(lists.write(tasks, path), 2)
                self.assertEqual(lists.read(path), [("https://a.org/a.zip", page), ("https://b.org/b?x=1", "")])
                with open(path, encoding="utf-8") as f:
                    self.assertNotIn("word", f.read())
            # as IDM writes it, with things that are none of our business
            with open(path, "wb") as f:
                f.write("<\r\nhttps://c.org/文件.rar\r\ncookie: sid=1\r\nreferer: https://c.org/p\r\nUser-Agent: Mozilla\r\n>\r\n<\r\nnonsense\r\n>\r\n".encode("utf-16"))
            self.assertEqual(lists.read(path), [("https://c.org/文件.rar", "https://c.org/p")])


if __name__ == "__main__":
    unittest.main()
