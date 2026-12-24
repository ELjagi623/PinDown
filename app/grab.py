"""Goes through a website and finds the files on it, page by page, or keeps a copy of the pages for reading without a network.

Pages are asked for one after the other over a few connections, never more than MOST_PAGES, and only links that are written in the
page are followed: nothing is clicked, sent or executed. Addresses that sign out are left alone."""
import fnmatch
import html
import html.parser
import http.client
import json
import os
import re
import threading
import time
import urllib.parse
from collections import deque

from . import core, kinds, net

MOST_PAGES, MOST_FILES, PAGE = 3000, 20000, 8_000_000
WORKERS = 4
USUAL = {"name": "", "start": "", "levels": "1", "outside": "0", "above": "off", "below": "on", "same_site": "off", "types": "", "names": "",
         "without": "", "smallest": "", "largest": "", "pages_only": "", "pages_without": "", "copy": "off", "tree": "off", "folder": "", "queue": ""}
_LEAVE = re.compile(r"(log|sign)[-_]?(out|off)|abmelden|退出登录|注销", re.I)
_PAGE = re.compile(r"\.(html?|xhtml|php\d?|aspx?|jsp|do|cgi|cfm)$", re.I)
PICTURES = "jpg jpeg png gif webp avif svg bmp tif tiff heic ico"
_TAGS = {"a": ("href",), "area": ("href",), "link": ("href",), "img": ("src", "data-src", "data-original", "srcset"), "source": ("src", "srcset"),
         "video": ("src", "poster"), "audio": ("src",), "track": ("src",), "script": ("src",), "iframe": ("src",), "frame": ("src",), "embed": ("src",),
         "object": ("data",), "input": ("src",), "body": ("background",)}


class _Reader(html.parser.HTMLParser):
    """The addresses in a page: [(tag, address)]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found, self.base, self.style = [], "", False

    def handle_starttag(self, tag, attributes):
        got = dict(attributes)
        if tag == "base" and got.get("href") and not self.base:
            self.base = got["href"]
        self.style = tag == "style"
        if tag == "meta" and (got.get("http-equiv") or "").lower() == "refresh" and (m := re.search(r"url\s*=\s*['\"]?([^'\"]+)", got.get("content") or "", re.I)):
            self.found.append(("a", m[1]))
        for name in _TAGS.get(tag, ()):
            if value := got.get(name):
                for one in ([p.split()[0] for p in value.split(",") if p.strip()] if name == "srcset" else [value]):
                    self.found.append((tag if tag != "link" or "stylesheet" in (got.get("rel") or "") or "icon" in (got.get("rel") or "") else "a", one))
        if "url(" in (got.get("style") or ""):
            self.found += [("img", u) for u in _urls(got["style"])]

    handle_startendtag = handle_starttag

    def handle_data(self, data):
        if self.style:
            self.found += [("img", u) for u in _urls(data)]


def _urls(css):
    return [m[1] or m[2] or m[3] for m in re.finditer(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)\s]*))\s*\)""", css)
            if (m[1] or m[2] or m[3]) and not (m[1] or m[2] or m[3]).startswith("data:")]


def _words(text):
    return [w for w in re.split(r"[\s,;]+", str(text or "").lower()) if w]


def _like(url, patterns):
    """Does the address, its site or its file name fit one of these? `*` stands for anything."""
    p = urllib.parse.urlsplit(url.lower())
    host, path = p.hostname or "", urllib.parse.unquote(p.path)
    whole = [url.lower(), url.lower().partition("://")[2], host, path, path.rsplit("/", 1)[-1], path.lstrip("/")]
    return any(fnmatch.fnmatchcase(w, p) or "*" not in p and (p.strip("/") in (host,) or w.startswith(p.rstrip("/") + "/")) for p in patterns for w in whole)


def _root(host):
    """The part of a name that belongs to one owner, roughly: files.example.co.uk -> example.co.uk."""
    parts = host.split(".")
    n = 3 if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in ("com", "co", "net", "org", "edu", "gov", "ac") else 2
    return host if re.fullmatch(r"[\d.]+|.*:.*", host) else ".".join(parts[-n:])


class Grab:
    """One walk through a site. Read `state()` meanwhile; `files` are what fits, in the order in which they were found."""

    def __init__(self, project, visitor=None):
        self.p = {**USUAL, **{k: str(v) for k, v in project.items() if k in USUAL}}
        self.start, login = core.links.split(self.p["start"] if "://" in self.p["start"] else "https://" + self.p["start"].strip())
        self.visitor = core.introduced(self.start, visitor) or core.Visitor()
        login = login or core.sites.login(self.start)
        if login:
            self.visitor.sign_in(self.start, login)
        p = urllib.parse.urlsplit(self.start)
        self.host, self.home = (p.hostname or "").removeprefix("www."), p.path.rpartition("/")[0] + "/"
        self.levels, self.outside = (min(int(self.p[k]), 20) if self.p[k].isdigit() else 0 for k in ("levels", "outside"))
        types = _words(self.p["types"])
        self.types = {e for t in types for e in (PICTURES if t == "pictures" else kinds.usual_types(t) or t.lstrip("*.")).split()}
        self.names, self.without = _words(self.p["names"]), _words(self.p["without"])
        self.only, self.never = _words(self.p["pages_only"]), _words(self.p["pages_without"])
        size = lambda k: float(self.p[k]) * 1e6 if re.fullmatch(r"\d+(\.\d+)?", self.p[k]) else 0
        self.smallest, self.largest, self.copy = size("smallest"), size("largest"), self.p["copy"] == "on"
        self.lock, self.news, self.halt = threading.Lock(), threading.Event(), threading.Event()
        self.queue, self.seen, self.files, self.pages, self.busy = deque([(self.start, self.levels, self.outside, "")]), {self.start}, {}, {}, 0
        self.read_, self.failed, self.error, self.done = 0, 0, None, False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.halt.set()

    def state(self):
        with self.lock:
            return {"pages": self.read_, "waiting": len(self.queue) + self.busy, "failed": self.failed, "count": len(self.files), "done": self.done, "error": self.error, "saved": self.saved}

    # ---- which addresses are of interest

    def _here(self, host):
        host = host.removeprefix("www.")
        return host == self.host or self.p["below"] == "on" and _root(host) == _root(self.host)

    def _page_fits(self, url):
        p = urllib.parse.urlsplit(url)
        if _LEAVE.search(p.path + "?" + p.query) or self.never and _like(url, self.never) or self.only and not _like(url, self.only):
            return False
        return self.p["above"] == "on" or (p.hostname or "").removeprefix("www.") != self.host or p.path.startswith(self.home)

    def _file_fits(self, url, ending, name=""):
        if self.p["same_site"] == "on" and not self._here(urllib.parse.urlsplit(url).hostname or ""):
            return False
        if self.types and ending not in self.types or self.names and not (_like(url, self.names) or name and any(fnmatch.fnmatchcase(name.lower(), n) for n in self.names)) \
                or self.without and (_like(url, self.without) or name and any(fnmatch.fnmatchcase(name.lower(), n) for n in self.without)):
            return False
        return bool(self.types or self.names or ending)

    def _add(self, url, page, size=-1, name=""):
        with self.lock:
            if url not in self.files and len(self.files) < MOST_FILES and not (0 <= size < self.smallest) and not (self.largest and size > self.largest):
                self.files[url] = {"url": url, "page": page, "size": size, "name": name or core.links.path_name(url) or urllib.parse.urlsplit(url).hostname}

    def _follow(self, found, base, page, levels, outside):
        for tag, address in found:
            try:
                url = core.links.split(urllib.parse.urljoin(base, html.unescape(address.strip())))[0].partition("#")[0]
            except ValueError:
                continue
            p = urllib.parse.urlsplit(url)
            ending = p.path.rsplit(".", 1)[-1].lower() if re.search(r"\.[a-z0-9]{1,12}$", p.path, re.I) and not _PAGE.search(p.path) else ""
            if ending and (tag not in ("a", "area", "iframe", "frame") or len(ending) <= 5 or ending in kinds.usual.by_type):
                if self.copy and tag not in ("a", "area") or self._file_fits(url, ending):
                    self._add(url, page)
                if self.copy and ending == "css":
                    with self.lock:
                        if url not in self.seen:
                            self.seen.add(url)
                            self.queue.append((url, -1, -1, page))
                continue
            if tag not in ("a", "area", "iframe", "frame"):
                if self.copy:                       # a style or picture without an ending in its name
                    self._add(url, page)
                continue
            here = self._here(p.hostname or "")
            rest = (levels - 1, outside) if here else (levels, outside - 1)
            if rest[0 if here else 1] < 0 or not self._page_fits(url):
                continue
            with self.lock:
                if url not in self.seen and len(self.seen) < MOST_PAGES:
                    self.seen.add(url)
                    self.queue.append((url, *rest, page))

    # ---- the walk

    def _run(self):
        try:
            workers = [threading.Thread(target=self._work, daemon=True) for _ in range(min(WORKERS, core.connections(self.start) or WORKERS))]
            for w in workers:
                w.start()
            for w in workers:
                w.join()
            if (self.smallest or self.largest) and not self.halt.is_set():
                self._weigh()
        finally:
            self.done = True

    def _work(self):
        while not self.halt.is_set():
            with self.lock:
                one = self.queue.popleft() if self.queue else None
                if not one and not self.busy:
                    return
                self.busy += bool(one)
            if not one:
                time.sleep(0.05)
                continue
            try:
                self._look(*one)
            except core.UserError as e:
                with self.lock:
                    self.failed += 1
                    if one[0] == self.start:
                        self.error = {"key": e.key, "values": e.values}
            except Exception:                       # a page that nobody can read must not end the walk
                self.failed += 1
            finally:
                with self.lock:
                    self.busy -= 1

    def _open(self, url, page, headers=None):
        visitor = core.Visitor(referer=page or self.visitor.referer, agent=self.visitor.agent)
        visitor.cookies, visitor.login, visitor.knock = self.visitor.cookies, self.visitor.login, self.visitor.knock
        last, r = core.follow(url, headers, visitor)
        if r.status == 401 and visitor.password(last) and not visitor.knock:
            r.close()
            visitor.knock = self.visitor.knock = True
            last, r = core.follow(url, headers, visitor)
        return last, r

    def _look(self, url, levels, outside, page):
        last, r = net.patiently(lambda: self._open(url, page), url, self.halt.is_set, lambda why: None, 20)
        with r:
            if r.status != 200:
                raise core.status_error(r.status, False)
            kind = (r.headers.get("Content-Type") or "").lower()
            if "html" not in kind:                  # a file whose address does not say so
                name = core.links.header_name(r.headers.get("Content-Disposition") or "") or core.links.path_name(last)
                ending = name.rsplit(".", 1)[-1].lower() if "." in name else ""
                if self._file_fits(url, ending, name):
                    size = r.headers.get("Content-Length") or ""
                    self._add(url, page, int(size) if size.isdigit() else -1, name)
                if self.copy and "text/css" in kind:            # what a style sheet needs lies next to it
                    text = r.read(PAGE).decode("utf-8", "replace")
                    for address in {*_urls(text), *re.findall(r"@import\s+[\"']([^\"']+)", text)}:
                        self._add(urllib.parse.urljoin(last, address).partition("#")[0], last)
                return
            raw = b""
            while len(raw) < PAGE and not self.halt.is_set() and (data := r.read(262144)):
                raw += data
        said = re.search(r"charset=[\"']?([\w-]+)", kind) or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:4096], re.I)
        code = said[1] if said else "utf-8"
        try:
            text = raw.decode(code if isinstance(code, str) else code.decode(), "replace")
        except LookupError:
            text = core.links.decode(raw)
        reader = _Reader()
        reader.feed(text)
        with self.lock:
            self.read_ += 1
            if self.copy:
                self.pages[url] = {"text": text, "last": last, "base": reader.base}
        self._follow(reader.found, urllib.parse.urljoin(last, reader.base), last, levels, outside)

    def _weigh(self):
        """Ask for the size of the files, because only some sizes are wanted."""
        todo = deque(f for f in self.files.values() if f["size"] < 0)

        def work():
            while todo and not self.halt.is_set():
                try:
                    f = todo.popleft()
                    _, r = self._open(f["url"], f["page"], {"Range": "bytes=0-0"})
                    with r:
                        m = re.match(r"bytes 0-0/(\d+)$", r.headers.get("Content-Range") or "")
                        f["size"] = int(m[1]) if m else int(r.headers.get("Content-Length") or -1) if r.status == 200 else -1
                except (IndexError, core.UserError, OSError, ValueError):
                    continue
        workers = [threading.Thread(target=work, daemon=True) for _ in range(WORKERS)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        with self.lock:
            self.files = {u: f for u, f in self.files.items() if f["size"] < 0 or f["size"] >= self.smallest and (not self.largest or f["size"] <= self.largest)}

    # ---- a copy for reading without a network

    @staticmethod
    def place(url, page=False):
        """Where a file of the site lies in the copy: site/folder/name."""
        p = urllib.parse.urlsplit(url)
        path = urllib.parse.unquote(p.path)
        if page and not re.search(r"\.x?html?$", path, re.I):
            path = path.rstrip("/") + "/index.html" if path.endswith("/") or not path else path + ".html"
        if p.query:
            import hashlib
            stem, ext = os.path.splitext(path)
            path = f"{stem} {hashlib.sha256(p.query.encode()).hexdigest()[:8]}{ext}"
        return core.safe_path((p.hostname or "site") + "/" + path.lstrip("/"))

    LARGE = 20_000_000                  # bytes: larger files belong on the list of downloads

    def save(self, folder, large):
        """Fetch what belongs to the pages, then write them. `large(file, path)` is called for what is better downloaded like any other
        file. Returns the first page."""
        todo, self.saved = deque(self.files.values()), 0

        def work():
            while not self.halt.is_set():
                try:
                    f = todo.popleft()
                except IndexError:
                    return
                there = os.path.join(folder, self.place(f["url"]))
                try:
                    _, r = self._open(f["url"], f["page"])
                    with r:
                        if r.status != 200:
                            raise core.status_error(r.status, False)
                        if int(r.headers.get("Content-Length") or 0) > self.LARGE:
                            large(f, there)
                            continue
                        os.makedirs(os.path.dirname(there), exist_ok=True)
                        with open(there + ".part", "wb") as out:
                            while data := r.read(65536):
                                if self.halt.is_set():
                                    break
                                out.write(data)
                                core.limit.take(len(data), self.halt)
                    if self.halt.is_set():
                        os.remove(there + ".part")
                    else:
                        os.replace(there + ".part", there)
                except (core.UserError, OSError, ValueError, http.client.HTTPException):
                    with self.lock:
                        self.failed += 1
                finally:
                    with self.lock:
                        self.saved += 1
        workers = [threading.Thread(target=work, daemon=True) for _ in range(WORKERS)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        return "" if self.halt.is_set() else self.write(folder)

    saved = None                        # how many of the files are fetched, once `save` is at work

    def write(self, folder):
        """Write the pages; links between them, and to `files`, lead to the copies, all others to the internet. Returns the first page."""
        places = {**{u: self.place(u) for u in self.files}, **{u: self.place(u, True) for u in self.pages}}
        for url, page in self.pages.items():
            places.setdefault(page["last"].partition("#")[0], places[url])
        for url, page in self.pages.items():
            mine = places[url]
            base = urllib.parse.urljoin(page["last"], page["base"])

            def turn(address):
                text = html.unescape(address.strip())
                if not text or re.match(r"(#|data:|javascript:|mailto:|tel:)", text, re.I):
                    return address
                try:
                    whole = core.links.split(urllib.parse.urljoin(base, text))[0]
                except ValueError:
                    return address
                bare, sign, mark = whole.partition("#")
                if bare not in places:
                    return html.escape(whole)
                way = os.path.relpath(places[bare], os.path.dirname(mine)).replace(os.sep, "/")
                return html.escape(urllib.parse.quote(way) + sign + mark)

            def tag(m):
                def one(a):
                    name, quote, value = a[2].lower(), a[4] or "", a[5] if a[4] else a[6]
                    if name == "srcset":
                        value = ", ".join(" ".join([turn(p.split()[0]), *p.split()[1:]]) for p in value.split(",") if p.strip())
                    elif name == "style":
                        value = re.sub(r"(url\(\s*['\"]?)([^)'\"]+)", lambda u: u[1] + turn(u[2]), value)
                    else:
                        value = turn(value)
                    return a[1] + a[2] + a[3] + (quote or '"') + value + (quote or '"')
                return re.sub(r"""(\s)(href|src|srcset|poster|data-src|data-original|background|style|data)(\s*=\s*)(?:(["'])(.*?)\4|([^\s>"']+))""", one, m[0], flags=re.I | re.S)
            text = re.sub(r"<base\b[^>]*>", "", page["text"], flags=re.I)
            text = re.sub(r"""<(?:a|area|link|img|source|video|audio|track|script|iframe|frame|embed|object|input|body|div|span|section|td|table|li|p)\b(?:"[^"]*"|'[^']*'|[^'">])*>""",
                          tag, text, flags=re.I)
            text = re.sub(r"(<meta[^>]+charset=[\"']?)[\w-]+", r"\1utf-8", text, count=1, flags=re.I)
            if not re.search(r"<meta[^>]+charset=", text[:4096], re.I):
                text = re.sub(r"(<head\b[^>]*>)", r'\1<meta charset="utf-8">', text, count=1, flags=re.I)
            there = os.path.join(folder, mine)
            os.makedirs(os.path.dirname(there), exist_ok=True)
            with open(there, "w", encoding="utf-8", errors="replace", newline="") as f:
                f.write(text)
        return os.path.join(folder, places[self.start]) if self.start in self.pages else ""


class Projects:
    """The settings of walks that the user wants to repeat."""

    def __init__(self, path):
        self.path, self.all = path, []
        try:
            with open(path, encoding="utf-8") as f:
                self.all = [{**USUAL, **{k: str(v) for k, v in p.items() if k in USUAL}} for p in json.load(f) if p.get("name")]
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + ".new", "w", encoding="utf-8") as f:
            json.dump(self.all, f, ensure_ascii=False, indent=1)
        os.replace(self.path + ".new", self.path)

    def put(self, project):
        p = {**USUAL, **{k: str(v)[:2000] for k, v in project.items() if k in USUAL}}
        p["start"] = core.links.hidden(p["start"])          # a password belongs into the settings of the site
        self.all = sorted([q for q in self.all if q["name"] != p["name"]] + [p], key=lambda q: q["name"].casefold())[:100]
        self._save()

    def remove(self, name):
        self.all = [q for q in self.all if q["name"] != name]
        self._save()
