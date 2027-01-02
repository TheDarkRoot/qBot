"""A small baseline JPEG encoder (4:2:0). Blocks that were seen before are not worked out again,
which is what makes it usable on a router: from one picture to the next only a few of them change."""

from __future__ import annotations

from typing import Any

_ZIGZAG = (0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
           35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63)
_LUMA = (16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
         18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99)
_CHROMA = (17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99, 24, 26, 56, 99, 99, 99, 99, 99, 47, 66, 99, 99, 99, 99, 99, 99) + (99,) * 32
_SCALE = (1.0, 1.387039845, 1.306562965, 1.175875602, 1.0, 0.785694958, 0.541196100, 0.275899379)

# The Huffman tables of the standard (Annex K): how many codes of each length, and what they mean.
_DC = ((bytes((0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0)), bytes(range(12))),
       (bytes((0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0)), bytes(range(12))))
_AC = ((bytes((0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 125)), bytes.fromhex(
    "01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445464748494a"
    "535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7"
    "c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9fa")),
       (bytes((0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 119)), bytes.fromhex(
    "000102031104052131061241510761711322328108144291a1b1c109233352f0156272d10a162434e125f11718191a262728292a35363738393a434445464748494a"
    "535455565758595a636465666768696a737475767778797a82838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6"
    "c7c8c9cad2d3d4d5d6d7d8d9dae2e3e4e5e6e7e8e9eaf2f3f4f5f6f7f8f9fa")))


def _codes(table: tuple[bytes, bytes]) -> dict[int, str]:
    out: dict[int, str] = {}
    code = at = 0
    for length, count in enumerate(table[0], 1):
        for _ in range(count):
            out[table[1][at]] = format(code, f"0{length}b")
            code, at = code + 1, at + 1
        code <<= 1
    return out


def _number(value: int) -> tuple[int, str]:
    """How many bits a value needs, and these bits."""
    if not value:
        return 0, ""
    size = abs(value).bit_length()
    return size, format(value if value > 0 else value + (1 << size) - 1, f"0{size}b")


def _transform(row: Any) -> tuple[float, ...]:
    """The cosine transform of eight values (Arai, Agui and Nakajima), still to be scaled."""
    a, b, c, d, e, f, g, h = row
    s0, s7, s1, s6, s2, s5, s3, s4 = a + h, a - h, b + g, b - g, c + f, c - f, d + e, d - e
    p, q, r, s = s0 + s3, s0 - s3, s1 + s2, s1 - s2
    z = (s + q) * 0.707106781
    u, v, w = s4 + s5, (s5 + s6) * 0.707106781, s6 + s7
    k = (u - w) * 0.382683433
    m, n, x, y = 0.541196100 * u + k, 1.306562965 * w + k, s7 + v, s7 - v
    return p + r, x + n, q + z, y - m, p - r, y + m, q - z, x - n


class Encoder:
    def __init__(self, quality: int, wide: int = 128, high: int = 128, keep: int = 6000) -> None:
        """`wide` and `high` are multiples of 16; `keep` is how many blocks are remembered (6000 are about 1 MB)."""
        self._wide, self._high, self._keep = wide, high, keep
        factor = 5000 // quality if quality < 50 else 200 - 2 * quality
        tables = [[max(1, min(255, (v * factor + 50) // 100)) for v in t] for t in (_LUMA, _CHROMA)]
        self._div = [[1 / (t[i] * _SCALE[i >> 3] * _SCALE[i & 7] * 8) for i in range(64)] for t in tables]
        self._dc, self._ac = [_codes(t) for t in _DC], [_codes(t) for t in _AC]
        self._seen: tuple[dict[bytes, tuple[int, str]], ...] = ({}, {})
        head = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        for n, t in enumerate(tables):
            head += b"\xff\xdb\x00\x43" + bytes([n]) + bytes(t[i] for i in _ZIGZAG)
        head += b"\xff\xc0\x00\x11\x08" + high.to_bytes(2, "big") + wide.to_bytes(2, "big") + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
        for kind, pair in ((0, _DC), (16, _AC)):
            for n, (counts, values) in enumerate(pair):
                head += b"\xff\xc4" + (19 + len(values)).to_bytes(2, "big") + bytes([kind + n]) + counts + values
        self._head = head + b"\xff\xda\x00\x0c\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00"

    def _block(self, pixels: bytes, kind: int) -> tuple[int, str]:
        div, codes = self._div[kind], self._ac[kind]
        if pixels.count(pixels[:1]) == 64:
            return round((pixels[0] - 128) * 64 * div[0]), codes[0]
        rows = [_transform(pixels[i:i + 8]) for i in range(0, 64, 8)]
        cols = [_transform(col) for col in zip(*rows, strict=True)]
        flat = [cols[x][y] for y in range(8) for x in range(8)]
        flat[0] -= 8192
        bits, zeros = [], 0
        for at in _ZIGZAG[1:]:
            value = round(flat[at] * div[at])
            if not value:
                zeros += 1
                continue
            while zeros > 15:
                bits.append(codes[0xF0])
                zeros -= 16
            size, text = _number(value)
            bits.append(codes[zeros << 4 | size] + text)
            zeros = 0
        if zeros:
            bits.append(codes[0])
        return round(flat[0] * div[0]), "".join(bits)

    def encode(self, y: bytes, cb: bytes, cr: bytes) -> bytes:
        """The picture from its brightness and its two colour planes, which have half the width and height."""
        last, out, wide, half = [0, 0, 0], [], self._wide, self._wide // 2

        def put(plane: bytes, comp: int, start: int, stride: int) -> None:
            kind = 1 if comp else 0
            seen = self._seen[kind]
            key = b"".join([plane[i:i + 8] for i in range(start, start + 8 * stride, stride)])
            found = seen.get(key)
            if found is None:
                if len(seen) >= self._keep:
                    seen.clear()
                found = seen[key] = self._block(key, kind)
            size, text = _number(found[0] - last[comp])
            last[comp] = found[0]
            out.append(self._dc[kind][size] + text + found[1])
        for my in range(0, self._high, 16):
            for mx in range(0, wide, 16):
                top = my * wide + mx
                for start in (top, top + 8, top + 8 * wide, top + 8 * wide + 8):
                    put(y, 0, start, wide)
                small = my // 2 * half + mx // 2
                put(cb, 1, small, half)
                put(cr, 2, small, half)
        bits = "".join(out)
        bits += "1" * (-len(bits) % 8)
        return self._head + int(bits, 2).to_bytes(len(bits) // 8, "big").replace(b"\xff", b"\xff\x00") + b"\xff\xd9"


def padded(data: bytes, least: int) -> bytes:
    """Filled up with a comment: the clock shows a loading sign for a moment when pictures are very small."""
    short = least - len(data)
    return data if short < 4 else data[:2] + b"\xff\xfe" + (short - 2).to_bytes(2, "big") + b" " * (short - 4) + data[2:]
