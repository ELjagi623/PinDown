# SPDX-License-Identifier: AGPL-3.0-or-later
"""PikPak (mypikpak.com), after what GeZi-downloader does; see NOTICE.md in this folder.

Its API is of the same kind as Xunlei's, so only what differs is here. A share can be listed without signing in; to fetch a file
of it, it is first saved into the folder "PinDown" of the user's drive, where it stays. Nothing is ever deleted. PikPak cannot be
reached from every country without a proxy; the one that is set in the system is used."""
import re
import urllib.parse

from .xunlei import Xunlei


class PikPak(Xunlei):
    key = "pikpak"
    name_zh = name_en = "PikPak"
    login_url = "https://mypikpak.com/drive/login"
    connections = 32
    share_needs_login = False

    api = "https://api-drive.mypikpak.com/drive/v1"
    auth = "https://user.mypikpak.com/v1"
    web = "https://mypikpak.com"
    login_hosts = ("mypikpak.com", "www.mypikpak.com", "drive.mypikpak.com")
    share_hosts = ("mypikpak.com", "www.mypikpak.com", "mypikpak.net", "www.mypikpak.net")
    client_id = "YUMx5nI8ZU8Ap8pm"
    any_client = False              # the signature below is that of this client only
    client_version = "2.0.0"
    package = "mypikpak.com"
    salts = ("C9qPpZLN8ucRTaTiUMWYS9cQvWOE", "+r6CQVxjzJV6LCV", "F", "pFJRC", "9WXYIDGrwTCz2OiVlgZa90qpECPD6olt",
             "/750aCr4lm/Sly/c", "RB+DT/gZCrbV", "", "CyLsf7hdkIRxRm215hl", "7xHvLi2tOYP0Y92b", "ZGTXXxu8E/MIWaEDB+Sm/",
             "1UI3", "E7fP5Pfijd+7K+t6Tg/NhuLq0eEUVChpJSkrKxpO", "ihtqpG6FMt65+Xk+tWUH2", "NhXXU9rg4XXdzo7u5o")

    def _top(self, share):
        """An address like /s/<share>/<folder>/<folder> points into a folder of the share."""
        parts = urllib.parse.urlsplit(share.url).path.split("/")[3:]
        return [p for p in parts if re.fullmatch(r"[A-Za-z0-9_-]{6,}", p)]

    def _action(self, method, url):
        """One captcha token serves all files, and all tasks."""
        path = urllib.parse.urlsplit(url).path
        return method + ":" + re.sub(r"^(/drive/v1/(?:files|tasks))/.*", r"\1", path)


provider = PikPak()
