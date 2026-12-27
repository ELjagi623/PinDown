"""Checks finished downloads whose files were deleted or moved: what is said about them, and fetching them again in the same
entry.  Run: python tests/test_gone.py"""
import os
import time
import unittest
from unittest import mock

import test_core as T
import test_manager as M
import test_places as P
from app import core, gone, sites, window


def missing_drive():
    if not core.WINDOWS:
        return "/Volumes/no such drive"
    return next(c for c in "QRXYZVW" if not os.path.exists(c + ":\\")) + ":\\"


class GoneTests(M.ManagerTests):
    """Only what is below; the others run in their own file."""

    def done(self, **k):
        return self.until(self.add(**k), "finished")

    def api(self):
        a = window.Api.__new__(window.Api)
        a._list = self.m
        return a

    def test_the_same_entry_under_the_same_name(self):
        t = self.done(name="paper.pdf", category="documents")
        id, path = t["id"], t["paths"][0]
        counted = self.m.totals.view()["all"]["bytes"]
        self.assertIsNone(self.m.fetch_again(id), "nothing is missing")
        os.remove(path)
        self.assertEqual(self.m.fetch_again(id), id)
        t = self.until(id, "finished")
        self.assertEqual((t["paths"], t["title"], len(self.m.tasks), t["redo"] if "redo" in t else None), ([path], "paper.pdf", 1, None))
        self.same_data(path)
        self.assertEqual(self.m.totals.view()["all"]["bytes"], counted + len(T.DATA))

    def test_the_number_in_a_name_stays_and_nothing_is_overwritten(self):
        other = os.path.join(self.dir, "file.bin")
        with open(other, "wb") as f:
            f.write(b"mine")
        t = self.done()
        self.assertEqual(os.path.basename(t["paths"][0]), "file (1).bin")
        os.remove(t["paths"][0])
        os.remove(other)
        self.m.fetch_again(t["id"])
        t = self.until(t["id"], "finished")
        self.assertEqual(t["paths"], [os.path.join(self.dir, "file (1).bin")])
        # Something else lies at the old place by now, under the name the download had at first
        os.remove(t["paths"][0])
        with open(other, "wb") as f:
            f.write(b"mine")
        t["renamed"], t["paths"] = None, [other + ".moved-away"]
        self.m.fetch_again(t["id"])
        t = self.until(t["id"], "finished")
        with open(other, "rb") as f:
            self.assertEqual(f.read(), b"mine")
        self.same_data(t["paths"][0])

    def test_an_address_that_does_not_answer_changes_nothing(self):
        t = self.done()
        os.remove(t["paths"][0])
        before = dict(t)
        T.Site.expired = {"/file.bin"}
        with self.assertRaises(core.UserError) as e:
            self.m.fetch_again(t["id"])
        self.assertEqual((e.exception.key, self.m._task(t["id"])), ("denied", before))
        self.assertEqual(self.api().fetch_again(t["id"]), {"error": {"key": "denied", "values": {}}})
        T.Site.expired = set()
        self.assertEqual(self.api().fetch_again(t["id"]), {"id": t["id"]})
        self.same_data(self.until(t["id"], "finished")["paths"][0])

    def test_a_check_that_was_cancelled_starts_nothing(self):
        t = self.done()
        os.remove(t["paths"][0])
        a = self.api()
        a.fetch_stop(7)
        self.assertEqual(a.fetch_again(t["id"], 7), {"id": None})
        self.assertEqual(self.m._task(t["id"])["status"], "finished")

    def test_a_new_address_for_one_that_is_gone(self):
        t = self.done()
        path = t["paths"][0]
        os.remove(path)
        self.m.look_up(T.BASE + "/signed")
        t["page"], t["link"] = T.BASE + "/page", T.BASE + "/old.bin"
        self.assertEqual(self.m.expect(t["id"]), T.BASE + "/page")
        self.assertEqual(self.m.continues([core.RemoteFile("", "x.bin", len(T.DATA))]), t["id"], "from its page, by the browser")
        self.m.relink(t["id"], T.BASE + "/signed")
        t = self.until(t["id"], "finished")
        self.assertEqual((t["paths"], len(self.m.tasks)), ([path], 1))
        self.same_data(path)

    def test_a_drive_that_is_not_there(self):
        t = self.done()
        t["folder"] = os.path.join(missing_drive(), "films")
        t["paths"] = [os.path.join(t["folder"], "file.bin")]
        self.assertTrue(gone.away(t["paths"][0]))
        self.assertFalse(gone.away(self.dir))
        self.assertFalse(gone.lost(t))
        T.Site.asked = []
        with self.assertRaises(core.UserError) as e:
            self.m.fetch_again(t["id"])
        self.assertEqual((e.exception.key, T.Site.asked, t["status"]), ("gone_away_text", [], "finished"))
        self.assertTrue(self.api().gone([t["id"]], "open")["items"][0]["drive"])

    def test_what_is_said(self):
        a = self.api()
        t = self.done()
        self.assertIsNone(a.gone([t["id"]], "open"))
        got = os.path.join(self.dir, "photo.jpg")
        r = self.m.received([got], "photo.jpg", self.dir, 3, "Mum")["id"]
        one = a.gone([t["id"], r], "move")["items"]
        self.assertEqual([(x["id"], x["again"], x["source"]) for x in one], [(r, False, "Mum")])
        self.assertIsNone(self.m.fetch_again(r), "there is no address")
        self.assertIsNone(a.gone([t["id"], r], "copy"), "what is there is copied")
        # an archive that was unpacked and then deleted
        folder = os.path.join(self.dir, "unpacked")
        os.mkdir(folder)
        os.remove(t["paths"][0])
        t["unpacked"] = folder
        self.assertIsNone(a.gone([t["id"]], "open"))
        self.assertIsNone(a.gone([t["id"]], "show"))
        self.assertTrue(a.gone([t["id"]], "rename")["items"][0]["unpacked"])
        with mock.patch.object(window, "_open") as open_:
            self.assertIsNone(a.open_file(t["id"]))
            self.assertIsNone(a.show_file(t["id"]))
        self.assertEqual(open_.call_args_list, [mock.call(folder)] * 2)
        self.m.settings["unpack"] = "on"
        self.m.fetch_again(t["id"])
        self.assertEqual(self.until(t["id"], "finished")["unpacked"], folder)

    def test_only_what_is_missing_is_fetched(self):
        P.Hub.repos = {"Org/Net": {P.A: {"config.json": b"{}", "model.safetensors": P.BIG, "vocab.txt": b"v" * 300}}}
        P.Hub.now, P.Hub.asked, P.Hub.slow = {"Org/Net": P.A}, [], 0
        for p in (mock.patch.object(core, "web_open", P.stand_in), mock.patch.object(sites, "SCOPE_WEB", P.BASE)):
            p.start()
            self.addCleanup(p.stop)
        self.settings["helpers"] = "off"
        self.m.look_up("https://huggingface.co/Org/Net")
        t = self.until(self.m.add("https://huggingface.co/Org/Net")["id"], "finished")
        paths, size = list(t["paths"]), t["size"]
        self.assertEqual(len(paths), 3)
        os.remove(paths[1])
        with open(paths[0], "wb") as f:
            f.write(b"changed by the user")
        a = self.api()
        item = a.gone([t["id"]], "show")["items"][0]
        self.assertEqual((item["missing"], item["count"]), (1, 3))
        self.assertIsNone(a.gone([t["id"]], "copy"))
        self.m.fetch_again(t["id"])
        self.assertEqual(self.m._task(t["id"])["redo"]["names"], [t["names"][1]])
        t = self.until(t["id"], "finished")
        self.assertEqual((t["paths"], t["size"], t["done"], len(self.m.tasks)), (paths, size, size, 1))
        self.assertTrue(all(os.path.exists(p) for p in paths))
        with open(paths[0], "rb") as f:
            self.assertEqual(f.read(), b"changed by the user")
        # taken off the list while it runs again: what was there stays
        os.remove(paths[1])
        self.settings["at_once"] = "0"          # so that it is taken off before it begins
        self.m.fetch_again(t["id"])
        self.m.remove(t["id"])
        time.sleep(0.5)
        self.assertEqual([os.path.exists(p) for p in paths], [True, False, True])
        self.assertFalse(os.path.exists(os.path.splitext(paths[0])[0] + " (1).json"))


for name in dir(M.ManagerTests):                # its own tests do not run a second time here
    if name.startswith("test_") and name not in vars(GoneTests):
        setattr(GoneTests, name, None)
del M.ManagerTests

if __name__ == "__main__":
    unittest.main()
