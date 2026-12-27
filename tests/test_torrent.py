"""Checks BitTorrent downloads against sharers in this process. Nothing leaves this computer.  Run: python tests/test_torrent.py"""
import base64
import http.server
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse
from unittest import mock

import test_core as T
from app import core, manager, net, peers, roads, torrent

try:
    import libtorrent as lt
except ImportError:
    lt = None

LOCAL = {"listen_interfaces": "127.0.0.1:0", "enable_dht": False, "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False,
         "allow_multiple_connections_per_ip": True, "min_reconnect_time": 1, "stop_tracker_timeout": 1}
torrent.SETTINGS = LOCAL
FILES = {"one.bin": 3_000_001, "sub/two.bin": 2_500_000, "sub/three.txt": 70_000, "empty.txt": 0}
MB = 1024 * 1024


class Web(http.server.BaseHTTPRequestHandler):
    """A site with .torrent files that is the tracker as well."""
    pages, peers, at = {}, [], {}       # at: port -> address, for those who are not at 127.0.0.1
    folder, asked = "", []              # files that a web server has as well, and who asked for them

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        kind, body = Web.pages.get(path, ("", None))
        if path == "/announce":
            kind, body = "text/plain", lt.bencode({b"interval": 1800, b"peers": [
                {b"ip": Web.at.get(p, "127.0.0.1").encode(), b"port": p, b"peer id": b"x" * 20} for p in Web.peers]})
        part = core.re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range") or "")
        if path.startswith("/mirror/") and part:
            Web.asked.append(self.headers["User-Agent"])
            with open(os.path.join(Web.folder, urllib.parse.unquote(path[8:])), "rb") as f:
                whole = f.read()
            lo, hi = int(part[1]), int(part[2])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(whole)}")
            self.send_header("Content-Length", str(hi - lo + 1))
            self.end_headers()
            for i in range(lo, hi + 1, 65536):
                self.wfile.write(whole[i:min(i + 65536, hi + 1)])
                time.sleep(0.05)
            return
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")


class Friend:
    """Another device that can open connections, as the program sees it."""
    names = ("friend",)

    def __init__(self, road=True, **about):
        self.about, self.there, self.wanted, self.told, self.socks, self.called = about, True, 0, [], [], []
        if road:
            self.road = lambda device: self.open_road

    def want(self):
        self.wanted += 1

    def look(self):
        return (["test:friend"], "phone_ready") if self.there else ([], "peer_away")

    def info(self, device):
        return {"name": "Friend", "kind": "windows", "phone_id": "friend", **self.about}

    def fits(self, device, link, remote):
        return True

    def begin(self, device, title):
        self.told.append(title)

    def open_road(self, host, port):
        if not self.there:
            raise OSError("gone")
        self.called.append((host, port))
        self.socks.append(s := socket.create_connection((host, port), 5, None if sys.platform == "darwin" else ("127.0.1.1", 0)))
        return s

    def open(self, device, url, lo, hi, headers=None):
        return subprocess.Popen(T._real_range("pc", url, lo, hi, {"User-Agent": "Friend"}), stdout=subprocess.PIPE, creationflags=core.NO_WINDOW)

    def leave(self):
        self.there = False
        for s in self.socks:
            roads._hang_up(s)


web = T.Quiet(("127.0.0.1", 0), Web)
threading.Thread(target=web.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{web.server_port}"


def job_ours():
    return {a for s in torrent._sessions for u in s.users.values() for a in u.ours}


@unittest.skipUnless(lt, "libtorrent is not installed")
class TorrentTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        core.HOME = os.path.join(self.dir, "home")
        core.helpers[:], core.together = [], False
        core.find_phones = lambda: ([], "phone_none")
        self.sharers, self.jobs, self.m = [], [], None
        Web.pages, Web.peers, Web.at, Web.asked = {}, [], {}, []
        Web.folder, roads.LOCAL_OK = os.path.join(self.dir, "source"), True

    def tearDown(self):
        for j in self.jobs:
            j.stop()
            j.thread.join(15)
        if self.m:
            self.m.close()
        torrent.close()
        self.sharers.clear()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---- the other side

    def make(self, name="Some_Thing", files=FILES, seed=1, tracker=True, **k):
        """Write files and make a torrent of them. Returns its bytes."""
        source = os.path.join(self.dir, "source")
        for n, size in files.items():
            path = os.path.join(source, name, n) if n else os.path.join(source, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(random.Random(f"{seed}{n}").randbytes(size))
        new = lt.create_torrent(lt.list_files(os.path.join(source, name)), k.get("piece", 64 * 1024), k.get("flags", 0))
        lt.set_piece_hashes(new, source)
        if tracker:
            new.add_tracker(BASE + "/announce")
        if "mirror" in k:
            new.add_url_seed(BASE + "/mirror/" + k["mirror"])
        return lt.bencode(new.generate())

    def share(self, data, speed=0, only=None, at="127.0.0.1"):
        """Somebody who has it, or `only` this file of it."""
        session = lt.session(lt.session_params({**LOCAL, **({} if at == "127.0.0.1" else {
            "listen_interfaces": at + ":0", "outgoing_interfaces": at, "allow_multiple_connections_per_ip": False})}))
        params = lt.load_torrent_buffer(data)
        params.save_path, params.trackers = os.path.join(self.dir, "source"), []
        params.flags &= ~lt.torrent_flags.auto_managed & ~lt.torrent_flags.paused
        if only:
            files = params.ti.layout()
            for i in range(files.num_files()):
                if files.file_path(i).endswith(only):
                    path = os.path.join(self.dir, "part", files.file_path(i))
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    shutil.copy(os.path.join(params.save_path, files.file_path(i)), path)
            params.file_priorities = [4 * files.file_path(i).endswith(only) for i in range(files.num_files())]
            params.save_path = os.path.join(self.dir, "part")
        handle = session.add_torrent(params)
        if speed:
            handle.set_upload_limit(speed)
        end = time.time() + 20
        while not handle.status().is_finished and time.time() < end:
            time.sleep(0.02)
        self.sharers.append((session, handle))
        Web.peers.append(session.listen_port())
        Web.at[session.listen_port()] = at
        return session, handle

    def magnet(self, data, peer=True):
        link = lt.make_magnet_uri(lt.torrent_info(lt.bdecode(data)))
        link = link.split("&tr=")[0]
        return link + (f"&x.pe=127.0.0.1:{Web.peers[-1]}" if peer else "")

    @staticmethod
    def wrap(link):
        return "thunder://" + base64.b64encode(f"AA{link}ZZ".encode("gbk")).decode()

    def put(self, data, path="/some.torrent", kind="application/x-bittorrent"):
        Web.pages[path] = kind, data
        return BASE + path

    # ---- this side

    def begin(self, link, picks=None, **k):
        sub, files = core.look_up(link)
        files = [f for f in files if picks is None or f.path.replace(os.sep, "/") in picks]
        job = torrent.TorrentDownload(files, os.path.join(self.dir, "got", sub), **k)
        self.jobs.append(job)
        job.start()
        return job

    def wait(self, what, seconds=40, why="it did not happen"):
        end = time.time() + seconds
        while not what():
            if time.time() > end:
                self.fail(why)
            time.sleep(0.03)

    def end(self, job, stage="finished"):
        job.thread.join(60)
        self.assertEqual((job.stage, job.error and (job.error.key, job.error.values)),
                         (stage, job.error and (job.error.key, job.error.values)))
        if stage == "finished":
            self.assertIsNone(job.error)
        return job

    def same(self, path, name, folder="Some_Thing"):
        with open(path, "rb") as a, open(os.path.join(self.dir, "source", folder, name) if name else
                                         os.path.join(self.dir, "source", folder), "rb") as b:
            self.assertTrue(a.read() == b.read(), f"{path} is not what was shared")

    def got(self):
        root = os.path.join(self.dir, "got")
        return sorted(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/") for d, _, fs in os.walk(root) for f in fs)

    def manage(self):
        self.settings = {"folder": os.path.join(self.dir, "got"), "sort": "off", "at_once": "3"}
        self.m = manager.Manager(self.settings)
        return self.m

    def until(self, id, *status, seconds=60):
        self.wait(lambda: self.m._task(id)["status"] in status, seconds, f"{status} did not come")
        return self.m._task(id)

    # ---- looking up

    def test_what_is_a_torrent(self):
        for link in ("magnet:?xt=urn:btih:" + "a" * 40, "MAGNET:?xt=x", "https://x.com/a.torrent", "https://x.com/a.TORRENT?k=1",
                     "file:///c:/a%20b.torrent", os.path.join(self.dir, "a.torrent"), f'"{os.path.join(self.dir, "a.torrent")}"'):
            self.assertTrue(torrent.is_torrent(link), link)
        for link in ("https://x.com/a.torrent.zip", "https://x.com/torrent", "a.torrent", "", "https://[x/a.torrent"):
            self.assertFalse(torrent.is_torrent(link), link)
        self.assertTrue(torrent.is_torrent("https://x.com/get?id=1", "application/x-bittorrent"))
        magnet = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=x"
        self.assertEqual(core.find_link(f"take this: {magnet} ok"), magnet)
        self.assertEqual(core.find_link("https://x.com/a.torrent"), "https://x.com/a.torrent")

    def test_every_way_to_look_one_up(self):
        data = self.make()
        self.share(data)
        path = os.path.join(self.dir, "a b.torrent")
        with open(path, "wb") as f:
            f.write(data)
        expected = {n: s for n, s in FILES.items()}
        links = [self.put(data), self.put(data, "/get"), path, f'"{path}"', "file:" + urllib.request.pathname2url(path, add_scheme=False)
                 if sys.version_info >= (3, 14) else "file:" + urllib.request.pathname2url(path), self.magnet(data),
                 self.wrap(self.magnet(data)), self.wrap(self.put(data))]
        for link in links:
            sub, files = core.look_up(link)
            self.assertEqual((sub, {f.path.replace(os.sep, "/"): f.size for f in files}), ("Some_Thing", expected), link)
            self.assertEqual(manager.category_of(files, sub), "other")
            shutil.rmtree(os.path.join(core.HOME, "torrents"))
        self.assertFalse(os.path.exists(os.path.join(core.HOME, "Some_Thing")), "looking must not download")

    def test_a_deleted_file_of_a_finished_torrent_comes_again(self):
        data = self.make()
        self.share(data)
        m = self.manage()
        link = self.put(data)
        m.look_up(link)
        id = m.add(link)["id"]
        t = self.until(id, "finished")
        paths, size = list(t["paths"]), t["size"]
        os.remove(paths[1])
        self.assertEqual(m.fetch_again(id), id)
        t = self.until(id, "finished")
        self.assertEqual((t["paths"], t["size"], len(m.tasks)), (paths, size, 1))
        for name, path in zip(t["names"], paths):
            self.same(path, name)
        self.assertEqual(len(self.got()), len(paths), "no second copy and nothing left over")

    def test_one_file_needs_no_folder(self):
        sub, files = core.look_up(self.put(self.make("film.mkv", {"": 100_000})))
        self.assertEqual((sub, [f.path for f in files]), ("", ["film.mkv"]))
        sub, files = core.look_up(self.put(self.make("Folder", {"in/film.mkv": 100_000})))
        self.assertEqual((sub, [f.path for f in files]), ("", ["film.mkv"]))

    def test_names_from_strangers_do_no_harm(self):
        info = {b"name": b"../..\\evil", b"piece length": 16384, b"pieces": b"x" * 20, b"files": [
            {b"length": 5, b"path": [b"..", b"..", b"a.txt"]}, {b"length": 5, b"path": [b"A.TXT"]}, {b"length": 5, b"path": [b"con.txt"]},
            {b"length": 5, b"path": [b"n" * 300 + b".mkv"]}, {b"length": 5, b"path": [b"d:x", b"/etc", b"b?.txt "]}]}
        sub, files = core.look_up(self.put(lt.bencode({b"info": info})))
        self.assertEqual(len({core.same_name(f.path) for f in files}), 5)
        for f in files:
            root = os.path.join(self.dir, "x")
            self.assertEqual(os.path.commonpath([root, os.path.abspath(os.path.join(root, sub, f.path))]), root)
            self.assertFalse(set(':?*"') & set(f.path))
        self.assertTrue(files[3].path.endswith(".mkv") and len(files[3].path) < 150)

    def test_bad_ones(self):
        def key(link, **k):
            with self.assertRaises(core.UserError, msg=link) as c:
                torrent.look_up(link, **k)
            return c.exception.key
        self.assertEqual(key("magnet:?xt=urn:btih:abc"), "bad_link")
        self.assertEqual(key(self.put(b"d4:info3:abce")), "torrent_bad")
        self.assertEqual(key(self.put(b"")), "torrent_bad")
        self.assertEqual(key(self.put(b" <!DOCTYPE html><p>Sign in")), "web_page")
        self.assertEqual(key(BASE + "/gone.torrent"), "not_found")
        self.assertEqual(key(os.path.join(self.dir, "gone.torrent")), "file_gone")
        self.assertEqual(key("magnet:?xt=urn:btih:" + "a" * 40, patience=1), "torrent_nobody")
        with mock.patch.dict(torrent.SETTINGS, enable_dht=True, dht_bootstrap_nodes=""):
            torrent.close()
            self.assertEqual(key("magnet:?xt=urn:btih:" + "b" * 40, patience=1), "no_connection")

    def test_search_can_be_ended(self):
        link, began = "magnet:?xt=urn:btih:" + "a" * 40, time.time()
        threading.Timer(0.5, torrent.cancel, (link,)).start()
        with self.assertRaises(core.UserError):
            torrent.look_up(link)
        self.assertLess(time.time() - began, 5)

    def test_without_libtorrent(self):
        link = self.put(b"d4:info3:abce")
        with mock.patch.object(torrent, "_lt", None), mock.patch.dict(sys.modules, libtorrent=None):
            self.assertFalse(torrent.available())
            for l in (link, "magnet:?xt=urn:btih:" + "a" * 40):
                with self.assertRaises(core.UserError) as c:
                    core.look_up(l)
                self.assertEqual(c.exception.key, "torrent")
        self.assertTrue(torrent.available())

    def test_every_message_exists(self):
        with open(os.path.join(T.ROOT, "app", "strings.json"), encoding="utf-8") as f:
            texts = json.load(f)
        with open(torrent.__file__, encoding="utf-8") as f:
            code = f.read()
        used = set(core.re.findall(r'"(torrent\w*|no_connection|file_\w+|disk_\w+|web_page|bad_link|changed)"', code)) - {"torrents"}
        self.assertLessEqual({"torrent", "torrent_bad", "torrent_nobody", "torrent_alone"}, used)
        for language in texts.values():
            self.assertLessEqual(used, language.keys())

    # ---- downloading

    def test_everything(self):
        for flags in (0, lt.create_torrent.v1_only, lt.create_torrent.v2_only):
            with self.subTest(flags):
                data = self.make(seed=flags, flags=flags)
                self.share(data)
                job = self.end(self.begin(self.put(data)))
                self.assertEqual(self.got(), sorted("Some_Thing/" + n for n in FILES))
                for e in job.entries:
                    self.same(e.target, os.path.relpath(e.target, os.path.join(self.dir, "got", "Some_Thing")))
                s = job.snapshot()
                self.assertEqual((s["done"], s["total"], s["by"]), (sum(FILES.values()),) * 2 + ({"pc": sum(FILES.values())},))
                self.assertEqual(job.checked, len(FILES))
                self.wait(lambda: not os.listdir(os.path.join(core.HOME, "torrents")), 5, "what was remembered of it is left")
                shutil.rmtree(os.path.join(self.dir, "got"))
                Web.peers.clear()

    def test_only_what_was_chosen(self):
        data = self.make(piece=1024 * 1024)             # the files share pieces
        self.share(data)
        job = self.end(self.begin(self.magnet(data), ["sub/two.bin"]))
        self.assertEqual(self.got(), ["Some_Thing/sub/two.bin"])
        self.same(job.entries[0].target, "sub/two.bin")
        self.assertEqual(job.snapshot()["done"], FILES["sub/two.bin"])

    def test_existing_files_stay(self):
        data = self.make("film.mkv", {"": 200_000})
        self.share(data)
        os.makedirs(os.path.join(self.dir, "got"))
        with open(os.path.join(self.dir, "got", "film.mkv"), "w") as f:
            f.write("mine")
        job = self.end(self.begin(self.put(data)))
        self.assertEqual(self.got(), ["film (1).mkv", "film.mkv"])
        self.same(job.entries[0].target, "", "film.mkv")

    def test_long_paths(self):
        name = "/".join(["folder " + "x" * 80] * 3) + "/" + "y" * 90 + ".bin"
        data = self.make("Long", {"a.bin": 100_000, "b/" + "z" * 20: 10}, flags=lt.create_torrent.v1_only)
        self.share(data)
        sub, files = core.look_up(self.put(data))
        files = torrent.renamed(files, [name.replace("/", os.sep), "b"])
        job = torrent.TorrentDownload(files, os.path.join(self.dir, "got", sub))
        self.jobs.append(job)
        job.start()
        self.end(job)
        self.same(torrent._long(job.entries[0].target), "a.bin", "Long")
        shutil.rmtree(torrent._long(os.path.join(self.dir, "got")) if len(self.dir) > 240 else "\\\\?\\" + os.path.join(self.dir, "got")
                      if core.WINDOWS else os.path.join(self.dir, "got"))

    def test_nothing_is_uploaded_afterwards(self):
        data = self.make()
        _, sharer = self.share(data)
        link = self.put(data)
        self.end(self.begin(link))
        self.assertTrue(all(not s.users for s in torrent._sessions))
        self.wait(lambda: sharer.status().num_peers == 0, 10, "still connected")

    def test_upload_stays_modest(self):
        """Another one who downloads the same gets no more from us than the limit allows."""
        data = self.make("big.bin", {"": 12 * MB})
        self.share(data, speed=6 * MB)
        with mock.patch.object(torrent, "UPLOAD", 200 * 1024):
            job = self.begin(self.put(data), limit=1_000_000)
            self.wait(lambda: job.done > 2 * MB)
            session = lt.session(lt.session_params(dict(LOCAL)))
            params = lt.load_torrent_buffer(data)
            params.save_path, params.trackers = os.path.join(self.dir, "other"), []
            other = session.add_torrent(params)
            other.connect_peer(("127.0.0.1", torrent._sessions[0].lib.listen_port()))
            before, began = job.sent, time.time()
            time.sleep(4)
            sent = job.sent - before
            self.assertGreater(sent, 0)
            self.assertLess(sent / (time.time() - began), 350 * 1024)
            del session, other

    def test_speed_limit_while_it_runs(self):
        data = self.make("big.bin", {"": 30 * MB})
        self.share(data)
        job = self.begin(self.put(data), limit=500_000)

        def rate(seconds=3):
            a, t = job.received, time.time()
            time.sleep(seconds)
            return (job.received - a) / (time.time() - t)
        self.wait(lambda: job.done > 0)
        self.assertLess(rate(), 800_000)
        job.set_limit(3_000_000)
        time.sleep(1)
        now = rate()
        self.assertGreater(now, 1_000_000)
        self.assertLess(now, 4_500_000)
        job.set_limit(0)
        self.end(job)

    def test_pause_and_go_on(self):
        data = self.make("big.bin", {"": 10 * MB})
        _, sharer = self.share(data, speed=3 * MB)
        link = self.put(data)
        job = self.begin(link)
        self.wait(lambda: job.done > 3 * MB)
        self.assertGreater(job.snapshot()["peers"], 0)
        job.stop()
        self.end(job, "paused")
        self.assertTrue(all(".parts/" in f for f in self.got()), "nothing else is there")
        sharer.set_upload_limit(0)
        torrent.close()
        Web.pages.clear()                                       # the link has expired
        files = torrent.again(job.source.hash, link)[1]
        more = torrent.TorrentDownload(files, os.path.join(self.dir, "got"))
        self.jobs.append(more)
        more.start()
        self.end(more)
        self.assertLess(more.received, 10 * MB - job.done + MB)
        self.same(more.entries[0].target, "", "big.bin")
        self.assertEqual(self.got(), ["big.bin"])

    def crash(self, link):
        """A PinDown that is killed in the middle. Returns how much it had."""
        code = ("import sys,json,time;sys.path.insert(0,sys.argv[1]);from app import core,torrent;core.HOME=sys.argv[2];"
                "torrent.SETTINGS=json.loads(sys.argv[3]);torrent.SAVE_EVERY=1;files=core.look_up(sys.argv[4])[1];"
                "j=torrent.TorrentDownload(files,sys.argv[5]);j.start()\n"
                "while 1: print(j.done,j.stage,flush=True);time.sleep(.05)")
        p = subprocess.Popen([sys.executable, "-c", code, T.ROOT, core.HOME, json.dumps(LOCAL), link, os.path.join(self.dir, "got")],
                             stdout=subprocess.PIPE, text=True)
        done = 0
        for line in p.stdout:
            done = int(line.split()[0])
            if done > 5 * MB:
                break
        p.kill()
        p.wait()
        p.stdout.close()
        return done

    def test_crash(self):
        data = self.make("big.bin", {"": 12 * MB})
        _, sharer = self.share(data, speed=2 * MB)
        link = self.put(data)
        had = self.crash(link)
        sharer.set_upload_limit(0)
        job = self.end(self.begin(link))
        self.assertLess(job.received, 12 * MB - had + 4 * MB, "it began anew")
        self.same(job.entries[0].target, "", "big.bin")
        self.assertEqual(self.got(), ["big.bin"])

    def test_power_failure(self):
        """What was noted as complete is read again if the computer went off, because the disk may not have it."""
        data = self.make("big.bin", {"": 12 * MB})
        _, sharer = self.share(data, speed=2 * MB)
        link = self.put(data)
        self.crash(link)
        work = next(d.path for d in os.scandir(os.path.join(self.dir, "got")) if d.name.endswith(".parts"))
        with open(os.path.join(work, "0"), "r+b") as f:         # zeros everywhere, as after a power failure
            f.write(bytes(3 * MB))
        os.utime(os.path.join(work, "open"), (1e9, 1e9))
        sharer.set_upload_limit(0)
        job = self.end(self.begin(link))
        self.assertLess(job.received, 12 * MB)
        self.same(job.entries[0].target, "", "big.bin")

    def test_files_that_vanished_come_again(self):
        data = self.make()
        _, sharer = self.share(data, speed=2 * MB)
        link = self.put(data)
        job = self.begin(link)
        self.wait(lambda: job.done > 2 * MB)
        job.stop()
        self.end(job, "paused")
        for f in list(os.scandir(job.work)):
            if f.name.isdigit():
                os.remove(f.path)
        sharer.set_upload_limit(0)
        for e in self.end(self.begin(link)).entries:
            self.same(e.target, os.path.relpath(e.target, os.path.join(self.dir, "got", "Some_Thing")))

    def test_crash_while_the_files_get_their_names(self):
        data = self.make()
        self.share(data)
        link, real, count = self.put(data), torrent._move, []

        def move(old, new, *a):
            if os.path.basename(old).isdigit():
                count.append(old)
                if len(count) == 2:
                    raise PermissionError(13, "Access is denied")
            return real(old, new, *a)
        with mock.patch.object(torrent, "_move", move):
            job = self.end(self.begin(link), "error")
        self.assertEqual(job.error.key, "file_error")
        self.sharers.clear()                                    # nobody is needed any more
        self.end(self.begin(link))
        self.assertEqual(self.got(), sorted("Some_Thing/" + n for n in FILES))

    def test_several_at_once_and_one_of_them_twice(self):
        jobs = []
        for i in range(3):
            data = self.make(f"t{i}", {"a.bin": 2 * MB, "b.bin": 2 * MB}, seed=i)
            self.share(data, speed=700_000)       # not done before the second one gives up
            jobs.append((f"t{i}", self.begin(self.put(data, f"/{i}.torrent"))))
        jobs.append(("t0", self.begin(BASE + "/0.torrent", ["a.bin"])))
        self.wait(lambda: len(torrent._sessions) == 2 and sum(len(s.users) for s in torrent._sessions) == 4)
        same = self.begin(BASE + "/1.torrent")
        self.assertEqual(self.end(same, "error").error.key, "already_running")
        for name, job in jobs:
            self.end(job)
            for e in job.entries:
                self.same(e.target, e.remote.path, name)
        self.assertEqual(self.got(), sorted([f"t{i}/{n}.bin" for i in range(3) for n in "ab"] + ["t0/a (1).bin"]))

    def test_reasons_why_nothing_comes(self):
        data = self.make()
        link = self.put(data)
        with mock.patch.object(torrent, "PATIENCE", 3), mock.patch.object(torrent, "QUIET", 1):
            job = self.begin(link)
            self.wait(lambda: job.snapshot()["last_fail"], 10)
            self.assertEqual(job.thread.is_alive(), True)
            self.assertEqual(self.end(job, "error").error.key, "torrent_nobody")
            self.share(data, only="one.bin")
            job = self.end(self.begin(link), "error")
            self.assertEqual(job.error.key, "torrent_incomplete")
            self.assertGreater(job.done, 0)
        self.share(data)
        self.end(self.begin(link))

    def test_everybody_was_gone_for_a_while(self):
        data = self.make("big.bin", {"": 6 * MB})
        session, sharer = self.share(data, speed=MB)
        link, port = self.magnet(data), Web.peers[-1]
        job = self.begin(link)
        self.wait(lambda: job.done > MB)
        session.remove_torrent(sharer)
        del session, sharer
        self.sharers.clear()
        self.wait(lambda: not job.snapshot()["peers"], 20)
        time.sleep(25)                                          # long enough to give up on it
        with mock.patch.dict(LOCAL, listen_interfaces=f"127.0.0.1:{port}"):
            self.share(data)
        self.assertEqual(Web.peers[-1], port)
        self.end(job)
        self.same(job.entries[0].target, "", "big.bin")

    def test_the_network_is_gone_for_a_while(self):
        data = self.make("big.bin", {"": 6 * MB})
        session, sharer = self.share(data, speed=MB)
        link, port = self.magnet(data), Web.peers[-1]
        state = [net.OK]
        with mock.patch.object(torrent, "PATIENCE", 12), mock.patch.object(torrent, "QUIET", 1), \
                mock.patch.object(net, "look", lambda after=None: (state[0], time.monotonic())):
            job = self.begin(link)
            self.wait(lambda: job.done > MB)
            torrent._sessions[0].dht = True                     # as in real life; only who knows the network can miss it
            state[0] = net.AWAY
            session.remove_torrent(sharer)
            del session, sharer
            self.sharers.clear()
            self.wait(lambda: job.last_fail and job.last_fail.key == "waiting_network", 20)
            time.sleep(14)
            self.assertEqual((job.stage, job.last_fail.key), ("downloading", "waiting_network"))
            state[0] = net.LOGIN
            self.wait(lambda: job.last_fail.key == "network_login", 5)
            with mock.patch.dict(LOCAL, listen_interfaces=f"127.0.0.1:{port}"):
                self.share(data)
            state[0] = net.OK
            began = time.time()
            self.end(job)
            self.assertLess(time.time() - began, 60)
        self.same(job.entries[0].target, "", "big.bin")

    def test_full_disk(self):
        data = self.make()
        self.share(data)
        link = self.put(data)
        with mock.patch.object(core.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=1000)):
            self.assertEqual(self.end(self.begin(link), "error").error.key, "disk_full")
        for code in (112, 39) if core.WINDOWS else (28,):
            self.assertEqual(torrent._disk_error(code).key, "disk_full_now")
        self.assertEqual(torrent._disk_error(5).key, "file_error")
        self.assertEqual(torrent._disk_error(28, "generic").key, "disk_full_now")

    def test_disk_that_cannot_be_written(self):
        data = self.make()
        self.share(data)
        link = self.put(data)
        sub, files = core.look_up(link)
        job = torrent.TorrentDownload(files, os.path.join(self.dir, "got", sub))
        self.jobs.append(job)
        index = next(f.index for f in files if f.path == "one.bin")
        os.makedirs(os.path.join(job.work, str(index)))         # a folder where the file should be
        job.start()
        self.assertIn(self.end(job, "error").error.key, ("file_error", "unexpected"))

    def test_a_disk_that_does_not_answer(self):
        """Nothing gets its name before all of it is certain to be written."""
        class Never(threading.Event):
            def wait(self, timeout=None):
                return False
        data = self.make()
        self.share(data)
        link, begin = self.put(data), torrent._User.__init__

        def deaf(user, *a):
            begin(user, *a)
            user.flushed = Never()
        with mock.patch.object(torrent._User, "__init__", deaf):
            self.assertEqual(self.end(self.begin(link), "error").error.key, "file_error")
        self.assertFalse([n for n in self.got() if not n.split("/")[-2].endswith(".parts")], "it was given out")
        job = self.end(self.begin(link))
        for e in job.entries:
            self.same(e.target, os.path.relpath(e.target, os.path.join(self.dir, "got", "Some_Thing")))

    # ---- together with other devices

    def crowd(self, data, speed=700_000, count=6):
        """People at different places who share it. Each accepts one connection from every place, as most programs do."""
        return [self.share(data, speed, at=f"127.0.0.{i + 2}")[1] for i in range(count)]

    def helped(self, link, friend, mode="always", **k):
        core.helpers[:] = [friend]
        return self.begin(link, mode=mode, **k)

    def checked(self, job, name, folder="Some_Thing"):
        self.end(job)
        self.same(job.entries[0].target, name, folder)
        s = job.snapshot()
        self.assertEqual(sum(s["by"].values()), s["total"])
        self.assertIsNone(job.trouble)
        self.wait(lambda: not any(t.name == "tunnel" for t in threading.enumerate()), 10, "connections stay open")
        self.assertEqual([(x.away, x.more) for x in torrent._sessions], [(set(), 0)] * len(torrent._sessions))
        return s

    @unittest.skipIf(sys.platform == "darwin", "a Mac has only one address of its own")
    def test_another_device_helps(self):
        data = self.make("big.bin", {"": 24 * MB})
        self.crowd(data)
        friend = Friend()
        job = self.helped(self.put(data), friend)
        self.wait(lambda: job.bytes.get("test:friend", 0) > 2 * MB)
        s = job.snapshot()
        self.assertEqual((s["phones"], s["looking"], s["note"]), (["test:friend"], True, "phone_ready"))
        called = {p.ip[0] for p in job.handle.get_peer_info() if p.ip not in job_ours()}
        self.assertFalse(called & torrent._sessions[0].away, "the same peer is called from both places")
        s = self.checked(job, "", "big.bin")
        self.assertGreater(min(s["by"].values()), 3 * MB, s["by"])
        self.assertLess(sum(s["bytes"].values()), 24 * MB * 1.15, "much came twice")
        self.assertEqual(friend.told, ["big.bin"])

    @unittest.skipIf(sys.platform == "darwin", "a Mac has only one address of its own")
    def test_another_connection_of_this_computer_helps(self):
        from app import adapters
        cable = adapters.Facts("cable", 1, "127.0.0.9", "127.0.0.1", medium="cable")
        nic, data = adapters.Adapters(lambda confirmed: ({cable.device: cable}, {}), os.path.join(self.dir, "networks.json")), self.make("big.bin", {"": 24 * MB})
        self.crowd(data)
        with mock.patch.object(adapters, "LOCAL_OK", True), mock.patch.object(nic, "_probe", lambda *a: True), \
                mock.patch.object(net, "proxy", lambda url: None):
            self.wait(lambda: nic.look()[0])
            job = self.helped(self.put(data), nic)
            s = self.checked(job, "", "big.bin")
        self.assertGreater(s["by"].get(cable.device, 0), 3 * MB, s["by"])
        nic.close()

    @unittest.skipIf(sys.platform == "darwin", "a Mac has only one address of its own")
    def test_the_other_device_leaves_and_comes_back(self):
        data = self.make("big.bin", {"": 64 * MB})
        people = self.crowd(data)
        friend = Friend()
        job = self.helped(self.put(data), friend)
        self.wait(lambda: job.bytes.get("test:friend", 0) > 2 * MB)
        friend.leave()
        self.wait(lambda: not job.snapshot()["phones"], 10)
        had, done = job.snapshot()["bytes"]["test:friend"], job.done
        self.assertGreaterEqual(had, 2 * MB)
        self.wait(lambda: job.done > done + 3 * MB, 20, "the computer does not go on alone")
        self.wait(lambda: not torrent._sessions[0].away, 5)
        self.assertEqual(job.snapshot()["bytes"]["test:friend"], had)
        for p in people:                # or the download may be over before the device has anything to do again
            p.set_upload_limit(200_000)
        friend.there, called = True, len(friend.called)
        self.wait(lambda: len(friend.called) > called, 10, "it was not taken back")
        self.wait(lambda: job.snapshot()["bytes"]["test:friend"] > had + MB, 30, "it was taken back, but brings nothing")
        self.assertLess(job.done, job.snapshot()["total"], "the download was over too early to tell")
        for p in people:
            p.set_upload_limit(0)
        self.checked(job, "", "big.bin")

    def test_the_only_way_is_another_device(self):
        """Also: what the notes say about peers and web servers must not contain the ways through other devices."""
        data = self.make("big.bin", {"": 12 * MB}, tracker=False)
        _, sharer = self.share(data, speed=2 * MB)
        link, friend = self.put(data), Friend()
        job = self.helped(link, friend)
        self.wait(lambda: torrent._sessions and torrent._sessions[0].users)
        user = next(iter(torrent._sessions[0].users.values()))
        user.known.add(("127.0.0.1", Web.peers[0]))
        self.wait(lambda: job.done > 4 * MB)
        ours = set(user.ours)
        job.stop()
        self.end(job, "paused")
        s = job.snapshot()
        self.assertEqual((s["by"], s["bytes"]["pc"] < 200_000), ({"test:friend": job.done}, True))
        with open(os.path.join(job.work, "resume"), "rb") as f:
            saved = lt.read_resume_data(f.read())
        self.assertTrue(ours and not ours & set(saved.peers))
        core.helpers[:] = []
        sharer.set_upload_limit(0)
        Web.pages.clear()
        files = torrent.again(job.source.hash, link)[1]
        more = torrent.TorrentDownload(files, os.path.join(self.dir, "got"))
        self.assertEqual(more.by, s["by"])
        self.jobs.append(more)
        more.start()
        self.wait(lambda: more.handle)
        more.handle.connect_peer(("127.0.0.1", Web.peers[0]))
        after = self.checked(more, "", "big.bin")
        self.assertAlmostEqual(after["by"]["test:friend"], s["by"]["test:friend"], delta=MB)     # what came during the pause
        self.assertEqual(after["useful"]["test:friend"], 0)

    def test_web_servers_through_another_device(self):
        for name, files, mirror in (("Some_Thing", {"a b.bin": 14 * MB, "sub/c.bin": 14 * MB}, ""), ("one file.bin", {"": 28 * MB}, ""),
                                    ("one.bin", {"": 28 * MB}, "one.bin")):
            with self.subTest(name):
                Web.asked.clear()
                data = self.make(name, files, tracker=False, mirror=mirror)
                job = self.helped(self.put(data, f"/{len(name)}.torrent"), Friend())
                self.wait(lambda: job.snapshot()["phones"], 10)
                s = self.checked(job, "a b.bin" if len(files) > 1 else "", name)
                self.assertGreater(s["bytes"]["test:friend"], MB, s)
                self.assertGreater(s["bytes"]["pc"], 0)
                self.assertEqual({a[:6] for a in Web.asked}, {"Friend", "PinDow"})

    def test_when_others_are_called(self):
        data = self.make("big.bin", {"": 30 * MB})
        _, sharer = self.share(data, speed=3 * MB)
        link, friend = self.put(data), Friend()
        with mock.patch.multiple(core.Advisor, START=0.3, ALONE=1), mock.patch.object(torrent, "SETTLE", 1):
            job = self.helped(link, friend, "auto")             # done soon anyway
            self.wait(lambda: job.done > 12 * MB)
            self.assertEqual((job.snapshot()["phones"], job.note, job.looking, friend.wanted), ([], "standby", False, 0))
            sharer.set_upload_limit(200_000)
            with mock.patch.object(core.Advisor, "LATER", 2):
                self.wait(lambda: job.snapshot()["phones"], 20, "nobody was called")
            sharer.set_upload_limit(0)                          # who has joined stays, also when it is fast again
            self.end(job)
            self.assertTrue(core.together and friend.told)
            core.together = False
            sharer.set_upload_limit(300_000)
            job = self.helped(link, friend, "off")

            time.sleep(4)
            self.assertEqual((job.snapshot()["phones"], job.looking), ([], False))
            job.mode = "always"                                 # changed in the settings while it runs
            self.wait(lambda: job.snapshot()["phones"], 5)
            job.mode = "off"
            self.wait(lambda: not job.snapshot()["phones"], 5)
            job.set_limit(100_000)                              # the limit is what makes it slow
            job.mode = "auto"
            job.advisor = core.Advisor()
            core.together = False
            time.sleep(4)
            self.assertEqual(job.snapshot()["phones"], [])

    @unittest.skipIf(sys.platform == "darwin", "a Mac has only one address of its own")
    def test_a_paired_computer_helps(self):
        """Over the real line between two PinDowns. Here both have the same address, so nobody but the other one calls the sharers."""
        first = 45000 + os.getpid() % 2000 * 4
        ports, key = range(first, first + 4), os.urandom(32)
        a, b = (peers.Peers(os.path.join(self.dir, n), places={"127.0.0.1": "127.0.0.1"}, ports=ports) for n in "ab")
        self.addCleanup(a.close), self.addCleanup(b.close)
        for x, y in ((a, b), (b, a)):
            x.cost = lambda here: ""
            x._keep_peer(y.id, key, {"name": "Desk", "kind": "windows"}, "127.0.0.1")
        self.wait(lambda: a.look()[0], 20, "they do not find each other")
        data = self.make("big.bin", {"": 24 * MB}, tracker=False)
        self.crowd(data)
        job = self.helped(self.put(data), a)
        self.wait(lambda: job.handle)
        next(iter(torrent._sessions[0].users.values())).known.update((ip, p) for p, ip in Web.at.items())
        device = "lan:" + b.id
        self.wait(lambda: job.bytes.get(device, 0) > 2 * MB)
        self.assertEqual((b.helping()[0]["title"], b.helping()[0]["id"]), ("big.bin", a.id))
        s = self.checked(job, "", "big.bin")
        self.assertGreater(s["by"][device], 20 * MB)
        self.wait(lambda: not b.helping(), 10)

    def test_devices_that_cannot_help_with_torrents(self):
        data = self.make("big.bin", {"": 6 * MB})
        self.share(data, speed=MB)
        job = self.helped(self.put(data), Friend(road=False))
        self.wait(lambda: job.note == "torrent_alone", 10)
        self.assertEqual((job.snapshot()["phones"], job.looking), ([], True))
        self.assertIsNone(core.road("test:friend"))
        self.end(job)

    @unittest.skipIf(sys.platform == "darwin", "a Mac has only one address of its own")
    def test_one_limit_for_all_devices(self):
        data = self.make("big.bin", {"": 60 * MB})
        self.crowd(data, 3 * MB)
        job = self.helped(self.put(data), Friend(), limit=2_000_000)
        self.wait(lambda: job.bytes.get("test:friend", 0) > MB)
        before, began = job.received, time.time()
        time.sleep(6)
        self.assertLess((job.received - before) / (time.time() - began), 2_600_000)
        job.set_limit(0)
        self.checked(job, "", "big.bin")

    def test_who_brought_it(self):
        fit = torrent._fit
        self.assertEqual(fit({"pc": 1, "a": 2}, 3), {"pc": 1, "a": 2})
        self.assertEqual(fit({}, 5), {"pc": 5})
        self.assertEqual(fit({"a": 5}, 0), {})
        for by, done in (({"pc": 10, "a": 5, "b": 1}, 7), ({"a": 3, "b": 3}, 10 ** 12 + 1), ({"a": 1}, 3)):
            new = fit(by, done)
            self.assertEqual(sum(new.values()), done)
            self.assertTrue(all(n > 0 for n in new.values()))

    # ---- in the list of downloads

    def test_one_limit_for_torrents_and_others(self):
        self.addCleanup(core.limit.set, 0)
        self.share(data := self.make("big.bin", {"": 60 * MB}))
        link, m = self.put(data), self.manage()
        m.set_limit("2")
        m.look_up(link)
        big = m._task(m.add(link)["id"])
        self.wait(lambda: big["done"] > MB)
        time.sleep(3)

        def total():
            return sum(t["done"] for t in m.tasks)
        before, began = total(), time.time()                        # one peer sends in bursts, so measure for a while
        time.sleep(9)
        alone = (total() - before) / (time.time() - began) / 1e6
        self.assertTrue(1.4 < alone < 2.5, alone)
        m.look_up(T.BASE + "/file.bin")
        web = m._task(m.add(T.BASE + "/file.bin")["id"])            # 5 MB from a fast site
        before, began, had = total(), time.time(), big["done"]
        self.until(web["id"], "finished")
        took = time.time() - began
        both = (total() - before) / took / 1e6
        self.assertTrue(1.2 < both < 2.9 and took > 2.8 and big["done"] - had > MB, (both, took, big["done"] - had))
        m.set_limit("0")
        self.wait(lambda: big["status"] == "finished", 20)

    def test_in_the_list(self):
        data = self.make("My_Film", {"film.mkv": 6 * MB, "film.txt": 5000, "extra.iso": MB})
        _, sharer = self.share(data, speed=2 * MB)
        link, m = self.magnet(data), self.manage()
        sub, files = m.look_up(link)
        picks = [i for i, f in enumerate(files) if f.path != "extra.iso"]
        id = m.add(link, picks)["id"]
        t = m._task(id)
        self.assertEqual((t["title"], t["category"], t["torrent"]), ("My_Film", "video", files[0].torrent))
        self.wait(lambda: 2 * MB < t["done"] < 6 * MB)
        self.assertGreater(m.state()["live"][id]["peers"], 0)
        self.assertEqual(m.helpers()[1], "standby")
        m.pause(id)
        self.until(id, "paused")
        m.resume(id)
        self.until(id, "running")
        m.close()                                               # and PinDown starts again
        torrent.close()
        self.m = m = manager.Manager(self.settings)
        had = m._task(id)["done"]
        self.assertGreater(had, 2 * MB)
        sharer.set_upload_limit(0)
        Web.peers.clear()
        t = self.until(id, "finished")
        self.assertEqual((t["done"], t["size"], t["pc"]), (6 * MB + 5000,) * 3)
        self.assertEqual(self.got(), ["My_Film/film.mkv", "My_Film/film.txt"])
        self.same(t["paths"][0], "film.mkv", "My_Film")
        if core.WINDOWS:
            self.wait(lambda: os.path.exists(t["paths"][1] + ":Zone.Identifier"), 5)
            with open(t["paths"][1] + ":Zone.Identifier") as f:
                self.assertIn("ZoneId=3", f.read())
        m.remove(id)
        time.sleep(0.5)
        self.assertEqual(self.got(), ["My_Film/film.mkv", "My_Film/film.txt"])

    def test_removed_from_the_list(self):
        data = self.make(files={"a.bin": 6 * MB, "b/c.bin": 6 * MB})
        self.share(data, speed=2 * MB)
        link, m = self.put(data), self.manage()
        m.look_up(link)
        id = m.add(link)["id"]
        self.wait(lambda: (t := m._task(id))["done"] > MB)
        m.remove(id)
        self.wait(lambda: not os.path.exists(os.path.join(self.dir, "got", "Some_Thing")) and not os.listdir(os.path.join(core.HOME, "torrents")),
                  30, "something is left")

    def test_different_torrents_under_one_name(self):
        """Many sites call all their files "download.torrent"."""
        from app import window
        one, two = (self.make(n, {"": s * MB}, seed=s) for n, s in (("one.bin", 1), ("two.bin", 2)))
        self.share(one), self.share(two)
        m = self.manage()
        link = self.put(one)
        m.look_up(link)
        first = m.add(link, start=time.time() + 3600)["id"]
        self.put(two)                                           # now something else lies there
        m.look_up(link)
        second = m.add(link)["id"]
        self.assertNotEqual(first, second)
        m.resume(first)
        for id in (first, second):
            self.until(id, "finished")
        self.assertEqual(self.got(), ["one.bin", "two.bin"])
        self.same(os.path.join(self.dir, "got", "one.bin"), "", "one.bin")
        self.same(os.path.join(self.dir, "got", "two.bin"), "", "two.bin")
        paths = [window.Api.keep_torrent(None, "download.torrent", base64.b64encode(d).decode()) for d in (one, two, one)]
        self.assertEqual((len(set(paths)), paths[0]), (2, paths[2]))
        self.assertEqual([core.look_up(p)[1][0].path for p in paths[:2]], ["one.bin", "two.bin"])

    def test_the_same_torrent_twice_is_one_download(self):
        data = self.make()
        self.share(data, speed=MB)
        m, a, b = self.manage(), self.put(data), self.magnet(data)
        m.look_up(a), m.look_up(b)
        id = m.add(a)["id"]
        self.assertEqual(m.add(b)["id"], id)
        self.assertNotEqual(m.add(b, [0])["id"], id)            # but not other files of it

    def test_name_and_link_can_be_changed(self):
        data = self.make("film.mkv", {"": 6 * MB})
        self.share(data, speed=2 * MB)
        link, m = self.put(data), self.manage()
        m.look_up(link, name="film.mkv.torrent")                # what a browser calls it
        id = m.add(link, name="better.mkv")["id"]
        self.wait(lambda: m._task(id)["done"] > MB)
        m.pause(id)
        self.until(id, "paused")
        other = self.magnet(data)
        m.look_up(other)
        m.relink(id, other)
        t = self.until(id, "finished")
        self.assertEqual(self.got(), ["better.mkv"])
        self.assertLessEqual(t["pc"], 6 * MB)
        wrong = self.put(self.make("film.mkv", {"": 6 * MB}, seed=9), "/other.torrent")
        m.look_up(link), m.look_up(wrong)
        id = m.add(link)["id"]
        m.pause(id)
        self.until(id, "paused")
        with self.assertRaises(core.UserError) as c:
            m.relink(id, wrong)
        self.assertEqual(c.exception.key, "other_file")

    def test_command_line(self):
        data = self.make()
        self.share(data)
        code = ("import sys,json;sys.path.insert(0,sys.argv[1]);from app import cli,core,torrent;core.HOME=sys.argv[2];"
                "torrent.SETTINGS=json.loads(sys.argv[3]);del sys.argv[1:4];sys.exit(cli.main())")

        def run(*args):
            return subprocess.run([sys.executable, "-c", code, T.ROOT, core.HOME, json.dumps(LOCAL), *args], capture_output=True,
                                  text=True, encoding="utf-8")
        r = run(self.magnet(data), "--list")
        self.assertIn(f"{len(FILES)} files", r.stdout, r.stderr)
        began = time.time()
        r = run(self.put(data), "-o", os.path.join(self.dir, "got"), "-i", "sub/*")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Checksums verified.", r.stdout)
        self.assertEqual(self.got(), ["Some_Thing/sub/three.txt", "Some_Thing/sub/two.bin"])
        self.assertLess(time.time() - began, 20)
        r = run(self.put(b"nonsense"))
        self.assertEqual((r.returncode, r.stderr.strip()), (1, "Error: The torrent file is damaged or invalid."))


if __name__ == "__main__":
    unittest.main()
