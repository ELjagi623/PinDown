"""RAR and 7z, read with libarchive, which Windows 10 and later and macOS bring with them (it is what their `tar` uses).
Only reading: names and bytes come out, and the caller decides where they go. Split archives are read as one stream.
The library reads in a process of its own (`apart`): a file from the internet that makes it crash or hang ends that
process and not PinDown."""
import bisect
import ctypes
import ctypes.util
import multiprocessing
import os
import struct
import sys
import time
import zlib

from . import links

_OK, _END, _WARN = 0, 1, -20
_FILE_TYPE, _REGULAR = 0o170000, 0o100000
_BLOCK = 256 * 1024
SILENT = 120                # seconds without a word after which the reading process is given up
_P = ctypes.c_void_p
_READ = ctypes.CFUNCTYPE(ctypes.c_ssize_t, _P, _P, ctypes.POINTER(_P))
_SEEK = ctypes.CFUNCTYPE(ctypes.c_int64, _P, _P, ctypes.c_int64, ctypes.c_int)


class Broken(Exception):
    """It cannot be read: damaged, incomplete, with a password, or of a kind this computer cannot open."""


class Volumes:
    """The parts of a split archive, seen as one file."""

    def __init__(self, paths):
        self.files, self.starts, self.size, self.at = [], [], 0, 0
        try:
            for p in paths:
                self.files.append(open(p, "rb"))
                self.starts.append(self.size)
                self.size += os.fstat(self.files[-1].fileno()).st_size
        except OSError:
            self.close()
            raise

    def read(self, n=-1):
        n = self.size - self.at if n is None or n < 0 else n
        out = []
        while n > 0 and self.at < self.size:
            i = bisect.bisect_right(self.starts, self.at) - 1
            f = self.files[i]
            f.seek(self.at - self.starts[i])
            data = f.read(n)
            if not data:
                break
            out.append(data)
            self.at += len(data)
            n -= len(data)
        return b"".join(out)

    def seek(self, offset, whence=0):
        to = offset + (0 if whence == 0 else self.at if whence == 1 else self.size)
        if to < 0:
            raise OSError("before the start")
        self.at = to
        return to

    def tell(self):
        return self.at

    def seekable(self):
        return True

    def close(self):
        for f in self.files:
            f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _vint(data, at):
    n = shift = 0
    while True:
        byte = data[at]
        n, shift, at = n | (byte & 0x7f) << shift, shift + 7, at + 1
        if byte < 0x80:
            return n, at


def _checksums(f):
    """The CRC32 of every entry of a RAR archive in their order, None where it has none, as far as the headers can be
    read. libarchive does not compare them, so that a damaged file would be unpacked without a word."""
    out = []
    try:
        sign = f.read(8)
        new = sign == b"Rar!\x1a\x07\x01\x00"
        if not new and sign[:7] != b"Rar!\x1a\x07\x00":
            return out
        at = 8 if new else 7
        while at < f.size:
            f.seek(at)
            data = f.read(64)
            if data[:4] == b"Rar!":                     # the next part of a split archive begins
                at += 8 if new else 7
                continue
            body = 0
            if new:
                size, i = _vint(data, 4)
                length = i + size
                kind, i = _vint(data, i)
                flags, i = _vint(data, i)
                if flags & 1:
                    _, i = _vint(data, i)
                if flags & 2:
                    body, i = _vint(data, i)
                if kind == 4:                           # everything behind it is encrypted
                    break
                if kind == 2:                           # a file or a folder
                    if not flags & 8:                   # not the continuation of one
                        out.append(None)
                    what, i = _vint(data, i)
                    _, i = _vint(data, i)
                    _, i = _vint(data, i)
                    i += 4 if what & 2 else 0
                    if what & 4 and not flags & 16 and out:    # the checksum of the whole stands in the last part
                        out[-1] = struct.unpack_from("<I", data, i)[0]
            else:
                _, kind, flags, length = struct.unpack_from("<HBHH", data)
                if kind == 0x73 and flags & 0x80:
                    break
                if flags & 0x8000 or kind == 0x74:
                    body = struct.unpack_from("<I", data, 7)[0]
                if kind == 0x74:
                    if flags & 0x100:
                        body += struct.unpack_from("<I", data, 32)[0] << 32
                    if not flags & 1:
                        out.append(None)
                    if not flags & 2 and out:
                        out[-1] = struct.unpack_from("<I", data, 16)[0]
            if length < 3:
                break
            at += length + body
    except (IndexError, struct.error, OSError):
        pass
    return out


def _name(lib, entry):
    raw = lib.archive_entry_pathname(entry)
    text = lib.archive_entry_pathname_utf8(entry)
    text = text.decode("utf-8", "replace") if text else None
    # Old RAR programs write names in GBK without saying so; libarchive then takes every byte for a letter.
    if text is None or raw and not text.isascii() and max(text) <= "\xff" and raw == text.encode("latin-1"):
        return links.decode(raw or b"")
    return text


_lib = None


def _library():
    global _lib
    if _lib is None:
        if os.name == "nt":             # by its full name, so that no file next to a download can take its place
            name = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "archiveint.dll")
        elif sys.platform == "darwin":
            name = "/usr/lib/libarchive.2.dylib"
        else:
            name = ctypes.util.find_library("archive") or "libarchive.so.13"
        try:
            lib = ctypes.CDLL(name)
            for f, result, args in (
                    ("read_new", _P, []), ("read_free", ctypes.c_int, [_P]),
                    ("read_support_format_rar", ctypes.c_int, [_P]), ("read_support_format_7zip", ctypes.c_int, [_P]),
                    ("read_set_callback_data", ctypes.c_int, [_P, _P]),
                    ("read_set_read_callback", ctypes.c_int, [_P, _READ]), ("read_set_seek_callback", ctypes.c_int, [_P, _SEEK]),
                    ("read_open1", ctypes.c_int, [_P]), ("read_next_header", ctypes.c_int, [_P, ctypes.POINTER(_P)]),
                    ("read_data", ctypes.c_ssize_t, [_P, _P, ctypes.c_size_t]), ("error_string", ctypes.c_char_p, [_P]),
                    ("entry_pathname", ctypes.c_char_p, [_P]), ("entry_pathname_utf8", ctypes.c_char_p, [_P]),
                    ("entry_filetype", ctypes.c_uint, [_P]), ("entry_size", ctypes.c_int64, [_P]),
                    ("entry_size_is_set", ctypes.c_int, [_P]), ("entry_is_encrypted", ctypes.c_int, [_P]), ("entry_hardlink_utf8", ctypes.c_char_p, [_P])):
                function = getattr(lib, "archive_" + f)
                function.restype, function.argtypes = result, args
            if hasattr(lib, "archive_read_support_format_rar5"):        # not in the oldest Windows 10
                lib.archive_read_support_format_rar5.argtypes = [_P]
            _lib = lib
        except (OSError, AttributeError):
            _lib = False
    if not _lib:
        raise Broken("no libarchive")
    return _lib


def entries(paths):
    """Yield (name, size or None, pieces) for every ordinary file. `pieces` gives its bytes and has to be used up before
    the next one is asked for; for a file that is stored as a second name of an earlier one (a hard link), it is that
    name instead. Raises Broken."""
    lib = _library()
    with Volumes(paths) as source:
        sums = _checksums(source)
        source.seek(0)
        buffer = ctypes.create_string_buffer(_BLOCK)

        def read(archive, data, where):
            try:
                got = source.read(_BLOCK)
                ctypes.memmove(buffer, got, len(got))
                where[0] = ctypes.addressof(buffer)
                return len(got)
            except Exception:
                return -30

        def seek(archive, data, offset, whence):
            try:
                return source.seek(offset, whence)
            except Exception:
                return -30

        read, seek = _READ(read), _SEEK(seek)
        a = lib.archive_read_new()
        if not a:
            raise Broken("no memory")
        try:
            why = lambda: Broken((lib.archive_error_string(a) or b"damaged").decode("utf-8", "replace"))
            lib.archive_read_support_format_rar(a)
            lib.archive_read_support_format_7zip(a)
            if hasattr(lib, "archive_read_support_format_rar5"):
                lib.archive_read_support_format_rar5(a)
            lib.archive_read_set_callback_data(a, None)         # without it, opening crashes
            lib.archive_read_set_read_callback(a, read)
            lib.archive_read_set_seek_callback(a, seek)
            if lib.archive_read_open1(a) != _OK:
                raise why()
            entry, out = _P(), ctypes.create_string_buffer(_BLOCK)
            number = -1
            while (code := lib.archive_read_next_header(a, ctypes.byref(entry))) != _END:
                if code not in (_OK, _WARN):
                    raise why()
                number += 1
                if lib.archive_entry_is_encrypted(entry):
                    raise Broken("password")
                if lib.archive_entry_filetype(entry) & _FILE_TYPE not in (_REGULAR, 0):     # some say nothing about it
                    continue                # folders are made as needed; links could point anywhere
                name, check = _name(lib, entry), sums[number] if number < len(sums) else None
                size = lib.archive_entry_size(entry) if lib.archive_entry_size_is_set(entry) else None

                if target := lib.archive_entry_hardlink_utf8(entry):
                    yield name, None, target.decode("utf-8", "replace")
                    continue

                def pieces(size=size, check=check):
                    total = crc = 0
                    while n := lib.archive_read_data(a, out, _BLOCK):
                        if n < 0:           # also a wrong checksum
                            raise why()
                        data = ctypes.string_at(out, n)
                        total, crc = total + n, zlib.crc32(data, crc) if check is not None else 0
                        yield data
                    if size is not None and total != size:
                        raise Broken("cut short")
                    if check is not None and crc != check:
                        raise Broken("wrong checksum")
                yield name, size, pieces()
        finally:
            lib.archive_read_free(a)


def _serve(paths, pipe):
    """The reading process: what `entries` finds, sent through the pipe."""
    try:
        for name, size, pieces in entries(paths):
            pipe.send(("file", name, size))
            if isinstance(pieces, str):
                pipe.send(("same", pieces))
                continue
            for data in pieces:
                pipe.send(("data", data))
            pipe.send(("end",))
        pipe.send(("done",))
    except Broken as e:
        pipe.send(("broken", str(e)))
    except Exception as e:              # also what ctypes makes of a crash on Windows
        pipe.send(("broken", type(e).__name__))


def apart(paths, stopped=lambda: False):
    """Like `entries`, read by another process. Raises Broken."""
    context = multiprocessing.get_context("spawn")          # the same everywhere; forking a program with threads is unsafe
    here, there = context.Pipe(False)
    process = context.Process(target=_serve, args=(paths, there), daemon=True)

    def word():
        since = time.monotonic()
        while not here.poll(0.2):
            if stopped():
                raise Broken("stopped")
            if time.monotonic() - since > SILENT:
                raise Broken("no answer")
        try:
            said = here.recv()
        except (EOFError, OSError):
            raise Broken("the library ended")
        if said[0] == "broken":
            raise Broken(said[1])
        return said

    def pieces(said):
        while said[0] == "data":
            yield said[1]
            said = word()

    try:
        try:
            process.start()
        except OSError as e:
            raise Broken(f"no process: {e}")
        there.close()                   # so that the end of the other one is noticed
        while (said := word())[0] != "done":
            first = word()
            yield said[1], said[2], first[1] if first[0] == "same" else pieces(first)
    finally:
        there.close()
        if process.pid:
            process.kill()
            process.join(10)
        here.close()
