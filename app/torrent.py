"""BitTorrent: magnet links and .torrent files, with the help of libtorrent. Where that is missing, everything else works.

While a download runs, its files lie in a hidden folder next to where they belong, under numbers instead of names.
Nothing is uploaded once it is complete.
"""
import atexit
import copy
import ctypes
import errno
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

from . import __version__, core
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
        self.alone, self.gap, self.next = True, 8, 0.0      # has no peers, so we ask again; how soon and when
        self.resume = None                      # the newest notes about what has arrived
        self.asked = self.answered = 0          # how often they were asked for, and came
        self.flushed = threading.Event()        # its files are closed
        self.tracker = False                    # some tracker answered
        self.trouble = None


class _Session:
    """A connection to the BitTorrent network. All downloads share one; only the same torrent twice needs two."""

    def __init__(self):
        lt = _library()
        self.lock, self.users = threading.Lock(), {}
        self.idle, self.over = time.time(), threading.Event()
        self.nodes = 0                          # other computers of the DHT that we know
        params = lt.session_params()
        try:                                    # the way into the network from last time, which saves many seconds
            with open(os.path.join(core.HOME, "dht.dat"), "rb") as f:
                params = lt.read_session_params(f.read(), lt.save_state_flags_t.save_dht_state)
        except (OSError, RuntimeError):
            pass
        c = lt.alert_category
        params.settings = {**SETTINGS, "upload_rate_limit": UPLOAD, "alert_mask": c.error | c.status | c.storage | c.tracker,
                           "user_agent": f"PinDown/{__version__} libtorrent/{lt.version}"}
        self.dht = SETTINGS.get("enable_dht", True)
        self.lib = lt.session(params)
        everybody = lt.ip_filter()              # the limit is for computers of the same campus as well
        for first, last in (("0.0.0.0", "255.255.255.255"), ("::", "ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff")):
            everybody.add_rule(first, last, 1 << self.lib.global_peer_class_id)
        self.lib.set_peer_class_filter(everybody)
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.thread.start()

    def add(self, params):
        with self.lock:
            peers = list(params.peers)[:50]
            handle = self.lib.add_torrent(params)
            user = self.users[hash(handle)] = _User(handle, peers)
        return handle, user

    def leave(self, handle):
        with self.lock:
            self.users.pop(hash(handle), None)
            self.idle = time.time()
            self.lib.remove_torrent(handle)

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
                        user.resume = lt.write_resume_data_buf(a.params)
                        user.answered += 1
                    elif isinstance(a, lt.save_resume_data_failed_alert):       # nothing new
                        user.answered += 1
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

    def why(self, user, status):
        """The reason why nothing comes."""
        if status.num_peers:
            whole = status.num_seeds or status.distributed_copies >= 1 or not status.has_metadata
            return "torrent_busy" if whole else "torrent_incomplete"
        if status.total_payload_download:               # they are left as soon as they have nothing more for us
            return "torrent_incomplete"
        return "no_connection" if self.dht and not self.nodes and not user.tracker else "torrent_nobody"


_sessions, _pool = [], threading.Lock()


def _join(params):
    """Begin with a torrent. Returns (session, handle, user)."""
    lt = _library()
    params.flags = (params.flags | lt.torrent_flags.duplicate_is_error) & ~lt.torrent_flags.auto_managed & ~lt.torrent_flags.paused
    with _pool:
        for session in [s for s in _sessions if not s.over.is_set()]:
            try:
                return session, *session.add(params)
            except RuntimeError as e:
                if "already exists" not in str(e):
                    raise UserError("torrent_bad")
        session = _Session()
        _sessions.append(session)
        return session, *session.add(params)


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


def _reachable(handle):
    """The peers that we called, so that we know their address."""
    return [p.ip for p in handle.get_peer_info() if p.flags & _lt.peer_info.local_connection and ":" not in p.ip[0]]


def _ask(link, params, patience):
    """Ask those who have a torrent what is in it."""
    params.save_path = core.HOME                # nothing is written
    params.flags |= _lt.torrent_flags.default_dont_download
    params.file_priorities = []
    over = _asking[link] = threading.Event()
    session, handle, user = _join(params)
    try:
        end = time.time() + patience
        while not (status := handle.status()).has_metadata:
            user.alone = not status.num_peers
            if time.time() > end or over.is_set():
                why = session.why(user, status)
                raise UserError("torrent_nobody" if why == "torrent_busy" else why)
            over.wait(0.1)
        params.ti = handle.torrent_file()
        params.peers = params.peers + _reachable(handle)        # they answer at once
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


class TorrentDownload:
    """Same surface as core.Download: start(), stop(), snapshot(), thread, entries, stage, error. Only this computer
    takes part. `set_limit` may be called at any time."""

    def __init__(self, files, folder, mode="auto", limit=0, done=0):
        """`done`: what an earlier try is known to have brought, to show until its files were read."""
        self.mode, self.advisor = mode, core.Advisor()
        self.folder, self.source = folder, files[0].source
        self.entries = [_Entry(f, folder) for f in files]
        self.work = _work(self.source.hash, [f.path for f in files], folder)
        self.total, self.done, self.begun = sum(f.size for f in files), done, None
        self.received = self.sent = self.peers = self.seeds = 0
        self.limit, self.handle = max(int(limit or 0), 0), None
        self.stage, self.error, self.checked, self.last_fail = "downloading", None, 0, None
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
            return {"stage": self.stage, "error": self.error, "total": self.total, "done": self.done,
                    "bytes": {"pc": self.received}, "useful": {"pc": max(self.done - self.begun, 0) if self.begun is not None else 0},
                    "by": {"pc": self.done}, "phones": [], "looking": False, "note": "torrent_alone",
                    "checked": self.checked, "last_fail": self.last_fail, "peers": self.peers, "seeds": self.seeds,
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
        params.download_limit = self.limit
        return params

    def _fetch(self):
        """Download until everything is there. Returns False when paused."""
        states = _library().torrent_status
        session, handle, user = _join(self._params())
        with self.lock:
            self.handle = handle
            handle.set_download_limit(self.limit)
        moved, saved, checking, complete, room, flushing, known = time.time(), time.time(), True, False, False, False, 0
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
                    self.peers, self.seeds = s.num_peers, s.num_seeds
                user.alone = not s.num_peers
                if s.num_peers and now > known:
                    known = now + 10
                    user.peers = _reachable(handle)[:50] or user.peers
                if checking:
                    continue
                if not room:
                    room, self.begun = True, done
                    core._remove(self._at("check"))
                    need = self.total - done
                    if core.shutil.disk_usage(self.work).free < need + 200 * 1024 * 1024:
                        raise UserError("disk_full", size=f"{need / 1e9:.1f} GB")
                if s.is_finished:
                    complete = True
                    return True
                if now - moved > min(QUIET, PATIENCE):
                    self.last_fail = UserError(session.why(user, s))
                    if now - moved > PATIENCE:
                        raise self.last_fail
                else:
                    self.last_fail = None
                if now - saved > SAVE_EVERY and user.answered >= user.asked:
                    saved = now
                    flushing = True             # what waits in memory would not be noted
                    user.flushed.clear()
                    handle.flush_cache()
                if flushing and user.flushed.is_set():
                    flushing = False
                    user.asked += 1
                    handle.save_resume_data(_lt.save_resume_flags_t.only_if_modified)
                self._write_note(user)
            return False
        finally:
            with self.lock:
                self.handle, self.peers, self.seeds = None, 0, 0
            handle.pause()
            if complete or not checking:
                user.flushed.clear()
                handle.flush_cache()
                user.flushed.wait(30 if complete else 4)
            if complete:
                clean = True
            elif not checking:                  # else the check has to begin anew
                user.asked += 1
                handle.save_resume_data(0)
                end = time.time() + 3
                while user.answered < user.asked and time.time() < end:
                    time.sleep(0.02)
                clean = user.answered >= user.asked and self._write_note(user)
            else:
                clean = not os.path.exists(self._at("check"))
            session.leave(handle)
            if clean:
                core._remove(self._at("open"))

    def _write_note(self, user):
        data, user.resume = user.resume, None
        try:
            if data:
                _write(self._at("resume"), data)
            return True
        except OSError:                         # perhaps a virus scanner is looking at the file; next time
            return False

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
    ours = re.compile(r"\d+$|(resume|open|check|moving|made|lock)(\.new)?$|\.[0-9a-f]+\.parts$")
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
