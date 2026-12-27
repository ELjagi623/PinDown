"""What the window can ask for about files between the user's own devices. The work itself is done in moves.py."""
import os
import platform
import types

import webview
from webview.dom import _dnd_state

from . import core, manager, moves

_dnd_state["num_listeners"] += 1            # pywebview only tells where dropped files lie if somebody has asked for it
SHOWN = 200                                 # files of a folder that are counted before the sheet appears


class Sending:
    """A part of window.Api."""

    _moves, _arrivals, _last = None, 0, None        # how many things came in; the last of them, for the page

    def _begin_sending(self):
        ways = {k: self._ways[k] for k in ("air", "lan") if hasattr(self._ways.get(k), "takes")}
        self._moves = moves.Moves(ways, self._place_for, self._came, self._sent, lambda: self._settings["receive"] == "on")
        self._moves.words = lambda job: self._t("from_device").format(name=platform.node())

    def _place_for(self, name, size, folder):
        """Where a file that comes in belongs: with the downloads of its type."""
        file = types.SimpleNamespace(path=name, size=size)
        return os.path.normpath(self._list.folder_for("other" if folder else manager.category_of([file], "")))

    def _came(self, paths, title, folder, size, name, count):
        task = self._list.received(paths, title, folder, size, name)
        self._arrivals += 1
        self._last = {"title": title, "name": name, "id": task["id"]}
        if count:
            self._pop("received", 8, id=task["id"], title=title if count == 1 else self._t("files").format(n=count), source=name, size=size if count == 1 else 0)

    def _sent(self, job):
        title = job["title"] if job["count"] == 1 else self._t("files").format(n=job["count"])
        if job["status"] == "sent":
            self._pop("sent", 4, title=title, source=job["name"])
        else:
            self._pop("failed", 10, title=title, error=job["error"])

    def _targets(self):
        """The devices that files can be sent to: [{"id", "name", "kind", "here", "note"}], those that are here first."""
        found, air, lan = [], self._ways.get("air"), self._ways.get("lan")
        plugged = {core.phone_id(s): s for s in core.plugged if core.phone_id(s)}
        if hasattr(air, "takes"):
            for i, name in air.names.items():
                here = air.there(i) or i in plugged
                found.append({"id": "air:" + i, "name": name, "kind": "phone", "here": here, "note": "send_update" if here and air.takes.get(i) is False else ""})
        if hasattr(lan, "takes"):
            for i, name in lan.names.items():
                kind, takes = lan.info("lan:" + i)["kind"], lan.takes(i)
                if kind not in ("iphone", "ipad"):
                    found.append({"id": "lan:" + i, "name": name, "kind": "pc", "here": takes is not None, "note": "send_update" if takes is False else ""})
        for s, note in dict(core.plugged).items():      # without the app, through the cable
            if note != "phone_unauthorized" and core.phone_id(s) not in getattr(air, "names", {}):
                found.append({"id": "usb:" + s, "name": core.phone_name(s) or self._t("phone"), "kind": "phone", "here": True, "note": ""})
        for f in found:
            f["note"] = f["note"] or ("connected" if f["here"] else "peer_away")
        return sorted(found, key=lambda f: not f["here"])

    def _sending_state(self):
        return {"targets": self._targets(), "moves": self._moves.state() if self._moves else [], "arrivals": self._arrivals, "last": self._last}

    # ---- for the page

    @staticmethod
    def _describe(paths):
        """[{"path", "name", "size", "folder"}]; the size of a large folder is not counted to the end."""
        found = []
        for p in paths:
            p = os.path.abspath(p)
            try:
                if os.path.isdir(p):
                    size, n = 0, 0
                    for at, _, names in os.walk(p):
                        for f in names:
                            n += 1
                            size += os.path.getsize(moves.after._long(os.path.join(at, f))) if n <= SHOWN else 0
                        if n > SHOWN:
                            size = -1
                            break
                    found.append({"path": p, "name": os.path.basename(p) or p, "size": size, "folder": True})
                else:
                    found.append({"path": p, "name": os.path.basename(p), "size": os.path.getsize(moves.after._long(p)), "folder": False})
            except OSError:
                continue
        return found

    def send_pick(self):
        picked = self._main.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True)
        return self._describe(picked or ())

    def dropped(self, names):
        """Files that were just dropped on the page. It only knows their names; the window knows where they lie."""
        waiting, found = _dnd_state["paths"], []
        for name in names:
            hit = next((p for p in waiting if core.urllib.parse.unquote(p[0]) == name), None) or next((p for p in waiting if os.path.basename(p[1].rstrip("\\/")) == name), None)
            if hit:
                waiting.remove(hit)
                found.append(hit[1])
        waiting.clear()
        return self._describe(found)

    def send_files(self, device, paths):
        name = next((t["name"] for t in self._targets() if t["id"] == device), "")
        try:
            return {"id": self._moves.send(device, name, [str(p) for p in paths])}
        except core.UserError as e:
            return {"error": {"key": e.key, "values": e.values}}

    def send_task(self, device, id):
        """Send what a finished download has brought."""
        t, paths = self._list._task(id), self._paths(id)
        if not paths or len(paths) < len(t["paths"]):
            return {"error": {"key": "file_gone", "values": {}}}
        if len(t["names"]) == 1:            # also a video with its subtitles
            return self.send_files(device, paths)
        base = os.path.basename(t["folder"])
        inside = [(p, base + "/" + os.path.relpath(p, t["folder"]).replace(os.sep, "/")) for p in paths]
        name = next((d["name"] for d in self._targets() if d["id"] == device), "")
        try:
            return {"id": self._moves.send(device, name, inside, t["title"])}
        except core.UserError as e:
            return {"error": {"key": e.key, "values": e.values}}

    def send_cancel(self, id):
        self._moves.cancel(id)

    def send_again(self, id):
        self._moves.again(id)
