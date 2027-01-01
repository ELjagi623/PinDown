# SPDX-License-Identifier: AGPL-3.0-or-later
"""AES in CBC mode with PKCS#7 padding (FIPS 197), for the short messages that some netdisks encrypt.

seal.py has the system's cipher, but only in counter mode; these sites want CBC, and their messages are small."""


def _xtime(a):
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def _tables():
    power, log, x = [0] * 255, [0] * 256, 1
    for i in range(255):
        power[i], log[x] = x, i
        x ^= _xtime(x)                  # times 3, which generates the whole field

    def times(a, b):
        return power[(log[a] + log[b]) % 255] if a and b else 0

    sbox, back = [0] * 256, [0] * 256
    for a in range(256):
        inverse = power[(255 - log[a]) % 255] if a else 0
        s = 0x63
        for turn in range(5):
            s ^= ((inverse << turn) | (inverse >> (8 - turn))) & 0xFF
        sbox[a], back[s] = s, a

    def word(a, b, c, d):
        return a << 24 | b << 16 | c << 8 | d

    def turned(table):
        tables = [table]
        for _ in range(3):
            tables.append([(w >> 8) | ((w & 0xFF) << 24) for w in tables[-1]])
        return tables

    enc = turned([word(times(s, 2), s, s, times(s, 3)) for s in sbox])
    dec = turned([word(times(s, 14), times(s, 9), times(s, 13), times(s, 11)) for s in back])
    return sbox, back, enc, dec


_S, _BACK, (_E0, _E1, _E2, _E3), (_D0, _D1, _D2, _D3) = _tables()


def _substitute(table, a, b, c, d):
    return table[a >> 24] << 24 | table[b >> 16 & 255] << 16 | table[c >> 8 & 255] << 8 | table[d & 255]


def _expand(key):
    """The round keys for encrypting and for decrypting, as lists of 32-bit words."""
    if len(key) not in (16, 24, 32):
        raise ValueError("key")
    nk = len(key) // 4
    words = [int.from_bytes(key[i:i + 4], "big") for i in range(0, len(key), 4)]
    rcon = 1
    for i in range(nk, 4 * (nk + 7)):
        t = words[-1]
        if i % nk == 0:
            t = (t << 8 | t >> 24) & 0xFFFFFFFF
            t = _substitute(_S, t, t, t, t) ^ rcon << 24
            rcon = _xtime(rcon)
        elif nk > 6 and i % nk == 4:
            t = _substitute(_S, t, t, t, t)
        words.append(words[-nk] ^ t)
    inverse = []
    for at in range(len(words) - 4, -1, -4):
        for w in words[at:at + 4]:
            if 0 < at < len(words) - 4:
                w = _D0[_S[w >> 24]] ^ _D1[_S[w >> 16 & 255]] ^ _D2[_S[w >> 8 & 255]] ^ _D3[_S[w & 255]]
            inverse.append(w)
    return words, inverse


def _encrypt_block(rk, block):
    s0, s1, s2, s3 = (block >> 96) ^ rk[0], (block >> 64 & 0xFFFFFFFF) ^ rk[1], (block >> 32 & 0xFFFFFFFF) ^ rk[2], (block & 0xFFFFFFFF) ^ rk[3]
    for k in range(4, len(rk) - 4, 4):
        s0, s1, s2, s3 = (
            _E0[s0 >> 24] ^ _E1[s1 >> 16 & 255] ^ _E2[s2 >> 8 & 255] ^ _E3[s3 & 255] ^ rk[k],
            _E0[s1 >> 24] ^ _E1[s2 >> 16 & 255] ^ _E2[s3 >> 8 & 255] ^ _E3[s0 & 255] ^ rk[k + 1],
            _E0[s2 >> 24] ^ _E1[s3 >> 16 & 255] ^ _E2[s0 >> 8 & 255] ^ _E3[s1 & 255] ^ rk[k + 2],
            _E0[s3 >> 24] ^ _E1[s0 >> 16 & 255] ^ _E2[s1 >> 8 & 255] ^ _E3[s2 & 255] ^ rk[k + 3])
    t0, t1 = _substitute(_S, s0, s1, s2, s3) ^ rk[-4], _substitute(_S, s1, s2, s3, s0) ^ rk[-3]
    t2, t3 = _substitute(_S, s2, s3, s0, s1) ^ rk[-2], _substitute(_S, s3, s0, s1, s2) ^ rk[-1]
    return t0 << 96 | t1 << 64 | t2 << 32 | t3


def _decrypt_block(rk, block):
    s0, s1, s2, s3 = (block >> 96) ^ rk[0], (block >> 64 & 0xFFFFFFFF) ^ rk[1], (block >> 32 & 0xFFFFFFFF) ^ rk[2], (block & 0xFFFFFFFF) ^ rk[3]
    for k in range(4, len(rk) - 4, 4):
        s0, s1, s2, s3 = (
            _D0[s0 >> 24] ^ _D1[s3 >> 16 & 255] ^ _D2[s2 >> 8 & 255] ^ _D3[s1 & 255] ^ rk[k],
            _D0[s1 >> 24] ^ _D1[s0 >> 16 & 255] ^ _D2[s3 >> 8 & 255] ^ _D3[s2 & 255] ^ rk[k + 1],
            _D0[s2 >> 24] ^ _D1[s1 >> 16 & 255] ^ _D2[s0 >> 8 & 255] ^ _D3[s3 & 255] ^ rk[k + 2],
            _D0[s3 >> 24] ^ _D1[s2 >> 16 & 255] ^ _D2[s1 >> 8 & 255] ^ _D3[s0 & 255] ^ rk[k + 3])
    t0, t1 = _substitute(_BACK, s0, s3, s2, s1) ^ rk[-4], _substitute(_BACK, s1, s0, s3, s2) ^ rk[-3]
    t2, t3 = _substitute(_BACK, s2, s1, s0, s3) ^ rk[-2], _substitute(_BACK, s3, s2, s1, s0) ^ rk[-1]
    return t0 << 96 | t1 << 64 | t2 << 32 | t3


def cbc_encrypt(key, iv, data):
    rk, last, out = _expand(key)[0], int.from_bytes(iv, "big"), bytearray()
    pad = 16 - len(data) % 16
    data = bytes(data) + bytes([pad]) * pad
    for at in range(0, len(data), 16):
        last = _encrypt_block(rk, int.from_bytes(data[at:at + 16], "big") ^ last)
        out += last.to_bytes(16, "big")
    return bytes(out)


def cbc_decrypt(key, iv, data):
    if not data or len(data) % 16:
        raise ValueError("length")
    rk, last, out = _expand(key)[1], int.from_bytes(iv, "big"), bytearray()
    for at in range(0, len(data), 16):
        block = int.from_bytes(data[at:at + 16], "big")
        out += (_decrypt_block(rk, block) ^ last).to_bytes(16, "big")
        last = block
    pad = out[-1]
    if not 1 <= pad <= 16 or out[-pad:] != bytes([pad]) * pad:
        raise ValueError("padding")
    return bytes(out[:-pad])
