"""Other download programs on this computer: Xunlei (Thunder), Internet Download Manager, qBittorrent, and one that the user
chooses. PinDown hands them an address and nothing else: they see neither the browser's cookies nor what is already here."""
import base64
import os
import re
import subprocess
import sys

from . import core

# What each of them can take: "web" (http, https, ftp), "magnet", "torrent" (a .torrent file or the address of one).
TAKES = {"thunder": {"web", "magnet", "torrent"}, "idm": {"web"}, "qbittorrent": {"magnet", "torrent"}, "own": {"web", "magnet", "torrent"}}
NAMES = {"idm": "IDM", "qbittorrent": "qBittorrent"}


def kinds(address, name=""):
    """What an address is, or nothing if it is none that may be handed over. It becomes an argument of another program: only
    addresses with a scheme and .torrent files that are there, so that nothing can pass for an option."""
    if not isinstance(address, str) or not address or len(address) > 20000 or re.search(r"[\x00-\x1f\x7f]", address):
        return set()
    if re.match(r"magnet:\?", address, re.I):
        return {"magnet"}
    if re.match(r"(https?|ftps?)://[^/\s]+", address, re.I):
        path = re.split(r"[?#]", address)[0]
        torrent = path.lower().endswith(".torrent") or str(name).lower().endswith(".torrent")
        return {"web", "torrent"} if torrent else {"web"}
    if address.lower().endswith(".torrent") and os.path.isabs(address) and os.path.isfile(address):
        return {"torrent"}
    return set()


def address_of(task, look_up, kept=""):
    """What another program gets for a download on the list, or "" if there is nothing that it could take. `look_up`:
    (link) -> (folder, files), asked only where the link may lead to a page and not to the file itself; `kept`: our copy
    of a torrent's file."""
    link = task["link"]
    if task["torrent"]:
        return link if kinds(link) else kept if kinds(kept) else ""
    if not link or task["stream"] or len(task["names"]) != 1:        # many files, or a video in many parts
        return ""
    try:
        files = look_up(link)[1]
    except core.UserError:          # PinDown cannot reach it: that is when another program is wanted most
        return link if kinds(link) else ""
    found = next((f for f in files if f.path == task["names"][0]), files[0] if len(files) == 1 else None)
    address = getattr(found, "page_url", "")
    return address if kinds(address) else link if kinds(link) else ""


def _registry(root, path, name=""):
    import winreg
    try:
        with winreg.OpenKey(getattr(winreg, root), path) as key:
            value = winreg.QueryValueEx(key, name)[0]
    except OSError:
        return ""
    return os.path.expandvars(value) if isinstance(value, str) else ""


def _exe(command):
    """The program in a command line of the registry, if it is there."""
    m = re.match(r'\s*"([^"]+)"|\s*(.+?\.exe)(?=\s|$)', command or "", re.I)
    path = (m[1] or m[2]) if m else ""
    return path if path.lower().endswith(".exe") and os.path.isfile(path) else ""


def _first(paths):
    return next((p for p in paths if p and os.path.isfile(p)), "")


def _folders():
    return [os.environ[k] for k in ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(k)]


def _thunder():
    if core.WINDOWS:            # what Windows would start for a thunder:// link; an entry that was left behind does not count
        return _exe(_registry("HKEY_CLASSES_ROOT", r"thunder\shell\open\command"))
    return next((p for p in ("/Applications/Thunder.app", "/Applications/迅雷.app") if os.path.isdir(p)), "")


def _idm():
    if not core.WINDOWS:
        return ""
    return _first([_registry("HKEY_CURRENT_USER", r"Software\DownloadManager", "ExePath"),
                   *(os.path.join(f, "Internet Download Manager", "IDMan.exe") for f in _folders())])


def _qbittorrent():
    if core.WINDOWS:
        kept = [_registry("HKEY_LOCAL_MACHINE", path, "InstallLocation") for path in (r"SOFTWARE\qBittorrent", r"SOFTWARE\WOW6432Node\qBittorrent")]
        return _first([*(os.path.join(f, "qbittorrent.exe") for f in kept if f), *(os.path.join(f, "qBittorrent", "qbittorrent.exe") for f in _folders())])
    return next((p for p in ("/Applications/qbittorrent.app", "/Applications/qBittorrent.app") if os.path.isdir(p)), "")


def usable(program):
    """May this be chosen as the user's own program? A script would read parts of an address as commands."""
    if not program or not os.path.isabs(program):
        return False
    if core.WINDOWS:
        return program.lower().endswith(".exe") and os.path.isfile(program)
    return program.endswith(".app") and os.path.isdir(program) if sys.platform == "darwin" else False


def name_of(program):
    return os.path.splitext(os.path.basename(program.rstrip("/\\")))[0]


def found(own=""):
    """{id: program} of those that are on this computer. `own`: the program that the user has chosen."""
    every = {"thunder": _thunder(), "idm": _idm(), "qbittorrent": _qbittorrent(), "own": own if usable(own) else ""}
    return {k: v for k, v in every.items() if v}


def title(id, program, thunder):
    """How a program is called on a button. `thunder`: Xunlei in the user's language."""
    return thunder if id == "thunder" else name_of(program) if id == "own" else NAMES[id]


def offers(address, own="", thunder="Thunder", name=""):
    """[{"id", "name"}]: the programs that can take this address."""
    what = kinds(address, name)
    return [{"id": id, "name": title(id, program, thunder)} for id, program in found(own).items() if what & TAKES[id]] if what else []


def wrapped(address):
    """The thunder:// form of an address."""
    return "thunder://" + base64.b64encode(f"AA{address}ZZ".encode("utf-8")).decode("ascii")


def give(id, address, own="", name=""):
    """Start that program with the address. Returns whether it was started."""
    program = found(own).get(id)
    if not program or not kinds(address, name) & TAKES[id]:
        return False
    what = kinds(address, name)
    try:
        if id == "thunder" and "web" in what:
            _open(wrapped(address), program)
        elif sys.platform == "darwin":
            _run(["open", "-a", program, address])
        else:
            _run([program, *(["/d"] if id == "idm" else []), address])
    except OSError:
        return False
    return True


def _open(link, program):
    """A thunder:// link goes where Windows or macOS send it: Xunlei starts if it is not running."""
    if core.WINDOWS:
        os.startfile(link)
    else:
        _run(["open", "-a", program, link])


def _run(command):
    # The program lives longer than PinDown: it must not inherit what our bootloader left.
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI_", "_MEIPASS"))}
    subprocess.Popen(command, env=clean, close_fds=True)
