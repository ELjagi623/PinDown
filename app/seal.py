"""The cipher for the contents of files that are sent between two devices: AES-256 in counter mode.

Python brings no cipher, and one written in Python would take minutes for a film, so the system does it. The first counter of
message n is n as 12 bytes, then 2 as 4 bytes. That is what GCM uses, the only such mode Windows has; its own check value is
not needed, because every message carries one already (peers.py, wireless.py). In Java it is "AES/CTR/NoPadding", see Link.java."""
import ctypes
import struct
import sys

WINDOWS = sys.platform == "win32"
BLOCK = 256 * 1024              # bytes in one message


def possible():
    return WINDOWS or sys.platform == "darwin"


class _Info(ctypes.Structure):
    """BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO"""
    _fields_ = [("size", ctypes.c_ulong), ("version", ctypes.c_ulong), ("nonce", ctypes.c_void_p), ("nonce_size", ctypes.c_ulong),
                ("more", ctypes.c_void_p), ("more_size", ctypes.c_ulong), ("tag", ctypes.c_void_p), ("tag_size", ctypes.c_ulong),
                ("mac", ctypes.c_void_p), ("mac_size", ctypes.c_ulong), ("aad", ctypes.c_ulong), ("data", ctypes.c_ulonglong), ("flags", ctypes.c_ulong)]


class Stream:
    """One direction of one connection, for one thread. Every message has a number of its own, so no counter is used twice with a key."""

    def __init__(self, key):
        if len(key) != 32:
            raise ValueError("key")
        self.key, self.lib = key, None
        if WINDOWS:
            self.how, self.handle, mode = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.create_unicode_buffer("ChainingModeGCM")
            self.lib = ctypes.WinDLL("bcrypt")
            if self.lib.BCryptOpenAlgorithmProvider(ctypes.byref(self.how), ctypes.c_wchar_p("AES"), None, 0) \
                    or self.lib.BCryptSetProperty(self.how, ctypes.c_wchar_p("ChainingMode"), mode, ctypes.sizeof(mode), 0) \
                    or self.lib.BCryptGenerateSymmetricKey(self.how, ctypes.byref(self.handle), None, 0, key, len(key), 0):
                raise OSError("no cipher")
        elif sys.platform == "darwin":
            self.lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        else:
            raise OSError("no cipher")

    def __del__(self):
        if WINDOWS and self.lib:
            if self.handle:
                self.lib.BCryptDestroyKey(self.handle)
            if self.how:
                self.lib.BCryptCloseAlgorithmProvider(self.how, 0)

    def __call__(self, number, data):
        """Encrypt or decrypt message `number`, which is the same."""
        n, data = len(data), bytes(data)
        if n > BLOCK:
            raise OSError("bad message")
        if not n:
            return b""
        out = ctypes.create_string_buffer(n)
        if WINDOWS:
            nonce, tag, done = ctypes.create_string_buffer(struct.pack(">IQ", 0, number), 12), ctypes.create_string_buffer(16), ctypes.c_ulong()
            info = _Info(ctypes.sizeof(_Info), 1, ctypes.addressof(nonce), 12, None, 0, ctypes.addressof(tag), 16)
            if self.lib.BCryptEncrypt(self.handle, data, n, ctypes.byref(info), None, 0, out, n, ctypes.byref(done), 0):
                raise OSError("cipher")
        else:
            maker, done, size = ctypes.c_void_p(), ctypes.c_size_t(), ctypes.c_size_t
            # encrypt, counter mode, AES, no padding, ..., big-endian counter
            if self.lib.CCCryptorCreateWithMode(0, 4, 0, 0, struct.pack(">IQI", 0, number, 2), self.key, size(32), None, size(0), 0, 2, ctypes.byref(maker)):
                raise OSError("cipher")
            try:
                if self.lib.CCCryptorUpdate(maker, data, size(n), out, size(n), ctypes.byref(done)):
                    raise OSError("cipher")
            finally:
                self.lib.CCCryptorRelease(maker)
        if done.value != n:
            raise OSError("cipher")
        return out.raw
