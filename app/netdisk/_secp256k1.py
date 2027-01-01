# SPDX-License-Identifier: AGPL-3.0-or-later
"""Just enough of ECDSA on secp256k1 for the device signature of Aliyun Drive. The nonce follows RFC 6979, so no randomness is
needed to sign. Not hardened against timing: the key only names this installation to one site."""
import hashlib
import hmac

P = 2 ** 256 - 2 ** 32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def add(a, b):
    """The sum of two points; None is the point at infinity."""
    if a is None or b is None:
        return a or b
    if a[0] == b[0]:
        if (a[1] + b[1]) % P == 0:
            return None
        slope = 3 * a[0] * a[0] * pow(2 * a[1], -1, P) % P
    else:
        slope = (b[1] - a[1]) * pow(b[0] - a[0], -1, P) % P
    x = (slope * slope - a[0] - b[0]) % P
    return x, (slope * (a[0] - x) - a[1]) % P


def multiply(k, point=G):
    total = None
    while k:
        if k & 1:
            total = add(total, point)
        point = add(point, point)
        k >>= 1
    return total


def public_key(d):
    """The uncompressed form, as hex: 04, x, y."""
    x, y = multiply(d)
    return f"04{x:064x}{y:064x}"


def _nonces(d, digest):
    """RFC 6979, with SHA-256."""
    seed = d.to_bytes(32, "big") + (int.from_bytes(digest, "big") % N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    for sep in (b"\x00", b"\x01"):
        k = hmac.new(k, v + sep + seed, hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        nonce = int.from_bytes(v, "big")
        if 0 < nonce < N:
            yield nonce
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign(d, message):
    """(r, s, v) over the SHA-256 of `message`, with s in the lower half; v is the recovery number."""
    digest = hashlib.sha256(message).digest()
    e = int.from_bytes(digest, "big")
    for k in _nonces(d, digest):
        x, y = multiply(k)
        r = x % N
        s = pow(k, -1, N) * (e + r * d) % N
        if r and s:
            v = (y & 1) | (2 if x >= N else 0)
            if s > N // 2:
                s, v = N - s, v ^ 1
            return r, s, v
