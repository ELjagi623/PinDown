"""Checks the counting behind a netdisk download's connections (app/netdisk/strategy.py).

Run: python tests/test_netdisk_strategy.py
"""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.netdisk import strategy  # noqa: E402

MB = 1024 * 1024


class StrategyTests(unittest.TestCase):
    def test_connections_begin_in_steps(self):
        steps = [1]
        while steps[-1] < 512:
            steps.append(strategy.next_step(steps[-1], 512))
        self.assertEqual(steps, [1, 2, 4, 16, 256, 512])

        s = strategy.Strategy(512, 0)
        s.open(0.2)
        self.assertEqual(s.gate, 1)             # the one let in has not begun
        s.started = 1
        s.open(0.1)
        self.assertEqual(s.gate, 1)             # too soon
        s.open(0.2)
        self.assertEqual(s.gate, 2)
        s.open(10.3)
        self.assertEqual(s.gate, 4)             # nobody waits for ever

    def test_a_refusal_halves_but_not_below_what_is_served(self):
        s = strategy.Strategy(512, 0)
        s.refused(1, 10)
        self.assertEqual(s.cap, 256)
        s.refused(1.5, 10)                      # the same crowd being turned away: nothing new
        self.assertEqual(s.cap, 256)
        s.refused(10, 200)
        self.assertEqual(s.cap, 200)
        s.refused(100, 0)
        self.assertEqual(s.cap, 100)
        for now in (10 ** 4, 10 ** 5, 10 ** 6, 10 ** 7, 10 ** 8, 10 ** 9, 10 ** 10, 10 ** 11):
            s.refused(now, 0)
        self.assertEqual(s.cap, 1)

    def test_connections_that_do_not_come_about(self):
        s = strategy.Strategy(64, 0)
        for _ in range(7):
            s.failed(1, 0)
        self.assertEqual(s.cap, 64)             # the square root of 64 is what it takes
        s.failed(1, 0)
        self.assertEqual(s.cap, 32)
        t = strategy.Strategy(64, 0)
        for now in range(0, 80, 10):            # far apart: chance
            t.failed(now, 0)
        self.assertEqual(t.cap, 64)

    def run_seconds(self, s, now, got, speed, seconds, busy=None):
        for _ in range(seconds):
            now, got = now + 1, got + speed
            s.tick(now, got, s.cap if busy is None else busy)
        return now, got

    def test_more_are_tried_again_and_stay_only_if_faster(self):
        s = strategy.Strategy(64, 0)
        s.tick(0, 0, 0)
        s.refused(0, 0)
        self.assertEqual(s.cap, 32)
        now, got = self.run_seconds(s, 0, 0, 100, 1)
        self.assertEqual(s.cap, 32)             # it waits first
        now, got = self.run_seconds(s, now, got, 100, 1)
        self.assertEqual(s.cap, 64)             # the trial
        now, got = self.run_seconds(s, now, got, 200, 3)
        self.assertEqual((s.cap, s.trial), (64, None))

        s = strategy.Strategy(64, 0)
        s.tick(0, 0, 0)
        s.refused(0, 0)
        now, got = self.run_seconds(s, 0, 0, 100, 3)
        self.assertEqual(s.cap, 64)
        now, got = self.run_seconds(s, now, got, 100, 3)
        self.assertEqual((s.cap, s.trial), (32, None))
        now, got = self.run_seconds(s, now, got, 100, 2)
        self.assertEqual(s.cap, 32)             # and waits longer before the next one

    def test_a_refusal_ends_a_trial(self):
        s = strategy.Strategy(64, 0)
        s.tick(0, 0, 0)
        s.refused(0, 0)
        self.run_seconds(s, 0, 0, 100, 3)
        self.assertEqual(s.cap, 64)
        s.refused(3.5, 0)
        self.assertEqual((s.cap, s.trial), (16, None))

    def test_the_slow_ones_get_a_new_connection(self):
        s = strategy.Strategy(512, 0)
        fast = [(i, 1000, 10 ** 6, i) for i in range(10)]
        slow = [(100 + i, 10 + i, 10 ** 6, 100 + i) for i in range(6)]
        self.assertEqual(s.slow(2, fast + slow), [100, 101, 102])       # three at a time, the slowest
        self.assertEqual(s.slow(3, fast + slow), [])                    # not again so soon
        self.assertEqual(s.slow(4, fast + slow), [100])                 # four in ten seconds
        self.assertEqual(s.slow(13, fast + slow), [100, 101, 102])
        self.assertEqual(s.slow(24, fast + slow), [101, 102, 103])      # the same stretch only three times
        self.assertEqual(strategy.Strategy(8, 0).slow(2, fast + [(100, 10, 5, 100)]), [])      # it is nearly done
        self.assertEqual(strategy.Strategy(8, 0).slow(2, fast + [(100, 600, 10 ** 6, 100)]), [])

    def test_the_last_ones_are_compared_with_what_was_usual(self):
        s = strategy.Strategy(512, 0)
        self.assertEqual(s.slow(2, [(i, 1000, 10 ** 6, i) for i in range(10)]), [])
        self.assertEqual(s.slow(4, [(20, 40, 10 ** 5, 20), (21, 50, 10 ** 5, 21)]), [20, 21])
        self.assertEqual(s.slow(20, [(22, 40, 10 ** 5, 22)]), [22])

    def test_enough_pieces_and_not_more_connections_than_work(self):
        self.assertEqual(strategy.piece(1024 * MB, 512, 4 * MB), 256 * 1024)
        self.assertEqual(strategy.piece(100 * MB, 512, 448 * 1024), 128 * 1024)
        self.assertEqual(strategy.piece(5 * MB, 512, 256 * 1024), 256 * 1024)       # never longer than usual
        self.assertEqual(strategy.piece(100 * 1024 * MB, 512, 16 * MB), 16 * MB)
        self.assertEqual(strategy.useful(512, [(1024 * MB, 1024 * MB)], 8), 512)
        self.assertEqual(strategy.useful(512, [(10 * MB, 10 * MB)], 8), 40)
        self.assertEqual(strategy.useful(512, [(10 * MB, 100)], 8), 8)
        self.assertEqual(strategy.useful(4, [(10 * MB, 100)], 4), 4)
        self.assertEqual(strategy.useful(512, [(MB, MB)] * 1000, 8), 512)

    def test_a_mac_is_asked_for_more_open_files_or_gets_fewer_connections(self):
        class Limits:
            RLIMIT_NOFILE, RLIM_INFINITY = 8, -1

            def __init__(self, soft, hard):
                self.soft, self.hard = soft, hard

            def getrlimit(self, what):
                return self.soft, self.hard

            def setrlimit(self, what, limits):
                self.soft = limits[0]

        for soft, hard, wanted, connections, then in ((256, -1, 512, 512, 2112), (256, 256, 512, 48, 256), (256, 1024, 512, 240, 1024),
                                                      (10240, -1, 512, 512, 10240)):
            limits = Limits(soft, hard)
            with mock.patch.object(strategy, "os", types.SimpleNamespace(name="posix")), mock.patch.dict(sys.modules, resource=limits):
                self.assertEqual((strategy.room(wanted), limits.soft), (connections, then), (soft, hard))

    def test_the_computer_can_hold_them(self):
        self.assertTrue(32 <= strategy.room(512) <= 512)
        self.assertEqual(strategy.room(8), 8)


if __name__ == "__main__":
    unittest.main()
