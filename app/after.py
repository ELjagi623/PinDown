"""What can happen after a download: unpack an archive, put the computer to sleep or shut it down."""
import ctypes
import os
import shutil
import stat
import subprocess
import sys
import zipfile
import zlib

from . import core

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


def unpack(archive, stopped=lambda: False, mark=lambda path: None):
    """Unpack a .zip into a new folder next to it and return that folder. The archive stays, and nothing that
    exists is touched. `mark` is called with every file. Raises Unusable or OSError and leaves nothing behind."""
    target = _free(os.path.splitext(archive)[0])
    work = _free(target + ".unpacking")
    size = os.path.getsize(archive)
    try:
        with zipfile.ZipFile(archive) as z:
            items = [i for i in z.infolist() if not i.is_dir()]
            total = sum(i.file_size for i in items)
            if not items or len(items) > MOST_FILES:
                raise Unusable("number of files")
            if total > max(SMALL, size * RATIO):
                raise Unusable("grows too much")
            if total + ROOM > shutil.disk_usage(os.path.dirname(os.path.abspath(archive))).free:
                raise Unusable("no space")
            os.mkdir(_long(work))
            seen, left = set(), total
            for i in items:
                if i.flag_bits & 1:
                    raise Unusable("password")
                if stat.S_ISLNK(i.external_attr >> 16):
                    continue                        # a link could point anywhere
                # "..", drive letters and the like are gone after this.
                path = os.path.join(work, core.safe_path(_name(i)))
                stem, ext = os.path.splitext(path)
                k = 1
                while os.path.normcase(path) in seen:       # two names that are the same to Windows
                    k += 1
                    path = f"{stem} ({k}){ext}"
                seen.add(os.path.normcase(path))
                os.makedirs(_long(os.path.dirname(path)), exist_ok=True)
                with z.open(i) as source, open(_long(path), "xb") as f:
                    while data := source.read(1024 * 1024):
                        left -= len(data)
                        if left < 0:
                            raise Unusable("larger than it says")
                        if stopped():
                            raise Unusable("stopped")
                        f.write(data)
                mark(_long(path))
        inside, name = os.listdir(_long(work)), os.path.splitext(os.path.basename(archive))[0]
        target = _free(target)
        if inside == [name] and os.path.isdir(_long(os.path.join(work, name))):     # no folder with the same name twice
            os.rename(_long(os.path.join(work, name)), _long(target))
        else:
            os.rename(_long(work), _long(target))
        return target
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, ValueError, zlib.error) as e:
        raise Unusable(type(e).__name__)
    finally:
        if os.path.isdir(_long(work)):
            shutil.rmtree(_long(work), ignore_errors=True)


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
