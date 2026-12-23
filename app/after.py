"""What can happen after a download: unpack an archive, put the computer to sleep or shut it down."""
import ctypes
import os
import re
import shutil
import stat
import subprocess
import sys
import zipfile
import zlib

from . import archive, core

ROOM = 500 * 1024 * 1024            # bytes that must stay free on the disk
MOST_FILES = 200_000
SMALL, RATIO = 2 * 1024 ** 3, 200   # an archive may grow to 2 GB, or to 200 times its size


class Unusable(Exception):
    """This archive is better left alone. The text is for the log and the tests, not for the user."""


def _long(path):
    """Windows only accepts paths of more than 260 letters in this form."""
    return "\\\\?\\" + os.path.abspath(path) if core.WINDOWS and not path.startswith("\\\\") else path


def _free(path):
    """A name that does not exist yet."""
    name, k = path, 1
    while os.path.lexists(name):
        k += 1
        name = f"{path} ({k})"
    return name


# ---------------------------------------------------------------- which files make one archive

_SPLIT = re.compile(r"(.+?)\.(zip|7z|rar)\.(\d{3})", re.I)        # x.7z.001, x.7z.002: one file cut into parts
_PART = re.compile(r"(.+?)\.part(\d+)\.rar", re.I)                 # x.part1.rar, x.part2.rar
_OLD = re.compile(r"(.+?)\.(rar|[r-v]\d\d)", re.I)                  # x.rar, x.r00, x.r01
_ZIP = re.compile(r"(.+?)\.zip", re.I)
_7Z = re.compile(r"(.+?)\.7z", re.I)


def volume(name):
    """(what the parts of one archive have in common, the name without endings, the number of this part), or None if the
    file is no archive that can be unpacked. The first part has the lowest number."""
    base = os.path.basename(name)
    for kind, pattern in (("split", _SPLIT), ("part", _PART), ("old", _OLD), ("zip", _ZIP), ("7z", _7Z)):
        if m := pattern.fullmatch(base):
            number = int(m[3]) if kind == "split" else int(m[2]) if kind == "part" else 0
            if kind == "old":
                number = 0 if m[2].lower() == "rar" else (ord(m[2][0].lower()) - ord("r")) * 100 + int(m[2][1:]) + 1
            inner = m[2].lower() if kind == "split" else ""
            return (core.same_name(os.path.dirname(name)), m[1].casefold(), kind, inner), m[1], number
    return None


def parts(path):
    """The files on disk that make the archive `path` belongs to, in order. Raises Unusable if one is missing."""
    mine = volume(path)
    if not mine:
        raise Unusable("not an archive")
    folder = os.path.dirname(os.path.abspath(path))
    found = {}
    for name in os.listdir(_long(folder)):
        other = volume(os.path.join(os.path.dirname(path), name))
        if other and other[0] == mine[0] and os.path.isfile(_long(os.path.join(folder, name))):
            found[other[2]] = os.path.join(folder, name)
    kind = mine[0][2]
    first = 1 if kind in ("split", "part") else 0
    if sorted(found) != list(range(first, first + len(found))):
        raise Unusable("a part is missing")
    return [found[n] for n in sorted(found)]


def one_archive(paths):
    """The file to unpack when a download consists of one archive, whole or one or all of its parts, else ""."""
    all = [volume(p) for p in paths]
    if not all or not all[0] or any(not v or v[0] != all[0][0] for v in all):
        return ""
    first = min(paths, key=lambda p: volume(p)[2])
    kind = all[0][0][2]
    if kind in ("split", "part") or kind == "old" and volume(first)[2]:     # the first part may be another download's
        folder, ending = os.path.dirname(first), ".rar" if kind == "old" else ".001"
        if kind == "part":
            return next((os.path.join(folder, n) for n in os.listdir(_long(folder))
                         if (v := volume(os.path.join(folder, n))) and v[0] == all[0][0] and v[2] == 1), "")
        first = os.path.splitext(first)[0] + ending
    return first if os.path.isfile(_long(first)) else ""


# ---------------------------------------------------------------- unpacking

def unpack(path, stopped=lambda: False, mark=lambda path: None):
    """Unpack a ZIP, RAR or 7z archive, also a split one, into a new folder next to it and return that folder. The
    archive stays, and nothing that exists is touched. `mark` is called with every file. Raises Unusable or OSError and
    leaves nothing behind."""
    files = parts(path)
    _, stem, _ = volume(files[0])
    target = _free(os.path.join(os.path.dirname(path), stem))
    work = _free(target + ".unpacking")
    size = sum(os.path.getsize(f) for f in files)
    most = max(SMALL, size * RATIO)
    room = shutil.disk_usage(os.path.dirname(os.path.abspath(path))).free - ROOM
    source = None
    try:
        zipped = files[0].lower().endswith(".zip") or files[0].lower().endswith(".zip.001")
        source = _zip(files, most, room) if zipped else archive.apart(files, stopped)
        os.mkdir(_long(work))
        seen, count, told, came, written = set(), 0, 0, 0, {}
        for name, length, pieces in source:
            count += 1
            told += length or 0
            if count > MOST_FILES:
                raise Unusable("number of files")
            if told > most:
                raise Unusable("grows too much")
            if told > room:
                raise Unusable("no space")
            # "..", drive letters and the like are gone after this.
            out = os.path.join(work, core.safe_path(name))
            first, ext = os.path.splitext(out)
            k = 1
            while core.same_name(out) in seen:       # two names that are one file to the disk
                k += 1
                out = f"{first} ({k}){ext}"
            seen.add(core.same_name(out))
            os.makedirs(_long(os.path.dirname(out)), exist_ok=True)
            if isinstance(pieces, str):             # the same as an earlier file, which is copied
                if pieces not in written:
                    raise Unusable("link")
                told += os.path.getsize(_long(written[pieces]))
                if told > min(most, room):
                    raise Unusable("grows too much")
                pieces = _again(written[pieces])
            written[name] = out
            with open(_long(out), "xb") as f:
                for data in pieces:
                    came += len(data)
                    if came > min(most, room) or length is not None and f.tell() + len(data) > length:
                        raise Unusable("larger than it says")
                    if stopped():
                        raise Unusable("stopped")
                    f.write(data)
            mark(_long(out))
        if not count:
            raise Unusable("number of files")
        inside, same = os.listdir(_long(work)), stem
        target = _free(target)
        if inside == [same] and os.path.isdir(_long(os.path.join(work, same))):     # no folder with the same name twice
            os.rename(_long(os.path.join(work, same)), _long(target))
        else:
            os.rename(_long(work), _long(target))
        return target
    except (archive.Broken, zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, ValueError, zlib.error) as e:
        raise Unusable(str(e) if isinstance(e, archive.Broken) else type(e).__name__)
    finally:
        if source:
            source.close()                  # ends the reading process
        if os.path.isdir(_long(work)):
            shutil.rmtree(_long(work), ignore_errors=True)


def _again(path):
    with open(_long(path), "rb") as f:
        while data := f.read(1024 * 1024):
            yield data


def _zip(files, most, room):
    """The files in a ZIP archive, in the form of `archive.entries`. What it says about itself is looked at first."""
    with archive.Volumes(files) as source, zipfile.ZipFile(source) as z:
        items = [i for i in z.infolist() if not i.is_dir()]
        total = sum(i.file_size for i in items)
        if not items or len(items) > MOST_FILES:
            raise Unusable("number of files")
        if total > most:
            raise Unusable("grows too much")
        if total > room:
            raise Unusable("no space")
        for i in items:
            if i.flag_bits & 1:
                raise Unusable("password")
            if stat.S_ISLNK(i.external_attr >> 16):
                continue                        # a link could point anywhere

            def pieces(i=i):
                with z.open(i) as f:
                    while data := f.read(1024 * 1024):
                        yield data
            yield _name(i), i.file_size, pieces()


def _name(item):
    """Old Chinese zip programs write names in GBK without saying so; Python then reads them as cp437."""
    if item.flag_bits & 0x800 or item.filename.isascii():
        return item.filename
    raw = item.orig_filename.encode("cp437", "replace")
    for code in ("utf-8", "gbk"):
        try:
            return raw.decode(code)
        except UnicodeDecodeError:
            continue
    return item.filename


def perform(what):
    """"sleep" or "off". Shutting down is not forced: a program with unsaved work can still stop it."""
    if core.WINDOWS and what == "sleep":
        ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
    elif core.WINDOWS:
        subprocess.Popen(["shutdown", "/s", "/t", "0"], creationflags=core.NO_WINDOW)
    elif sys.platform == "darwin":
        subprocess.Popen(["osascript", "-e", f'tell app "System Events" to {"sleep" if what == "sleep" else "shut down"}'])
    else:
        subprocess.Popen(["systemctl", "suspend" if what == "sleep" else "poweroff"])
