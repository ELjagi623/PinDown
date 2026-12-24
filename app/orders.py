"""Orders from the command line and from other programs, in the way of Internet Download Manager:

    PinDown.exe /d URL [/p folder] [/f name] [/n] [/a] [/q]      /s starts the queues

They are handed to the window that is open, as small files; without one, it is opened. /n asks nothing, /a only puts the
download on the list, /q ends PinDown once everything is done, unless its window is open."""
import json
import os
import re
import time

from . import core

WORDS = {"d": "link", "p": "folder", "f": "name", "a": "wait", "n": "quiet", "q": "quit", "s": "start", "h": ""}
WITH = "dpf"                    # these are followed by a value
FRESH = 600                     # seconds: older ones are forgotten


def _place():
    return os.path.join(core.HOME, "orders")


def meant(arguments, console):
    """Are these for the window? With a console, only what begins like the orders of IDM."""
    return bool(arguments) and (bool(re.fullmatch(r"/[dpfanqsh]", arguments[0], re.I)) or not console and arguments[0] not in ("-h", "--help"))


def read(arguments):
    """{"link", "folder", "name", "wait", "quiet", "quit", "start"}, only what was said, or None if it is no order."""
    order, rest = {}, list(arguments)
    while rest:
        word = rest.pop(0)
        m = re.fullmatch(r"/([dpfanqsh])", word, re.I)
        key = WORDS[m[1].lower()] if m else ""
        if m and m[1].lower() in WITH:
            if not rest:
                return None
            order[key] = rest.pop(0)
        elif key:
            order[key] = True
        elif not m and "link" not in order and not word.startswith("-"):      # only an address
            order["link"] = word
    if "folder" in order:
        order["folder"] = os.path.abspath(os.path.expanduser(order["folder"]))
    if "link" in order and re.fullmatch(r".*\.torrent", order["link"], re.I) and "://" not in order["link"]:
        order["link"] = os.path.abspath(order["link"])
    return order or None


def send(order):
    os.makedirs(_place(), exist_ok=True)
    path = os.path.join(_place(), f"{time.time_ns()}")
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(order, f)
    os.replace(path + ".new", path + ".json")


def take():
    """The orders that have come in, the oldest first. Each is given once."""
    try:
        names = sorted(n for n in os.listdir(_place()) if n.endswith(".json"))
    except OSError:
        return []
    found = []
    for n in names:
        path = os.path.join(_place(), n)
        try:
            fresh = time.time() - os.path.getmtime(path) < FRESH
            with open(path, encoding="utf-8") as f:
                order = json.load(f)
            os.remove(path)
            if fresh and isinstance(order, dict):
                found.append(order)
        except (OSError, ValueError):
            continue
    return found
