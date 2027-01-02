"""A small QR code maker (byte mode, level M, versions 1 to 10): for the address and the one-time code shown in
the console, and for the authenticator app."""

from __future__ import annotations

# Level M: (error words per block, blocks of the first kind, data words in each, blocks of the second kind, data words in each)
_BLOCKS = [(10, 1, 16, 0, 0), (16, 1, 28, 0, 0), (26, 1, 44, 0, 0), (18, 2, 32, 0, 0), (24, 2, 43, 0, 0), (16, 4, 27, 0, 0),
           (18, 4, 31, 0, 0), (22, 2, 38, 2, 39), (22, 3, 36, 2, 37), (26, 4, 43, 1, 44)]
_ALIGN = [(), (6, 18), (6, 22), (6, 26), (6, 30), (6, 34), (6, 22, 38), (6, 24, 42), (6, 26, 46), (6, 28, 50)]
_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i], _LOG[_x] = _x, _i
    _x = _x << 1 ^ (0x11D if _x & 128 else 0)
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]

Grid = list[list[bool]]


def _check_words(data: list[int], count: int) -> list[int]:
    gen = [1]
    for i in range(count):
        gen = [(gen[j] if j < len(gen) else 0) ^ (_EXP[_LOG[gen[j - 1]] + i] if j and gen[j - 1] else 0) for j in range(len(gen) + 1)]
    rest = data + [0] * count
    for i in range(len(data)):
        if rest[i]:
            for j in range(1, count + 1):
                if gen[j]:
                    rest[i + j] ^= _EXP[_LOG[gen[j]] + _LOG[rest[i]]]
    return rest[len(data):]


def _words(data: bytes) -> tuple[int, list[int]]:
    """The version that holds the data and its words in the order they are drawn."""
    for version, (_ec, n1, k1, n2, k2) in enumerate(_BLOCKS, 1):
        room, wide = n1 * k1 + n2 * k2, 16 if version > 9 else 8
        if 4 + wide + 8 * len(data) <= room * 8:
            break
    else:
        raise ValueError("too long for a QR code")
    bits = f"0100{len(data):0{wide}b}" + "".join(f"{b:08b}" for b in data)
    bits += "0" * min(4, room * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(room - len(words))]
    ec = _BLOCKS[version - 1][0]
    blocks, at = [], 0
    for size in [k1] * n1 + [k2] * n2:
        blocks.append(words[at:at + size])
        at += size
    checks = [_check_words(b, ec) for b in blocks]
    return version, [b[i] for i in range(max(k1, k2)) for b in blocks if i < len(b)] + [c[i] for i in range(ec) for c in checks]


def _bch(value: int, poly: int, length: int) -> int:
    rest = value << length
    while rest.bit_length() > length:
        rest ^= poly << rest.bit_length() - length - 1
    return value << length | rest


_MASKS = (lambda r, c: (r + c) % 2, lambda r, c: r % 2, lambda r, c: c % 3, lambda r, c: (r + c) % 3, lambda r, c: (r // 2 + c // 3) % 2,
          lambda r, c: r * c % 2 + r * c % 3, lambda r, c: (r * c % 2 + r * c % 3) % 2, lambda r, c: ((r + c) % 2 + r * c % 3) % 2)


def _penalty(g: Grid) -> int:
    size, score = len(g), 0
    for lines in (g, [list(col) for col in zip(*g, strict=True)]):
        for line in lines:
            run = 1
            for i in range(1, size + 1):
                if i < size and line[i] == line[i - 1]:
                    run += 1
                else:
                    score += run - 2 if run > 4 else 0
                    run = 1
            text = "".join("1" if v else "0" for v in line)
            score += 40 * sum(text.startswith(p, i) for i in range(size - 10) for p in ("10111010000", "00001011101"))
    score += 3 * sum(g[r][c] == g[r + 1][c] == g[r][c + 1] == g[r + 1][c + 1] for r in range(size - 1) for c in range(size - 1))
    return score + int(abs(sum(map(sum, g)) * 20 - size * size * 10) // (size * size)) * 10


def make(text: str) -> Grid:   # noqa: C901 - one drawing, step by step
    """The code as rows of dark (True) and light fields, without the light border."""
    version, words = _words(text.encode("utf-8"))
    size = 17 + 4 * version
    g: Grid = [[False] * size for _ in range(size)]
    fixed: Grid = [[False] * size for _ in range(size)]

    def put(r: int, c: int, dark: bool) -> None:
        g[r][c], fixed[r][c] = dark, True
    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                if 0 <= top + r < size and 0 <= left + c < size:
                    put(top + r, left + c, 0 <= r < 7 and 0 <= c < 7 and max(abs(r - 3), abs(c - 3)) != 2)
    spots = _ALIGN[version - 1]
    for y in spots:
        for x in spots:
            if (y, x) not in ((6, 6), (6, size - 7), (size - 7, 6)):
                for r in range(-2, 3):
                    for c in range(-2, 3):
                        put(y + r, x + c, max(abs(r), abs(c)) != 1)
    for i in range(9):   # room for the format
        for r, c in ((8, i), (i, 8), (8, size - 1 - min(i, 7)), (size - 1 - min(i, 7), 8)):
            if not fixed[r][c]:
                put(r, c, False)
    put(size - 8, 8, True)
    if version > 6:
        info = _bch(version, 0x1F25, 12)
        for i in range(18):
            dark = bool(info >> i & 1)
            put(i // 3, size - 11 + i % 3, dark)
            put(size - 11 + i % 3, i // 3, dark)
    bits = iter("".join(f"{w:08b}" for w in words))
    up, col = True, size - 1
    while col > 0:
        col -= col == 6
        for r in range(size - 1, -1, -1) if up else range(size):
            for c in (col, col - 1):
                if not fixed[r][c]:
                    g[r][c] = next(bits, "0") == "1"
        up, col = not up, col - 2
    best: tuple[int, Grid] = (1 << 30, g)
    for number, mask in enumerate(_MASKS):
        out = [[v if fixed[r][c] else v != (mask(r, c) == 0) for c, v in enumerate(row)] for r, row in enumerate(g)]
        info = _bch(number, 0x537, 10) ^ 0x5412   # level M is 00
        for i in range(15):
            dark = bool(info >> i & 1)
            r1 = i if i < 6 else i + 1 if i < 8 else size - 15 + i
            out[r1][8] = dark
            c2 = size - 1 - i if i < 8 else 15 - i if i < 9 else 14 - i
            out[8][c2] = dark
        score = _penalty(out)
        if score < best[0]:
            best = (score, out)
    return best[1]


def for_console(text: str) -> str:
    """Two rows of fields in one line of half blocks, with a light border, for a dark or a light console."""
    g = make(text)
    size = len(g)

    def dark(r: int, c: int) -> bool:
        return 0 <= r < size and 0 <= c < size and g[r][c]
    lines = []
    for r in range(-2, size + 2, 2):
        cells = ((dark(r, c), dark(r + 1, c)) for c in range(-2, size + 2))
        lines.append("\x1b[30;107m" + "".join({(True, True): "█", (True, False): "▀", (False, True): "▄", (False, False): " "}[x] for x in cells) + "\x1b[0m")
    return "\n".join(lines)


def path(text: str) -> tuple[int, str]:
    """(fields per side, SVG path of the dark ones)."""
    g = make(text)
    return len(g), "".join(f"M{c} {r}h1v1h-1z" for r, row in enumerate(g) for c, v in enumerate(row) if v)
