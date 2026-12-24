"""How this computer reaches the internet: through which proxy, whether at all, and whether the network wants a login first.

A download that loses the network has not failed. Whoever meets an error asks `explain` what is really the matter and, if
it is one of WAIT, says so and stays in `wait` until the network is back. Nothing here changes a setting of the computer.
"""
import base64
import ctypes
import fnmatch
import http.client
import ipaddress
import json
import os
import queue
import re
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


class UserError(Exception):
    """A problem to show to the user. `key` names a text in strings.json."""

    def __init__(self, key, **values):
        super().__init__(key)
        self.key, self.values = key, values


# ---------------------------------------------------------------- the proxy

FRESH = 2                         # seconds for which what the computer says about its proxy is not asked again
ALIVE, DEAD = 10, 20              # seconds for which a proxy program counts as running, or as closed
mode, address = "system", ""      # "system", "none" or "own" with its address
beside = ()                       # sites that are asked without the user's own proxy: "example.com", "*.example.com"
_read, _checked, _script_said = (0.0, {}), {}, {}
_gate, _doors = threading.Lock(), {}


def use(how, own="", without=""):
    """The user's choice. It counts from the next connection on."""
    global mode, address, beside, _read
    beside = tuple(filter(None, re.split(r"[\s,;]+", str(without or "").lower())))
    mode, address, _read = how if how in ("none", "own") else "system", form(own) or "", (0.0, {})


def remembered(settings):
    """Take over the choice from the settings of the window, for the command line."""
    try:
        with open(settings, encoding="utf-8") as f:
            s = json.load(f)
        use(s.get("proxy"), s.get("proxy_address") or "", s.get("proxy_without") or "")
    except (OSError, ValueError, AttributeError, TypeError):
        pass


def form(text):
    """A proxy address as "http://host:port" or "socks5h://host:port" (names are then looked up by the proxy), or None."""
    text = str(text or "").strip()
    try:
        p = urllib.parse.urlsplit(text if "://" in text else "http://" + text)
        kind = p.scheme.lower()
        if kind not in ("http", "https") and not kind.startswith("socks") or not p.hostname or re.search(r"[\s\x00-\x1f\"\\]", text) \
                or p.path not in ("", "/") or p.query or p.fragment:
            return None
        # "https://" nearly always means "for https" here; proxies that are themselves reached by TLS are very rare.
        kind, port = ("socks5h", p.port or 1080) if kind.startswith("socks") else ("http", p.port or 80)
    except ValueError:
        return None
    host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
    login = p.netloc.rpartition("@")[0]
    return f"{kind}://{login + '@' if login else ''}{host}:{port}"


def _inside(host):
    """This very computer. Browsers never ask a proxy for it either."""
    host = (host or "").lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _private(host):
    """An address that only exists in the network around this computer."""
    try:
        a = ipaddress.ip_address((host or "").strip("[]"))
        return a.is_private or a in ipaddress.ip_network("100.64.0.0/10") if a.version == 4 else a.is_private
    except ValueError:
        return False


def proxy(url):
    """The proxy for this address, or None. One whose program was closed does not count: then it goes without."""
    global _read
    try:
        p = urllib.parse.urlsplit(url)
        scheme, host = p.scheme.lower(), p.hostname or ""
    except ValueError:
        return None
    if mode == "none" or not host or _inside(host):
        return None
    if mode == "own":
        found = None if _private(host) or "." not in host or _spared(host.lower()) else address
    else:
        when, all = _read
        if time.monotonic() - when > FRESH:
            all = urllib.request.getproxies()
            _read = time.monotonic(), all
        found = all.get(scheme) or all.get("all")
        if found and urllib.request.proxy_bypass(host):
            found = None
        elif not found:
            found = _script(url, scheme, host)
    found = form(found)
    return found if found and _runs(found) else None


def _spared(host):
    return any(fnmatch.fnmatchcase(host, s) or host == s.removeprefix("*.") or "*" not in s and host.endswith("." + s) for s in beside)


def _runs(found):
    """Does somebody listen there? Asked by one at a time: Windows needs two seconds to say no."""
    p = urllib.parse.urlsplit(found)
    with _gate:
        when, good = _checked.get(found, (None, False))
        if when is None or time.monotonic() - when > (ALIVE if good else DEAD):
            try:
                socket.create_connection((p.hostname, p.port), 3).close()
                good = True
            except OSError:
                good = False
            _checked[found] = time.monotonic(), good
        return good


def _script(url, scheme, host):
    """The proxy that a setup script (PAC) names for this address. Only Windows; it runs the script for us."""
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            script = str(winreg.QueryValueEx(k, "AutoConfigURL")[0])
    except OSError:
        return None
    return _ask_script(script, scheme, host) if script else None


def _ask_script(script, scheme, host):
    key = script, scheme, host
    with _gate:
        when, found = _script_said.get(key, (None, None))
        if when is not None and time.monotonic() - when < 60:
            return found

        class Options(ctypes.Structure):
            _fields_ = [("flags", ctypes.c_uint32), ("detect", ctypes.c_uint32), ("script", ctypes.c_wchar_p), ("reserved", ctypes.c_void_p),
                        ("reserved2", ctypes.c_uint32), ("logon", ctypes.c_int)]

        class Info(ctypes.Structure):
            _fields_ = [("access", ctypes.c_uint32), ("proxy", ctypes.c_void_p), ("bypass", ctypes.c_void_p)]
        found = None
        try:
            lib, free = ctypes.WinDLL("winhttp"), ctypes.windll.kernel32.GlobalFree
            lib.WinHttpOpen.restype, free.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
            session = ctypes.c_void_p(lib.WinHttpOpen("PinDown", 1, None, None, 0))
            lib.WinHttpSetTimeouts(session, 3000, 3000, 3000, 3000)
            info = Info()
            if lib.WinHttpGetProxyForUrl(session, ctypes.c_wchar_p(f"{scheme}://{host}/"), ctypes.byref(Options(2, 0, script, None, 0, 1)), ctypes.byref(info)):
                if info.access == 3 and info.proxy:
                    found = re.split(r"[;\s]+", ctypes.wstring_at(info.proxy))[0].rpartition("=")[2]
                for p in (info.proxy, info.bypass):
                    if p:
                        free(p)
            lib.WinHttpCloseHandle(session)
        except (OSError, AttributeError, ValueError):
            pass
        if len(_script_said) > 500:
            _script_said.clear()
        _script_said[key] = time.monotonic(), found
        return found


def curl(url):
    """(arguments, lines for its config) that make curl go the same way. A password belongs into the config, which others
    cannot read."""
    via = proxy(url)
    if not via:
        return ["--noproxy", "*"], []
    if "@" in via:
        quoted = via.replace("\\", "\\\\").replace('"', '\\"')
        return ["--noproxy", "", "--suppress-connect-headers"], [f'proxy = "{quoted}"']
    return ["--noproxy", "", "--proxy", via, "--suppress-connect-headers"], []


def login(via):
    """The header with the name and password of a proxy, or None."""
    p = urllib.parse.urlsplit(via)
    if p.username is None:
        return None
    words = f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password or '')}"
    return "Basic " + base64.b64encode(words.encode()).decode()


def socks(via, there, timeout=30):
    """A connection to `there` through a SOCKS5 proxy."""
    p, (host, port) = urllib.parse.urlsplit(via), there
    s = socket.create_connection((p.hostname, p.port), timeout)
    try:
        def read(n):
            data = b""
            while len(data) < n:
                more = s.recv(n - len(data))
                if not more:
                    raise OSError("the proxy hung up")
                data += more
            return data
        name, word = (urllib.parse.unquote(x or "").encode()[:255] for x in (p.username, p.password))
        s.sendall(b"\5\2\0\2" if p.username else b"\5\1\0")
        version, way = read(2)
        if way == 2:
            s.sendall(bytes([1, len(name)]) + name + bytes([len(word)]) + word)
            way = read(2)[1]
        if version != 5 or way:
            raise OSError("the proxy refuses")
        name = host.strip("[]").encode("idna" if not host.isascii() else "ascii")
        s.sendall(b"\5\1\0\3" + bytes([len(name)]) + name + struct.pack(">H", port))
        _, answer, _, kind = read(4)
        if answer:
            raise OSError("the proxy cannot connect")
        read({1: 4, 4: 16}.get(kind) or read(1)[0])
        read(2)
        return s
    except BaseException:
        s.close()
        raise


class _Way(urllib.request.BaseHandler):
    """Chooses the way anew for every request. `fixed`: always this one, None for a direct connection."""
    handler_order = 90

    def __init__(self, *fixed):
        self.fixed, self.plain = fixed, urllib.request.HTTPHandler()

    def http_open(self, request):
        via = self.fixed[0] if self.fixed else proxy(request.full_url)
        if not via:
            return None                 # the usual handlers go on
        if via.startswith("http:"):
            if word := login(via):
                request.add_unredirected_header("Proxy-authorization", word)
            request.set_proxy(via.rpartition("@")[2].removeprefix("http://"), "http")
            return None

        def connection(host, **more):
            secure = request.type == "https"
            c = http.client.HTTPSConnection(host, context=ssl.create_default_context(), **more) if secure else http.client.HTTPConnection(host, **more)
            c._create_connection = lambda there, timeout=30, source=None: socks(via, there, timeout)
            return c
        return self.plain.do_open(connection, request)

    https_open = http_open


def opener(*handlers, fixed=()):
    """Like urllib's, but it notices when the proxy is switched on, off or closed."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _Way(*fixed), *handlers)


# ---------------------------------------------------------------- is the network there?

# Addresses that systems ask for this very purpose: (address, status, how the answer begins or what it holds). The first one is
# what Windows asks itself. All are plain http on purpose: only that can be answered by the login page of a network.
PROBES = [("http://www.msftconnecttest.com/connecttest.txt", 200, b"Microsoft Connect Test"),
          ("http://connect.rom.miui.com/generate_204", 204, b""),
          ("http://captive.apple.com/hotspot-detect.html", 200, b"Success"),
          ("http://wifi.vivo.com.cn/generate_204", 204, b"")]
OK, AWAY, LOGIN = "ok", "away", "login"
WAIT = {"waiting_network", "network_login"}         # errors that are none: wait, then go on
LOST = {"no_connection", "no_server", "no_site", "proxy_fault"}
FIRST, ALL = 1.5, 5               # seconds for the first address, and for all of them
SOON, SELDOM = 2, 20              # seconds between two looks while somebody waits: at first, and later
AWAKE = 12 * 3600                 # seconds for which waiting keeps the computer from going to sleep

_news = threading.Condition()
_state, _begun, _asking, _pause = OK, float("-inf"), False, SOON
page = PROBES[0][0]               # a login page shows up when this is opened


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _probe(url, status, words, via):
    """OK, LOGIN, "other" for an answer that says nothing, or AWAY."""
    try:
        try:
            r = opener(_NoRedirect, fixed=(via,)).open(urllib.request.Request(url, headers={"User-Agent": "PinDown", "Cache-Control": "no-cache"}), timeout=4)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            body = r.read(4096)
            if r.status == status and (words in body if words else not body):
                return OK
            return LOGIN if r.status in (200, 511) and body or 300 < r.status < 400 else "other"
    except (OSError, http.client.HTTPException, ValueError):
        return AWAY


def _measure():
    global page
    answers, asked, began = queue.Queue(), 0, time.monotonic()

    def ask(probe, via=None):
        threading.Thread(target=lambda: answers.put((_probe(*probe, via), probe[0])), daemon=True).start()
    said = []

    def listen(until, count):
        while len(said) < count and (left := until - time.monotonic()) > 0:
            try:
                said.append(answers.get(timeout=left))
            except queue.Empty:
                break
            if said[-1][0] == OK:
                return True
        return False
    ask(PROBES[0])
    if listen(began + FIRST, 1):
        return OK
    asked = len(PROBES)
    for p in PROBES[1:]:
        ask(p)
    via = proxy(PROBES[0][0])           # in some companies nothing works without it
    if via:
        ask(PROBES[0], via)
        asked += 1
    if listen(began + ALL, asked):
        return OK
    for word, url in said:
        if word == LOGIN:
            page = url
            return LOGIN
    return OK if any(word == "other" for word, _ in said) else AWAY


def look(after=None):
    """What is known, without waiting: (state, when it was asked). Asks again in the background if that was before `after`,
    or if it is time to."""
    global _asking
    with _news:
        if after is None:
            after = time.monotonic() - _pause
        if not _asking and _begun < after:
            _asking = True
            threading.Thread(target=_ask, daemon=True).start()
        return _state, _begun


def _ask():
    global _state, _begun, _asking, _pause
    began, found = time.monotonic(), OK
    try:
        found = _measure()
    finally:
        with _news:
            _pause = SOON if found == OK or found != _state else min(_pause * 1.3, SELDOM)
            _state, _begun, _asking = found, began, False
            _news.notify_all()


def state(stop=lambda: False):
    """How it is now. Takes a moment."""
    after = time.monotonic() - 1.5      # many connections break at the same time; one question is enough for all
    while not stop():
        now, when = look(after)
        if when >= after:
            return now
        with _news:
            _news.wait(0.2)
    return OK


def _means(found):
    return UserError("waiting_network" if found == AWAY else "network_login")


def wait(stop, least=1.0, tell=lambda why: None):
    """Until the network is there again. False if nobody waits any more. `tell` hears when the reason becomes another one."""
    begun = time.monotonic()
    told = None
    while not stop():
        now, when = look()
        if now == OK and when > begun and time.monotonic() - begun >= least:
            return True
        if now != OK and when > begun and now != told:
            told = now
            tell(_means(now))
        time.sleep(0.2)
    return False


def worth_staying_awake(since):
    """Should the computer stay awake for a network that is gone since then? Through a night, but not on its battery."""
    if time.time() - since > AWAKE:
        return False
    if os.name == "nt":
        power = (ctypes.c_ubyte * 12)()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power)) and power[0] == 0:
            return False
    return True


def login_page(asked, final):
    """A web page came instead of a file. True if the answer was led to an address inside this network: that is a login page,
    also where the network lets the addresses above through."""
    a, b = (urllib.parse.urlsplit(u).hostname for u in (asked, final))
    return a != b and _private(b) and not _inside(b) and not _private(a) and not _inside(a)


def explain(error, link, stop=lambda: False):
    """What is really the matter when `link` ended with this error. Takes up to a few seconds if it is not clear."""
    try:
        p = urllib.parse.urlsplit(link)
        scheme, host = p.scheme.lower(), p.hostname
    except ValueError:
        return error
    lost = error.key == "no_connection"
    # A login page cannot pretend to be a https site, but many of those lead on to a http one.
    if not lost and error.key not in ("web_page", "changed", "site_error", "torrent_bad", "stream_unsupported") and \
            (error.key not in ("denied", "not_found") or scheme != "http"):
        return error
    if scheme in ("http", "https") and (_inside(host) or _private(host) and _route(host)):      # needs no internet
        return UserError("no_server") if lost else error
    now = state(stop)
    if now != OK:
        return _means(now)
    if not lost or scheme not in ("http", "https"):
        return error
    if proxy(link):
        return UserError("proxy_fault")
    return UserError("no_server" if _known(host) else "no_site")


def _known(host):
    """Is there such a name? Only a clear no counts."""
    try:
        socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return True
    except socket.gaierror as e:
        return e.errno not in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME))
    except (OSError, UnicodeError):
        return True


def _route(host):
    """Is this computer in any network that could lead there? Sends nothing."""
    try:
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host.strip("[]"), 9))
            return not ipaddress.ip_address(s.getsockname()[0].partition("%")[0]).is_link_local
    except (OSError, ValueError):
        return False


def patiently(work, link, stop, tell=lambda why: None, patience=0):
    """The result of `work`. While the network is gone or wants a login, tell so and wait. A server that does not answer
    gets `patience` seconds. Raises the UserError that explains it, also when `stop` says that nobody waits any more."""
    since, least = None, 1.0
    while True:
        try:
            result = work()
            tell(None)
            return result
        except UserError as e:
            why = e if stop() else explain(e, link, stop)
        if why.key in WAIT and not stop():
            tell(why)
            since = None
            if not wait(stop, least, tell):
                raise why
            least = min(least * 2, 30)
        elif why.key in LOST and not stop():
            since = since or time.monotonic()
            if time.monotonic() - since >= patience:
                raise why
            tell(why)
            end = time.monotonic() + 3
            while time.monotonic() < end and not stop():
                time.sleep(0.1)
        else:
            raise why
