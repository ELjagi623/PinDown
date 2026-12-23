"""Writes small RAR archives without compression, for the tests: no program that may be shipped can make them."""
import struct
import zlib


def _block4(kind, flags, body=b""):
    head = struct.pack("<BHH", kind, flags, 7 + len(body)) + body
    return struct.pack("<H", zlib.crc32(head) & 0xffff) + head


def rar4(files, volume=None, more=False, locked=False):
    """`files`: [(name as bytes, data)]. For a part of a split archive: `volume` = 0, 1, ..., `more` if parts follow, and
    every file is (name, data of this part, size of the whole, checksum of the whole, continued, continues)."""
    main = 0 if volume is None else 0x0001 | 0x0010 | (0x0100 if not volume else 0)
    out = b"Rar!\x1a\x07\x00" + _block4(0x73, main, bytes(6))
    for name, data, *part in files:
        size, crc, before, after = part or (len(data), zlib.crc32(data), False, False)
        flags = 0x8000 | before | after << 1 | locked << 2
        body = struct.pack("<IIBIIBBHI", len(data), size, 2, zlib.crc32(data) if after else crc, 0x5a210000, 20, 0x30, len(name), 0x20) + name
        out += _block4(0x74, flags, body) + data
    return out + _block4(0x7b, 0x4000 | more)


def _number(n):
    out = bytearray()
    while True:
        out.append(n & 0x7f | (0x80 if n > 0x7f else 0))
        n >>= 7
        if not n:
            return bytes(out)


def _block5(body):
    head = _number(len(body)) + body
    return struct.pack("<I", zlib.crc32(head)) + head


def rar5(files):
    out = b"Rar!\x1a\x07\x01\x00" + _block5(_number(1) + _number(0) + _number(0))
    for name, data in files:
        out += _block5(_number(2) + _number(2) + _number(len(data)) + _number(4) + _number(len(data)) + _number(0x20)
                       + struct.pack("<I", zlib.crc32(data)) + _number(0) + _number(0) + _number(len(name)) + name) + data
    return out + _block5(_number(5) + _number(0) + _number(0))
