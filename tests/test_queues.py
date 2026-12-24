"""Checks queues, their clock, synchronisation, the allowance, types of the user, other places and names, and the look of a virus
scanner.  Run: python tests/test_queues.py"""
import json
import os
import sys
import time
import unittest
from unittest import mock

import test_core as T
import test_manager as M
from app import after, core, kinds, manager, queues

DAY = 86400


def at(day, clock):
    """A moment in the week of Monday, 7 December 2026."""
    return time.mktime((2026, 12, 6 + day, *map(int, clock.split(":")), 0, 0, 0, -1))


class ClockTests(unittest.TestCase):
    def queue(self, now, **values):
        self.q = queues.Queues()
        with mock.patch.object(queues.time, "time", lambda: now):
            self.id = self.q.put("", {"name": "Night", "on": "on", **values})
        return lambda t: [(w, x["id"] == self.id) for w, x in self.q.tick(t)]

    def test_it_starts_and_stops_by_the_clock(self):
        tick = self.queue(at(1, "12:00"), begin="01:00", end="07:30")
        self.assertEqual(tick(at(1, "12:01")), [], "the time that is over does not count")
        self.assertEqual(self.q.coming(at(1, "12:01")), at(2, "01:00"))
        self.assertEqual(tick(at(2, "00:59")), [])
        self.assertEqual(tick(at(2, "01:00")), [("start", True)])
        self.assertEqual(tick(at(2, "05:00")), [("start", True)], "the computer was switched on later")
        self.assertEqual(tick(at(2, "08:00")), [], "the time is over")
        self.q.start(self.id, at(2, "01:00"))
        self.assertEqual((tick(at(2, "07:29")), tick(at(2, "07:30"))), ([], [("stop", True)]))
        self.q.stop(self.id)
        self.assertEqual((tick(at(2, "07:31")), tick(at(3, "01:00"))), ([], [("start", True)]))

    def test_without_an_end_it_is_not_begun_much_later(self):
        tick = self.queue(at(1, "12:00"), begin="01:00")
        self.assertEqual((tick(at(2, "01:59")), tick(at(2, "02:01"))), ([("start", True)], []))

    def test_only_on_its_days(self):
        tick = self.queue(at(1, "12:00"), begin="01:00", days="67")
        self.assertEqual(([bool(tick(at(d, "01:00"))) for d in range(2, 8)]), [False, False, False, False, True, True])
        self.assertEqual(self.q.coming(at(1, "12:00")), at(6, "01:00"))
        self.q.put(self.id, {"days": ""})
        self.assertIsNone(self.q.coming(at(1, "12:00")))

    def test_over_midnight(self):
        tick = self.queue(at(1, "12:00"), begin="23:00", end="06:00")
        self.assertEqual(tick(at(2, "03:00")), [("start", True)])
        self.q.start(self.id, at(1, "23:00"))
        self.assertEqual((tick(at(2, "05:59")), tick(at(2, "06:00"))), ([], [("stop", True)]))

    def test_a_synchronisation_comes_back(self):
        tick = self.queue(at(1, "00:00"), begin="08:00", end="13:00", sync="on", every="2")
        self.q.start(self.id, at(1, "08:00"))
        self.assertFalse(self.q.over(self.id, at(1, "08:10")))
        self.assertFalse(self.q.active(self.id))
        self.assertEqual((tick(at(1, "10:09")), tick(at(1, "10:10"))), ([], [("start", True)]))
        self.q.start(self.id, at(1, "12:10"))
        self.assertTrue(self.q.over(self.id, at(1, "12:20")), "the next round would come after the end")

    def test_only_what_is_allowed(self):
        self.queue(at(1, "00:00"), begin="25:00", then="format", at_once="99", tries="-1")
        self.assertEqual([self.q.get(self.id)[k] for k in ("begin", "then", "at_once", "tries")], ["01:00", "nothing", "2", "3"])
        self.assertEqual(self.q.put("", {"name": "  "}), "")

    @unittest.skipUnless(core.WINDOWS, "Windows only")
    def test_the_timer_that_wakes_the_computer(self):
        q = queues.Queues()
        q.wake(time.time() + 0.5)
        k = queues.ctypes.WinDLL("kernel32")
        self.assertEqual(k.WaitForSingleObject(q._alarm[1], 0), 258)
        self.assertEqual(k.WaitForSingleObject(q._alarm[1], 3000), 0)
        q.wake(None)


class QueueTests(M.ManagerTests):
    """With the helpers of ManagerTests; its own tests do not run again here."""

    def test_nothing_begins_before_the_queue(self):
        q = self.m.queues.put("", {"name": "Night", "at_once": "1"})
        ids = [self.add(f"/file.bin?{n}", name=f"{n}.bin", queue=q) for n in "abc"]
        time.sleep(1)
        self.assertEqual([self.m._task(i)["status"] for i in ids], ["waiting"] * 3)
        self.assertEqual((self.m.moving(), self.m.busy()), (False, False))
        self.m.resume(ids[1])                           # one by hand
        self.until(ids[1], "finished")
        self.assertEqual(self.m._task(ids[0])["status"], "waiting")
        said = []
        self.m.on_queue = said.append
        T.Site.slow, most = M.SLOW / 4, 0
        self.m.queue_start(q)
        end = time.time() + 60
        while time.time() < end and any(self.m._task(i)["status"] != "finished" for i in ids):
            most = max(most, len(self.m.jobs))
            time.sleep(0.02)
        self.assertEqual(most, 1)
        time.sleep(1)
        self.assertEqual(([x["name"] for x in said], self.m.queues.active(q)), (["Night"], False))

    def test_stopping_a_queue_is_no_pause(self):
        q = self.m.queues.put("", {"name": "Night"})
        id = self.add(queue=q)
        T.Site.slow = M.SLOW
        self.m.queue_start(q)
        self.moving(id)
        self.m.queue_stop(q)
        end = time.time() + 15
        while self.m.jobs and time.time() < end:
            time.sleep(0.05)
        t = self.m._task(id)
        self.assertEqual((t["status"], t["done"] > 0), ("waiting", True))
        time.sleep(1)
        self.assertEqual(t["status"], "waiting")
        T.Site.slow = 0
        self.m.queue_start(q)
        self.same_data(self.until(id, "finished")["paths"][0])
        other = self.add(name="x.bin", queue=q)
        self.m.queue_remove(q)
        self.assertEqual((self.m._task(other)["status"], self.m._task(other)["queue"]), ("paused", ""))

    def test_what_fails_is_tried_again_after_the_others(self):
        q = self.m.queues.put("", {"name": "Night", "at_once": "1", "tries": "1"})
        self.m.PAUSE = 0.5
        good, bad = self.add(name="good.bin", queue=q), self.add("/file.bin?bad", name="bad.bin", queue=q)
        self.m.found.clear()
        T.Site.expired = {"/file.bin?bad"}
        self.m.queue_start(q)
        t = self.until(bad, "error")
        self.assertEqual((t["tries"], t["error"]["key"], self.m._task(good)["status"]), (1, "denied", "finished"))

    def test_a_synchronisation_only_fetches_what_is_new(self):
        q = self.m.queues.put("", {"name": "Daily", "sync": "on"})
        id = self.add()
        first = self.until(id, "finished")["paths"][0]
        self.m.enqueue(id, q)
        T.Site.asked = []
        self.m.queue_start(q)
        end = time.time() + 20
        while self.m.queues.active(q) and time.time() < end:
            time.sleep(0.05)
        t = self.m._task(id)
        self.assertEqual((t["status"], t["look"], sum(hi - lo + 1 for lo, hi in T.Site.asked) < 1000), ("finished", False, True))
        with open(first, "wb") as f:
            f.write(b"old")
        t["version"] = ["older"]
        self.m.queue_start(q)
        end = time.time() + 30
        while self.m.queues.active(q) and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(self.m._task(id)["paths"], [first], "it takes the place of the old one")
        self.same_data(first)

    def test_the_allowance(self):
        self.settings["allowance"] = "1/2"
        T.Site.slow = M.SLOW / 2
        id = self.add()
        end = time.time() + 30
        while (not self.m.empty or self.m.jobs) and time.time() < end:
            time.sleep(0.05)
        t = self.m._task(id)
        self.assertEqual(t["status"], "waiting")
        self.assertTrue(1e6 <= t["done"] < 4e6, t["done"])
        self.assertAlmostEqual(self.m.empty, time.time() + 7200, delta=60)
        time.sleep(1)
        self.assertEqual((t["status"], len(self.m.jobs)), ("waiting", 0))
        self.m.close()
        self.m = self.open()                            # not forgotten when PinDown is started again
        time.sleep(1)
        self.assertEqual(self.m._task(id)["status"], "waiting")
        T.Site.slow = 0
        self.settings["allowance"] = "0"
        self.same_data(self.until(id, "finished")["paths"][0])

    def test_a_file_of_the_same_name(self):
        a = self.until(self.add(name="a.bin"), "finished")["paths"][0]
        b = self.until(self.add(name="a.bin"), "finished")["paths"][0]
        self.assertEqual(os.path.basename(b), "a (2).bin" if os.path.exists(os.path.join(self.dir, "a (2).bin")) else "a (1).bin")
        with open(a, "wb") as f:
            f.write(b"x")
        self.settings["again"] = "replace"
        self.assertEqual(self.until(self.add(name="a.bin"), "finished")["paths"], [a])
        self.same_data(a)

    def test_types_of_the_user(self):
        self.m.close()
        self.m = self.open()
        kinds.usual.set([{"id": "Lectures", "types": "pdf .PPTX", "sites": "*.edu.cn"}, {"id": "video", "folder": os.path.join(self.dir, "Films")},
                         {"id": "Local", "sites": "127.0.0.1", "folder": "Mine"}])
        named = lambda n: [core.RemoteFile("", n, 5)]
        self.assertEqual([self.m.category(u, named(n), "") for u, n in (("https://a.edu.cn/x", "a.pdf"), ("https://a.edu.cn/x", "a.zip"), ("https://b.org/x", "b.pptx"),
                          ("https://b.org/x", "b.mkv"), ("https://b.org/", "b"))], ["Lectures", "compressed", "Lectures", "video", "other"])
        self.assertEqual([self.m.folder_for(c) for c in ("Lectures", "video", "music", "other")],
                         [os.path.join(self.dir, "Lectures"), os.path.join(self.dir, "Films"), os.path.join(self.dir, "Music"), self.dir])
        t = self.until(self.add(), "finished")
        self.assertEqual((t["category"], t["paths"]), ("Local", [os.path.join(self.dir, "Mine", "file.bin")]))
        self.assertEqual([k["id"] for k in kinds.Kinds(kinds.usual.path).all][-3:], ["Lectures", "Local", "other"])
        kinds.usual = kinds.Kinds()

    def test_other_places_and_names(self):
        T.Site.slow = M.SLOW
        id = self.add()
        self.moving(id)
        there = os.path.join(self.dir, "elsewhere")
        done = self.m._task(id)["done"]
        self.m.place(id, there)
        self.m.place(id, name="b:c.bin")
        T.Site.slow = 0
        t = self.until(id, "finished")
        self.assertEqual(t["paths"], [os.path.join(there, "b_c.bin")])
        self.same_data(t["paths"][0])
        self.assertLess(t["pc"], len(T.DATA) * 1.1)
        self.assertGreater(done, 0)
        self.assertEqual([n for n in os.listdir(self.dir) if "file" in n], [])
        with open(os.path.join(self.dir, "b_c.bin"), "w"):
            pass
        self.m.place(id, self.dir)
        self.assertEqual(self.m._task(id)["paths"], [os.path.join(self.dir, "b_c (2).bin")])
        self.m.place(id, name="B_C (2).bin")            # only capitals
        self.assertIn("B_C (2).bin", os.listdir(self.dir))
        os.remove(self.m._task(id)["paths"][0])
        with self.assertRaises(core.UserError) as e:
            self.m.place(id, there)
        self.assertEqual(e.exception.key, "file_gone")

    def test_the_date_of_the_server(self):
        self.settings["server_time"] = "on"
        id = self.add()
        self.m.pause(id)
        self.until(id, "paused", "finished")
        for _, files in self.m.found.values():
            files[0].modified = 1_000_000_000
        self.m.resume(id)
        t = self.until(id, "finished")
        if t["took"]:
            self.assertEqual(int(os.path.getmtime(t["paths"][0])), 1_000_000_000)

    def test_a_scanner(self):
        self.settings.update(scan="own", scan_program=sys.executable,
                             scan_arguments='-c "import sys; sys.exit(\'bad\' in sys.argv[1])" "[File]"')
        ids = [self.add(f"/file.bin?{n[0]}", name=n) for n in ("good.bin", "bad & calc.bin")]
        for id, said in zip(ids, ("clean", "threat")):
            self.until(id, "finished")
            end = time.time() + 20
            while self.m._task(id)["scan"] == "scanning" and time.time() < end:
                time.sleep(0.05)
            self.assertEqual(self.m._task(id)["scan"], said)
        time.sleep(0.5)
        self.assertEqual([e["title"] for e in self.ended if e["status"] == "threat"], ["bad & calc.bin"])
        self.settings["scan_program"] = os.path.join(self.dir, "none.exe")
        self.assertEqual(after.scan([__file__], self.settings), "failed")

    def test_words_about_a_download(self):
        id = self.add(name="n.bin")
        self.m.say(id, " for the seminar ")
        self.until(id, "finished")
        self.m.close()
        self.m = self.open()
        self.assertEqual(self.m._task(id)["note"], "for the seminar")


for name in dir(M.ManagerTests):
    if name.startswith("test_") and name not in vars(QueueTests):
        setattr(QueueTests, name, None)

if __name__ == "__main__":
    unittest.main()
