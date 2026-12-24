"""Public trackers: servers that anybody may ask who shares a torrent. PinDown asks them in addition to those of the torrent, since old
magnet links often name none that still answers. Private torrents never get to them, see torrent.py.

The list is the user's own, or the newest of a public project, or the short one below."""
import ipaddress
import os
import re
import threading
import time
import urllib.parse

from . import core

# Those that answered reliably and knew the most sharers of 16 old, free torrents in December 2026. The last one is for networks that
# only let web traffic pass.
USUAL = ["udp://tracker.opentrackr.org:1337/announce", "udp://open.stealth.si:80/announce", "udp://open.tracker.cl:1337/announce",
         "udp://tracker.theoks.net:6969/announce", "udp://tracker.torrent.eu.org:451/announce", "udp://open.demonii.com:1337/announce",
         "udp://exodus.desync.com:6969/announce", "http://tracker.opentrackr.org:1337/announce"]
SOURCES = ["https://ngosang.github.io/trackerslist/trackers_best.txt", "https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt",
           "https://cdn.jsdelivr.net/gh/ngosang/trackerslist@master/trackers_best.txt"]
MOST = 40                       # of the user; a list from the network may add fewer
MOST_FETCHED = 20
EVERY, AGAIN = 30 * 86400, 86400        # seconds until a newer list is fetched, and after that has failed

on, update, own = False, False, ""      # the settings; until they are read, nobody is asked
_fetching = threading.Lock()
# What only a private tracker has in its address: the key by which it knows its member.
_KEY = re.compile(r"(pass_?key|auth_?key|torrent_pass|[?&/](pid|uk|key|token|auth|credential|secure)=)|/[0-9a-z]{32,}(?=/|\?|$)", re.I)


def clean(text, strange=False):
    """The addresses of trackers in a text, one per line. `strange`: from the network, so nothing that leads into the user's own."""
    out = []
    for word in str(text).split():
        try:
            u = urllib.parse.urlsplit(word)
            host, _ = u.hostname, u.port
        except ValueError:
            continue
        if u.scheme.lower() not in ("udp", "http", "https") or not host or u.username or len(word) > 300 or not word.isascii():
            continue
        if strange:
            try:
                if not ipaddress.ip_address(host).is_global:
                    continue
            except ValueError:
                if "." not in host or host.rsplit(".", 1)[-1].lower() in ("localhost", "local", "lan", "home", "internal", "test", "arpa"):
                    continue
            if personal([word]):
                continue
        if word not in out:
            out.append(word)
    return out


def personal(addresses):
    """Does one of these trackers know its members? Then the torrent is private, even before anybody said so."""
    return any(_KEY.search(a) for a in addresses)


def _file():
    return os.path.join(core.HOME, "trackers.txt")


def _fetched():
    try:
        with open(_file(), encoding="ascii") as f:
            return clean(f.read(20000), True)[:MOST_FETCHED]
    except (OSError, ValueError):
        return []


def listed():
    """The list as it is used, also while it is switched off."""
    return clean(own)[:MOST] or update and _fetched() or list(USUAL)


def now():
    """What to ask besides the trackers of a torrent that is not private."""
    if not on:
        return []
    if update and not clean(own):
        threading.Thread(target=refresh, daemon=True).start()       # for the next time
    return listed()


def refresh():
    """Fetch a newer list, if it is time for that. The project learns nothing but that somebody asked."""
    with _fetching:
        try:
            age = time.time() - os.path.getmtime(_file())
            if 0 <= age < (EVERY if os.path.getsize(_file()) else AGAIN):
                return
        except OSError:
            pass
        found = []
        for source in SOURCES:
            try:
                _, r = core.follow(source)
                with r:
                    if r.status == 200:
                        found = clean(r.read(20000).decode("ascii", "ignore"), True)[:MOST_FETCHED]
            except (OSError, core.UserError, core.http.client.HTTPException, ValueError):
                continue
            if found:
                break
        try:
            if found or not _fetched():
                os.makedirs(core.HOME, exist_ok=True)
                with open(_file(), "w", encoding="ascii") as f:     # an empty one: when we tried
                    f.write("\n".join(found))
            else:                                                   # the old list stays, and we try again in a day
                t = time.time() - EVERY + AGAIN
                os.utime(_file(), (t, t))
        except OSError:
            pass
