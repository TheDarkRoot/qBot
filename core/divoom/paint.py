"""Draws on a picture that is held as brightness and colour planes. Letters, gauges and boxes come as masks out of the
art.bin of a device, so that they can be laid down in any colour."""

from __future__ import annotations

import json
import math
import zlib
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

SIDE = 128   # of the small screens; a canvas may be wider
KEEP_DOTS = 2500   # larger masks are used seldom: they are worked out again instead of being kept
Color = tuple[int, int, int]
Dots = list[tuple[int, int]]   # (place, how much of the colour, 0-256)


def mix(a: Color, b: Color, share: float) -> Color:
    return (round(a[0] + (b[0] - a[0]) * share), round(a[1] + (b[1] - a[1]) * share), round(a[2] + (b[2] - a[2]) * share))


def _planes(c: Color) -> tuple[int, int, int]:
    y = .299 * c[0] + .587 * c[1] + .114 * c[2]
    return round(y), round(128 + (c[2] - y) * .564), round(128 + (c[0] - y) * .713)


class Art:
    """The masks. A mask becomes a list of its dots when it is used for the first time."""

    def __init__(self, path: Path) -> None:
        raw = zlib.decompress(path.read_bytes())
        size = int.from_bytes(raw[:4], "big")
        self._head: dict[str, Any] = json.loads(raw[4:4 + size])
        self._data = raw[4 + size:]
        self._dots: dict[tuple[int, int, int, int], tuple[Dots, Dots]] = {}

    def frame(self) -> tuple[bytes, ...]:
        at, out = int(self._head["f"]), []
        for n in (SIDE * SIDE, SIDE * SIDE, *[SIDE * SIDE // 4] * 3):
            out.append(self._data[at:at + n])
            at += n
        return tuple(out)

    def letters(self, size: str) -> dict[str, Any]:
        found: dict[str, Any] = self._head["g"][size]
        return found

    def mask(self, name: str) -> tuple[int, int, int, int, int]:
        x, y, w, h, at = self._head["m"][name]
        return x, y, w, h, at

    def dots(self, w: int, h: int, at: int, odd_x: int, odd_y: int, wide: int = SIDE) -> tuple[Dots, Dots]:
        """Places relative to the upper left corner, for the brightness and for the halved colour planes."""
        key = (at, odd_x, odd_y, wide)
        found = self._dots.get(key)
        if found is None:
            full: Dots = []
            sums: dict[int, int] = {}
            for n in range(w * h):
                two = self._data[at + (n >> 1)]
                a = two & 15 if n & 1 else two >> 4
                if a:
                    yy, xx = divmod(n, w)
                    full.append((yy * wide + xx, (a * 256 + 7) // 15))
                    small = (yy + odd_y >> 1) * (wide >> 1) + (xx + odd_x >> 1)
                    sums[small] = sums.get(small, 0) + a
            found = (full, [(k, v * 256 // 60) for k, v in sums.items()])
            if w * h <= KEEP_DOTS or wide == SIDE:
                self._dots[key] = found
        return found


class Canvas:
    def __init__(self, art: Art, planes: Sequence[bytes | bytearray], wide: int = SIDE) -> None:
        self.art, self.wide = art, wide
        self.y, self.cb, self.cr = (bytearray(p) for p in planes)
        self.high = len(self.y) // wide

    @classmethod
    def plain(cls, art: Art, wide: int, high: int, color: Color) -> Canvas:
        y, cb, cr = _planes(color)
        return cls(art, (bytes([y]) * (wide * high), bytes([cb]) * (wide * high // 4), bytes([cr]) * (wide * high // 4)), wide)

    def copy(self) -> Canvas:
        return Canvas(self.art, (self.y, self.cb, self.cr), self.wide)

    def fill(self, x: int, y: int, w: int, h: int, color: Color) -> None:
        """A large box in one colour over whatever was there; all four numbers are even."""
        cy, cb, cr = _planes(color)
        for row in range(y, y + h):
            self.y[row * self.wide + x:row * self.wide + x + w] = bytes([cy]) * w
        half = self.wide >> 1
        for row in range(y >> 1, y + h >> 1):
            at = row * half + (x >> 1)
            self.cb[at:at + (w >> 1)], self.cr[at:at + (w >> 1)] = bytes([cb]) * (w >> 1), bytes([cr]) * (w >> 1)

    def planes(self) -> tuple[bytes, bytes, bytes]:
        return bytes(self.y), bytes(self.cb), bytes(self.cr)

    def _lay(self, dots: tuple[Dots, Dots], x: int, y: int, color: Color, share: int = 256) -> None:
        cy, cb, cr = _planes(color)
        plane, base = self.y, y * self.wide + x
        for at, a in dots[0]:
            old = plane[base + at]
            plane[base + at] = old + ((cy - old) * a * share >> 16)
        blue, red, base = self.cb, self.cr, (y >> 1) * (self.wide >> 1) + (x >> 1)
        for at, a in dots[1]:
            much = a * share
            old = blue[base + at]
            blue[base + at] = old + ((cb - old) * much >> 16)
            old = red[base + at]
            red[base + at] = old + ((cr - old) * much >> 16)

    def stamp(self, name: str, color: Color, dx: int = 0, dy: int = 0, share: float = 1.0) -> None:
        x, y, w, h, at = self.art.mask(name)
        x, y = x + dx, y + dy
        self._lay(self.art.dots(w, h, at, x & 1, y & 1, self.wide), x, y, color, round(share * 256))

    def arc(self, name: str, center: tuple[float, float], share: float, color: Callable[[float], Color], dx: int = 0) -> None:
        """The part of a three-quarter ring that stands for `share`; `color` is asked with the height (0 top, 1 bottom)."""
        x, y, w, h, at = self.art.mask(name)
        x += dx
        cx, cy = center[0] + dx, center[1]
        full, small = self.art.dots(w, h, at, x & 1, y & 1, self.wide)
        tones = [color(row / max(1, h - 1)) for row in range(h)]
        rows: dict[int, tuple[Dots, Dots]] = {}

        def inside(px: float, py: float) -> bool:
            turn = (math.degrees(math.atan2(py - cy, px - cx)) - 135) % 360
            return share > 0 and (turn <= 270 * share or turn > 350)
        for place, a in full:
            row, col = divmod(place, self.wide)
            if inside(x + col + .5, y + row + .5):
                rows.setdefault(row, ([], []))[0].append((place, a))
        for place, a in small:
            row, col = divmod(place, self.wide >> 1)
            if inside((x >> 1 << 1) + col * 2 + 1, (y >> 1 << 1) + row * 2 + 1):
                rows.setdefault(min(h - 1, row * 2), ([], []))[1].append((place, a))
        for row, dots in rows.items():
            self._lay(dots, x, y, tones[row])

    def shade(self, name: str, color: Callable[[float], Color], dx: int = 0, dy: int = 0) -> None:
        """A mask whose colour goes from the top (0) to the bottom (1)."""
        x, y, w, h, at = self.art.mask(name)
        x, y = x + dx, y + dy
        full, small = self.art.dots(w, h, at, x & 1, y & 1, self.wide)
        rows: dict[int, tuple[Dots, Dots]] = {}
        for place, a in full:
            rows.setdefault(place // self.wide, ([], []))[0].append((place, a))
        for place, a in small:
            rows.setdefault(min(h - 1, place // (self.wide >> 1) * 2), ([], []))[1].append((place, a))
        for row, dots in rows.items():
            self._lay(dots, x, y, color(row / max(1, h - 1)))

    def points(self, found: Iterable[tuple[int, int, float]], color: Color) -> None:
        """Single dots (x, y, share from 0 to 1) in one colour. A dot may come twice; what falls outside is left out."""
        full: dict[int, int] = {}
        for x, y, share in found:
            if share > 0 and 0 <= x < self.wide and 0 <= y < self.high:
                at = y * self.wide + x
                full[at] = max(full.get(at, 0), min(256, round(share * 256)))
        sums: dict[int, int] = {}
        for at, a in full.items():
            row, col = divmod(at, self.wide)
            small = (row >> 1) * (self.wide >> 1) + (col >> 1)
            sums[small] = sums.get(small, 0) + a
        self._lay((list(full.items()), [(k, v >> 2) for k, v in sums.items()]), 0, 0, color)

    def rect(self, x: int, y: int, w: int, h: int, color: Color, share: float = 1.0) -> None:
        full = [(r * self.wide + c, 256) for r in range(h) for c in range(w)]
        sums: dict[int, int] = {}
        for r in range(h):
            for c in range(w):
                at = (r + (y & 1) >> 1) * (self.wide >> 1) + (c + (x & 1) >> 1)
                sums[at] = sums.get(at, 0) + 64
        self._lay((full, list(sums.items())), x, y, color, round(share * 256))

    def dot(self, x: int, y: int, color: Color, share: float) -> None:
        if 0 <= x < self.wide and 0 <= y < self.high and share > 0:
            a = min(256, round(share * 256))
            self._lay(([(0, a)], [(0, a >> 2)]), x, y, color)

    # ---- writing ----

    def width(self, text: str, size: str) -> float:
        letters = self.art.letters(size)
        return sum(letters[c][0] for c in text if c in letters)

    def fit(self, text: str, size: str, room: float) -> str:
        """As much of the text as there is room for."""
        text = "".join(c for c in text if c in self.art.letters(size)).strip()
        if self.width(text, size) <= room:
            return text
        while text and self.width(text, size) > room - 4:
            text = text[:-1]
        return text.rstrip(" .,-(") + "."

    def write(self, text: str, x: float, base: int, size: str, color: Color, side: str = "l") -> None:
        """`x` is the left end, the middle ("m") or the right end ("r"); `base` is the line the letters stand on."""
        letters = self.art.letters(size)
        x -= self.width(text, size) * {"l": 0, "m": .5, "r": 1}[side]
        for c in text:
            if c not in letters:
                continue
            step, *kinds = letters[c]
            whole = math.floor(x * 2 + .5)
            dx, dy, w, h, at = kinds[whole & 1]
            px, py = (whole >> 1) + dx, base + dy
            if w and 0 <= px and px + w <= self.wide and 0 <= py and py + h <= self.high:
                self._lay(self.art.dots(w, h, at, px & 1, py & 1, self.wide), px, py, color)
            x += step
