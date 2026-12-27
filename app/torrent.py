"""BitTorrent: magnet links and .torrent files, with the help of libtorrent. Where that is missing, everything else works.

While a download runs, its files lie in a hidden folder next to where they belong, under numbers instead of names.
Nothing is uploaded once it is complete.

Other devices help by lending their way to the internet: a part of the peers is reached through them, see roads.py. To
libtorrent these are peers like all others.
"""
import atexit
import copy
import ctypes
import errno
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque

from . import __version__, core, net, roads, trackers
from .core import UserError

UPLOAD = 256 * 1024               # bytes per second for all torrents together
FIND_PATIENCE = 90                # seconds until somebody must have told what is behind a magnet link
QUIET = 20                        # seconds without data until the reason is shown
PATIENCE = 30 * 60                # ... and until the download gives up
SAVE_EVERY = 10                   # seconds between notes of what has arrived, for the case of a crash
LINGER = 60                       # seconds the connection to the network stays open for the next torrent
TORRENT_MAX = 32 * 1024 * 1024    # a longer .torrent file is none
KEEP_DAYS = 30                    # how long a torrent that was only looked at is remembered
TICK = 0.25
SETTLE = 10                       # seconds until enough peers are found to tell how fast this computer is alone
CONNECTIONS = 200                 # to peers, from this computer
KNOWN = 5000                      # addresses of peers to remember
WRITTEN = 300                     # seconds until a complete download must be on the disk
HOLD = 3                          # seconds in which only the trackers that a magnet link names are asked
SOON, SOON_LEAST = 20, 2_000_000                  # seconds, and bytes: what a player needs next is fetched before all else. Of much more, the first come late
FEW = 4                           # so many peers that send are no loss for the computer, whatever they bring
GIFT = 12                         # seconds until it shows whether peers that were returned make the computer faster

# Tests change these. No ports are opened on the router.
SETTINGS = {
    "listen_interfaces": "0.0.0.0:0,[::]:0", "enable_upnp": False, "enable_natpmp": False,
    "dht_bootstrap_nodes": "dht.libtorrent.org:25401,router.bittorrent.com:6881,router.utorrent.com:6881,"
                           "dht.transmissionbt.com:6881",
    "stop_tracker_timeout": 1, "alert_queue_size": 20000}


# ---------------------------------------------------------------- libtorrent

_lt, _load = None, threading.Lock()


def _library():
    """libtorrent, or UserError where it does not run."""
    global _lt
    with _load:
        if _lt is None:
            try:
                if sys.platform == "darwin" and getattr(sys, "frozen", False):
                    import platform             # what we ship is made for macOS 15 and could end the program on others
                    if int(platform.mac_ver()[0].split(".")[0] or 0) < 15:
                        raise ImportError
                import libtorrent
            except (ImportError, OSError):
                raise UserError("torrent")
            _lt = libtorrent
        return _lt


def available():
    """Can this computer download torrents?"""
    try:
        return bool(_library())
    except UserError:
        return False


class _User:
    """What a session hears about one torrent."""

    def __init__(self, handle, peers):
        self.handle, self.peers = handle, peers # addresses that worked, to try them again
        self.alone, self.gap, self.next = True, 8, 0.0      # has no peers that send, so we ask again; how soon and when
        self.resume = None                      # the newest notes about what has arrived
        self.asked = self.answered = 0          # how often they were asked for, and came
        self.flushed = threading.Event()        # its files are closed
        self.tracker = False                    # some tracker answered
        self.trouble = None
        self.known = {p for p in peers if ":" not in p[0]}      # everybody we heard of, for the devices that help
        self.ours = set()                       # addresses on this computer that lead to peers through other devices
        self.good = set(peers)                  # peers that were connected
        self.extra = set()                      # public trackers that we added; they are not part of the torrent
        self.away, self.more = set(), 0         # peers that only other devices may call; how many connections those have
        self.pieces, self.came = {}, threading.Condition()      # pieces that were read for a player, None: that failed


class _Session:
    """A connection to the BitTorrent network. All downloads share one; only the same torrent twice needs two. Private torrents
    have their own: it knows no DHT and no public trackers, and is a different participant to everybody who sees both."""

    def __init__(self, private=False):
        lt = _library()
        self.lock, self.users = threading.Lock(), {}
        self.private, self.idle, self.over = private, time.time(), threading.Event()
        self.nodes = 0                          # other computers of the DHT that we know
        params = lt.session_params()
        wants = {**SETTINGS, **({"enable_dht": False, "enable_lsd": False} if private else {})}
        try:                                    # the way into the network from last time, which saves many seconds
            with open(os.path.join(core.HOME, "dht.dat"), "rb") as f:
                params = lt.read_session_params(f.read(), lt.save_state_flags_t.save_dht_state)
        except (OSError, RuntimeError):
            pass
        c = lt.alert_category
        params.settings = {**wants, "upload_rate_limit": UPLOAD, "alert_mask": c.error | c.status | c.storage | c.tracker,
                           "user_agent": f"PinDown/{__version__} libtorrent/{lt.version}", "connections_limit": CONNECTIONS,
                           # Peers that are reached through other devices all seem to be on this computer.
                           "allow_multiple_connections_per_ip": True, "max_web_seed_connections": 16}
        self.away, self.more = set(), 0
        self.dht = wants.get("enable_dht", True)
        self.lib = lt.session(params)
        everybody = lt.ip_filter()              # the limit is for computers of the same campus as well
        for first, last in (("0.0.0.0", "255.255.255.255"), ("::", "ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff")):
            everybody.add_rule(first, last, 1 << self.lib.global_peer_class_id)
        self.lib.set_peer_class_filter(everybody)
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.thread.start()

    def add(self, params, extra=()):
        """`extra`: public trackers."""
        with self.lock:
            peers = list(params.peers)[:50]
            if extra and not self.private:
                self._public()
                own = list(params.trackers)
                tiers = (list(params.tracker_tiers) + [0] * len(own))[:len(own)]
                extra = [t for t in extra if t not in own]
                params.trackers = own + extra
                params.tracker_tiers = tiers + [max(tiers, default=-1) + 1 + i for i in range(len(extra))]
            handle = self.lib.add_torrent(params)
            user = self.users[hash(handle)] = _User(handle, peers)
            user.extra = set() if self.private else set(extra)
        return handle, user

    def _public(self):
        # Otherwise nobody asks the others once the first tracker has answered, even if it knows nobody.
        self.lib.apply_settings({"announce_to_all_tiers": True})

    def extend(self, user, extra):
        """Ask these public trackers as well from now on."""
        with self.lock:
            own = user.handle.trackers()
            extra = [t for t in extra if t not in {o["url"] for o in own}]
            if self.private or not extra:
                return
            self._public()
            user.extra = set(extra)
            tier = max((o["tier"] for o in own), default=-1) + 1
            for i, t in enumerate(extra):
                user.handle.add_tracker({"url": t, "tier": tier + i})

    def leave(self, handle):
        with self.lock:
            self.users.pop(hash(handle), None)
            self.idle = time.time()
            self.lib.remove_torrent(handle)
            self._divide()

    def divide(self, user, away, more):
        """These peers are called through other devices, so not from here as well: most accept only one connection from the
        same network. `more`: connections that the other devices need."""
        with self.lock:
            user.away, user.more = away - {"127.0.0.1"}, more
            self._divide()

    def _divide(self):
        away = set().union(*(u.away for u in self.users.values()))
        more = sum(u.more for u in self.users.values())
        if away != self.away and self.lib:
            rules = _lt.ip_filter()
            for a in away:
                rules.add_rule(a, a, 1)
            self.lib.set_ip_filter(rules)
            self.away = away
        if more != self.more and self.lib:
            self.lib.apply_settings({"connections_limit": CONNECTIONS + more})
            self.more = more

    def _listen(self):
        lt, counted = _lt, 0.0
        while not self.over.is_set():
            self.lib.wait_for_alert(500)
            now = time.time()
            if now - counted > 2:
                counted = now
                self.lib.post_session_stats()
            with self.lock:
                self._ask_again(now)
                for a in self.lib.pop_alerts():         # they are gone after the next call
                    if isinstance(a, lt.session_stats_alert):
                        self.nodes = a.values.get("dht.dht_nodes", 0)
                    user = self.users.get(hash(a.handle)) if isinstance(a, lt.torrent_alert) else None
                    if not user:
                        continue
                    if isinstance(a, lt.save_resume_data_alert):
                        params = a.params
                        params.peers = [p for p in params.peers if p not in user.ours]
                        params.trackers, params.tracker_tiers = [t for t in params.trackers if t not in user.extra], []
                        if len(user.known) < KNOWN:
                            user.known.update(p for p in params.peers if ":" not in p[0])
                        user.resume = lt.write_resume_data_buf(params)
                        user.answered += 1
                    elif isinstance(a, lt.save_resume_data_failed_alert):       # nothing new
                        user.answered += 1
                    elif isinstance(a, lt.read_piece_alert):
                        with user.came:
                            user.pieces[a.piece] = bytes(a.buffer) if not a.ec.value() and a.size else None
                            user.came.notify_all()
                    elif isinstance(a, lt.cache_flushed_alert):
                        user.flushed.set()
                    elif isinstance(a, lt.tracker_reply_alert):
                        user.tracker = True
                    elif isinstance(a, (lt.file_error_alert, lt.torrent_error_alert)):
                        user.trouble = user.trouble or _disk_error(a.error.value(), a.error.category().name())
            with _pool:
                if not self.users and time.time() - self.idle > LINGER:
                    self.over.set()
                if self.over.is_set() and self in _sessions:
                    _sessions.remove(self)
        if self.dht:
            try:
                state = lt.write_session_params_buf(self.lib.session_state(lt.save_state_flags_t.save_dht_state),
                                                    lt.save_state_flags_t.save_dht_state)
                _write(os.path.join(core.HOME, "dht.dat"), state)
            except (OSError, RuntimeError):
                pass
        self.lib = None                                 # says goodbye to the trackers

    def _ask_again(self, now):
        """libtorrent asks the DHT once and then every 15 minutes, and drops peers that failed three times. That is not
        enough at the first start, when we know nobody in the DHT yet, and after the network was gone for a while."""
        for user in self.users.values():
            if not user.alone:
                user.gap, user.next = 8, now + 8
            elif now > user.next and (self.nodes >= 8 or not self.dht or user.gap > 30):
                user.next, user.gap = now + user.gap, min(user.gap * 1.5, 120)
                if self.dht:
                    user.handle.force_dht_announce()
                user.handle.force_reannounce()
                for peer in user.peers:
                    user.handle.connect_peer(peer, _lt.peer_info.tracker)       # only then it gets another chance

    def back(self, user):
        """The network was gone and is there again: do not wait until the next question is due."""
        try:
            self.lib.reopen_network_sockets(0)
        except (AttributeError, RuntimeError, TypeError):
            pass
        with self.lock:
            user.gap, user.next = 8 if self.nodes >= 8 else 31, 0.0     # the longer one asks also without the DHT

    def why(self, user, status):
        """The reason why nothing comes."""
        if status.num_peers:
            whole = status.num_seeds or status.distributed_copies >= 1 or not status.has_metadata
            return "torrent_busy" if whole else "torrent_incomplete"
        if status.total_payload_download:               # they are left as soon as they have nothing more for us
            return "torrent_incomplete"
        return "no_connection" if self.dht and not self.nodes and not user.tracker else "torrent_nobody"


_sessions, _pool = [], threading.Lock()


def _join(params, private=False, extra=()):
    """Begin with a torrent. `extra`: public trackers to ask as well. Returns (session, handle, user)."""
    lt = _library()
    params.flags = (params.flags | lt.torrent_flags.duplicate_is_error) & ~lt.torrent_flags.auto_managed & ~lt.torrent_flags.paused
    with _pool:
        for session in [s for s in _sessions if not s.over.is_set() and s.private == private]:
            try:
                return session, *session.add(params, extra)
            except RuntimeError as e:
                if "already exists" not in str(e):
                    raise UserError("torrent_bad")
        session = _Session(private)
        _sessions.append(session)
        return session, *session.add(params, extra)


@atexit.register
def close():
    """Leave the network. Downloads must have been stopped before."""
    with _pool:
        sessions = list(_sessions)
    for s in sessions:
        s.over.set()
    for s in sessions:
        s.thread.join(4)


def _disk_error(code, category="system"):
    if category not in ("system", "generic"):
        return UserError("unexpected", detail=f"{category} {code}")
    if code in ((39, 112) if core.WINDOWS and category == "system" else (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))):
        return UserError("disk_full_now")
    return UserError("file_error", detail=ctypes.FormatError(code) if core.WINDOWS and category == "system" else os.strerror(code))


# ---------------------------------------------------------------- what to download

def _local(link):
    """The path of a file on this computer, or None."""
    if re.match(r"file:", link, re.I):
        p = urllib.parse.urlsplit(link)
        path = urllib.request.url2pathname(p.path)
        return f"\\\\{p.netloc}{path}" if core.WINDOWS and p.netloc not in ("", "localhost") else path
    return None if re.match(r"[a-z][a-z0-9+.-]+:", link, re.I) else os.path.abspath(link)


def is_torrent(link, kind=""):
    """`kind` is the content type, if the site was asked already."""
    link = link.strip().strip('"<>')
    if re.match(r"magnet:", link, re.I) or "bittorrent" in kind.lower():
        return True
    try:
        if re.match(r"https?:", link, re.I):
            return urllib.parse.urlsplit(link).path.lower().endswith(".torrent")
    except ValueError:
        return False
    return link.lower().endswith(".torrent") and (link.lower().startswith("file:") or os.path.isabs(link) or os.path.isfile(link))


def _hash(params):
    """The name of a torrent in the network, also for one that was not read yet."""
    h = params.ti.info_hashes() if params.ti else params.info_hashes
    return str(h.v1 if h.has_v1() else h.v2)[:40]


def _private(info):
    """May only the trackers of this torrent say who shares it?"""
    return info.priv()


def _neat(name):
    """A harmless name for a file or folder that is not too long but keeps its type."""
    stem, ext = os.path.splitext(name.replace("/", "_").replace("\\", "_"))
    if len(ext) > 12:
        stem, ext = stem + ext, ""
    return core.safe_path(stem[:120 - len(ext)] + ext)


class TorrentFile:
    """One file of a torrent. Looks like core.RemoteFile."""
    sha256 = git_sha1 = etag = visitor = None
    page_url, ranges, private = "", False, False

    def __init__(self, source, index, path, size):
        self.source, self.index, self.path, self.size = source, index, path, size
        self.torrent = source.hash              # tells it from other files


class _Source:
    """A torrent that was read: `data` holds what libtorrent has to know about it."""

    def __init__(self, params):
        self.data, self.hash = _lt.write_resume_data_buf(params), _hash(params)
        layout = params.ti.layout()
        skip = _lt.file_flags_t.flag_pad_file | _lt.file_flags_t.flag_symlink
        found = [(i, re.split(r"[/\\]+", layout.file_path(i)), layout.file_size(i)) for i in range(layout.num_files())
                 if not layout.file_flags(i) & skip]
        if not found:
            raise UserError("torrent_bad")
        self.count = layout.num_files()
        self.sub = _neat(params.ti.name()) if len(found) > 1 else ""
        self.files, taken = [], set()
        for i, parts, size in found:
            path = os.path.join(*[_neat(p) for p in parts[1:] or parts]) if self.sub else _neat(parts[-1])
            stem, ext = os.path.splitext(path)
            k = 1
            while core.same_name(path) in taken:        # two names that are one to Windows
                k += 1
                path = f"{stem} ({k}){ext}"
            taken.add(core.same_name(path))
            self.files.append(TorrentFile(self, i, path, size))

    def params(self):
        return _lt.read_resume_data(self.data)


def _kept(hash):
    return os.path.join(core.HOME, "torrents", re.sub(r"\W", "", hash) + ".torrent")


def _recall(hash):
    """A torrent that was looked up before, so that a download can go on when its link has expired."""
    try:
        with open(_kept(hash), "rb") as f:
            source = _Source(_lt.read_resume_data(f.read()))
        return source if source.hash == hash else None
    except (OSError, RuntimeError, AttributeError, UserError):
        return None


def _keep(source):
    try:
        _write(_kept(source.hash), source.data)
        for f in list(os.scandir(os.path.dirname(_kept(source.hash)))):
            if time.time() - f.stat().st_mtime > KEEP_DAYS * 86400:
                core._remove(f.path)
    except OSError:
        pass


def _forget(hash):
    try:
        core._remove(_kept(hash))
    except OSError:
        pass


_asking = {}                      # link -> event that ends the search


def cancel(link):
    """Stop looking for what is behind a magnet link; that look_up ends with an error."""
    if link in _asking:
        _asking[link].set()


def look_up(link, visitor=None, patience=None):
    """Return (sub-folder name, [TorrentFile, ...]) for a magnet link, a link to a .torrent file or the path of one.
    A magnet link takes some seconds, or longer when only few have the files. Raises UserError."""
    lt, link = _library(), link.strip().strip('"<>')
    if re.match(r"magnet:", link, re.I):
        try:
            params = lt.parse_magnet_uri("magnet:" + link[7:])
        except (RuntimeError, ValueError):
            raise UserError("bad_link")
        source = _recall(_hash(params))
        if not source:
            source = _Source(_ask(link, params, FIND_PATIENCE if patience is None else patience))
    else:
        data = _read(link, visitor)
        try:
            source = _Source(lt.load_torrent_buffer(data))
        except (RuntimeError, ValueError):
            raise UserError("web_page" if data[:1024].lstrip().lower().startswith((b"<!doctype", b"<html")) else "torrent_bad")
    _keep(source)
    return source.sub, source.files


def again(hash, link, visitor=None):
    """Like look_up, for a download that was begun with this torrent."""
    _library()
    source = _recall(hash)
    if source:
        return source.sub, source.files
    sub, files = look_up(link, visitor)
    if files[0].torrent != hash:
        raise UserError("changed")
    return sub, files


def _read(link, visitor):
    """The contents of a .torrent file."""
    path = _local(link)
    try:
        if path:
            with open(path, "rb") as f:
                data = f.read(TORRENT_MAX + 1)
        else:
            url, r = core.follow(link, None, visitor)
            with r:
                if r.status != 200:
                    raise core.status_error(r.status, core.is_hf(url))
                data = r.read(TORRENT_MAX + 1)
    except FileNotFoundError:
        raise UserError("file_gone")
    except OSError as e:
        raise UserError("file_error", detail=e.strerror or str(e)) if path else UserError("no_connection")
    except core.http.client.HTTPException:
        raise UserError("no_connection")
    if len(data) > TORRENT_MAX:
        raise UserError("torrent_bad")
    return data


def _reachable(handle, ours=()):
    """The peers that we called, so that we know their address."""
    return [p.ip for p in handle.get_peer_info() if p.flags & _lt.peer_info.local_connection and ":" not in p.ip[0] and p.ip not in ours
            and p.connection_type == _lt.peer_info.standard_bittorrent]


def _ask(link, params, patience):
    """Ask those who have a torrent what is in it. Whether it is a private one, only they can tell, unless its trackers do. The
    trackers in the link get some seconds alone, so that most private ones are known before anybody else hears of them. If it
    turns out later, we leave the public trackers and the DHT at once and keep nobody whom we met there."""
    own, given = (list(params.trackers), list(params.tracker_tiers)), list(params.peers)
    secret, public = trackers.personal(own[0]), trackers.now()
    params.save_path = core.HOME                # nothing is written
    params.flags |= _lt.torrent_flags.default_dont_download
    params.file_priorities = []
    over = _asking[link] = threading.Event()
    session, handle, user = _join(params, secret, () if own[0] else public)
    try:
        began, waits = time.time(), bool(own[0] and public and not secret)
        end, looked = began + patience, began
        while not (status := handle.status()).has_metadata:
            user.alone = not status.num_peers
            if waits and time.time() - began > HOLD:
                waits = False
                session.extend(user, public)
            if session.dht and not session.nodes and not status.num_peers and time.time() - looked > 5:
                looked = time.time()
                if net.state(over.is_set) != net.OK:            # no use to ask for so long
                    raise UserError("no_connection")
            if time.time() > end or over.is_set():
                why = session.why(user, status)
                raise UserError("torrent_nobody" if why == "torrent_busy" else why)
            over.wait(0.1)
        params.ti = handle.torrent_file()
        params.trackers, params.tracker_tiers = own
        params.peers = given if _private(params.ti) and not secret else given + _reachable(handle)         # they answer at once
        return params
    finally:
        _asking.pop(link, None)
        session.leave(handle)


# ---------------------------------------------------------------- the download

_naming = threading.Lock()        # two downloads must not take the same free name


class _Entry:
    def __init__(self, remote, folder):
        self.remote, self.target, self.finished = remote, os.path.join(folder, remote.path), False


def _work(hash, names, folder):
    """The folder of an unfinished download. Other files of the same torrent get another one."""
    return os.path.join(folder, hashlib.sha1("\n".join([hash, *names]).encode()).hexdigest()[:12] + ".parts")


def _fit(by, done):
    """Device -> bytes, so that it comes to `done` altogether. After a crash the notes may be a little older than the files."""
    had = sum(by.values())
    if had == done:
        return dict(by)
    by = {d: n * done // had for d, n in by.items()} if had else {}
    by["pc"] = by.get("pc", 0) + done - sum(by.values())
    return {d: n for d, n in by.items() if n}


class TorrentDownload:
    """Same surface as core.Download: start(), stop(), snapshot(), thread, entries, stage, error. `mode` may be changed and
    `set_limit` called at any time."""

    def __init__(self, files, folder, mode="auto", limit=0, done=0):
        """`done`: what an earlier try is known to have brought, to show until its files were read."""
        self.mode, self.advisor, self.plan = mode, core.Advisor(), "alone"
        self.teams = {}                     # device -> roads.Team, those who help now
        self.left = {}                      # device -> bytes it brought before it left
        self.bytes = {"pc": 0}              # bytes received per device, this session
        self.note, self.looking, self.hungry = "searching" if mode == "always" else "standby", mode == "always", False
        self.rate, self.first, self.trouble = 0, None, None         # first: when data began to come; trouble: for tests
        self.marks = deque(maxlen=10)       # (time, bytes) of the last seconds
        self.gave, self.full = (0.0, 0.0), 0.0          # when peers were returned, and the computer's speed then; it needs none until
        self.folder, self.source = folder, files[0].source
        self.entries = [_Entry(f, folder) for f in files]
        self.work = _work(self.source.hash, [f.path for f in files], folder)
        self.total, self.done, self.begun = sum(f.size for f in files), done, None
        self.by, self.before = {}, {}       # device -> bytes of the files it brought; the same when this session began
        try:
            with open(self._at("by"), encoding="utf-8") as f:
                self.by = {str(d): int(n) for d, n in json.load(f).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        self.received = self.sent = self.peers = self.seeds = 0
        self.limit, self.handle = max(int(limit or 0), 0), None
        self.stage, self.error, self.checked, self.last_fail = "downloading", None, 0, None
        self.aims, self.user, self.had, self.soon = [], None, None, []      # what is played, see play.py; pieces on the disk; the next ones
        layout = self.source.params().ti.layout()
        self.length, self.starts = layout.piece_length(), [layout.file_offset(e.remote.index) for e in self.entries]
        self.offline, self.awake = None, True                       # since when the network is gone; is the computer kept from sleeping?
        self.lock, self.halt = threading.RLock(), threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.halt.set()

    def set_limit(self, speed):
        """Bytes per second; 0 for no limit."""
        with self.lock:
            self.limit = max(int(speed or 0), 0)
            if self.handle:
                self.handle.set_download_limit(self.limit)

    def snapshot(self):
        with self.lock:
            by = _fit(self.by, self.done)
            return {"stage": self.stage, "error": self.error, "total": self.total, "done": self.done, "bytes": dict(self.bytes),
                    "useful": {d: max(n - self.before.get(d, 0), 0) if self.begun is not None else 0 for d, n in {"pc": 0, **by}.items()},
                    "by": by, "phones": list(self.teams), "looking": self.looking, "note": self.note, "checked": self.checked, "last_fail": self.last_fail, "peers": self.peers, "seeds": self.seeds,
                    "uploaded": self.sent}

    # ---- main thread

    def _at(self, name):
        return _long(os.path.join(self.work, str(name)))

    def _run(self):
        core._keep_awake(True)
        guard = None
        try:
            new = not os.path.isdir(self.folder)
            os.makedirs(_long(self.work), exist_ok=True)
            if core.WINDOWS:
                ctypes.windll.kernel32.SetFileAttributesW(ctypes.c_wchar_p(self.work), 2)       # hidden
            guard = self._guard()
            if new:
                _write(self._at("made"), b"")
            if os.path.exists(self._at("moving")) or self._fetch():
                self.stage = "checking"
                with _naming:
                    self._deliver()
                self.checked, self.stage = len(self.entries), "finished"
            else:
                self.stage = "paused"
        except UserError as e:
            self.error, self.stage = e, "error"
        except OSError as e:
            self.error, self.stage = _disk_error(getattr(e, "winerror", None) or e.errno or 0,
                                                 "system" if getattr(e, "winerror", None) else "generic"), "error"
        except Exception as e:  # never leave the window waiting for a dead thread
            self.error, self.stage = UserError("unexpected", detail=f"{type(e).__name__}: {e}"), "error"
        finally:
            if guard:
                guard.close()
            if self.stage == "finished":
                _clear(self.work)
                _forget(self.source.hash)
            core._keep_awake(False)

    def _guard(self):
        """Nobody else may work in the folder. Windows needs a moment to let go of what a crashed program held."""
        end = time.time() + 3
        while True:
            try:
                return core._lock(self._at("lock"))
            except UserError:
                if time.time() > end:
                    raise
                time.sleep(0.1)

    def _params(self):
        """What to fetch, and what is there from an earlier try."""
        params = self.source.params()
        try:            # after a power failure, what was noted may never have reached the disk
            if os.path.getmtime(self._at("open")) < time.time() - time.monotonic() - 5:
                _write(self._at("check"), b"")
        except OSError:
            pass
        if not os.path.exists(self._at("check")):       # without notes, libtorrent reads and checks all that is there
            try:
                with open(self._at("resume"), "rb") as f:
                    saved = _lt.read_resume_data(f.read())
                if _hash(saved) == self.source.hash:
                    saved.ti, saved.trackers = params.ti, list(dict.fromkeys(saved.trackers + params.trackers))
                    saved.url_seeds = params.url_seeds          # the others were other devices
                    saved.tracker_tiers, saved.peers = [], saved.peers + params.peers
                    params = saved
            except (OSError, RuntimeError):
                pass
        _write(self._at("open"), b"")
        wanted = {e.remote.index for e in self.entries}
        params.save_path = self.work
        params.renamed_files = {i: str(i) for i in range(self.source.count)}
        params.file_priorities = [4 if i in wanted else 0 for i in range(self.source.count)]
        params.piece_priorities = []
        params.flags &= ~_lt.torrent_flags.sequential_download
        params.download_limit = self.limit
        return params

    def _fetch(self):
        """Download until everything is there. Returns False when paused."""
        states = _library().torrent_status
        params = self._params()
        private = _private(params.ti)
        session, handle, user = _join(params, private, () if private else trackers.now())
        with self.lock:
            self.handle, self.user, self.soon = handle, user, []
            handle.set_download_limit(self.limit)
        moved, saved, checking, complete, room, flushing, known = time.time(), time.time(), True, False, False, False, 0
        over, asked = threading.Event(), 0
        threading.Thread(target=self._watch, args=(session, handle, user, over), daemon=True).start()
        try:
            while not self.halt.wait(TICK):
                if user.trouble:
                    raise user.trouble
                now, s, got = time.time(), handle.status(), handle.file_progress()
                checking = s.state in (states.checking_files, states.checking_resume_data, states.downloading_metadata)
                done = self.done if s.state == states.checking_resume_data else sum(got[e.remote.index] for e in self.entries)
                with self.lock:
                    if checking or done != self.done or s.total_payload_download != self.received:
                        moved = now
                    self.stage = "checking" if checking else "downloading"
                    self.done, self.received, self.sent = done, s.total_payload_download, s.total_payload_upload
                    self.peers, self.seeds, self.rate = s.num_peers, s.num_seeds, s.download_payload_rate
                    if not checking and room:
                        self._credit()
                if self.aims and not checking:
                    self.steer()
                user.alone = not s.num_peers or s.num_peers < 5 and s.download_payload_rate < 100_000      # so few and so slow is like nobody
                if s.num_peers and now > known:
                    known = now + 10
                    there = _reachable(handle, user.ours)
                    user.peers = there[:50] or user.peers
                    user.known.update(there)
                    user.good.update(there)
                if checking:
                    continue
                if not room:
                    with self.lock:
                        self.by = _fit(self.by, done)
                        room, self.begun, self.before = True, done, dict(self.by)
                    core._remove(self._at("check"))
                    need = self.total - done
                    if core.shutil.disk_usage(self.work).free < need + 200 * 1024 * 1024:
                        raise UserError("disk_full", size=f"{need / 1e9:.1f} GB")
                if s.is_finished:
                    complete = True
                    return True
                if now - moved > min(QUIET, PATIENCE):
                    state, _ = net.look(None if self.offline else time.monotonic() - 30) if session.dht else (net.OK, 0)
                    if state == net.OK:
                        if self.offline:                    # now everybody gets the usual time to answer
                            self.offline, moved = None, now
                            session.back(user)
                        self.last_fail = UserError(session.why(user, s))
                        if now - moved > PATIENCE:
                            raise self.last_fail
                    else:                       # that is not the fault of the torrent, so it does not count
                        self.offline, moved = self.offline or now, now - min(QUIET, PATIENCE) - 0.01
                        self.last_fail = UserError("waiting_network" if state == net.AWAY else "network_login")
                else:
                    self.last_fail = self.offline = None
                core.doze(self)
                if now - saved > SAVE_EVERY and user.answered >= user.asked:
                    saved = now
                    flushing = True             # what waits in memory would not be noted
                    user.flushed.clear()
                    handle.flush_cache()
                if flushing and user.flushed.is_set():
                    flushing = False
                    user.asked += 1
                    handle.save_resume_data(_lt.save_resume_flags_t.only_if_modified)
                elif self.hungry and not flushing and now - asked > 3 and user.answered >= user.asked:
                    asked = now                 # these notes also say which peers are known
                    user.asked += 1
                    handle.save_resume_data(0)
                self._write_note(user)
            return False
        finally:
            over.set()
            had = handle.status().pieces if self.aims and not checking else None
            with self.lock:
                self.handle, self.had, self.peers, self.seeds, self.looking = None, None, 0, 0, False
            self._only({}, session, handle, user)
            handle.pause()
            if complete or not checking:
                for _ in range(2 if complete else 1):       # the first answer may belong to an earlier question
                    user.flushed.clear()
                    handle.flush_cache()
                    written = user.flushed.wait(WRITTEN if complete else 4)
            if complete:
                clean = written
                if not written:                     # a file with gaps must not get its name: the next try checks all of it
                    _write(self._at("check"), b"")
            elif not checking:                  # else the check has to begin anew
                user.asked += 1
                handle.save_resume_data(0)
                end = time.time() + 3
                while user.answered < user.asked and time.time() < end:
                    time.sleep(0.02)
                clean = user.answered >= user.asked and self._write_note(user)
                self.had = had if user.flushed.is_set() else None       # a player may go on with what is on the disk
            else:
                clean = not os.path.exists(self._at("check"))
            session.leave(handle)
            if clean:
                core._remove(self._at("open"))
            if complete and not written:
                raise user.trouble or UserError("file_error", detail=self._title())

    # ---- a file that is played meanwhile, see play.py

    def there(self, file, at):
        """How many bytes of this file can be read from `at` on, without a gap."""
        e = self.entries[file]
        if e.finished:
            return e.remote.size - at
        place = self.starts[file] + at
        n, last = place // self.length, (self.starts[file] + e.remote.size - 1) // self.length
        with self.lock:
            handle, had = self.handle, self.had
        try:
            has = handle.have_piece if handle else (lambda n: had is not None and n < len(had) and had[n])
            first = n
            while n <= last and n - first < 3 and has(n):
                n += 1
        except RuntimeError:                    # it is over
            return 0
        return max(min(n * self.length - place, e.remote.size - at), 0) if n > first else 0

    def read(self, file, at, count):
        """At most until the end of a piece. libtorrent is asked for it, because what has come may not be on the disk yet."""
        e = self.entries[file]
        with self.lock:
            handle, user = self.handle, self.user
        if not handle or e.finished:
            return core.peep(e.target if e.finished else self._at(e.remote.index), at, count)
        n, skip = divmod(self.starts[file] + at, self.length)
        with user.came:
            if n not in user.pieces:
                while len(user.pieces) > 3:
                    user.pieces.pop(next(iter(user.pieces)))
                handle.read_piece(n)
                if not user.came.wait_for(lambda: n in user.pieces, 10):
                    return b""
            data = user.pieces[n]
            if data is None:
                user.pieces.pop(n)
                return b""
        return data[skip:skip + count]

    def steer(self):
        """Fetch first what the players need next, from the fastest peers, and the rest in its order."""
        with self.lock:
            handle, places = self.handle, [(f, at) for aim in self.aims for f in (aim.file,) for at in aim.now()]
            if not handle or not places and not self.soon:
                return
            count, want = max(SOON_LEAST, int(self.rate * SOON)) // self.length + 2, {}
            try:
                for f, at in places:
                    n = (self.starts[f] + at) // self.length
                    last = (self.starts[f] + self.entries[f].remote.size - 1) // self.length
                    for k in range(n, min(n + count, last + 1)):
                        if not handle.have_piece(k):
                            want[k] = min(k - n, want.get(k, k))
                want = sorted(want, key=lambda k: (want[k], k))
                if want == self.soon:
                    return
                if not self.soon or not places:
                    (handle.set_flags if places else handle.unset_flags)(_lt.torrent_flags.sequential_download)
                for k in set(self.soon) - set(want):
                    if not handle.have_piece(k):
                        handle.reset_piece_deadline(k)
                        handle.piece_priority(k, 4)
                for i, k in enumerate(want):
                    if k not in self.soon:
                        handle.piece_priority(k, 7)
                    if i < 8:
                        handle.set_piece_deadline(k, 500 * i)
                self.soon = want
            except RuntimeError:                # the torrent is over
                pass

    def _write_note(self, user):
        data, user.resume = user.resume, None
        try:
            if data:
                _write(self._at("resume"), data)
                _write(self._at("by"), json.dumps(self.by).encode())
            return True
        except OSError:                         # perhaps a virus scanner is looking at the file; next time
            return False

    def _credit(self):
        """Who brought it? Everybody a share of what is new in the files, as large as its share of what came in."""
        got = dict(self.left)
        for d, team in self.teams.items():
            got[d] = got.get(d, 0) + team.got
        got["pc"] = max(self.received - sum(got.values()), self.bytes["pc"])
        new, came = self.done - sum(self.by.values()), {d: n - self.bytes.get(d, 0) for d, n in got.items()}
        if new < 0:
            self.by = _fit(self.by, self.done)
        elif new:
            if not sum(came.values()):
                came = got if sum(got.values()) else {"pc": 1}
            for d, n in _fit(came, new).items():
                self.by[d] = self.by.get(d, 0) + n
        self.bytes = got

    # ---- other devices

    def _watch(self, session, handle, user, over):
        """Decides if other devices are needed, and lets everybody help who is there."""
        looked, counted, lonely, woken = 0.0, 0.0, None, {}
        while not over.wait(0.5):
            try:
                now = time.time()
                if self.begun is None:                      # what is there is still being checked
                    continue
                if self.received and not self.first:
                    self.first = now
                if self.mode == "auto" and now - counted >= min(1, core.Advisor.ALONE / 5):
                    counted, s = now, self.snapshot()
                    self.advisor.helping = self.advisor.helping or core.together
                    # While nothing comes at all there are no peers, and other devices would not find any either.
                    self.plan = self.advisor.rest() if not self.first or self.offline or core.limit.holding() or self.limit and self.rate > self.limit * 0.8 \
                        else self.advisor.update(now, s["bytes"], s["total"] - s["done"], now - self.first > SETTLE)
                plan = "help" if self.mode == "always" else self.plan if self.mode == "auto" else "alone"
                if plan != "help":
                    self._only({}, session, handle, user)
                    self.note, self.looking, lonely = "standby", False, None
                    if plan == "soon" and now - looked > 4:         # connecting takes a while, so begin early
                        looked = now
                        core.call_helpers()
                    continue
                if now - looked > 4 or not self.looking:
                    looked = now
                    # Calling a phone keeps the radio busy, so rest a while when nobody answers for a minute.
                    good, note = core.find_devices(want=lonely is None or (now - lonely) % 240 < 60)
                    lonely = None if good else lonely or now
                    ways = {d: road for d in good if (road := core.road(d))}
                    if over.is_set():
                        return
                    self._only(ways, session, handle, user)
                    self.note, self.looking = note if ways or not good else "torrent_alone", True
                    if ways:                                # from now on they stay
                        self.advisor.helping = core.together = True
                    for d in ways:
                        if d not in woken:
                            core.tell(d, "PinDown" if getattr(self, "nameless", False) else self._title())
                        if d not in woken or now - woken[d] > 60 and not self.offline and self.teams[d].tunnels and now - self.teams[d].worked > 30:
                            core.wake(d, d in woken)
                            woken[d] = time.time()
                self._share_out(session, handle, user)
            except Exception as e:                          # trouble with a helper must never reach the download
                if not over.is_set():
                    self.trouble = e

    def _title(self):
        names = [os.path.basename(e.remote.path) for e in self.entries]
        return names[0] + (f" (+{len(names) - 1})" if len(names) > 1 else "")

    def _only(self, ways, session, handle, user):
        """From now on exactly these devices help: {device: its road}"""
        with self.lock:
            gone = [self.teams.pop(d) for d in list(self.teams) if d not in ways]
            for t in gone:
                self.left[t.device] = self.left.get(t.device, 0) + t.got
            new = [] if self.halt.is_set() or not self.handle else [d for d in ways if d not in self.teams]
            for d in new:
                self.teams[d] = roads.Team(d, ways[d], lambda a: handle.connect_peer(a, _lt.peer_info.tracker, 1), user.ours)
        back = [a for t in gone for a, tunnel in list(t.tunnels.items()) if tunnel.live] + [a for t in gone for a, _ in t.free() if a in user.good]
        for t in gone:
            t.close()
        try:
            for link in [link for t in gone if t.site for link in t.site.links]:
                handle.remove_url_seed(link)
            if gone:
                session.divide(user, {a[0] for t in list(self.teams.values()) for a in list(t.tunnels)}, roads.PEERS * len(self.teams))
                for a in back:                                      # now this computer may call them
                    handle.connect_peer(a, _lt.peer_info.tracker)
            params = self.source.params() if new else None
            for d in new:
                for link in self.teams[d].web(params.url_seeds, params.ti.name(), params.ti.num_files() == 1):
                    handle.add_url_seed(link)
        except RuntimeError:                                        # the torrent is over
            pass

    def _share_out(self, session, handle, user):
        """Give the devices that help peers to call: those nobody is connected to, and some of the computer's. Whoever brings
        more than the computer has enough and even returns some, unless the computer has shown that more peers do not make it
        any faster."""
        teams = list(self.teams.values())
        if not teams:
            self.marks.clear()
            return
        self.marks.append((time.time(), dict(self.bytes)))
        (began, first), (now, last) = self.marks[0], self.marks[-1]
        speed = lambda d: (last.get(d, 0) - first.get(d, 0)) / max(now - began, 1)
        info = handle.get_peer_info()
        mine = {p.ip: p for p in info if p.ip not in user.ours}
        back = []
        for t in teams:
            for a, good in t.free():
                if good:
                    user.good.add(a)
                if a in user.good:
                    back.append(a)
        taken = {a for t in teams for a in list(t.tunnels)}
        fresh = [a for a in list(user.known) if a not in mine and a not in taken and roads.public(*a)]
        random.shuffle(fresh)
        fresh.sort(key=lambda a: a not in user.good)                # those that have worked first
        # The fast ones: they have most to give, and the computer gets as much from the others when its network is the limit.
        send = sorted((p for p in mine.values() if p.down_speed > roads.ALIVE and p.flags & _lt.peer_info.local_connection and ":" not in p.ip[0]
                       and p.connection_type == _lt.peer_info.standard_bittorrent and roads.public(*p.ip)), key=lambda p: -p.down_speed)
        self.hungry = False
        for i, t in enumerate(sorted(teams, key=lambda t: speed(t.device))):
            can = [a for a in fresh if t.can(a)]
            t.look(bool(can))
            room, has = t.room(), t.sending() + t.starting()
            if has >= FEW and speed(t.device) > speed("pc") * 1.1 and now > self.full:
                room, (when, before) = 0, self.gave
                if when and now - when > GIFT:              # what became of the last ones?
                    self.gave = 0.0, 0.0
                    if speed("pc") < before * 1.1:
                        self.full = now + 8 * GIFT
                        continue
                if not self.gave[0] and has > FEW and speed(t.device) > speed("pc") * 1.25:
                    self.gave = now, speed("pc")
                    t.give_back(2 if has > 2 * FEW else 1)
            more = [p.ip for p in send if t.can(p.ip)][:max(0, min((len(send) - 1 - has) // 2, 2, room))]
            if has >= FEW and speed(t.device) > speed("pc") * 0.7:
                more = []
            send = [p for p in send if p.ip not in more]
            give = more + can[:min(room - len(more), -(-len(can) // (len(teams) - i)))]
            self.hungry = self.hungry or len(can) < room
            fresh = [a for a in fresh if a not in give]
            taken.update(give)
            user.good.update(more)
            session.divide(user, {a[0] for a in taken}, roads.PEERS * len(teams))
            for a in give:
                t.take(a, a in more)
        for a in back:                              # now that nobody else calls them, this computer may
            if a not in taken:
                handle.connect_peer(a, _lt.peer_info.tracker)

    # ---- the end

    def _deliver(self):
        """Give the files their names. A crash in between does no harm: the plan is on the disk."""
        try:
            with open(self._at("moving"), encoding="utf-8") as f:
                plan = json.load(f)
            targets = [plan[str(e.remote.index)] for e in self.entries]
        except (OSError, ValueError, KeyError, TypeError):
            targets, taken = [], set()
            for e in self.entries:
                stem, ext = os.path.splitext(e.target)
                target, k = e.target, 0
                while core.same_name(target) in taken or os.path.exists(_long(target)):
                    k += 1
                    target = f"{stem} ({k}){ext}"
                taken.add(core.same_name(target))
                targets.append(target)
            _write(self._at("moving"), json.dumps({e.remote.index: t for e, t in zip(self.entries, targets)}).encode())
        for e, target in zip(self.entries, targets):
            here, there = self._at(e.remote.index), _long(target)
            os.makedirs(os.path.dirname(there), exist_ok=True)
            if os.path.exists(here):
                core._sparse(here, False)
                _move(here, there)
            elif not os.path.exists(there):
                if e.remote.size:
                    raise UserError("file_error", detail=os.path.basename(target))
                open(there, "wb").close()
            e.target, e.finished = target, True
        with self.lock:
            self.done = self.total


# ---------------------------------------------------------------- files

def _long(path):
    """Windows needs this for paths of more than 260 characters, and torrents have long names."""
    if not core.WINDOWS or len(path) < 240 or path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    return "\\\\?\\UNC" + path[1:] if path.startswith("\\\\") else "\\\\?\\" + path


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "wb") as f:
        f.write(data)
    _move(path + ".new", path)


def _move(old, new, patience=5):
    """Rename a file. A virus scanner may be looking at it for a moment."""
    end = time.time() + patience
    while True:
        try:
            return os.replace(old, new)
        except PermissionError:
            if time.time() > end:
                raise
            time.sleep(0.05)


def _clear(work):
    """Remove what we put into the folder of an unfinished download, and only that."""
    ours = re.compile(r"\d+$|(resume|by|open|check|moving|made|lock)(\.new)?$|\.[0-9a-f]+\.parts$")
    made = os.path.exists(os.path.join(work, "made"))       # the folder around it was made for this torrent
    for attempt in range(50):
        try:
            for f in list(os.scandir(work)):
                if ours.match(f.name) and f.is_file():
                    core._remove(f.path)
            os.rmdir(work)
            if made and not os.listdir(os.path.dirname(work)):
                os.rmdir(os.path.dirname(work))
            return
        except FileNotFoundError:
            return
        except OSError:                                             # still being looked at
            time.sleep(0.1)


def discard(files, folder):
    """Delete what an unfinished download left on disk. Finished files are never touched. The files need nothing
    but `torrent` and `path`, in the order in which they were downloaded."""
    if files:
        _clear(_work(files[0].torrent, [f.path for f in files], folder))
        _forget(files[0].torrent)


def renamed(files, names):
    """The same files under other names, without a change to what others may still use."""
    files = [copy.copy(f) for f in files]
    for f, n in zip(files, names):
        f.path = n
    return files
