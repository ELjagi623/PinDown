# SPDX-License-Identifier: AGPL-3.0-or-later
"""Links to netdisks: which site they belong to, and how one file or folder of a netdisk is written down as a link of its own,
which the list of downloads keeps. That link holds no cookies and no tokens."""
import base64
import importlib
import json
import re
import urllib.parse

from ..net import UserError
from .base import Item, Share

KEYS = ("baidu", "quark", "aliyun", "xunlei", "uc", "pan115", "tianyi", "yidong", "pan123", "pikpak", "guangya")      # as shown
SCHEME = "netdisk://"
_URL = re.compile(r"https?://[^\s<>\"'\u3000-\u303f\u3400-\u9fff\uff00-\uffef]+", re.I)
_CODE = re.compile(r"(?:提取码|访问码|提取密码|访问密码|密码|口令|pwd|code)\s*[:：=]?\s*([A-Za-z0-9]{4,8})(?![A-Za-z0-9])", re.I)
_found = None


def providers():
    """{key: Provider}. A netdisk whose module does not load is left out."""
    global _found
    if _found is None:
        found = {}
        for key in KEYS:
            try:
                found[key] = importlib.import_module("." + key, __name__).provider
            except ImportError as e:
                if e.name != f"{__name__}.{key}":
                    raise
        _found = found
    return _found


def provider(key):
    try:
        return providers()[key]
    except KeyError:
        raise UserError("pan_failed", detail=key)


def recognize(url):
    for p in providers().values():
        try:
            share = p.recognize(url)
        except ValueError:
            share = None
        if share:
            return share
    return None


def find(text):
    """All netdisk shares in a copied text, each once. A code written next to a link goes with it."""
    text = text[:100_000]
    links = [(m.start(), m.end(), m[0].rstrip(".,;:!?)]}")) for m in _URL.finditer(text)]
    shares, seen = [], set()
    for n, (start, end, url) in enumerate(links):
        share = recognize(url)
        if not share or (share.provider, share.sid) in seen:
            continue
        seen.add((share.provider, share.sid))
        if not share.code:              # written behind the link, or else before it, but not beyond the neighbouring links
            after = text[end:links[n + 1][0] if n + 1 < len(links) else end + 120][:120]
            before = text[links[n - 1][1] if n else 0:start][-60:]
            found = _CODE.search(after) or (_CODE.search(before) if not n else None)
            share.code = found[1] if found else ""
        shares.append(share)
    return shares


def write(key, share, item):
    """The link under which the list keeps this file or folder."""
    ref = {"u": share.url if share else "", "c": share.code if share else "", "i": item.id, "n": item.name,
           "s": item.size, "d": item.folder, "x": item.extra}
    packed = base64.urlsafe_b64encode(json.dumps(ref, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return f"{SCHEME}{key}/{urllib.parse.quote(item.name)}?r={packed.decode('ascii').rstrip('=')}"


def read(link):
    """(provider, Share or None, Item) of a link that `write` has made."""
    try:
        parts = urllib.parse.urlsplit(link)
        packed = urllib.parse.parse_qs(parts.query)["r"][0]
        ref = json.loads(base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4)).decode("utf-8"))
        p = provider(parts.netloc)
        share = None
        if ref["u"]:
            share = p.recognize(ref["u"])
            share.code = ref["c"]
        return p, share, Item(ref["i"], ref["n"], ref["s"], ref["d"], ref["x"])
    except (KeyError, IndexError, ValueError, TypeError, AttributeError):
        raise UserError("bad_link")
