"""Checks downloads that go where LM Studio and huggingface_hub look for models, against a stand-in for the sites. All homes are made up.
Run: python tests/test_places.py"""
import contextlib
import hashlib
import http.server
import io
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

import test_core as T
from app import after, cli, core, manager, places, sites

A, B = "a" * 40, "b" * 40
BIG, BIG2 = random.Random(5).randbytes(1_300_000), random.Random(6).randbytes(700_000)
SHOWN = "https://huggingface.co/Org/Tiny-GGUF"


def oid(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Hub(http.server.BaseHTTPRequestHandler):
    """The answers of Hugging Face, and a bit of ModelScope."""
    protocol_version = "HTTP/1.1"
    repos, now, asked, slow = {}, {}, [], 0          # repos: name -> {commit: {path: bytes}}; now: name -> commit of main

    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", **h):
        self.send_response(code)
        for k, v in h.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        for i in range(0, len(body), 65536):
            self.wfile.write(body[i:i + 65536])
            time.sleep(Hub.slow if len(body) > 65536 else 0)

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        Hub.asked.append(path)
        large = lambda n: n.endswith((".gguf", ".safetensors", ".parquet"))
        if m := re.fullmatch(r"/cdn/([0-9a-f]{64})", path):
            data = next(d for r in Hub.repos.values() for files in r.values() for d in files.values() if sha(d) == m[1])
            r = re.match(r"bytes=(\d+)-(\d+)$", self.headers.get("Range") or "")
            lo, hi = (int(r[1]), min(int(r[2]), len(data) - 1)) if r else (0, len(data) - 1)
            return self.reply(206, data[lo:hi + 1], Content_Range=f"bytes {lo}-{hi}/{len(data)}")
        if m := re.fullmatch(r"/api/v1/models/([^/]+/[^/]+)/repo/files", path):
            files = Hub.repos[m[1]][A]
            return self.reply(200, json.dumps({"Data": {"Files": [{"Path": n, "Size": len(d), "Sha256": sha(d), "IsLFS": large(n), "Type": "blob"}
                                                                  for n, d in files.items()]}}).encode())
        if not (m := re.fullmatch(r"/api/(?:models|datasets)/([^/]+/[^/]+)/(tree|revision)/([^/]+)(?:/(.+))?", path)):
            m = re.fullmatch(r"/(?:models/|datasets/)?([^/]+/[^/]+)/(resolve)/([^/]+)/(.+)", path)
        repo = m and next((r for r in Hub.repos if r.lower() == m[1].lower()), None)
        if not repo:
            return self.reply(404)
        commit = Hub.now[repo] if m[3] in ("main", "master") else m[3]
        files = Hub.repos[repo].get(commit)
        if files is None:
            return self.reply(404)
        if m[2] == "revision":
            return self.reply(200, json.dumps({"id": repo, "sha": commit}).encode())
        if m[2] == "tree":
            return self.reply(200, json.dumps([{"type": "file", "path": n, "size": len(d), "oid": oid(d), **({"lfs": {"oid": sha(d), "size": len(d)}} if large(n) else {})}
                                               for n, d in files.items() if n.startswith(m[4] or "")]).encode())
        if m[4] not in files:
            return self.reply(404)
        if large(m[4]):
            return self.reply(302, Location=f"{BASE}/cdn/{sha(files[m[4]])}")
        self.reply(200, files[m[4]], Content_Type="text/plain")


server = T.Quiet(("127.0.0.1", 0), Hub)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"
_open = core.web_open


def stand_in(url, headers=None):
    return _open(re.sub(r"^https://(huggingface\.co|hf-mirror\.com)", BASE, url), headers)


def tree(folder):
    return sorted(os.path.relpath(os.path.join(at, n), folder).replace(os.sep, "/") for at, _, names in os.walk(folder) for n in names)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


try:
    with tempfile.TemporaryDirectory() as _d:
        os.symlink("a", os.path.join(_d, "b"))
    LINKS = True
except OSError:
    LINKS = False


class Places(unittest.TestCase):
    links = LINKS

    def setUp(self):
        Hub.repos = {"Org/Tiny-GGUF": {A: {"README.md": b"# tiny\n", "Tiny-Q4.gguf": BIG, "Q8/Tiny-Q8-00001-of-00002.gguf": BIG2,
                                           "Q8/Tiny-Q8-00002-of-00002.gguf": BIG2[:300_000], "mmproj-F16.gguf": BIG2[:400_000]}},
                     "Org/Net": {A: {"config.json": b"{}", "copy/config.json": b"{}", "model.safetensors": BIG, "sub/a b.txt": b"x"},
                                 B: {"config.json": b'{"new":1}', "copy/config.json": b"{}", "model.safetensors": BIG, "sub/a b.txt": b"x"}}}
        Hub.now, Hub.asked, Hub.slow = {n: A for n in Hub.repos}, [], 0
        core.helpers[:] = []
        core.find_phones, core.tell, core.together = lambda: ([], "phone_none"), lambda device, title: None, False
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.user, self.cache, self.models = (os.path.join(self.dir, n) for n in ("user", "hf", "Models of mine"))
        for d in (self.user, self.cache, self.models):
            os.mkdir(d)
        env = {"USERPROFILE": self.user, "HOME": self.user, "HF_HUB_CACHE": self.cache}
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(core, "web_open", stand_in), mock.patch.object(sites, "SCOPE_WEB", BASE),
                  mock.patch.object(core, "HOME", os.path.join(self.dir, "home"))):
            p.start()
            self.addCleanup(p.stop)
        for k in ("HF_HOME", "HUGGINGFACE_HUB_CACHE", "XDG_CACHE_HOME", "HF_TOKEN", "HF_HUB_DISABLE_SYMLINKS"):
            os.environ.pop(k, None)
        self.program = os.path.join(self.dir, "LM Studio.exe")
        write(self.program, b"")
        self.install()
        self.settings = {"folder": os.path.join(self.dir, "Downloads"), "sort": "on", "at_once": "3", "helpers": "off", "unpack": "on"}
        self.m = manager.Manager(self.settings)
        self.addCleanup(lambda: self.m.close())
        self.binned = []

    def install(self, **settings):
        home = os.path.join(self.user, ".lmstudio")
        write(os.path.join(home, ".internal", "app-install-location.json"), json.dumps({"path": self.program}).encode())
        write(os.path.join(home, "settings.json"), json.dumps({"downloadsFolder": self.models, **settings}).encode())

    def add(self, link, names=None, place="hf", **k):
        _, files = self.m.look_up(link)
        picks = [i for i, f in enumerate(files) if f.path.replace(os.sep, "/") in names] if names else None
        return self.m.add(link, picks, place=place, **k)

    def until(self, t, *status):
        end = time.time() + 40
        while time.time() < end:
            if t["status"] in status:
                return t
            time.sleep(0.03)
        self.fail(f"{t['status']} {t['error']}")

    def get(self, *a, **k):
        t = self.until(self.add(*a, **k), "finished", "error")
        self.assertIsNone(t["error"])
        return t

    def bin(self, paths):
        for p in paths:
            self.assertFalse(os.path.islink(p))
            self.binned.append(p)
            os.remove(p)
        return True

    def trash(self, t):
        kept = [p for o in self.m.tasks if o is not t and o["status"] == "finished" for p in o["paths"]]
        self.assertTrue(places.delete(t["place"], [p for p in t["paths"] if os.path.exists(p)], kept, self.bin))
        self.m.remove(t["id"])

    def repo(self, name="models--Org--Net"):
        return os.path.join(self.cache, name)

    def loads(self, name, revision="main", repo="models--Org--Net"):
        """What the library does without a network."""
        ref = os.path.join(self.repo(repo), "refs", revision)
        commit = read(ref).decode() if os.path.isfile(ref) else revision
        return read(os.path.join(self.repo(repo), "snapshots", commit, name))

    # ---- LM Studio

    def test_where_lm_studio_is(self):
        self.assertEqual(places.lmstudio(), self.models)
        self.install(downloadsFolder="")
        self.assertEqual(places.lmstudio(), os.path.join(self.user, ".lmstudio", "models"))
        self.install(downloadsFolder=os.path.join(self.dir, "disk that is not there"))
        self.assertEqual(places.lmstudio(), "")
        self.install()
        os.remove(self.program)                     # uninstalled, but its folder is still there
        self.assertEqual(places.lmstudio(), "")
        shutil.move(os.path.join(self.user, ".lmstudio"), os.path.join(self.dir, "moved"))
        self.assertEqual(places.lmstudio(), "")
        write(self.program, b"")
        write(os.path.join(self.user, ".lmstudio-home-pointer"), os.path.join(self.dir, "moved").encode())
        self.assertEqual(places.lmstudio(), self.models)
        for broken in (b"", b"[1]", b"\xff\xfe"):
            write(os.path.join(self.dir, "moved", "settings.json"), broken)
            self.assertEqual(places.lmstudio(), os.path.join(self.dir, "moved", "models"))

    def test_what_is_offered(self):
        def ask(link, *names):
            files = core.look_up(link)[1]
            picks = [i for i, f in enumerate(files) if f.path.replace(os.sep, "/") in names] if names else None
            return [p["id"] for p in places.offers(link, files, picks)]
        self.assertEqual(ask(SHOWN), ["lmstudio", "hf"])
        self.assertEqual(ask(SHOWN, "README.md"), ["hf"])
        self.assertEqual(ask(SHOWN + "/resolve/main/Tiny-Q4.gguf"), ["lmstudio", "hf"])
        self.assertEqual(ask("https://hf-mirror.com/Org/Net"), ["hf"])
        self.assertEqual(ask("https://modelscope.cn/models/Org/Tiny-GGUF"), ["lmstudio"])
        self.assertEqual(ask("https://huggingface.co/datasets/Org/Net"), ["hf"])
        self.assertEqual(places.offers(T.BASE + "/file.bin", [core.RemoteFile("", "a.gguf", 1)]), [])
        for repo, names, mac, fits in (("mlx-community/X-4bit", ["config.json", "model.safetensors"], True, True), ("a/X-MLX-8bit", ["config.json", "m.safetensors"], True, True),
                                       ("mlx-community/X", ["config.json", "model.safetensors"], False, False), ("a/X", ["config.json", "model.safetensors"], True, False),
                                       ("mlx-community/X", ["model.safetensors"], True, False), ("a/X", ["x.gguf", "model.safetensors"], True, False)):
            self.assertEqual(places._for_lmstudio(repo, names, mac), fits, (repo, names, mac))
        os.environ.pop("HF_HUB_CACHE")              # nobody here uses the library
        self.assertEqual(ask(SHOWN), ["lmstudio"])
        self.assertEqual(places.hf_cache(), os.path.join(self.user, ".cache", "huggingface", "hub"))
        with mock.patch.dict(os.environ, {"HF_HOME": os.path.join(self.dir, "x")}):
            self.assertEqual(places.hf_cache(), os.path.join(self.dir, "x", "hub"))

    def test_lm_studio_finds_the_model(self):
        Hub.slow = 0.03
        t = self.add(SHOWN, ("Q8/Tiny-Q8-00001-of-00002.gguf", "Q8/Tiny-Q8-00002-of-00002.gguf", "mmproj-F16.gguf"), "lmstudio")
        seen = set()
        while t["status"] in ("waiting", "running"):
            now = [n for n in tree(self.models) if n.endswith(".gguf")]
            seen.update(now)
            if "Org/Tiny-GGUF/Tiny-Q8-00001-of-00002.gguf" in now:          # the first part comes last
                self.assertEqual(len(now), 3)
            time.sleep(0.002)
        self.until(t, "finished")
        self.assertEqual(tree(self.models), ["Org/Tiny-GGUF/Tiny-Q8-00001-of-00002.gguf", "Org/Tiny-GGUF/Tiny-Q8-00002-of-00002.gguf", "Org/Tiny-GGUF/mmproj-F16.gguf"])
        self.assertEqual((t["folder"], t["title"], t["category"]), (os.path.join(self.models, "Org", "Tiny-GGUF"), "Org/Tiny-GGUF", "models"))
        self.assertEqual(sorted(t["paths"]), [os.path.join(self.models, *n.split("/")) for n in tree(self.models)])
        self.assertEqual(self.m.listed(SHOWN), "finished")

    def test_a_file_of_two_downloads_stays_until_both_are_deleted(self):
        one = self.get(SHOWN, ("Tiny-Q4.gguf", "mmproj-F16.gguf"), "lmstudio")
        Hub.asked = []
        two = self.get("https://modelscope.cn/models/Org/Tiny-GGUF", ("mmproj-F16.gguf", "Q8/Tiny-Q8-00002-of-00002.gguf"), "lmstudio")
        self.assertFalse([p for p in Hub.asked if p.endswith("mmproj-F16.gguf")])
        self.trash(two)
        self.assertEqual(tree(self.models), ["Org/Tiny-GGUF/Tiny-Q4.gguf", "Org/Tiny-GGUF/mmproj-F16.gguf"])
        self.trash(one)
        self.assertEqual(os.listdir(self.models), [])

    def test_a_different_file_is_not_replaced_unless_wanted(self):
        mine = os.path.join(self.models, "Org", "Tiny-GGUF", "Tiny-Q4.gguf")
        write(mine, b"my own")
        link = SHOWN + "/resolve/main/Tiny-Q4.gguf"
        t = self.until(self.add(link, place="lmstudio"), "error")
        self.assertEqual((t["error"]["key"], read(mine)), ("existing_differs", b"my own"))
        self.m.remove(t["id"])
        t = self.get(link, place="lmstudio", replace=True)
        self.assertEqual((read(mine) == BIG, t["paths"]), (True, [mine]))
        Hub.asked = []
        self.get(link, place="lmstudio", replace=True)
        self.assertFalse([p for p in Hub.asked if p.startswith("/cdn")])

    def test_rename_and_move(self):
        t = self.get(SHOWN + "/resolve/main/Tiny-Q4.gguf", place="lmstudio")
        self.m.place(t["id"], None, "Mine.gguf")
        self.assertEqual((tree(self.models), t["place"]["into"]), (["Org/Tiny-GGUF/Mine.gguf"], ["Mine.gguf"]))
        self.m.place(t["id"], os.path.join(self.dir, "else"))
        self.assertEqual((os.listdir(self.models), t["place"], tree(os.path.join(self.dir, "else"))), ([], None, ["Mine.gguf"]))
        t = self.get("https://huggingface.co/Org/Net")
        for a in ((None, "x"), (self.dir, None)):
            with self.assertRaises(core.UserError) as e:
                self.m.place(t["id"], *a)
            self.assertEqual(e.exception.key, "place_fixed")
        Hub.slow = 0.1
        t = self.add(SHOWN, ("Q8/Tiny-Q8-00001-of-00002.gguf", "Tiny-Q4.gguf"), "lmstudio")
        with self.assertRaises(core.UserError) as e:
            self.m.place(t["id"], self.dir)
        self.assertEqual(e.exception.key, "not_movable")

    def test_pieces_survive_a_restart_and_go_with_the_download(self):
        for place, folder in (("lmstudio", self.models), ("hf", self.cache)):
            Hub.slow = 0.15
            t = self.add(SHOWN, ("Tiny-Q4.gguf", "README.md"), place)
            while t["done"] < 200_000:
                time.sleep(0.02)
            self.m.close()
            self.assertTrue(tree(folder))
            self.assertFalse([n for n in tree(folder) if not re.search(r"/\.pindown/\w+/(\d+\.part(\.json)?|place\.json)$", n)], tree(folder))
            Hub.slow, Hub.asked = 0, []
            Hub.now["Org/Tiny-GGUF"] = B            # the repository moves on meanwhile
            Hub.repos["Org/Tiny-GGUF"][B] = {**Hub.repos["Org/Tiny-GGUF"][A], "README.md": b"new"} if place == "hf" else Hub.repos["Org/Tiny-GGUF"][A]
            self.m = manager.Manager(self.settings)
            t = self.m.tasks[0]
            self.until(t, "finished")
            self.assertEqual(sorted(map(read, t["paths"])), sorted([BIG, b"# tiny\n"]))
            self.assertFalse([n for n in tree(folder) if ".pindown" in n])
            Hub.now["Org/Tiny-GGUF"], Hub.slow = A, 0.15
            t = self.add("https://huggingface.co/Org/Tiny-GGUF/tree/main/Q8", None, place)
            while not t["done"]:
                time.sleep(0.02)
            before = [n for n in tree(folder) if ".pindown" not in n]
            self.m.remove(t["id"])
            end = time.time() + 15
            while tree(folder) != before and time.time() < end:
                time.sleep(0.05)
            self.assertEqual(tree(folder), before)
            Hub.slow = 0

    # ---- the cache of Hugging Face

    def test_the_layout_of_the_library(self):
        t = self.get("https://hf-mirror.com/org/net")           # the library knows it by the name as the site writes it
        self.assertEqual(t["folder"], os.path.join(self.repo(), "snapshots", A))
        for name, data in Hub.repos["Org/Net"][A].items():
            self.assertEqual(self.loads(name), data)
        self.assertEqual(read(os.path.join(self.repo(), "refs", "main")), A.encode())
        blobs = os.path.join(self.repo(), "blobs")
        if self.links:
            self.assertEqual(sorted(os.listdir(blobs)), sorted([sha(BIG), oid(b"{}"), oid(b"x")]))
            self.assertEqual(os.readlink(os.path.join(t["folder"], "sub", "a b.txt")), os.path.join("..", "..", "..", "blobs", oid(b"x")))
        else:
            self.assertFalse(os.path.exists(blobs))
        self.assertEqual(sorted(os.listdir(self.repo())), ["blobs", "refs", "snapshots"][not self.links:])
        self.get("https://huggingface.co/datasets/Org/Net/resolve/main/sub/a%20b.txt")
        self.assertEqual(self.loads("sub/a b.txt", repo="datasets--Org--Net"), b"x")

    def test_what_is_there_is_not_fetched_again_and_stays(self):
        write(os.path.join(self.repo(), "blobs", sha(BIG)), BIG)
        write(os.path.join(self.repo(), "snapshots", A, "config.json"), b"{}")
        write(os.path.join(self.repo(), "snapshots", A, "other.bin"), b"other")
        t = self.get("https://huggingface.co/Org/Net")
        self.assertFalse([p for p in Hub.asked if p.startswith("/cdn") or p.endswith("config.json")])
        self.assertEqual((self.loads("model.safetensors"), self.loads("copy/config.json"), self.loads("other.bin")), (BIG, b"{}", b"other"))
        self.assertEqual(read(os.path.join(self.repo(), "blobs", sha(BIG))), BIG)
        self.trash(t)
        self.assertEqual(tree(os.path.join(self.repo(), "snapshots")), [A + "/other.bin"])

    def test_a_damaged_cache_is_left_alone(self):
        for at in (("blobs", sha(BIG)), ("snapshots", A, "model.safetensors")):
            path = os.path.join(self.repo(), *at)
            for wrong in (b"short", bytes(len(BIG))):
                write(path, wrong)
                t = self.until(self.add("https://huggingface.co/Org/Net"), "error")
                self.assertEqual((t["error"]["key"], read(path) == wrong, os.path.exists(os.path.join(self.repo(), "refs"))), ("existing_differs", True, False))
                self.m.remove(t["id"])
            os.remove(path)

    def test_deleting_keeps_what_another_revision_needs(self):
        old = self.get("https://huggingface.co/Org/Net")
        Hub.now["Org/Net"] = B
        Hub.asked = []
        new = self.get("https://huggingface.co/Org/Net")
        if self.links:
            self.assertFalse([p for p in Hub.asked if p.startswith("/cdn")])
        self.assertEqual((self.loads("config.json"), self.loads("config.json", A)), (b'{"new":1}', b"{}"))
        self.trash(new)
        self.assertEqual(self.loads("model.safetensors", A), BIG)
        self.assertEqual(self.loads("copy/config.json", A), b"{}")
        self.assertFalse(os.path.exists(os.path.join(self.repo(), "refs", "main")))
        self.trash(old)
        self.assertEqual(os.listdir(self.cache), [])

    def test_a_newer_revision_of_somebody_else_stays_the_newest(self):
        Hub.slow = 0.1
        t = self.add("https://huggingface.co/Org/Net")
        while not t["done"]:
            time.sleep(0.02)
        write(os.path.join(self.repo(), "refs", "main"), B.encode())
        Hub.slow = 0
        self.until(t, "finished")
        self.assertEqual((read(os.path.join(self.repo(), "refs", "main")), self.loads("model.safetensors", A)), (B.encode(), BIG))

    def test_other_revisions(self):
        Hub.repos["Org/Net"]["refs/pr/1"] = Hub.repos["Org/Net"][A]
        place = {"kind": "hf", "base": self.repo(), "rev": "refs/pr/1", "commit": A}
        self.assertEqual(places._ref(place), os.path.join(self.repo(), "refs", "refs", "pr", "1"))
        for rev in ("../x", "a//b", A):
            self.assertEqual(places._ref({**place, "rev": rev}), "")
        self.get("https://huggingface.co/Org/Net/tree/" + A)
        self.assertEqual((self.loads("config.json", A), os.path.exists(os.path.join(self.repo(), "refs"))), (b"{}", False))

    def test_a_synchronisation_brings_the_newer_commit(self):
        q = self.m.queues.put("", {"name": "q", "sync": "on"})
        q = q if isinstance(q, str) else self.m.queues.all[-1]["id"]
        t = self.get("https://huggingface.co/Org/Net")
        self.m.enqueue(t["id"], q)
        for commit, config in ((A, b"{}"), (B, b'{"new":1}')):
            Hub.now["Org/Net"] = commit
            self.m.queue_start(q)
            time.sleep(0.2)
            self.until(t, "finished", "error")
            self.assertEqual((t["error"], self.loads("config.json"), t["folder"]), (None, config, os.path.join(self.repo(), "snapshots", commit)))
            self.assertTrue(all(p.startswith(t["folder"]) and os.path.isfile(p) for p in t["paths"]))

    def test_the_same_download_twice(self):
        Hub.slow = 0.1
        a = self.add(SHOWN, ("Tiny-Q4.gguf",))
        self.assertIs(a, self.add("https://hf-mirror.com/Org/Tiny-GGUF", ("Tiny-Q4.gguf",)))
        b = self.add(SHOWN, ("Tiny-Q4.gguf",), "lmstudio")
        c = self.add(SHOWN, ("Tiny-Q4.gguf",), None)
        self.assertEqual(len({a["id"], b["id"], c["id"]}), 3)
        Hub.slow = 0
        for t in (a, b, c):
            self.until(t, "finished")
            self.assertEqual(read(t["paths"][0]), BIG)

    # ---- the console

    def run_cli(self, *words):
        out, err = io.StringIO(), io.StringIO()
        for s in (out, err):
            s.reconfigure = lambda **k: None
        with mock.patch.object(sys, "argv", ["pindown", *words]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main()
        return code, out.getvalue(), err.getvalue()

    def test_the_console(self):
        code, out, _ = self.run_cli("huggingface.co/Org/Tiny-GGUF", "-i", "*Q4*", "--to", "lmstudio", "--no-phone")
        self.assertEqual((code, tree(self.models)), (0, ["Org/Tiny-GGUF/Tiny-Q4.gguf"]))
        self.assertIn(os.path.join(self.models, "Org", "Tiny-GGUF", "Tiny-Q4.gguf"), out)
        code, out, _ = self.run_cli("https://huggingface.co/Org/Net", "--to", "hf", "--no-phone")
        self.assertEqual((code, self.loads("copy/config.json")), (0, b"{}"))
        self.assertIn("Checksums verified.", out)
        self.assertEqual(self.run_cli("https://huggingface.co/Org/Net", "--to", "lmstudio", "--no-phone")[0], 1)
        self.assertIn("cache", self.run_cli("https://modelscope.cn/models/Org/Net", "--to", "hf", "--no-phone")[2])

    def test_the_console_goes_on_with_an_earlier_commit(self):
        _, files = core.look_up("https://huggingface.co/Org/Net")
        place, _ = places.plan("hf", "https://huggingface.co/Org/Net", files, lambda x: core.look_up(x)[1])
        write(os.path.join(places._stage(place), "place.json"), json.dumps(place).encode())
        Hub.now["Org/Net"] = B
        self.assertEqual(self.run_cli("https://huggingface.co/Org/Net", "--to", "hf", "--no-phone")[0], 0)
        self.assertEqual((self.loads("config.json", A), tree(self.repo())[-1].startswith("snapshots/" + A)), (b"{}", True))


class Linked:
    """Links for a computer that does not allow them: a second name of the same file, and a note of what it points to."""

    def __init__(self):
        self.to, self.remove, self.islink = {}, os.remove, os.path.islink

    @staticmethod
    def key(path):
        return core.same_name(os.path.abspath(str(path).removeprefix("\\\\?\\")))

    def symlink(self, target, path):
        whole = os.path.join(os.path.dirname(path), target)
        if os.path.exists(whole):               # else it is only tried whether links work
            os.link(whole, path)
            self.to[self.key(path)] = target

    def patches(self):
        def remove(path):
            self.remove(path)
            self.to.pop(self.key(path), None)
        return (mock.patch.object(os, "symlink", self.symlink), mock.patch.object(os, "readlink", lambda p: self.to[self.key(p)]),
                mock.patch.object(os, "remove", remove), mock.patch.object(os.path, "islink", lambda p: self.key(p) in self.to or self.islink(p)))


@unittest.skipIf(LINKS, "real links are tested")
class PlacesWithLinks(Places):
    """The cache as it is on a Mac, and on Windows in developer mode."""
    links = True

    def setUp(self):
        super().setUp()
        for p in Linked().patches():
            p.start()
            self.addCleanup(p.stop)


for _name in dir(Places):                       # what has nothing to do with links is not done twice
    if _name.startswith("test_") and _name not in ("test_the_layout_of_the_library", "test_what_is_there_is_not_fetched_again_and_stays", "test_a_synchronisation_brings_the_newer_commit",
                                                   "test_deleting_keeps_what_another_revision_needs", "test_a_damaged_cache_is_left_alone"):
        setattr(PlacesWithLinks, _name, None)


if __name__ == "__main__":
    unittest.main()
