"""Pages of well-known sites that stand for files: what the link of the page means, and which files lie behind it."""
import http.client
import json
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import core
from .core import RemoteFile, UserError, safe_path

# Files of these are only handed out to their own program or to a browser that is signed in.
_CLOUD = re.compile(r"(^|\.)(pan\.baidu\.com|yun\.baidu\.com|quark\.cn|alipan\.com|aliyundrive\.com|cloud\.189\.cn|yun\.139\.com|"
                    r"weiyun\.com|115\.com|115cdn\.com|123pan\.(com|cn)|123\d{3}\.com|pan\.xunlei\.com|drive\.uc\.cn|"
                    r"lanzou\w?\.com|lanzn\.com|ctfile\.com|jianguoyun\.com|mega\.nz|mega\.io|mediafire\.com|wetransfer\.com|"
                    r"onedrive\.live\.com|1drv\.ms|drive\.google\.com|dropbox\.com)$", re.I)
_NO_VIDEO = re.compile(r"(^|\.)(youtube\.com|youtu\.be|bilibili\.com|b23\.tv)$", re.I)
_VIDEO = re.compile(r"(^|\.)(vimeo\.com|dailymotion\.com|v\.qq\.com|iqiyi\.com|iq\.com|youku\.com|mgtv\.com|douyin\.com|tiktok\.com|"
                    r"ixigua\.com|acfun\.cn|kuaishou\.com|video\.weibo\.com|twitch\.tv)$", re.I)
_SCOPE = re.compile(r"https?://((?:www\.)?modelscope\.(?:cn|ai))/(models|datasets)/([^/?#]+/[^/?#]+)/?([^?#]*)(?:\?([^#]*))?", re.I)
_RELEASE = re.compile(r"https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)/releases(?:/?|/latest/?|/tag/([^?#]+?)/?)(?:[?#].*)?", re.I)
RELEASES_WEB, SCOPE_WEB = "https://github.com", ""      # the second only for tests: another place for the questions


def _host(url):
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def page(url):
    """What to say when there is a page and no file behind this address: the key of a text, or None."""
    host = _host(url)
    return "cloud_page" if _CLOUD.search(host) else "no_video_site" if _NO_VIDEO.search(host) else \
        "video_page" if _VIDEO.search(host) else None


def better(url):
    """The address of the file, for links that show a page about it. scan.js of the extension has the same rules."""
    p = urllib.parse.urlsplit(url)
    host, path, q = _host(url), p.path, dict(urllib.parse.parse_qsl(p.query, keep_blank_values=True))
    if host in ("drive.google.com", "drive.usercontent.google.com"):
        m = re.match(r"/(?:a/[^/]+/)?file/(?:u/\d+/)?d/([\w-]{10,})", path)
        id = m[1] if m else q.get("id", "") if path in ("/open", "/uc", "/download") or re.fullmatch(r"/u/\d+/uc", path) else ""
        if re.fullmatch(r"[\w-]{10,}", id):     # `confirm` skips the page that says a large file was not checked for viruses
            key = q.get("resourcekey", "")
            return f"https://drive.usercontent.google.com/download?id={id}&export=download&confirm=t" + \
                (f"&resourcekey={urllib.parse.quote(key)}" if key else "")
    if host == "docs.google.com":
        m = re.match(r"/(document|presentation|spreadsheets)/(?:u/\d+/)?d/([\w-]{20,})(?!.*/export)", path)
        if m and m[2] != "e":
            return f"https://docs.google.com/{m[1]}/d/{m[2]}/export" + \
                {"document": "?format=docx", "presentation": "/pptx", "spreadsheets": "?format=xlsx"}[m[1]]
    if host in ("dropbox.com", "www.dropbox.com") and re.match(r"/(s|sh|scl/f[io])/", path) and q.get("dl") != "1" and "raw" not in q:
        rest = [x for x in p.query.split("&") if x and not x.startswith("dl=")]
        return urllib.parse.urlunsplit(p._replace(query="&".join([*rest, "dl=1"]), fragment=""))
    if host in ("github.com", "www.github.com") and re.match(r"/[^/]+/[^/]+/blob/[^/]+/.", path):
        return urllib.parse.urlunsplit(p._replace(path=re.sub(r"^(/[^/]+/[^/]+)/blob/", r"\1/raw/", path), fragment=""))
    if re.search(r"/-/blob/[^/]+/.", path):     # GitLab, also where a university runs its own
        return urllib.parse.urlunsplit(p._replace(path=path.replace("/-/blob/", "/-/raw/", 1), fragment=""))
    return url


def known(url):
    """Does this address stand for files although it doesn't look like it? Such a page may be opened without being asked."""
    m = _SCOPE.fullmatch(url)
    return bool(_RELEASE.fullmatch(url) or m or better(url) != url and _host(better(url)).endswith(
        ("drive.usercontent.google.com", "dropbox.com")))


def look_up(url, visitor=None):
    """(address, sub-folder name, files) for a page that lists files, or None for all other addresses."""
    m = _SCOPE.match(url)
    if m:
        return _modelscope(url, m, visitor)
    m = _RELEASE.fullmatch(url)
    return _release(*m.groups()) if m else None


def _ask(url, most=30_000_000):
    """The answer of a site to a program."""
    try:
        _, r = core.follow(url)
        with r:
            if r.status != 200:
                raise core.status_error(r.status, False)
            return r.read(most)
    except (OSError, http.client.HTTPException):
        raise UserError("no_connection")


# ---------------------------------------------------------------- ModelScope

def _modelscope(url, m, visitor):
    host, kind, repo, rest, query = m[1].lower(), m[2].lower(), m[3], m[4], dict(urllib.parse.parse_qsl(m[5] or ""))
    repo, seg = urllib.parse.unquote(repo), [urllib.parse.unquote(s) for s in rest.split("/") if s]
    rev, only, below = query.get("Revision") or query.get("revision") or query.get("version") or "master", "", ""
    if seg[:2] == ["file", "view"]:
        seg = ["resolve", *seg[2:]]
    if len(seg) > 1 and seg[0] in ("resolve", "blob", "tree"):
        rev, path = seg[1], "/".join(seg[2:]) or query.get("fileName", "")
        only, below = ("", path) if seg[0] == "tree" else (path, "")
    q = urllib.parse.quote
    api, items, n = f"{SCOPE_WEB or 'https://' + host}/api/v1/{kind}/{q(repo)}/repo/", [], 1
    while True:
        data = _ask(api + (f"files?Revision={q(rev, safe='')}&Recursive=true" if kind == "models" else
                           f"tree?Revision={q(rev, safe='')}&Root=&Recursive=True&PageNumber={n}&PageSize=200"))
        try:
            answer = json.loads(data)
            data = answer.get("Data") or {}
            new = [(str(f["Path"]), int(f["Size"]), str(f.get("Sha256") or "").lower(), bool(f.get("IsLFS")))
                   for f in data.get("Files") or () if f.get("Type") != "tree"]
            count = len(data.get("Files") or ())
            total = int(data.get("TotalCount") or 0)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise UserError("site_error", code="-")
        items += new
        if kind == "models" or not count or n * 200 >= total:
            break
        n += 1
    files = []
    for path, size, sha256, large in items:
        if only and path != only or below and not path.startswith(below.rstrip("/") + "/"):
            continue
        files.append(RemoteFile(f"{SCOPE_WEB or 'https://' + host}/{kind}/{q(repo)}/resolve/{q(rev, safe='')}/{q(path)}",
                                safe_path(path), size,
                                sha256=sha256 if re.fullmatch(r"[0-9a-f]{64}", sha256) else None, ranges=large))
    if not files:
        raise UserError("not_found")
    if only:                                    # as for any other link, so that a download goes on when this list can't be had
        sha256, (f,) = files[0].sha256, core._direct(files[0].page_url, visitor)[1]
        f.mark, f.sha256 = f.identity, sha256
        return url, "", [f]
    return url, safe_path(repo.replace("/", "_")), files


# ---------------------------------------------------------------- GitHub

def _release(owner, repo, tag):
    """The files of a release, for the user to choose from. The address names the release, so that "latest" stays the same one."""
    repo = repo.removesuffix(".git")
    api = f"{core.GITHUB_API}/repos/{owner}/{repo}/releases"
    files, web = [], f"{RELEASES_WEB}/{owner}/{repo}/releases"
    try:
        try:
            r = json.loads(_ask(f"{api}/tags/{tag}" if tag else f"{api}/latest"))
        except UserError as e:
            if tag or e.key != "not_found":     # there may be none that is finished, only test versions
                raise
            r = (json.loads(_ask(f"{api}?per_page=1")) or [None])[0]
            if not r:
                raise UserError("no_release")
        tag = urllib.parse.quote(r["tag_name"], safe="")
        for a in r["assets"]:
            digest = re.fullmatch(r"sha256:([0-9a-f]{64})", a.get("digest") or "")
            files.append(RemoteFile(a["browser_download_url"], safe_path(a["name"]), int(a["size"]), sha256=digest and digest[1]))
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise UserError("site_error", code="-")
    except UserError as e:
        if e.key not in ("denied", "too_many"):
            raise
        # GitHub answers 60 questions an hour, and in a dormitory everybody shares them. The page itself has no such limit.
        if not tag:
            last, r = core.follow(web + "/latest")
            r.close()
            tag = last.rpartition("/releases/tag/")[2]
            if not tag:
                raise UserError("no_release")
        page = _ask(f"{web}/expanded_assets/{tag}").decode("utf-8", "replace")
        links = list(dict.fromkeys(re.findall(r'href="(/[^"]+/releases/download/[^"]+)"', page)))
        with ThreadPoolExecutor(8) as pool:
            files = [f for _, (f,) in pool.map(lambda x: core._direct(RELEASES_WEB + x.replace("&amp;", "&")), links)]
    address = f"https://github.com/{owner}/{repo}/releases/tag/{tag}"
    if not files:
        return address, *core._direct(f"{RELEASES_WEB}/{owner}/{repo}/archive/refs/tags/{tag}.zip")
    for f in files:
        f.release, f.mark = len(files) > 1, f.page_url
    return address, safe_path(f"{repo} {urllib.parse.unquote(tag)}".replace("/", "-")) if len(files) > 1 else "", files
