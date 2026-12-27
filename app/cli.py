"""Command line. Needs nothing but Python; meant for scripts and AI agents as much as for people."""
import argparse
import fnmatch
import json
import os
import sys
import time

from . import book, checksum, core, net, places

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "strings.json"), encoding="utf-8") as _f:
    TEXT = json.load(_f)["en"]


def size(n):
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{max(n, 0) / 1e3:.1f} KB"


def message(e):
    return TEXT[e.key].format(**e.values)


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    p = argparse.ArgumentParser(prog="pindown", description="Download with this computer, and with a USB-connected Android "
                                "phone and paired computers when it takes long. Run the same command again to resume.")
    p.add_argument("link", help="direct file link, a Hugging Face or ModelScope model, folder or file page, a GitHub release page, a magnet link, or a .torrent file")
    to = p.add_mutually_exclusive_group()
    to.add_argument("-o", "--output", default=".", help="folder to save into (default: current folder)")
    to.add_argument("--to", choices=("lmstudio", "hf"), help="put a model where LM Studio or Hugging Face's Python library looks for it")
    p.add_argument("-i", "--include", action="append", metavar="PATTERN",
                   help='only files matching this, such as "*Q4_K_M*.gguf" (repeatable)')
    p.add_argument("-l", "--list", action="store_true", help="list the files and sizes, download nothing")
    p.add_argument("--limit", type=float, default=0, metavar="MB/S", help="the most to download per second, such as 2.5 (default: no limit)")
    p.add_argument("--checksum", default="", metavar="VALUE", help="SHA-256, SHA-512, SHA-1 or MD5 that the file must have (a single file); exit code 1 if it does not")
    who = p.add_mutually_exclusive_group()
    who.add_argument("--phone", action="store_true", help="use the other devices from the start (default: when it is worth it)")
    who.add_argument("--no-phone", action="store_true", help="use this computer only")
    a = p.parse_args()
    core.limit.set(max(a.limit, 0) * 1e6)
    net.remembered(os.path.join(core.HOME, "settings.json"))        # the proxy that is set in the window
    core.sites = book.Book(os.path.join(core.HOME, "sites.json"))   # and what is set for single sites
    told = [None]

    def tell(why):
        if why and why.key != told[0]:
            print(message(why), file=sys.stderr)
        told[0] = why and why.key
    try:
        address, sub, files = net.patiently(lambda: core.locate(a.link), a.link, lambda: False, tell)
        if a.include:
            files = [f for f in files if any(fnmatch.fnmatch(f.path.replace(os.sep, "/"), i) for i in a.include)]
            if not files:
                print("Error: no file matches --include. Use --list to see the names.", file=sys.stderr)
                return 1
        if a.list:
            for f in files:
                print(f"{size(f.size):>10}  {f.path}")
            print(f"{len(files)} files, {size(sum(f.size for f in files))}")
            return 0
        value = ""
        if a.checksum:
            if len(files) != 1 or getattr(files[0], "stream", False) or getattr(files[0], "torrent", ""):
                print("Error:", TEXT["checksum_single"], file=sys.stderr)
                return 1
            try:
                value = checksum.read(a.checksum, [files[0].path])
            except checksum.Unreadable as e:
                print("Error:", TEXT[str(e)], file=sys.stderr)
                return 1
        place = None
        if a.to:
            place, files = places.plan(a.to, address, files, lambda link: core.look_up(link)[1])
        return run(files, os.path.join(os.path.abspath(a.output), sub),
                   "off" if a.no_phone else "always" if a.phone else "auto", place, value)
    except core.UserError as e:
        print("Error:", message(e), file=sys.stderr)
        return 1
    except KeyboardInterrupt:                   # while waiting for the network
        return 130


def _adapters():
    """The other connections of this computer, such as a cable next to Wi-Fi."""
    try:
        from .adapters import Adapters
        core.helpers.append(Adapters())
        core.helpers[-1].want()                 # looks for the internet there in the background
    except Exception:                           # only an extra
        pass


def _others():
    """The computers that were paired in the window of PinDown help here as well. It may be running or not."""
    try:
        from .peers import Peers
        others = Peers(guest=True)
    except Exception:                           # only an extra
        return None
    if not others.peers:
        return None
    core.helpers.append(others)
    others.want()
    return others


def run(files, folder, mode, place=None, value=""):
    kind = core.Download
    if getattr(files[0], "stream", False):
        from .stream import LiveDownload, StreamDownload
        kind = LiveDownload if files[0].live else StreamDownload
    elif getattr(files[0], "torrent", ""):
        from .torrent import TorrentDownload as kind
    others = None
    if mode != "off" and not files[0].page_url.lower().startswith("ftp"):       # FTP is for this computer alone
        others = _others()
        _adapters()
    job, meter = places.Placed(files, place, mode) if place else kind(files, folder, mode), core.Meter()
    if hasattr(job, "set_limit"):               # torrents keep to it by themselves
        job.set_limit(core.limit.rate)
    if value:
        job.checksum = value
    began, shown = time.time(), 0.0
    job.start()
    try:
        while job.thread.is_alive():
            job.thread.join(0.5)
            s = job.snapshot()
            pc, phone, left = meter.update(s)
            if s["stage"] == "downloading" and time.time() - shown >= 10 and time.time() - began > 3:
                shown = time.time()
                pct = f"{100 * s['done'] / s['total']:.1f}%" if s["total"] else size(s["done"])
                if job.last_fail and pc + phone < 5e4:
                    print(f"{pct}  {message(job.last_fail)}")
                    continue
                eta = (f", {left / 60:.0f} min left" if left >= 90 else f", {left:.0f} s left") if left else ""
                who = "" if mode == "off" else f", other devices {phone / 1e6:.1f}" if s["phones"] else \
                    ", other devices: " + TEXT.get(s["note"], "").lower()
                who += f", {s['peers']} peers" if "peers" in s else ""
                print(f"{pct}  {(pc + phone) / 1e6:.1f} MB/s (computer {pc / 1e6:.1f}{who}){eta}")
    except KeyboardInterrupt:
        if hasattr(job, "finish"):              # a broadcast: what was recorded becomes a video
            job.finish()
        else:
            job.stop()
        job.thread.join()
        if others:
            others.close()
        if job.stage != "finished":
            print("Paused. Run the same command to resume.", file=sys.stderr)
            return 130
    if others:
        others.close()
    if job.stage != "finished":
        print("Error:", message(job.error) if job.error else "stopped", file=sys.stderr)
        print("Progress is saved. Run the same command to resume.", file=sys.stderr)
        return 1
    took = max(time.time() - began, 0.1)
    check = ("Checksums verified." if job.checked == len(job.entries) else "The site gives no checksum."
             if not job.checked else f"Checksums verified for {job.checked} of {len(job.entries)} files.")
    print(f"Finished: {size(job.total)} in {took:.0f} s. {check}")
    for path in getattr(job, "paths", None) or [e.target for e in job.entries]:
        print(path)
    if value and job.match is False:
        print("Error:", TEXT["checksum_differs"], "The file was kept.", file=sys.stderr)
        return 1
    if value:
        print("The checksum matches.")
    return 0
