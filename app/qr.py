"""QR codes as SVG pictures: byte mode, versions 1 to 10, error correction level M (15 % may be unreadable)."""

CHECKS = (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26)            # check bytes per block, by version
BLOCKS = (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5)
TOTAL = (0, 26, 44, 70, 100, 134, 172, 196, 242, 292, 346)      # all bytes
ALIGN = ((), (), (6, 18), (6, 22), (6, 26), (6, 30), (6, 34), (6, 22, 38), (6, 24, 42), (6, 26, 46), (6, 28, 50))
MASKS = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0, lambda x, y: (x + y) % 3 == 0,
         lambda x, y: (x // 3 + y // 2) % 2 == 0, lambda x, y: x * y % 2 + x * y % 3 == 0,
         lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0, lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)


def _times(a, b):
    """Multiplication in the field the check bytes are made in."""
    r = 0
    for i in range(7, -1, -1):
        r = (r << 1) ^ ((r >> 7) * 0x11D)
        r ^= ((b >> i) & 1) * a
    return r


def _check_bytes(data, count):
    poly, root = [0] * (count - 1) + [1], 1
    for _ in range(count):
        for j in range(count):
            poly[j] = _times(poly[j], root) ^ (poly[j + 1] if j + 1 < count else 0)
        root = _times(root, 2)
    rest = [0] * count
    for b in data:
        f = b ^ rest.pop(0)
        rest.append(0)
        rest = [r ^ _times(p, f) for r, p in zip(rest, poly)]
    return rest


def _codewords(data, version):
    room = TOTAL[version] - CHECKS[version] * BLOCKS[version]
    bits = "0100" + format(len(data), "016b" if version > 9 else "08b") + "".join(format(b, "08b") for b in data)
    bits += "0" * min(4, room * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(room - len(words))]
    n, short = BLOCKS[version], room // BLOCKS[version]
    blocks, at = [], 0
    for i in range(n):                  # the last blocks may be one byte longer
        size = short + (i >= n - room % n)
        blocks.append(words[at:at + size])
        at += size
    checks = [_check_bytes(b, CHECKS[version]) for b in blocks]
    return [b[i] for i in range(short + 1) for b in blocks if i < len(b)] + \
        [c[i] for i in range(CHECKS[version]) for c in checks]


def _penalty(m):
    """How hard a pattern is to read, by the rules of the standard."""
    n, score = len(m), 0
    for lines in (m, list(zip(*m))):
        for line in lines:
            s = "".join("1" if v else "0" for v in line)
            run, last = 0, ""
            for c in s + " ":
                if c == last:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run, last = 1, c
            s = "0000" + s + "0000"
            for i in range(len(s) - 10):
                score += 40 * (s[i:i + 11] in ("10111010000", "00001011101"))
    for y in range(n - 1):
        for x in range(n - 1):
            score += 3 * (m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1])
    dark = sum(map(sum, m))
    return score + 10 * (abs(dark * 100 // (n * n) - 50) // 5)


def matrix(data):
    """Rows of True (dark) and False."""
    version = next((v for v in range(1, 11)
                    if 12 + (v > 9) * 8 + 8 * len(data) <= 8 * (TOTAL[v] - CHECKS[v] * BLOCKS[v])), None)
    if not version:
        raise ValueError("too long")
    n = version * 4 + 17
    m = [[False] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(x, y, dark):
        m[y][x], fixed[y][x] = bool(dark), True

    for i in range(n):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):
        for y in range(max(cy - 4, 0), min(cy + 5, n)):
            for x in range(max(cx - 4, 0), min(cx + 5, n)):
                put(x, y, max(abs(x - cx), abs(y - cy)) not in (2, 4))
    spots = ALIGN[version]
    for cx in spots:
        for cy in spots:
            if (cx, cy) not in ((6, 6), (6, n - 7), (n - 7, 6)):
                for y in range(-2, 3):
                    for x in range(-2, 3):
                        put(cx + x, cy + y, max(abs(x), abs(y)) != 1)
    if version > 6:
        rest = version
        for _ in range(12):
            rest = (rest << 1) ^ ((rest >> 11) * 0x1F25)
        for i in range(18):
            dark = (version << 12 | rest) >> i & 1
            put(n - 11 + i % 3, i // 3, dark)
            put(i // 3, n - 11 + i % 3, dark)

    def label(mask):                    # level M is 00
        rest = mask
        for _ in range(10):
            rest = (rest << 1) ^ ((rest >> 9) * 0x537)
        bits = (mask << 10 | rest) ^ 0x5412
        for i in range(15):
            dark = bits >> i & 1
            put(8, i if i < 6 else i + 1 if i < 8 else n - 15 + i, dark)
            put(n - 1 - i if i < 8 else 7 if i == 8 else 14 - i, 8, dark)
        put(8, n - 8, True)

    label(0)
    bits = iter("".join(format(b, "08b") for b in _codewords(data, version)))
    up = True
    for right in (*range(n - 1, 6, -2), 5, 3, 1):
        for y in range(n - 1, -1, -1) if up else range(n):
            for x in (right, right - 1):
                if not fixed[y][x]:
                    m[y][x] = next(bits, "0") == "1"
        up = not up

    best = None
    plain = [row[:] for row in m]
    for k, flip in enumerate(MASKS):
        m = [[v != (not fixed[y][x] and flip(x, y)) for x, v in enumerate(row)] for y, row in enumerate(plain)]
        label(k)
        score = _penalty(m)
        if best is None or score < best[0]:
            best = score, m
    return best[1]


def _outlines(m):
    """The edges of the dark areas as closed lines of corner points, dark side on the right."""
    n, after = len(m), {}
    dark = lambda x, y: 0 <= x < n and 0 <= y < n and m[y][x]
    for y in range(n):
        for x in range(n):
            if m[y][x]:
                for free, a, b in ((not dark(x, y - 1), (x, y), (x + 1, y)), (not dark(x + 1, y), (x + 1, y), (x + 1, y + 1)),
                                   (not dark(x, y + 1), (x + 1, y + 1), (x, y + 1)), (not dark(x - 1, y), (x, y + 1), (x, y))):
                    if free:
                        after.setdefault(a, []).append(b)
    while after:
        # Start where only one line passes: there the way on is always clear.
        start = at = next(a for a, ends in after.items() if len(ends) == 1)
        line, way = [], None
        while True:
            ends = after[at]
            # Where two areas touch at a corner, stay with the same one: turn right.
            to = next((e for e in ends if way and (e[0] - at[0], e[1] - at[1]) == (-way[1], way[0])), ends[0])
            ends.remove(to)
            if not ends:
                del after[at]
            now = to[0] - at[0], to[1] - at[1]
            if now != way:
                line.append(at)
            at, way = to, now
            if at == start:
                break
        if line[0][0] == line[1][0] == line[-1][0] or line[0][1] == line[1][1] == line[-1][1]:
            line.pop(0)                 # the start was in the middle of a straight side
        yield line


def _soft(line, r):
    """A closed line with round corners."""
    out = []
    for i, (x, y) in enumerate(line):
        (px, py), (qx, qy) = line[i - 1], line[(i + 1) % len(line)]
        toward = lambda ax, ay: (x + ((ax > x) - (ax < x)) * r, y + ((ay > y) - (ay < y)) * r)
        (ax, ay), (bx, by) = toward(px, py), toward(qx, qy)
        out.append(f"{'L' if out else 'M'}{ax:g} {ay:g}Q{x} {y} {bx:g} {by:g}")
    return "".join(out) + "Z"


def svg(text, edge=4):
    """A picture with soft shapes, always dark on white with its quiet edge, so that every camera reads it."""
    m = matrix(text.encode("utf-8"))
    n = len(m)
    eyes = (0, 0), (n - 7, 0), (0, n - 7)
    rest = [[v and not any(ex <= x < ex + 7 and ey <= y < ey + 7 for ex, ey in eyes) for x, v in enumerate(row)]
            for y, row in enumerate(m)]
    path = "".join(_soft(line, .4) for line in _outlines(rest))
    for x, y in eyes:
        for a, b, r in ((0, 7, 1), (1, 6, .6), (2, 5, .5)):
            path += _soft([(x + a, y + a), (x + b, y + a), (x + b, y + b), (x + a, y + b)], r)
    size = n + 2 * edge
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-edge} {-edge} {size} {size}" role="img">'
            f'<rect x="{-edge}" y="{-edge}" width="{size}" height="{size}" rx="3" fill="#fff" stroke="none"/>'
            f'<path fill="#1d1d1f" fill-rule="evenodd" stroke="none" d="{path}"/></svg>')
