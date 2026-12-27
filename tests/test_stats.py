"""Checks the totals over time: nothing is counted twice, also across pause, restart and crash.  Run: python tests/test_stats.py"""
import json
import os
import shutil
import tempfile
import time
import types
import unittest

import test_core as T
import test_manager as M
from app import core, stats, steam


def task(id="a", pc=0, phone=0, **more):
    return {"id": id, "pc": pc, "phone": phone, "devices": {}, "status": "running", "saved": 0, "took": 0, "added": time.time(), "ended": None, **more}


class TotalsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "stats.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def total(self, s, key="bytes"):
        return s.view()["all"][key]

    def test_only_what_is_new_counts(self):
        s = stats.Totals(self.path)
        for got in (10, 40, 40, 0, 30, 100):        # taken up again, a download says for a moment that it has nothing
            s.count(task(pc=got))
        self.assertEqual(self.total(s), 100)

    def test_bytes_moved_from_one_device_to_another_do_not_count_again(self):
        s = stats.Totals(self.path)
        s.count(task(pc=10, phone=90))
        s.count(task(pc=60, phone=40))
        self.assertEqual((self.total(s), self.total(s, "other")), (100, 90))

    def test_other_connections_of_this_computer_are_this_computer(self):
        s = stats.Totals(self.path)
        s.count(task(pc=10, phone=30, devices={"pc": {"bytes": 10}, "nic:1": {"bytes": 20}, "usb1": {"bytes": 10}}))
        self.assertEqual((self.total(s), self.total(s, "other")), (40, 10))

    def test_a_crash_counts_nothing_twice_and_nothing_is_lost(self):
        s = stats.Totals(self.path)
        s.count(task(pc=50))
        s.save()
        s.count(task(pc=80))                        # never written
        s = stats.Totals(self.path, [task(pc=80)])
        self.assertEqual(self.total(s), 50)
        s.count(task(pc=80))                        # what the pieces on the disk say
        self.assertEqual(self.total(s), 80)

    def test_time_saved_once_when_finished_and_not_the_same_minutes_twice(self):
        s, now = stats.Totals(self.path), time.time()
        s.count(task("a", pc=1, saved=500.5))       # not finished: nothing to be told yet
        self.assertEqual(self.total(s, "saved"), 0)
        a = task("a", pc=1, saved=100, status="finished", took=60, ended=now)
        s.count(a)
        s.count(a)
        self.assertEqual(self.total(s, "saved"), 100)
        s.count(task("b", pc=1, saved=100, status="finished", took=60, ended=now + 30))     # half of it ran beside the first
        self.assertEqual(self.total(s, "saved"), 150)
        s.count(task("c", pc=1, saved=100, status="finished", took=60, ended=now + 500))
        self.assertEqual(self.total(s, "saved"), 250)

    def test_the_list_seeds_the_totals_once(self):
        then = time.time() - 40 * 86400
        tasks = [task("a", pc=5, phone=5, status="finished", ended=then, added=then, saved=90, took=10), task("b", pc=7), task("c")]
        s = stats.Totals(self.path, tasks)
        s.save()
        s = stats.Totals(self.path, tasks)
        for t in tasks:
            s.count(t)
        v = s.view()
        self.assertEqual((v["all"]["bytes"], v["all"]["other"], v["all"]["saved"]), (17, 5, 90))
        self.assertEqual(s.months[stats.month(then)]["bytes"], 10)
        self.assertLess(v["since"], then + 1)

    def test_months(self):
        s = stats.Totals(self.path)
        jan, feb = time.mktime((2027, 1, 5, 12, 0, 0, 0, 0, -1)), time.mktime((2027, 2, 5, 12, 0, 0, 0, 0, -1))
        s.count(task("a", pc=1), time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1)))
        s.count(task("b", pc=2), jan)
        self.assertEqual([s.view(jan)[k]["bytes"] for k in ("month", "last", "all")], [2, 1, 3])
        self.assertEqual([s.view(feb)[k]["bytes"] for k in ("month", "last")], [0, 2])

    def test_reset_does_not_count_the_list_again(self):
        s = stats.Totals(self.path)
        s.count(task(pc=10))
        s.reset()
        s.count(task(pc=10))
        self.assertEqual(self.total(s), 0)
        s.count(task(pc=15))
        self.assertEqual(self.total(s), 5)

    def test_a_newer_file_in_the_same_place(self):
        s = stats.Totals(self.path)
        s.count(task(pc=10))
        for version, got in ((["2"], 4), (["2"], 10)):      # paused in between: the same file
            s.anew("a", version)
            s.count(task(pc=got))
        self.assertEqual(self.total(s), 20)

    def test_a_damaged_file_and_steam(self):
        with open(self.path, "w") as f:
            f.write("{")
        s = stats.Totals(self.path, [task(pc=3)])
        s.guest(10, 20)
        s.guest(0, 0)
        self.assertEqual((self.total(s), self.total(s, "other")), (33, 20))


class SteamTotalsTests(unittest.TestCase):
    def test_what_goes_through_the_gate(self):
        got = []
        s = steam.Steam(lambda: "auto", client=object(), count=lambda *a: got.append(a))
        for shares in ({"pc": 10, "usb1": 5}, {"pc": 30, "usb1": 25}, {"pc": 30}, {"pc": 31, "usb1": 4}):      # it left and came back
            s.gate = types.SimpleNamespace(shares=lambda: dict(shares))
            s._tally()
        self.assertEqual([sum(x) for x in zip(*got)], [31, 29])


class ManagerTotalsTests(unittest.TestCase):
    """The same through the real list, against the server of test_core.py."""
    setUp, tearDown, open, add, until, moving = (getattr(M.ManagerTests, n) for n in ("setUp", "tearDown", "open", "add", "until", "moving"))

    def counted(self):
        return self.m.totals.view()["all"]["bytes"]

    def test_pause_restart_and_resume(self):
        T.Site.delay = M.SLOW
        id = self.add()
        self.moving(id)
        self.m.pause(id)
        self.until(id, "paused")
        half = self.counted()
        self.assertTrue(0 < half <= len(T.DATA))
        self.m.close()
        self.m = self.open()
        self.assertEqual(self.counted(), half)
        T.Site.delay = 0
        self.m.resume(id)
        self.until(id, "finished")
        self.assertEqual(self.counted(), len(T.DATA))
        self.m.close()
        self.m = self.open()
        self.assertEqual(self.counted(), len(T.DATA))

    def test_clearing_the_list_keeps_the_totals_and_again_counts_again(self):
        id = self.add()
        self.until(id, "finished")
        self.m.remove(id, patience=30)
        self.m.close()
        self.m = self.open()
        self.assertEqual((self.counted(), self.m.totals.seen), (len(T.DATA), {}))
        self.until(self.add(), "finished")
        self.assertEqual(self.counted(), 2 * len(T.DATA))

    def test_removed_while_it_runs(self):
        T.Site.delay = M.SLOW
        id = self.add()
        self.moving(id)
        self.m.remove(id)
        self.assertGreater(self.counted(), 0)


if __name__ == "__main__":
    unittest.main()
