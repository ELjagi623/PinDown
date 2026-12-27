"""pindown: links, with which the browser extension starts PinDown.

Every web page can open such a link, so it does one thing only: PinDown starts, or shows its window. The command that is
registered does not contain the link, and nothing that arrives with one is read. On a Mac the link is named in Info.plist
(build_mac.sh) and reaches the program as an Apple event, see `mac.listen`."""
import os
import re
import sys

from . import core

SCHEME = "pindown"
FLAG = "--link"                             # says that a link started the program
KEY = r"Software\Classes" + "\\" + SCHEME   # of the current user only; installer.iss writes the same


def plain(argv):
    """The arguments of a start. Of one by a link there are none, whatever came with it."""
    if argv[1:2] == [FLAG] or any(a.lower().startswith(SCHEME + ":") for a in argv[1:]):
        return argv[:1]
    return argv


def command(program):
    return f'"{program}" {FLAG}'            # no "%1": the link itself is not passed on


def _installed(program):
    return os.path.isfile(os.path.join(os.path.dirname(program), "unins000.exe"))


def register(program=None, key=KEY):
    """Point the links to this program, at each start: it may have been moved. An installed copy keeps them as long as it is
    there; a portable one leaves them to it. Returns whether they lead here now."""
    if not program:
        if not (core.WINDOWS and getattr(sys, "frozen", False)):    # from source there is nothing to start simply
            return False
        program = sys.executable
    import winreg

    def read(below, name=None):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key + below) as k:
                return str(winreg.QueryValueEx(k, name)[0])
        except OSError:
            return None
    there = re.match(r'"([^"]+)"', read(r"\shell\open\command") or "")
    other = there[1] if there else ""
    if os.path.normcase(other) != os.path.normcase(program) and os.path.isfile(other) and _installed(other) and not _installed(program):
        return False
    try:
        for below, name, value in (("", None, "URL:PinDown"), ("", "URL Protocol", ""), (r"\DefaultIcon", None, f"{program},0"),
                                   (r"\shell\open\command", None, command(program))):
            if read(below, name) != value:
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + below) as k:
                    winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        return True
    except OSError:
        return False
