"""What is in a ZIP archive that has not been downloaded: its list of contents stands at the end, so only that is fetched."""
import io
import zipfile

from . import after, core

BLOCK, MOST_BYTES, MOST_FILES = 65536, 24 * 1024 * 1024, 5000


class _Remote(io.RawIOBase):
    """Reads from a file on a site as if it lay here."""

    def __init__(self, remote):
        self.remote, self.at, self.blocks, self.came = remote, 0, {}, 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, offset, whence=0):
        self.at = max(0, offset + (0, self.at, self.remote.size)[whence])
        return self.at

    def read(self, n=-1):
        end = self.remote.size if n is None or n < 0 else min(self.at + n, self.remote.size)
        first, last = self.at // BLOCK, (end - 1) // BLOCK
        missing = [k for k in range(first, last + 1) if k not in self.blocks] if end > self.at else []
        if missing:                             # what lies together is asked for together
            lo, hi = missing[0] * BLOCK, min((missing[-1] + 1) * BLOCK, self.remote.size) - 1
            self.came += hi - lo + 1
            if self.came > MOST_BYTES:
                raise core.UserError("zip_unreadable")
            data = core.Download._sample(self.remote, lo, hi)
            for k in range(missing[0], missing[-1] + 1):
                self.blocks[k] = data[k * BLOCK - lo:(k + 1) * BLOCK - lo]
        whole = b"".join(self.blocks[k] for k in range(first, last + 1)) if end > self.at else b""
        out = whole[self.at - first * BLOCK:end - first * BLOCK]
        self.at += len(out)
        return out


def possible(remote):
    return remote.path.lower().endswith(".zip") and remote.ranges and remote.size > 0 and not getattr(remote, "torrent", "") \
        and not getattr(remote, "stream", False) and not getattr(remote, "netdisk", "")       # its link may write into the netdisk


def contents(remote):
    """{"files": [{"name", "size"}], "count", "size", "locked"}. Raises UserError."""
    try:
        with zipfile.ZipFile(_Remote(remote)) as z:
            items = [i for i in z.infolist() if not i.is_dir()]
    except (zipfile.BadZipFile, ValueError, NotImplementedError, EOFError):
        raise core.UserError("zip_unreadable")
    return {"files": [{"name": after._name(i), "size": i.file_size} for i in items[:MOST_FILES]], "count": len(items),
            "size": sum(i.file_size for i in items), "locked": any(i.flag_bits & 1 for i in items)}
