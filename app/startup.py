"""PinDown starts with the computer and waits in the background, so that paired devices can count on it."""
import os
import plistlib
import sys

from . import core

HIDDEN = "--background"         # started like this, no window opens
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "PinDown"
AGENT = os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", "app.pindown.plist")


def possible():
    """Only the built program: from source there is nothing that could be started simply."""
    return bool(getattr(sys, "frozen", False)) and (core.WINDOWS or sys.platform == "darwin")


def switch(on):
    """Returns whether it worked. Windows' own switch in the Task Manager stays in charge: this doesn't touch it."""
    try:
        (_windows if core.WINDOWS else _mac)(on)
        return True
    except OSError:
        return False


def _windows(on):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as k:
        if on:
            command = f'"{sys.executable}" {HIDDEN}'
            try:
                if winreg.QueryValueEx(k, NAME)[0] == command:
                    return
            except FileNotFoundError:
                pass
            winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(k, NAME)
            except FileNotFoundError:
                pass


def _mac(on):
    if on:
        data = plistlib.dumps({"Label": "app.pindown", "ProgramArguments": [sys.executable, HIDDEN], "RunAtLoad": True,
                               "ProcessType": "Interactive"})
        try:
            with open(AGENT, "rb") as f:
                if f.read() == data:
                    return
        except FileNotFoundError:
            pass
        os.makedirs(os.path.dirname(AGENT), exist_ok=True)
        with open(AGENT, "wb") as f:
            f.write(data)
    else:
        try:
            os.remove(AGENT)
        except FileNotFoundError:
            pass
