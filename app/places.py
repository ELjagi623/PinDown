"""Places where other programs look for models: the folder of LM Studio, and the cache of Hugging Face's Python library.

A download for one of them first collects its pieces in a folder of its own inside the place, `.pindown/<key>`. Everything ends in
".part" there, which none of these programs takes for a model. The files go where they belong only when all of them are complete and
checked. So a download that was paused, or that failed, is never seen there, and two downloads may bring the same file.

Hugging Face's cache is laid out as huggingface_hub does it (`_hf_hub_download_to_cache_dir`): `blobs/<etag>`, `snapshots/<commit>/<file>`
as a link to it, `refs/<revision>` with the commit. Where links are not possible, as on most Windows computers, the file itself lies in
the snapshot. The etag is the SHA-256 of a large file and the git checksum of a small one, and the list of files tells both.
"""
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import urllib.parse

from . import core
from .core import UserError

STAGE = ".pindown"
_WEIGHTS = (".safetensors", ".bin", ".pt", ".pth", ".ckpt", ".onnx", ".h5", ".msgpack", ".tflite", ".mlmodel", ".pdparams")
_COMMIT = re.compile(r"[0-9a-f]{40}")


def _long(path):
    return "\\\\?\\" + os.path.abspath(path) if core.WINDOWS and not path.startswith("\\\\") else path


# ---------------------------------------------------------------- what a link stands for

def source(link):
    """{"hf", "type", "repo", "rev"} of a model or dataset, or None. `hf`: it is from Hugging Face, or a site that shows the same."""
    from . import sites
    if core.is_hub(link):
        try:
            kind, _, repo, rev, *_ = core._hf_parse(link)
        except UserError:
            return None
        return {"hf": True, "type": kind, "repo": repo, "rev": rev} if kind != "spaces" else None
    m = sites._SCOPE.match(link)
    return {"hf": False, "type": m[2].lower(), "repo": urllib.parse.unquote(m[3]), "rev": ""} if m else None


def _inside(f):
    """Where a file lies in its repository, as the site writes it."""
    m = re.search(r"/resolve/[^/]+/(.+)$", f.page_url.partition("?")[0])
    path = urllib.parse.unquote(m[1]) if m else f.path.replace(os.sep, "/")
    if any(p in ("", ".", "..") for p in path.split("/")) or re.search(r'[\\<>:"|?*\x00-\x1f]' if core.WINDOWS else r"\x00", path):
        raise UserError("place_unfit")
    return path


# ---------------------------------------------------------------- LM Studio

def _read(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except (OSError, ValueError):
        return ""


def _json(path):
    try:
        found = json.loads(_read(path))
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def lmstudio():
    """The folder in which LM Studio looks for models, or "" if it is not installed here."""
    user = os.path.expanduser("~")
    homes = [_read(os.path.join(user, ".lmstudio-home-pointer")).strip(), os.path.join(user, ".lmstudio"), os.path.join(user, ".cache", "lm-studio")]
    for home in homes:
        if not home or not os.path.isfile(os.path.join(home, "settings.json")):
            continue
        # Its folder stays behind when it is uninstalled. It notes where the program lies; without that note it counts as installed.
        program = _json(os.path.join(home, ".internal", "app-install-location.json")).get("path")
        if isinstance(program, str) and program and not os.path.exists(program):
            return ""
        folder_ = _json(os.path.join(home, "settings.json")).get("downloadsFolder")
        if isinstance(folder_, str) and folder_:
            return os.path.normpath(folder_) if os.path.isdir(folder_) else ""      # perhaps on a disk that is not connected
        return os.path.join(home, "models")
    return ""


def _for_lmstudio(repo, names, mac=None):
    """Can LM Studio use these files? GGUF, and on a Mac also models made for MLX, as a whole."""
    names = [n.lower() for n in names]
    weights = [n for n in names if n.endswith(_WEIGHTS)]
    if any(n.endswith(".gguf") for n in names):
        return not weights
    mac = sys.platform == "darwin" and platform.machine() == "arm64" if mac is None else mac
    return bool(mac and re.search(r"(^|[^a-z])mlx([^a-z]|$)", repo.lower()) and "config.json" in names and weights and
                all(n.endswith(".safetensors") for n in weights))


# ---------------------------------------------------------------- the cache of Hugging Face

def hf_cache():
    """Where huggingface_hub keeps its files. It asks the same variables in the same order."""
    e, whole = os.environ, lambda p: os.path.normpath(os.path.expandvars(os.path.expanduser(p)))
    home = e.get("HF_HOME") or os.path.join(e.get("XDG_CACHE_HOME") or os.path.join("~", ".cache"), "huggingface")
    return whole(e.get("HF_HUB_CACHE") or e.get("HUGGINGFACE_HUB_CACHE") or os.path.join(home, "hub"))


def _uses_hf():
    """Does anything on this computer use that cache? Nobody else has to know what it is."""
    return any(os.environ.get(k) for k in ("HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE")) or os.path.isdir(hf_cache())


def _links(at):
    """Can links be made here? Windows allows it in developer mode, and not on every disk."""
    if os.environ.get("HF_HUB_DISABLE_SYMLINKS", "").upper() in ("1", "ON", "YES", "TRUE"):
        return False
    with tempfile.TemporaryDirectory(dir=at) as d:
        try:
            os.symlink("a", os.path.join(d, "b"))
            return True
        except (OSError, NotImplementedError):
            return False


def _commit(given, s):
    """(commit, the name of the repository as the site writes it) of what a revision stands for now."""
    q, site = urllib.parse.quote, "https://huggingface.co" if core.is_hf(given) else "https://hf-mirror.com"
    _, r = core.follow(f"{site}/api/{s['type']}/{q(s['repo'])}/revision/{q(s['rev'], safe='')}")
    with r:
        if r.status != 200:
            raise core.status_error(r.status, True)
        try:
            told = json.loads(r.read(30_000_000))
            commit, name = str(told["sha"]), str(told.get("id") or "")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise UserError("site_error", code="-")
    if not _COMMIT.fullmatch(commit):
        raise UserError("site_error", code="-")
    return commit, name if name.lower() == s["repo"].lower() else s["repo"]


def link(given, place):
    """The address to read a download from: for the cache always the same commit, also when the repository has moved on."""
    if not place or place["kind"] != "hf":
        return given
    _, prefix, repo, _, sub, single = core._hf_parse(given)
    q = urllib.parse.quote
    return f"https://{urllib.parse.urlsplit(given).hostname}/{prefix}{q(repo)}/{'resolve' if single else 'tree'}/{place['commit']}" + ("/" + q(sub) if sub else "")


# ---------------------------------------------------------------- which places there are, and what goes where

def offers(given, files, picks=None):
    """[{"id", "folder"}]: the places that make sense for the chosen files. Nothing chosen yet: for what could be chosen."""
    s = source(given)
    if not s or not files:
        return []
    names, all = [f.path.replace(os.sep, "/") for f in files], []
    some = [names[i] for i in picks] if picks else [n for n in names if n.lower().endswith(".gguf")] or names
    if s["type"] == "models" and _for_lmstudio(s["repo"], some) and (root := lmstudio()):
        all.append({"id": "lmstudio", "folder": _base("lmstudio", root, s)})
    if s["hf"] and _uses_hf():
        all.append({"id": "hf", "folder": _base("hf", hf_cache(), s)})
    return all


def _base(kind, root, s):
    owner, name = s["repo"].split("/", 1)
    return os.path.join(root, core.safe_path(owner), core.safe_path(name)) if kind == "lmstudio" else \
        os.path.join(root, "--".join((s["type"], owner, name)))


def plan(kind, given, files, look_up):
    """(place, files) for a download. The place is what the list remembers of it: "root", the folder of the program; "base", that of the
    repository; "into", where each file goes below `folder(place)`. `look_up(link)` gives the files of a link. Raises UserError."""
    s = source(given)
    if kind == "lmstudio":
        root = lmstudio()
        if not root:
            raise UserError("place_missing")
        if not s or s["type"] != "models" or not _for_lmstudio(s["repo"], [f.path for f in files]):
            raise UserError("place_unfit")
        # It expects publisher/repository/file, and `mmproj` next to the model.
        flat = [os.path.basename(f.path) if f.path.lower().endswith(".gguf") else f.path for f in files]
        into = flat if len({core.same_name(n) for n in flat}) == len(flat) else [f.path for f in files]
        return {"kind": kind, "root": root, "base": _base(kind, root, s), "into": into}, files
    if not s or not s["hf"]:
        raise UserError("place_not_hf")
    wanted, root = [_inside(f) for f in files], hf_cache()
    commit, s["repo"] = _commit(given, s)
    place = {"kind": kind, "root": root, "base": _base(kind, root, s), "into": [os.path.join(*w.split("/")) for w in wanted],
             "rev": s["rev"], "commit": commit}
    place["was"] = _read(_ref(place))
    begun = _begun(place)
    for one in [begun, place] if begun else [place]:        # goes on with what is there, although there may be a newer commit
        try:
            found = {_inside(f): f for f in look_up(link(given, one))}
            break
        except UserError as e:
            if one is place or e.key != "not_found":
                raise
    if any(w not in found for w in wanted):
        raise UserError("changed")
    return one, [found[w] for w in wanted]


def renew(place, given):
    """The same place for what the revision stands for now."""
    s = source(given)
    if place["kind"] != "hf" or not s:
        return place
    commit, _ = _commit(given, s)
    return place if commit == place["commit"] else {**place, "commit": commit, "was": _read(_ref(place))}


def same(a, b):
    """Would these two bring the same files to the same place? None: an ordinary folder."""
    return not a and not b or bool(a and b) and all(a.get(k) == b.get(k) for k in ("kind", "base", "into", "rev"))


def folder(place):
    return os.path.join(place["base"], "snapshots", place["commit"]) if place["kind"] == "hf" else place["base"]


def _stage(place):
    key = json.dumps([place.get("commit"), place["into"]])
    return os.path.join(place["base"], STAGE, hashlib.sha1(key.encode()).hexdigest()[:12])


def _begun(place):
    """An unfinished download of the same files, which has an earlier commit perhaps."""
    try:
        for name in os.listdir(os.path.join(place["base"], STAGE)):
            old = _json(os.path.join(place["base"], STAGE, name, "place.json"))
            if same(old, place) and _COMMIT.fullmatch(str(old.get("commit"))):
                return {**place, "commit": old["commit"]}
    except OSError:
        pass
    return None


def _ref(place):
    """The file that says which commit the revision stands for, or "" if there is none, as for a commit itself."""
    parts = place["rev"].split("/")
    if place["rev"] == place["commit"] or any(p in ("", ".", "..") or re.search(r'[\\<>:"|?*\x00-\x1f]', p) for p in parts):
        return ""
    return os.path.join(place["base"], "refs", *parts)


# ---------------------------------------------------------------- the download

def _etag(f):
    return f.sha256 or f.git_sha1


def _holds(path, f):
    """Is this file what the site has?"""
    if not _etag(f) or os.path.getsize(_long(path)) != f.size:
        return False
    h = hashlib.sha256() if f.sha256 else hashlib.sha1(b"blob %d\0" % f.size)
    with open(_long(path), "rb") as file:
        while data := file.read(4 * 1024 * 1024):
            h.update(data)
    return h.hexdigest() == _etag(f)


class Placed(core.Download):
    """Like any other download. What is there already is checked and not fetched again; nothing that is there is changed, except that a
    file in the folder of LM Studio gives way to a newer one if the user wants that."""

    def __init__(self, files, place, mode="always"):
        self.place, self.collect = place, _stage(place)
        self.paths = [os.path.join(folder(place), n) for n in place["into"]]      # where the files are at the end, in the order of the names
        goals, some = {}, []
        for f, final in zip(files, self.paths):
            key = _etag(f) if place["kind"] == "hf" else final
            if not key:
                raise UserError("place_unfit")
            if key not in goals:                    # the cache keeps two files with the same contents only once
                some.append(f)
            goals.setdefault(key, []).append(final)
        super().__init__(some, self.collect, mode)
        for n, (e, (key, finals)) in enumerate(zip(self.entries, goals.items())):
            e.finals, e.blob = finals, os.path.join(place["base"], "blobs", key) if place["kind"] == "hf" else ""
            e.renew = e.remote.replace and not e.blob
            e.target = os.path.join(self.collect, str(n))
            e.part, e.state = e.target + ".part", e.target + ".part.json"

    def _run(self):
        try:
            os.makedirs(self.collect, exist_ok=True)
            with open(os.path.join(self.collect, "place.json"), "w", encoding="utf-8") as f:
                json.dump(self.place, f)
            for e in self.entries:
                self._look(e)
        except (UserError, OSError) as e:
            self.error, self.stage = e if isinstance(e, UserError) else UserError("file_error", detail=e.strerror or str(e)), "error"
            self.halt.set()
            return
        super()._run()
        if self.stage == "finished":
            discard(self.place)

    def _look(self, e):
        """Is the file there already? Then it is checked at the end, like those that are fetched."""
        f = e.remote
        f.replace = False                           # among the pieces there is nothing to replace
        for path in filter(None, (*e.finals, e.blob)):
            if os.path.isfile(_long(path)):
                if _holds(path, f) if e.renew else _etag(f) and os.path.getsize(_long(path)) == f.size:
                    e.target = path
                    return
                if not e.renew:
                    raise UserError("existing_differs", name=os.path.basename(e.finals[0]))

    def _settle(self, entry):
        """Not one by one, but all together at the end."""

    def _verify(self):
        super()._verify()
        if self.halt.is_set() or self.anew:
            return
        (self._into_cache if self.place["kind"] == "hf" else self._into_folder)()
        for e in self.entries:
            e.target, e.finished = e.finals[0], True

    def _into_folder(self):
        # What makes a program take notice comes last: the first part of a split model, and the description of an MLX one.
        last = lambda e: bool(re.search(r"-0*1-of-\d+\.gguf$|(^|[\\/])config\.json$", e.finals[0], re.I))
        todo = sorted((e for e in self.entries if not e.finished), key=last)
        for e in todo:                              # another download may have brought it meanwhile
            if os.path.isfile(_long(e.finals[0])) and not e.renew and not _holds(e.finals[0], e.remote):
                raise UserError("existing_differs", name=os.path.basename(e.finals[0]))
        for e in todo:
            if e.renew or not os.path.isfile(_long(e.finals[0])):
                os.makedirs(_long(os.path.dirname(e.finals[0])), exist_ok=True)
                core._sparse(e.part, False)
                os.replace(_long(e.part), _long(e.finals[0]))
                e.finished = True

    def _into_cache(self):
        links = _links(self.collect)
        for e in self.entries:
            there, missing = e.target if e.finished else "", [p for p in e.finals if not os.path.isfile(_long(p))]
            for p in missing:
                os.makedirs(_long(os.path.dirname(p)), exist_ok=True)
                if os.path.lexists(_long(p)):       # a link to something that is gone
                    os.remove(_long(p))
            if os.path.isfile(_long(e.blob)):       # perhaps the library has fetched it meanwhile
                there = e.blob
            elif not there and len(missing) < len(e.finals):
                there = next(p for p in e.finals if p not in missing)
            if not there:
                core._sparse(e.part, False)
                there = e.blob if links else missing.pop(0)
                os.makedirs(_long(os.path.dirname(there)), exist_ok=True)
                os.replace(_long(e.part), _long(there))
            for p in missing:
                if links and there == e.blob:
                    os.symlink(os.path.relpath(there, os.path.dirname(p)), p)
                else:
                    self._copy(there, p)
        ref = _ref(self.place)
        # Whoever has changed it since then knows something newer.
        if ref and _read(ref) in ("", self.place["was"]) and _read(ref) != self.place["commit"]:
            os.makedirs(os.path.dirname(ref), exist_ok=True)
            new = os.path.join(self.collect, "ref")
            with open(new, "w", encoding="utf-8") as f:
                f.write(self.place["commit"])
            os.replace(new, ref)

    def _copy(self, old, new):
        """Without links every snapshot has files of its own, as the library does it."""
        size = os.path.getsize(_long(old))
        if shutil.disk_usage(self.collect).free < size + 200 * 1024 * 1024:
            raise UserError("disk_full", size=f"{size / 1e9:.1f} GB")
        part = os.path.join(self.collect, "copy.part")
        shutil.copyfile(_long(old), _long(part))
        os.replace(_long(part), _long(new))


# ---------------------------------------------------------------- taking away

def _empty(path, root):
    """Remove folders that have nothing in them, from this one up to `root`, which stays."""
    path, root = os.path.abspath(path), os.path.abspath(root)
    while core.same_name(path).startswith(core.same_name(root) + os.sep):
        try:
            os.rmdir(_long(path))
        except FileNotFoundError:
            pass
        except OSError:
            return
        path = os.path.dirname(path)


def discard(place):
    """Delete the pieces of an unfinished download. What is in its place stays."""
    shutil.rmtree(_long(_stage(place)), ignore_errors=True)
    _empty(os.path.join(place["base"], STAGE), place["root"])


def tidy(place):
    """After files were taken to another folder."""
    _empty(place["base"], place["root"])


def _points_to(path):
    return os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(path)))


def delete(place, paths, kept, recycle):
    """Delete finished files, and in the cache also their contents, unless another snapshot needs them. `kept`: files that belong to
    other downloads as well; `recycle(paths)` puts files into the recycle bin and says whether that worked."""
    kept = {core.same_name(p) for p in kept}
    mine = [p for p in paths if core.same_name(p) not in kept and os.path.lexists(p)]
    if place["kind"] != "hf":
        if mine and not recycle(mine):
            return False
        for p in mine:
            _empty(os.path.dirname(p), place["root"])
        return True
    base, gone, used = place["base"], {core.same_name(p) for p in mine}, set()
    snapshots, blobs = os.path.join(base, "snapshots"), os.path.join(base, "blobs")
    links = [p for p in mine if os.path.islink(p)]
    for at, _, names in os.walk(snapshots):
        for p in (os.path.join(at, n) for n in names):
            if core.same_name(p) not in gone and os.path.islink(p):
                used.add(core.same_name(_points_to(p)))
    free = sorted({b for b in map(_points_to, links) if core.same_name(os.path.dirname(b)) == core.same_name(blobs) and
                   core.same_name(b) not in used and os.path.lexists(b)})
    whole = [p for p in mine if p not in links] + [b for b in free if not os.path.islink(b)]
    if whole and not recycle(whole):
        return False
    for p in [*links, *(b for b in free if os.path.islink(b))]:     # newer versions share contents between repositories by links
        os.remove(p)
    for p in mine:
        _empty(os.path.dirname(p), snapshots)
    for commit in {os.path.relpath(p, snapshots).split(os.sep)[0] for p in mine}:
        if not _COMMIT.fullmatch(commit) or os.path.isdir(os.path.join(snapshots, commit)):
            continue
        for at, _, names in os.walk(os.path.join(base, "refs"), topdown=False):
            for p in (os.path.join(at, n) for n in names):
                if _read(p).strip() == commit:
                    os.remove(p)
            _empty(at, base)
        shutil.rmtree(os.path.join(base, ".no_exist", commit), ignore_errors=True)
    left = [n for d in (snapshots, blobs, os.path.join(base, STAGE)) if os.path.isdir(d) for n in os.listdir(d)]
    if mine and not left:                           # only notes about files that are not there any more
        shutil.rmtree(base, ignore_errors=True)
    return True
