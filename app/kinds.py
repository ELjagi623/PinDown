"""The types of downloads: which file endings and sites belong to them, and the folder of each. The user can change them and add own ones."""
import fnmatch
import json
import os
import re
import urllib.parse

# Same folder names as Internet Download Manager, so files of both end up together.
FOLDERS = {"models": "Models", "programs": "Programs", "documents": "Documents", "compressed": "Compressed",
           "video": "Video", "music": "Music", "other": ""}
TYPES = {
    "models": "gguf ggml safetensors pt pth ckpt onnx h5 tflite mlmodel",
    "programs": "exe msi msix msixbundle appx appxbundle dmg pkg deb rpm appimage apk xapk iso img jar",
    "documents": "pdf doc docx ppt pptx xls xlsx txt rtf epub mobi azw3 csv md odt ods odp djvu tex",
    "compressed": "zip rar 7z gz tgz xz bz2 zst tar lz4 lzma cab",
    "video": "mp4 mkv mov avi webm wmv flv m4v ts mpg mpeg",
    "music": "mp3 flac wav m4a aac ogg opus wma ape",
    "other": "",
}
MOST = 20                       # own ones


def _words(text):
    return re.findall(r"[^\s,;]+", str(text or "").lower())


class Kinds:
    """`all`: [{"id", "folder", "types", "sites"}]. The id of an own type is the name the user gave it."""

    def __init__(self, path=None):
        self.path, said = path, []
        try:
            with open(path, encoding="utf-8") as f:
                said = json.load(f)
        except (OSError, ValueError, TypeError):
            pass
        self.set(said if isinstance(said, list) else [], save=False)

    def set(self, said, save=True):
        """Take over a list from the window. What is missing of the usual ones is as at first."""
        said = {str(k["id"]): k for k in said if isinstance(k, dict) and k.get("id")}
        ids = [i for i in FOLDERS if i != "other"] + [i for i in said if i not in FOLDERS][:MOST] + ["other"]
        self.all = []
        for i in ids:
            k = said.get(i, {})
            types = _words(k["types"]) if "types" in k else TYPES.get(i, "").split()
            self.all.append({"id": i, "folder": str(k["folder"]).strip() if k.get("folder") is not None else FOLDERS.get(i, re.sub(r'[<>:"/\\|?*]', "_", i).strip(". ")),
                             "types": " ".join(dict.fromkeys(t.lstrip("*.") for t in types)), "sites": " ".join(_words(k.get("sites")))})
        own = [k for k in self.all if k["id"] not in FOLDERS]
        # What the user has added goes first: an own type may take an ending away from a usual one.
        self.by_type = {t: k["id"] for k in [*reversed([k for k in self.all if k not in own]), *reversed(own)] for t in k["types"].split()}
        if save and self.path:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".new", "w", encoding="utf-8") as f:
                json.dump(self.all, f, ensure_ascii=False, indent=1)
            os.replace(self.path + ".new", self.path)

    def of_site(self, link, name):
        """The type that is meant for this site, or "". With endings of its own, only those files belong to it."""
        host = (urllib.parse.urlsplit(link).hostname or "").lower().removeprefix("www.")
        ending = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        for k in self.all:
            if any(fnmatch.fnmatchcase(host, s) or host == s.removeprefix("www.") or "*" not in s and host.endswith("." + s) for s in k["sites"].split()):
                if not k["types"] or ending in k["types"].split():
                    return k["id"]
        return ""

    def folder(self, id, base):
        """Where files of this type go. A folder without a drive lies below the download folder."""
        k = next((k for k in self.all if k["id"] == id), None)
        return os.path.normpath(os.path.join(base, os.path.expanduser(k["folder"]))) if k and k["folder"] else base


usual = Kinds()


def usual_types(id):
    """The endings of a type, or ""."""
    return next((k["types"] for k in usual.all if k["id"].lower() == id.lower()), "")
