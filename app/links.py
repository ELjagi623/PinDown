"""Addresses and file names as people paste them and servers send them. Pure text work: nothing here opens a connection."""
import base64
import binascii
import email.header
import re
import unicodedata
import urllib.parse

_PARTS = re.compile(r"(https?|ftps?)://([^/?#\\]*)(.*)", re.I | re.S)
_BARE = re.compile(r"(?:(?:[\w-]+\.)+[^\W\d_]{2,24}|\d{1,3}(?:\.\d{1,3}){3}|localhost(?=:))(?::\d{1,5})?/\S*", re.I)
_NEAR = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}[:/]|localhost:", re.I)       # addresses in a building rarely have https


# ---------------------------------------------------------------- addresses

def _host(name):
    """bücher.example -> xn--bcher-kva.example, as browsers do it."""
    if name.isascii():
        return name
    out = []
    for label in re.split("[.\u3002\uff0e\uff61]", name):
        label = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", label).lower())
        out.append(label if label.isascii() else "xn--" + label.encode("punycode").decode("ascii"))
    return ".".join(out)


def _escape(text):
    """Only what can't be sent as it is. Everything else stays: signed addresses don't survive changes."""
    return re.sub(r"[^\x21-\x7e]+", lambda m: urllib.parse.quote(m[0].encode("utf-8", "replace")), text)


def split(url, ftp=False):
    """(address that can be sent as it is, (name, password) or None). Raises ValueError. The name and the password are never
    part of the address again, so that they reach no list, no log and no other device."""
    m = _PARTS.fullmatch(re.sub(r"[\t\r\n]", "", url).strip())
    if not m or m[1].lower().startswith("ftp") and not ftp:
        raise ValueError("not a web address")
    login, _, place = m[2].rpartition("@")
    if place.startswith("["):
        host, port = re.fullmatch(r"(\[[0-9a-f:.]+\])(:\d*)?", place, re.I).groups() if re.fullmatch(
            r"\[[0-9a-f:.]+\](:\d*)?", place, re.I) else ("", "")
    else:
        host, colon, port = place.partition(":")
        host, port = _host(urllib.parse.unquote(host)), colon + port
    # NFKC can turn one sign into several, also into "/" or "@": nobody may be led to another place that way.
    if not re.fullmatch(r"[\w.~!$&'()*+,;=\[\]:-]+", host, re.A) or not re.fullmatch(r"(:\d*)?", port or "") \
            or int((port or "")[1:] or 0) > 65535:
        raise ValueError("not a web address")
    rest = _escape(m[3])
    if m[1].lower().startswith("ftp"):      # there these are letters of the name like any other
        rest = rest.replace("?", "%3F").replace("#", "%23")
    name, _, word = login.partition(":")
    return f"{m[1].lower()}://{host}{port if port and port != ':' else ''}{rest if rest[:1] in ('/', '', chr(92)) else '/' + rest}", \
        (urllib.parse.unquote(name), urllib.parse.unquote(word)) if login else None


def redirect(url, location):
    """Where a Location header leads. http.client hands it over byte by byte; servers send UTF-8, GBK or whatever they like."""
    raw = location.strip().encode("latin-1", "replace")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = re.sub(rb"[^\x21-\x7e]", lambda m: b"%%%02X" % m[0][0], raw).decode("ascii")
    return split(urllib.parse.urljoin(url, text))[0]


def bare(text):
    """Is this an address without https:// in front?"""
    return bool(_BARE.fullmatch(text))


# Chinese download managers wrap links of any kind: Xunlei, FlashGet, QQ Xuanfeng.
WRAPPED = re.compile(r"(thunder|flashget|qqdl)://", re.I)
_INSIDE = re.compile(r"(https?|ftps?)://|magnet:\?|ed2k:", re.I)


def unwrap(link):
    """What is inside a thunder://, flashget:// or qqdl:// link: an address, a magnet link or an ed2k link. Other links, and those
    that hold nothing of this kind, come back as they are. A path on this computer or in its network is never taken out of one:
    the link may come from a website."""
    found = link.strip().strip('"<>')
    if not WRAPPED.match(found):
        return link
    for _ in range(3):                              # some are wrapped twice
        m = WRAPPED.match(found)
        if not m:
            break
        code = urllib.parse.unquote(found[m.end():])
        code = re.sub(r"\s", "", code.partition("&")[0]).replace("-", "+").replace("_", "/")
        code = code[:-1] if code.endswith("=/") or code.endswith("/") and len(code) % 4 == 1 else code       # some browsers add one
        code = code.rstrip("=")
        try:
            found = decode(base64.b64decode(code + "=" * (-len(code) % 4), validate=True)).strip("\0 \t\r\n")
        except (binascii.Error, ValueError):
            return link
        found = re.sub(r"^AA(.*)ZZ$|^\[FLASHGET\](.*?)(?:\[FLASHGET\])?$", lambda n: n[1] or n[2] or "", found, flags=re.S | re.I).strip()
    if not _INSIDE.match(found) and not bare(found):
        return link
    # Signs that would stand for many addresses in what a user types are only a name here.
    return _COUNTER.sub(lambda n: n[0].replace("[", "%5B").replace("]", "%5D"), re.sub(r"[\t\r\n]", "", found))


def candidates(link):
    """[(address, login), ...]: what to try for a link that was pasted, the likely one first. Raises ValueError."""
    link = unwrap(link)
    if re.match(r"[a-z][a-z0-9+.-]*://", link, re.I):
        return [split(link, ftp=True)]
    if not bare(link):
        raise ValueError("not a web address")
    return [split(f"{s}://{link}") for s in (("http", "https") if _NEAR.match(link) else ("https", "http"))]


_COUNTER = re.compile(r"\[(?:(\d{1,9})-(\d{1,9})|([a-z])-([a-z])|([A-Z])-([A-Z]))(?::(\d{1,4}))?\]")


def expand(link, most=500):
    """file[001-100].zip as a hundred addresses, also with letters ([a-z]) and steps ([0-100:10]). At most one more than `most`."""
    out = [link]
    while True:
        m = _COUNTER.search(out[0])
        if not m or re.fullmatch(r"[a-z][a-z0-9+.-]*://", out[0][:m.start()], re.I):
            return out
        step = max(int(m[7] or 1), 1)
        a, b = (int(m[1]), int(m[2])) if m[1] else (ord(m[3] or m[5]), ord(m[4] or m[6]))
        width = len(m[1]) if m[1] and m[1][0] == "0" else 0
        values = range(a, b + 1, step) if a <= b else range(a, b - 1, -step)
        words = [str(v).zfill(width) if m[1] else chr(v) for v in values[:most + 1]]
        out = [_COUNTER.sub(lambda _: w, x, count=1) for x in out for w in words][:most + 1]


def hidden(link):
    """The link without name and password, for showing it."""
    return re.sub(r"^(\s*[a-z][a-z0-9+.-]*://)[^/?#\s]*@", r"\1", link, flags=re.I)


# ---------------------------------------------------------------- names

def _chinese(raw):
    """Do these bytes look like GBK, not like a western alphabet? Ordinary signs and characters lie in A1-A9 and B0-D7."""
    good = all = i = 0
    while i < len(raw):
        if raw[i] < 0x80:
            i += 1
            continue
        if i + 1 >= len(raw) or raw[i + 1] < 0x40:
            return False
        all += 1
        good += raw[i + 1] >= 0xa1 and (0xa1 <= raw[i] <= 0xa9 or 0xb0 <= raw[i] <= 0xd7)
        i += 2
    return good * 2 > all


def decode(raw):
    """Bytes of unknown writing as text: UTF-8, else GBK, else Western."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if _chinese(raw):
        try:
            return raw.decode("gb18030")
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def _repair(value):
    """A name as it stood in a header, where http.client reads every byte as one letter."""
    if re.search(r"=\?[\w-]+\?[bq]\?[^?]*\?=", value, re.I):
        try:
            return str(email.header.make_header(email.header.decode_header(value)))
        except (ValueError, LookupError, email.header.HeaderParseError):
            pass
    raw = value.encode("latin-1", "replace")
    if value.isascii() and re.search(r"%[0-9a-f]{2}", value, re.I):
        raw = urllib.parse.unquote_to_bytes(raw)
    return decode(raw)


def header_name(disposition):
    """The file name in a Content-Disposition header, or None."""
    found = {}
    for key, value in re.findall(r';\s*([\w.*-]+)\s*=\s*("(?:\\.|[^"\\])*"?|[^;]*)', ";" + disposition):
        value = value.strip()
        if value.startswith('"'):
            value = re.sub(r'\\(["\\])', r"\1", value[1:-1] if value.endswith('"') and len(value) > 1 else value[1:])
        found.setdefault(key.lower(), value)
    star = re.fullmatch(r"([\w-]+)'[^']*'(.*)", found.get("filename*") or "")
    if star:
        raw = urllib.parse.unquote_to_bytes(star[2].encode("latin-1", "replace"))
        try:
            return raw.decode(star[1])
        except (LookupError, UnicodeDecodeError):
            return decode(raw)
    value = found.get("filename*") or found.get("filename")
    return _repair(value) if value else None


def path_name(url):
    """The last part of an address, readable."""
    return decode(urllib.parse.unquote_to_bytes(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]))
