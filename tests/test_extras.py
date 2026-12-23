"""Checks FTP links against the small server of ftpserver.py, and the unpacking of RAR and 7z.  Run: python tests/test_extras.py"""
import base64
import multiprocessing
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import ftpserver
import rar
import test_core as T
from app import after, archive, core, ftp, manager

DATA = os.urandom(3_000_000)

# Made with 7-Zip, password "secret": the names readable, and the whole list encrypted.
LOCKED_7Z = ("N3q8ryccAAQ7PTGiEAAAAAAAAABiAAAAAAAAAMbAOpexJMoa+iXbHJhcT8mypCQuAQQGAAEJEAAHCwEAAiQG8QcBElMP4Ui4hsMHeB7nQmqKXPpNPyEh"
             "AQABAAwPCwAICgHsGiEiAAAFARkBABENAHMALgB0AHgAdAAAABQKAQDVcIoPLZPdARUGAQAgAAAAAAA=")
HIDDEN_7Z = ("N3q8ryccAATRPKnNgAAAAAAAAAAuAAAAAAAAAM1N46TDPp04xIdA2BBD2vuKY3zuRlg0q3eeBDEgflyON9exdx71bDky7SWIxNxd7dpyQS/LndQPJlx9"
             "YW+GQ8Lf/LUczIndxBkCIRaAhJoZ9FZL2CJ4nim0bjrQLgKt00geNT8a2+B/gCGx2sJMUzpp4VKMrCChBd5qMwGDkjUCczSYMhcGEAEJcAAHCwEAASQG"
             "8QcBElMPov8nGqOvxPuvD4dxrdDwOwxiCgGX/INwAAA=")


def _dies(paths, pipe):
    """Instead of the reading process: it is gone in the middle of a file, as after a crash in the library."""
    pipe.send(("file", "half.bin", 10))
    pipe.send(("data", b"12345"))
    os._exit(5)


def _hangs(paths, pipe):
    time.sleep(60)


class Folder(unittest.TestCase):
    def setUp(self):
        core.helpers[:] = []
        core.find_phones, core.wake = lambda: ([], "phone_none"), lambda s, asleep=False: None
        core.tell, core.together = lambda device, title: None, False
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        core.HOME = os.path.join(self.dir, "home")

    def put(self, name, data):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()


class FtpTests(Folder):
    def server(self, files=None, **k):
        s = ftpserver.Server(files or {b"a.bin": DATA}, **k)
        self.addCleanup(s.close)
        return s

    def get(self, link, into="out", mode="auto"):
        _, files = core.look_up(link)
        job = core.Download(files, os.path.join(self.dir, into), mode)
        job.start()
        job.thread.join(60)
        self.assertEqual((job.stage, job.error and job.error.key), ("finished", None))
        self.assertEqual(self.read(job.entries[0].target), DATA)
        return job

    def key(self, link):
        with self.assertRaises(core.UserError) as c:
            core.look_up(link)
        return c.exception.key

    def test_in_parts_by_this_computer_alone(self):
        s = self.server(slow=0.002)
        with mock.patch.object(core, "find_phones", side_effect=AssertionError("no other device is asked")):
            job = self.get(s.url("a.bin"), mode="always")
        self.assertEqual(job.snapshot()["note"], "ftp_alone")
        self.assertGreater(len([at for at in s.started if at > 100]), 1, "in parts")
        self.assertLessEqual(s.most, ftp.CONNECTIONS + 1)

    def test_names(self):
        s = self.server({"中 文#1?.bin".encode(): DATA, "课件.bin".encode("gbk"): DATA})
        for name in ("中 文#1?.bin", "课件.bin"):
            job = self.get(s.url(name), into=name[0])
            self.assertEqual(os.path.basename(job.entries[0].target), name.replace("?", "_"))

    def test_password(self):
        s = self.server(login=("me", 'p@ss w"d'))
        self.assertEqual(self.key(s.url("a.bin")), "ftp_password_missing")
        self.assertEqual(self.key(s.url("a.bin", login="me:wrong")), "password_wrong")
        link = s.url("a.bin", login="me:p%40ss%20w%22d")
        address = core.locate(link)[0]
        self.assertNotIn("@", address)
        self.get(link)
        command, secret = ftp._command(address, 'me:p@ss w"d', [])
        self.assertNotIn("p@ss", " ".join(command))
        self.assertIn(b"p@ss", secret)

    def test_servers_that_fall_short(self):
        self.assertFalse(core.look_up(self.server(rest=False).url("a.bin"))[1][0].ranges)
        self.get(self.server(rest=False).url("a.bin"), into="whole")
        self.get(self.server(sizes=False).url("a.bin"), into="unknown")
        self.get(self.server(limit=1).url("a.bin"), into="one")

    def test_what_cannot_be_downloaded(self):
        s = self.server()
        self.assertEqual(self.key(s.url("nothing.bin")), "not_found")
        self.assertEqual(self.key(s.url()), "ftp_folder")
        self.assertEqual(self.key(s.url("a.bin", scheme="ftps")), "ftp_encryption")
        self.assertEqual(self.key("ed2k://|file|a|1|b|/"), "not_web")

    def test_paused_and_resumed(self):
        s = self.server(slow=0.03)
        link = s.url("a.bin")
        folder = os.path.join(self.dir, "out")
        job = core.Download(core.look_up(link)[1], folder, "off")
        job.start()
        end = time.time() + 20
        while job.snapshot()["done"] < 500_000 and time.time() < end:
            time.sleep(0.05)
        job.stop()
        job.thread.join(20)
        self.assertEqual(job.stage, "paused")
        s.slow = 0
        again = self.get(link)
        self.assertLess(again.bytes["pc"], len(DATA), "what was there is kept")

    def test_encrypted(self):
        openssl = shutil.which("openssl") or shutil.which(r"C:\Program Files\Git\mingw64\bin\openssl.exe")
        if not openssl:
            self.skipTest("needs openssl to make a certificate")
        key, cert = os.path.join(self.dir, "k.pem"), os.path.join(self.dir, "c.pem")
        subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
                        "-keyout", key, "-out", cert], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        implicit = self.server(context=context, implicit=True)
        self.assertEqual(self.key(implicit.url("a.bin", scheme="ftps")), "ftp_encryption", "nobody vouches for it")
        with mock.patch.object(ftp, "OPTIONS", ["-k"]):
            self.get(implicit.url("a.bin", scheme="ftps"), into="implicit")
        explicit = self.server(context=context)
        with mock.patch.object(ftp, "OPTIONS", ["-k", "--ssl-reqd"]):     # ftps:// with port 21 asks for this by itself
            self.get(explicit.url("a.bin"), into="explicit")
        self.assertIn("--ssl-reqd", ftp._command("ftps://example.com:21/a", None, [], direct=True)[0])

    def test_links_as_they_are_pasted(self):
        self.assertEqual(core.find_link("看 ftp://me:pw@x.org/pub/课件.zip下载后解压"), "ftp://me:pw@x.org/pub/课件.zip")
        self.assertEqual(core.find_links("ftps://x.org/a.iso"), ["ftps://x.org/a.iso"])
        self.assertEqual(core.links_in("ftp://x.org/a\nftp://x.org/my file.zip"), ["ftp://x.org/a", "ftp://x.org/my%20file.zip"])
        self.assertIsNone(core.find_link("ftp://x.org/pub/"))
        self.assertEqual(core.links.hidden("ftp://me:pw@x.org/a"), "ftp://x.org/a")


class ArchiveTests(Folder):
    def inside(self, folder):
        return sorted(os.path.relpath(os.path.join(r, f), folder).replace(os.sep, "/") for r, _, fs in os.walk(folder) for f in fs)

    def seven(self, name="a.7z"):
        """Written by the system's tar, which is libarchive as well."""
        self.put("src/x/中文.txt", b"text")
        self.put("src/big.bin", DATA[:100_000])
        tar = os.path.join(os.environ["SystemRoot"], "System32", "tar.exe") if core.WINDOWS else shutil.which("bsdtar") or "tar"
        path = os.path.join(self.dir, name)
        r = subprocess.run([tar, "--format=7zip", "-cf", path, "-C", os.path.join(self.dir, "src"), "."], capture_output=True)
        if r.returncode:
            self.skipTest("this tar cannot write 7z")
        return path

    def refused(self, *paths):
        before = sorted(os.listdir(self.dir))
        for path in paths:
            with self.assertRaises(after.Unusable, msg=path) as c:
                after.unpack(path)
        self.assertEqual(sorted(os.listdir(self.dir)), before)
        return str(c.exception)

    def test_7z(self):
        folder = after.unpack(self.seven())
        self.assertEqual(self.inside(folder), ["big.bin", "x/中文.txt"])
        self.assertEqual(self.read(os.path.join(folder, "big.bin")), DATA[:100_000])

    def test_rar(self):
        files = [(b"a.txt", b"hello"), ("说明.txt".encode("gbk"), b"old"), (rb"sub\b.bin", DATA[:30_000]),
                 (rb"..\..\out.txt", b"1"), (b"/abs.txt", b"2")]
        marked = []
        folder = after.unpack(self.put("r.rar", rar.rar4(files)), mark=marked.append)
        self.assertEqual((self.inside(folder), len(marked)), (["a.txt", "abs.txt", "out.txt", "sub/b.bin", "说明.txt"], 5))
        folder = after.unpack(self.put("five.rar", rar.rar5([("中.txt".encode(), b"x"), (b"../../up.txt", b"y"), (b"C:/c.txt", b"z")])))
        self.assertEqual(self.inside(folder), ["C_/c.txt", "up.txt", "中.txt"])
        self.assertNotIn("out.txt", os.listdir(self.dir))

    def test_damaged_or_locked(self):
        good = rar.rar4([(b"a.bin", DATA[:30_000])])
        flipped = bytearray(good)
        flipped[5000] ^= 1
        five = bytearray(rar.rar5([(b"a.bin", DATA[:30_000])]))
        five[5000] ^= 1
        seven = bytearray(self.read(self.seven()))
        shutil.rmtree(os.path.join(self.dir, "src"))
        os.remove(os.path.join(self.dir, "a.7z"))
        cut = self.put("cut.7z", bytes(seven[:len(seven) // 2]))
        seven[500] ^= 1
        self.refused(self.put("flip.rar", bytes(flipped)), self.put("five.rar", bytes(five)), self.put("cut.rar", good[:9000]),
                     self.put("flip.7z", bytes(seven)), cut, self.put("text.rar", b"no archive"), self.put("empty.7z", b""))
        self.assertEqual(self.refused(self.put("lock.rar", rar.rar4([(b"a", b"b")], locked=True))), "password")
        self.assertEqual(self.refused(self.put("lock.7z", base64.b64decode(LOCKED_7Z))), "password")
        self.refused(self.put("hidden.7z", base64.b64decode(HIDDEN_7Z)))
        with mock.patch.object(after, "SMALL", 10_000), mock.patch.object(after, "RATIO", 0):
            self.assertEqual(self.refused(self.put("big.rar", good)), "grows too much")

    def volumes(self):
        whole, data = DATA[:30_000], []
        import zlib
        for i in range(3):
            data.append(rar.rar4([(b"b.bin", whole[i * 10_000:(i + 1) * 10_000], len(whole), zlib.crc32(whole), i > 0, i < 2)],
                                 volume=i, more=i < 2))
        return whole, data

    def test_split(self):
        whole, data = self.volumes()
        paths = [self.put(f"m.part{i + 1}.rar", d) for i, d in enumerate(data)]
        for path in paths:
            folder = after.unpack(path)
            self.assertEqual((os.path.basename(folder).split()[0], self.read(os.path.join(folder, "b.bin"))), ("m", whole))
            shutil.rmtree(folder)
        old = [self.put("o.rar", data[0]), self.put("o.r00", data[1]), self.put("o.r01", data[2])]
        self.assertEqual(self.read(os.path.join(after.unpack(old[0]), "b.bin")), whole)
        os.remove(paths[2])
        self.refused(paths[0])
        os.remove(paths[0])
        self.assertEqual(self.refused(paths[1]), "a part is missing")
        seven = self.read(self.seven("s.7z"))
        cuts = [self.put(f"s.7z.{i + 1:03}", seven[i * 40_000:(i + 1) * 40_000]) for i in range(len(seven) // 40_000 + 1)]
        os.remove(os.path.join(self.dir, "s.7z"))
        self.assertEqual(self.inside(after.unpack(cuts[0])), ["big.bin", "x/中文.txt"])

    def test_a_library_that_crashes_or_hangs(self):
        path = self.put("a.rar", rar.rar4([(b"a.txt", b"x")]))
        with mock.patch.object(archive, "_serve", _dies):
            self.assertEqual(self.refused(path), "the library ended")
        with mock.patch.object(archive, "_serve", _hangs), mock.patch.object(archive, "SILENT", 1):
            self.assertEqual(self.refused(path), "no answer")
        with mock.patch.object(archive, "_serve", _hangs):
            asked = time.time()
            with self.assertRaises(after.Unusable):
                after.unpack(path, stopped=lambda: time.time() - asked > 1)
        self.assertEqual(os.listdir(self.dir), ["a.rar"])
        self.assertEqual(multiprocessing.active_children(), [])

    def test_second_names_and_files_without_a_kind(self):
        def told(paths):
            yield "a.txt", 3, iter([b"abc"])
            yield "b.txt", None, "a.txt"
        path = self.put("a.rar", b"")
        with mock.patch.object(archive, "apart", lambda files, stopped: (x for x in told(files))):
            folder = after.unpack(path)
            self.assertEqual(self.read(os.path.join(folder, "b.txt")), b"abc")
        with mock.patch.object(archive, "apart", lambda files, stopped: (x for x in [("b.txt", None, "../a.txt")])):
            self.assertEqual(self.refused(path), "link")

    def test_what_is_one_archive(self):
        for name in ("a.zip", "a.rar", "a.r00", "a.part1.rar", "a.part2.rar", "s.7z.001", "s.7z.002"):
            self.put(name, b"")
        one = lambda *names: os.path.basename(after.one_archive([os.path.join(self.dir, n) for n in names]))
        self.assertEqual((one("a.zip"), one("a.rar"), one("a.r00"), one("a.part2.rar"), one("s.7z.002", "s.7z.001")),
                         ("a.zip", "a.rar", "a.rar", "a.part1.rar", "s.7z.001"))
        self.assertEqual((one("a.zip", "a.rar"), one("setup.x64"), one("b.r00"), one("movie.mp4")), ("", "", "", ""))

    def test_the_download_that_finishes_last_unpacks(self):
        whole, data = self.volumes()
        served = {f"/m.part{i + 1}.rar".encode()[1:]: d for i, d in enumerate(data)}
        server = ftpserver.Server(served, slow=0.3)
        self.addCleanup(server.close)
        m = manager.Manager({"folder": self.dir, "sort": "on", "at_once": "1", "unpack": "on"})
        self.addCleanup(m.close)
        calls, real = [], after.unpack
        with mock.patch.object(after, "unpack", lambda *a: calls.append(a[0]) or real(*a)):
            for name in served:
                m.look_up(server.url(name.decode()))
            with m.lock:
                ids = [m.add(server.url(name.decode()))["id"] for name in served]
            end = time.time() + 40
            while time.time() < end and not any(m._task(i)["unpacked"] for i in ids):
                time.sleep(0.05)
        done = [m._task(i)["unpacked"] for i in ids if m._task(i)["unpacked"] is not None]
        self.assertEqual((len(calls), len(done)), (1, 1))
        self.assertEqual(self.read(os.path.join(done[0], "b.bin")), whole)


if __name__ == "__main__":
    unittest.main()
