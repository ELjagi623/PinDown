# SPDX-License-Identifier: AGPL-3.0-or-later
"""How 115 wants the request for a download address wrapped, and how its answer is unwrapped (`data` of the app interfaces).

Follows Pan115Crypto.cs of GeZi-downloader. A request is scrambled with a random key of 16 bytes, which goes along in front of
it, and encrypted with 115's public RSA key. The answer is "decrypted" with the same public key, starts with a salt of 16
bytes and is scrambled with the salt and the request's key."""
import base64
import secrets

_KTS = bytes.fromhex(
    "f0e569aebfdcbf8a1a45e8be7da673b8de8fe7c445da86c49b648b146ab4f1aa"
    "3801359e26692c86006b4fa5363462a62a966818f24afdbd6b978f4d8f8913b7"
    "6c8e93ed0e0d483ed72f88d8fefe7e8650954fd1eb832634db667b9c7e9d7a81"
    "32eab633de3aa95934663baaba816048b9d5819cf86c8477ff5478265fbee81e"
    "369f34805c452c9b76d51b8fccc3b8f5")
_XOR = bytes.fromhex("7806ad4c33865d184c013f46")
N = int(
    "8686980c0f5a24c4b9d43020cd2c22703ff3f450756529058b1cf88f09b86021"
    "36477198a6e2683149659bd122c33592fdb5ad47944ad1ea4d36c6b172aad633"
    "8c3bb6ac6227502d010993ac967d1aef00f0c8e038de2e4d3bc2ec368af2e9f1"
    "0a6f1eda4f7262f136420c07c331b871bf139f74f3010e3c4fe57df3afb71683", 16)
E = 0x10001
BLOCK, ROOM = 128, 117              # bytes of an RSA block, and of what fits into one


def _derive(seed, size):
    return bytes(((seed[i] + _KTS[size * i]) & 0xFF) ^ _KTS[size * (size - 1 - i)] for i in range(size))


def _xor(data, key):
    """The first len % 4 bytes count from the start of the key, and so does the rest, again."""
    odd, n = len(data) % 4, len(key)
    return bytes(b ^ key[(i if i < odd else i - odd) % n] for i, b in enumerate(data))


def scramble(body, key):
    return _xor(_xor(body, _derive(key, 4))[::-1], _XOR)


def unscramble(body, key, salt):
    return _xor(_xor(body, _derive(salt, 12))[::-1], _derive(key, 4))


def new_key():
    return secrets.token_bytes(16)


def encode(text, key):
    plain = key + scramble(text.encode("utf-8"), key)
    out = bytearray()
    for at in range(0, len(plain), ROOM):
        part = plain[at:at + ROOM]
        block = b"\x00\x02" + b"\xff" * (BLOCK - 3 - len(part)) + b"\x00" + part
        out += pow(int.from_bytes(block, "big"), E, N).to_bytes(BLOCK, "big")
    return base64.b64encode(bytes(out)).decode("ascii")


def decode(data, key):
    """The text of an answer; ValueError if it is not one."""
    raw = base64.b64decode(data)
    plain = bytearray()
    for at in range(0, len(raw), BLOCK):
        block = pow(int.from_bytes(raw[at:at + BLOCK], "big"), E, N).to_bytes(BLOCK, "big")
        start = block.find(0, 2) + 1
        if not 0 < start < BLOCK:
            raise ValueError("padding")
        plain += block[start:]
    if len(plain) <= 16:
        raise ValueError("length")
    return unscramble(bytes(plain[16:]), key, bytes(plain[:16])).decode("utf-8")
