# SPDX-License-Identifier: AGPL-3.0-or-later
"""How many connections a netdisk download opens, and what becomes of that number, as GeZi-downloader does it; see NOTICE.md.

The netdisks slow every connection down but take many of them, so the default number of the netdisk is opened at once (in a few
quick steps) instead of being found by trying. What the site refuses halves the number; later it is doubled again while that makes
the download faster. This file only counts and decides: `core.Download` opens and closes the connections and takes the time."""
import ctypes
import math
import os
from collections import deque

GRAIN = 64 * 1024               # as core.GRAIN
PIECES = 20000                  # as core.PIECES

# GeZi SlowStartGate.cs and DownloadService.cs: 1, 2, 4, 16, 256, all; the first eight start 25 ms apart (see Strategy)
STEP, STEP_LATE = 0.15, 10      # seconds between steps once those let in have taken work, and after which it goes on anyway

# GeZi H2ChunkTransport.cs, the HTTP/1.1 route: what is refused, and the way back
TICK = 1                        # seconds of one measurement
TRIAL = 3                       # measurements before it is said whether more connections were faster
# GeZi DownloadService.Chunking.cs, PreemptRound, and SpeedReconnectGovernor.cs: a connection far slower than the others
LOOK = 2                        # seconds between two looks
SLOW = 0.5                      # of the median speed of one connection
AT_ONCE = 3                     # connections replaced at one look
WINDOW, IN_WINDOW = 10, 4       # no more than this many replacements in so many seconds
AGAIN = 3                       # times the same stretch gets a new connection
SOON_DONE = 1                   # seconds: what is done sooner than this is not worth a new connection
CROWD = 8                       # with fewer connections left, their median says little: the last one of a larger number counts


def least_piece(size):
    """GeZi ChunkSplitter: a file is not cut smaller than this."""
    return 512 * 1024 if size < 8 * 1024 * 1024 else 256 * 1024 if size < 64 * 1024 * 1024 else 128 * 1024


def piece(size, connections, usual):
    """How long the pieces of a file are, so that there is enough for all connections (eight for each, as GeZi cuts)."""
    if size <= 0:
        return usual
    wanted = -(-size // (connections * 8) // GRAIN) * GRAIN
    return min(usual, max(wanted, least_piece(size), -(-size // PIECES // GRAIN) * GRAIN))


def useful(connections, files, floor):
    """No more connections than there is work for (GeZi ChunkSplitter.UsefulConcurrency), but never fewer than `floor`.
    `files`: [(size, bytes missing), ...]"""
    work = 0
    for size, left in files:
        work += max(1, left // least_piece(size)) if left > 0 else 0
        if work >= connections:
            return connections
    return max(min(floor, connections), work)


def room(wanted):
    """As many of the wanted connections as this computer can hold: a Mac lets a program have only 256 files open unless it
    asks for more, and each connection is a program of its own."""
    if os.name == "nt":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + \
                       [(n, ctypes.c_ulonglong) for n in ("total", "available", "a", "b", "c", "d", "e")]
        status = Status(length=ctypes.sizeof(Status))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return wanted
        return min(wanted, max(32, status.available // (8 * 1024 * 1024)))
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        need = wanted * 4 + 64
        if soft != resource.RLIM_INFINITY and soft < need:
            for target in (need, 4096, 1024):           # a system may refuse a number although `hard` allows it
                target = min(target, hard) if hard != resource.RLIM_INFINITY else target
                if target <= soft:
                    continue
                try:
                    resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
                    break
                except (ValueError, OSError):
                    pass
            soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        if soft != resource.RLIM_INFINITY:
            return min(wanted, max(8, (soft - 64) // 4))
    except (ImportError, ValueError, OSError):
        pass
    return wanted


def next_step(allowed, full):
    """GeZi SlowStartGate.NextAllowed."""
    if allowed >= full:
        return full
    if allowed <= 1:
        return min(2, full)
    return full if allowed > full // allowed else allowed * allowed


class Strategy:
    """The connections of one netdisk download. What is learned lasts as long as the download runs, as in GeZi, where it
    lasts as long as the task."""

    FILES = 8                   # files of a folder that are fetched at the same time
    MANY = 48                   # with more connections, the engine keeps sums for a moment instead of adding them up anew
    PATIENT = 15                # seconds without a byte, or for the connection to be made, before curl gives it up
    PER_LIMITED = 16 * 1024     # under a speed limit of the user, one connection for every so many bytes per second of it
    STAGGER, STAGGERED = 0.025, 8       # seconds between the first so many connections
    SMALL = 8                   # with so few pieces, everybody starts at once

    def __init__(self, full, now):
        self.full = self.cap = full             # the netdisk's number, and what of it is allowed at the moment
        self.gate, self.started, self.began, self.advanced = 1, 0, now, now
        self.streak, self.cooldown = 0, 0.0     # refusals in a row; nothing changes before `cooldown`
        self.failures, self.since = 0, None     # connections that did not come about, counted from `since`
        self.trial = None                       # [number before, since, bytes, measurements, failures]
        self.mean, self.variance, self.samples = 0.0, 0.0, 0
        self.ticked, self.got = None, 0
        self.looked, self.replaced, self.times, self.usual = now, deque(), {}, 0

    # ---- the beginning

    def open(self, now):
        """Let more begin, when it is time."""
        if self.gate < self.full and now - self.advanced >= STEP and (self.started >= self.gate or now - self.began >= STEP_LATE):
            self.gate, self.advanced = next_step(self.gate, self.full), now

    # ---- what the site says

    def _halve(self, receiving):
        """Half as many, but not fewer than the site is serving right now: those are known to be possible."""
        self.cap = min(self.cap, max(self.cap // 2, receiving, 1))

    def _wait(self, now, base):
        self.streak += 1
        self.cooldown = now + max(TICK, base) * 2 ** min(self.streak, 10)

    def _give_up_trial(self):
        if self.trial:
            self.cap, self.trial = self.trial[0], None

    def _enough(self):
        return max(2, math.ceil(math.sqrt(self.cap)))

    def refused(self, now, receiving):
        """HTTP 429, 408 or 5xx."""
        if now < self.cooldown:
            return
        self._give_up_trial()
        self.failures, self.since = 0, now
        self._halve(receiving)
        self._wait(now, now - self.ticked if self.ticked else TICK)

    def failed(self, now, receiving):
        """A connection that brought nothing. One may be chance; the square root of their number within a few seconds is not."""
        span = max(2, math.ceil(math.log2(max(2, self.samples))))
        if self.since is None or now - self.since >= span:
            self.since, self.failures = now, 0
        self.failures += 1
        if self.trial:
            self.trial[4] += 1
        if self.trial and self.trial[4] >= self._enough():
            self._give_up_trial()
            self.failures, self.since = 0, now
            self._wait(now, span)
        elif self.failures >= self._enough() and now >= self.cooldown:
            self._give_up_trial()
            self._halve(receiving)
            self.failures, self.since = 0, now
            self._wait(now, span)

    # ---- the way back

    def _baseline(self, speed):
        self.samples += 1
        before = speed - self.mean
        self.mean += before / self.samples
        self.variance = max(0.0, (self.variance * (self.samples - 1) + before * (speed - self.mean)) / self.samples) if self.samples > 1 else 0.0

    def tick(self, now, got, busy):
        """`got`: all bytes that have come; `busy`: connections there are. After a refusal, twice as many are tried again, and
        stay if that was clearly faster."""
        if self.ticked is None:
            self.ticked, self.got = now, got
            return
        if now - self.ticked < TICK:
            return
        came, speed = got - self.got, (got - self.got) / (now - self.ticked)
        self.ticked, self.got = now, got
        if self.trial:
            self.trial[2] += came
            self.trial[3] += 1
            if self.trial[3] < TRIAL:
                return
            before, since, bytes_, _, failures = self.trial
            fast = bytes_ / max(now - since, 0.001)
            if fast > 0 and (self.mean <= 0 or fast > self.mean + math.sqrt(self.variance)) and failures < self._enough():
                self.streak, self.cooldown, self.trial = 0, 0.0, None
                self._baseline(fast)
            else:
                self.cap, self.trial = before, None
                self._wait(now, now - since)
        elif speed > 0:
            self._baseline(speed)
            if busy >= self.cap and self.cap < self.full and now >= self.cooldown:
                self.trial = [self.cap, now, 0, 0, 0]
                self.cap, self.failures, self.since = min(self.cap * 2, self.full), 0, now

    # ---- the slow ones

    def slow(self, now, connections):
        """[(id, bytes per second, bytes it still has to bring, the stretch it is on), ...] of those that have run for a while.
        Returns the ids of those that should be closed and opened anew: a new connection may reach a faster server."""
        if now - self.looked < LOOK:
            return []
        self.looked = now
        if len(connections) < 2 and not (connections and self.usual):
            return []
        speeds = sorted(c[1] for c in connections)
        median = (speeds[(len(speeds) - 1) // 2] + speeds[len(speeds) // 2]) / 2
        if len(speeds) >= CROWD:
            self.usual = median
        else:               # the last ones may all be slow ones (GeZi compares them only with each other)
            median = max(median, self.usual)
        found = []
        for id, speed, left, stretch in sorted(connections, key=lambda c: c[1]):
            while self.replaced and now - self.replaced[0] >= WINDOW:
                self.replaced.popleft()
            if len(found) >= AT_ONCE or len(self.replaced) >= IN_WINDOW or speed > median * SLOW:
                break
            if speed > 0 and left <= speed * SOON_DONE or self.times.get(stretch, 0) >= AGAIN:
                continue
            self.times[stretch] = self.times.get(stretch, 0) + 1
            self.replaced.append(now)
            found.append(id)
        return found
