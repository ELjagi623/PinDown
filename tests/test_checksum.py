"""Checks the checksums that a user pastes: reading them, downloads that match or not, and the sheet for finished files.
Run: python tests/test_checksum.py"""
import contextlib
import hashlib
import io
import os
import sys
import time
import unittest
from unittest import mock

import test_core as T
import test_manager as M
from app import after, checksum, cli, core, extra, window

SHA, MD5 = T.SHA, hashlib.md5(T.DATA).hexdigest()
BAD = "0" * 64
ALL = {k: hashlib.new(k, T.DATA).hexdigest() for k in ("md5", "sha1", "sha256", "sha512")}


class Reading(unittest.TestCase):
    def test_what_is_recognised(self):
        for kind, value in ALL.items():
            for text in (value, "  " + value.upper() + " \r\n", f"{kind}:{value}", f"{kind.upper()}: {value}", f"{value}  file.bin",
                         f"{value} *dir/file.bin", f"{kind.upper()} (file.bin) = {value}"):
                self.assertEqual(checksum.read(text), f"{kind}:{value}", text)
        self.assertEqual(checksum.read(f"SHA-256: {SHA}"), "sha256:" + SHA)
        self.assertEqual(checksum.read(""), "")
        self.assertEqual(checksum.read(" \n "), "")

    def test_the_line_of_this_file(self):
        many = f"# sums\n{BAD}  other.zip\n{SHA}  File.BIN\n{'1' * 64}  third.zip\n"
        self.assertEqual(checksum.read(many, ["file.bin"]), "sha256:" + SHA)
        self.assertEqual(checksum.read(f"MD5: {MD5}\nSHA256: {SHA}", ["file.bin"]), "sha256:" + SHA)
        self.assertEqual(checksum.read(f"{SHA}  renamed.bin", ["file.bin"]), "sha256:" + SHA)     # one line alone
        for text, key in ((many, "checksum_no_line"), (f"{BAD}\n{SHA}", "checksum_no_line"), ("hello", "checksum_bad"),
                          (SHA[:-1], "checksum_bad"), ("md5:" + SHA, "checksum_bad"), (SHA + "g", "checksum_bad")):
            with self.assertRaises(checksum.Unreadable, msg=text) as e:
                checksum.read(text, ["nothing.iso"])
            self.assertEqual(str(e.exception), key, text)

    def test_the_file_may_go_while_it_is_read(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "f")
            with open(path, "wb") as f:
                f.write(T.DATA)
            h, moved = hashlib.sha256(), []
            with mock.patch.object(checksum, "CHUNK", 1 << 20):
                def move(done):
                    if not moved:
                        os.rename(path, path + ".moved")
                        os.remove(path + ".moved")
                        moved.append(done)
                self.assertTrue(checksum.feed(path, [h, None], progress=move))
            self.assertEqual(h.hexdigest(), SHA)


class Downloads(M.ManagerTests):
    """Only what is below; the others run in their own file."""

    def done(self, **k):
        return self.until(self.add(**k), "finished")

    def api(self):
        a = window.Api.__new__(window.Api)
        a._list = self.m
        return a

    def checked(self, a, id, text):
        r = a.checksum_start(id, text)
        end = time.time() + 30
        while time.time() < end and "ask" in r:
            s = a.checksum_state(r["ask"])
            if "sha256" in s or "error" in s:
                return s
            time.sleep(0.02)
        return r

    def test_match_and_every_kind(self):
        for kind, value in ALL.items():
            t = self.done(checksum=f"{kind}:{value}", name=kind + ".bin")
            self.assertEqual((t["check"], t["checksum"]), ("ok", f"{kind}:{value}"))
        self.assertEqual(self.done(name="none.bin")["check"], "")

    def test_a_mismatch_keeps_the_file_and_leaves_it_alone(self):
        self.settings["unpack"] = "on"
        with mock.patch.object(self.m, "_unpack") as unpack, mock.patch.object(after, "one_archive", lambda p: p[0]):
            t = self.done(checksum="sha256:" + BAD)
            self.assertEqual((t["status"], t["check"], t["error"], t["unpacked"]), ("finished", "mismatch", None, None))
            self.same_data(t["paths"][0])
            self.assertFalse(os.path.exists(t["paths"][0] + ".part"))
            time.sleep(0.6)
            self.assertEqual(unpack.call_count, 0)
            said = checksum.told(self.ended[0])
            self.assertEqual((said["status"], said["error"]["key"]), ("error", "checksum_differs"))
        # The value was typed wrong: corrected in the sheet, what was held back is done
        with mock.patch.object(self.m, "_unpack_finished") as unpack:
            r = self.checked(self.api(), t["id"], SHA)
            self.assertEqual((r["match"], r["sha256"], self.m._task(t["id"])["check"], unpack.call_count), (True, SHA, "ok", 1))

    def test_the_sheet(self):
        t = self.done()
        a, id = self.api(), t["id"]
        self.assertEqual(a.checksum_info(id), {"name": "file.bin", "value": "", "check": "", "again": True})
        r = self.checked(a, id, "")
        self.assertEqual((r["sha256"], r["match"], self.m._task(id)["check"]), (SHA, None, ""))
        self.assertEqual(self.checked(a, id, "nonsense"), {"error": {"key": "checksum_bad", "values": {}}})
        r = self.checked(a, id, "md5:" + "0" * 32)
        self.assertEqual((r["sha256"], r["match"], self.m._task(id)["check"]), (SHA, False, "mismatch"))
        os.remove(t["paths"][0])
        self.assertEqual(self.checked(a, id, SHA), {"error": {"key": "file_gone", "values": {}}})

    def test_cancelling_and_a_file_that_goes(self):
        t = self.done()
        a, real = self.api(), checksum.feed

        def slow(path, hashers, stopped, progress):
            def wait(done):
                progress(done)
                time.sleep(0.2)
            return real(path, hashers, stopped, wait)
        with mock.patch.object(checksum, "CHUNK", 1 << 19), mock.patch.object(checksum, "feed", slow):
            ask = a.checksum_start(t["id"], BAD)["ask"]
            time.sleep(0.3)
            s = a.checksum_state(ask)
            self.assertTrue(0 < s["done"] < s["total"], s)
            a.checksum_stop()
            time.sleep(0.6)
            self.assertEqual((a.checksum_state(ask)["done"] < s["total"], self.m._task(t["id"])["check"]), (True, ""))
            ask = a.checksum_start(t["id"], BAD)["ask"]
            time.sleep(0.3)
            os.remove(t["paths"][0])
            end = time.time() + 20
            while "error" not in a.checksum_state(ask) and time.time() < end:
                time.sleep(0.05)
            self.assertEqual((a.checksum_state(ask)["error"]["key"], self.m._task(t["id"])["check"]), ("file_gone", ""))

    def test_it_survives_a_restart(self):
        T.Site.slow = 0.004
        id = self.add(checksum="sha256:" + BAD)
        self.moving(id)
        self.m.close()
        T.Site.slow = 0
        self.m = self.open()
        t = self.until(id, "finished")
        self.assertEqual((t["checksum"], t["check"]), ("sha256:" + BAD, "mismatch"))
        self.m.close()
        self.m = self.open()
        self.assertEqual(self.m._task(id)["check"], "mismatch")

    def test_download_again_replaces_the_file_that_does_not_match(self):
        t = self.done(checksum="sha256:" + SHA)
        path = t["paths"][0]
        with open(path, "r+b") as f:
            f.write(b"damaged")
        self.assertFalse(self.checked(self.api(), t["id"], SHA)["match"])
        self.assertEqual(self.api().fetch_again(t["id"], 1, True), {"id": t["id"]})
        t = self.until(t["id"], "finished")
        self.assertEqual((t["paths"], t["check"], len(self.m.tasks)), ([path], "ok", 1))
        self.same_data(path)
        self.assertFalse(os.path.exists(os.path.splitext(path)[0] + " (1).bin"))

    def test_fetched_again_and_removed(self):
        t = self.done(checksum="md5:" + MD5)
        os.remove(t["paths"][0])
        self.m.fetch_again(t["id"])
        t = self.until(t["id"], "finished")
        self.assertEqual((t["checksum"], t["check"]), ("md5:" + MD5, "ok"))
        self.m.remove(t["id"])
        self.assertEqual(self.m.tasks, [])

    def test_a_newer_version_drops_the_old_value(self):
        t = self.done(checksum="sha256:" + SHA)
        q = self.m.queues.put("", {"name": "sync", "sync": "on"})
        self.m.enqueue(t["id"], q)
        t["version"] = "older"
        self.m.queue_start(q)
        t = self.until(t["id"], "finished")
        end = time.time() + 20
        while self.m._task(t["id"])["look"] and time.time() < end:
            time.sleep(0.05)
        t = self.until(t["id"], "finished")
        self.assertEqual((t["checksum"], t["check"]), ("", ""))

    def test_no_program_of_a_queue_after_a_mismatch(self):
        opened = []
        a = self.api()
        a._open_program, a._came_to_end = opened.append, False
        queue = {"id": "q", "program": "x.exe", "then": "nothing", "since": time.time() - 5}
        t = self.done(checksum="sha256:" + BAD)
        t["queue"] = "q"
        extra.Extra._queue_over(a, queue)
        self.assertEqual(opened, [])
        t["check"] = "ok"
        extra.Extra._queue_over(a, queue)
        self.assertEqual(opened, ["x.exe"])

    # ---- the console

    def run_cli(self, *words):
        out, err = io.StringIO(), io.StringIO()
        for s in (out, err):
            s.reconfigure = lambda **k: None
        with mock.patch.object(sys, "argv", ["pindown", *words]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main()
        return code, out.getvalue(), err.getvalue()

    def test_the_console(self):
        link = T.BASE + "/file.bin"
        with mock.patch.object(cli, "_others", lambda: None), mock.patch.object(cli, "_adapters", lambda: None):
            code, out, _ = self.run_cli(link, "-o", self.dir, "--no-phone", "--checksum", SHA.upper())
            self.assertEqual(code, 0, out)
            self.assertIn("The checksum matches.", out)
            os.remove(os.path.join(self.dir, "file.bin"))
            code, out, err = self.run_cli(link, "-o", self.dir, "--no-phone", "--checksum", "sha256:" + BAD)
            self.assertEqual(code, 1)
            self.assertIn("does not match", err)
            self.same_data(os.path.join(self.dir, "file.bin"))
            code, _, err = self.run_cli(link, "-o", self.dir, "--checksum", "abc")
            self.assertEqual((code, "not a checksum" in err), (1, True))


for name in dir(M.ManagerTests):                # its own tests do not run a second time here
    if name.startswith("test_") and name not in vars(Downloads):
        setattr(Downloads, name, None)
del M.ManagerTests

if __name__ == "__main__":
    unittest.main()
