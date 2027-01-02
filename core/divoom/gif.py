"""Moving pictures as GIF files. The Times Gate fetches such a file itself and repeats it on its own, without the loading
sign that it shows while the parts of a picture are sent to it one by one."""

from __future__ import annotations

SIDE = 128
COLORS = 255   # the first of the 256 places stays unused: the clock takes it for "see-through"
RARE, FAR = 70, 30   # so many places are kept for colours that are seldom but unlike all others
RARE, FAR = 70, 30   # so many places are kept for colours that are seldom but unlike all others


def _rgb(y: float, cb: float, cr: float) -> tuple[int, ...]:
    blue, red = cb - 128, cr - 128
    return tuple(max(0, min(255, round(v))) for v in (y + 1.402 * red, y - .344136 * blue - .714136 * red, y + 1.772 * blue))


def _plain(key: int) -> tuple[int, ...]:
    """The colour that a key of a Film stands for."""
    return _rgb((key >> 12) * 4 + 1.5, (key >> 6 & 63) * 4 + 1.5, (key & 63) * 4 + 1.5)


def squeeze(places: bytes) -> bytes:
    """The LZW data of one picture with places of 8 bits, cut into blocks."""
    known: dict[int, int] = {}
    out, held, bits, width, top = bytearray(), 256, 9, 9, 258   # it begins with the "clear" code
    get, before = known.get, places[0]
    for place in places[1:]:
        key = before << 8 | place
        code = get(key)
        if code is not None:
            before = code
            continue
        held |= before << bits
        bits += width
        while bits >= 8:
            out.append(held & 255)
            held >>= 8
            bits -= 8
        if top < 4096:
            known[key] = top
            if top == 1 << width and width < 12:
                width += 1
            top += 1
        else:
            held |= 256 << bits
            bits += width
            known.clear()
            width, top = 9, 258
        before = place
    for code in (before, 257):
        held |= code << bits
        bits += width
        if top == 1 << width and width < 12:
            width += 1
        top += 1
    while bits > 0:
        out.append(held & 255)
        held >>= 8
        bits -= 8
    return b"\x08" + b"".join(bytes([len(out[i:i + 255])]) + out[i:i + 255] for i in range(0, len(out), 255)) + b"\0"


class Film:
    """Takes the pictures one after the other, as brightness and halved colour planes, and keeps them only squeezed. The
    colours are chosen from the first picture: the others show the same things in other places."""

    def __init__(self, speed: int) -> None:
        self._speed = speed   # milliseconds for each picture
        self._places: dict[int, int] = {}   # a colour, coarsened, and its place in the table
        self._table: list[tuple[int, ...]] = [(0, 0, 0)]
        self._near: list[list[int]] = []    # the places by brightness, for colours that have none of their own
        self._parts: list[bytes] = []

    def __len__(self) -> int:
        return len(self._parts)

    def add(self, y: bytes, cb: bytes, cr: bytes) -> None:
        half = SIDE >> 1
        tones = [(b >> 2) << 6 | r >> 2 for b, r in zip(cb, cr, strict=True)]
        wide: list[int] = []
        for row in range(half):
            line = [v for v in tones[row * half:(row + 1) * half] for _ in (0, 1)]
            wide += line + line
        keys = [v >> 2 << 12 | tone for v, tone in zip(y, wide, strict=True)]
        if not self._parts:
            self._choose(keys)
        places = self._places
        for key in set(keys).difference(places):
            places[key] = self._closest(key)
        self._parts.append(squeeze(bytes([places[key] for key in keys])))

    def _choose(self, keys: list[int]) -> None:
        often: dict[int, int] = {}
        for key in keys:
            often[key] = often.get(key, 0) + 1
        ranked = sorted(often, key=lambda k: -often[k])
        chosen = ranked[:COLORS - RARE]
        taken = [_plain(key) for key in chosen]
        for key in ranked[COLORS - RARE:]:   # small bright things are rare, but they must not turn grey
            r, g, b = _plain(key)
            if len(chosen) < COLORS and min(abs(c[0] - r) + abs(c[1] - g) + abs(c[2] - b) for c in taken) > FAR:
                chosen.append(key)
                taken.append((r, g, b))
        for key, color in zip(chosen, taken, strict=True):
            self._places[key] = len(self._table)
            self._table.append(color)
        light = [(c[0] * 3 + c[1] * 6 + c[2]) // 10 for c in self._table]
        for level in range(64):   # a colour is compared only with those that are about as bright
            self._near.append(sorted(range(1, len(self._table)), key=lambda n: abs(light[n] - level * 4 - 2))[:24])

    def _closest(self, key: int) -> int:
        r, g, b = _plain(key)
        t = self._table
        return min(self._near[key >> 12], key=lambda n: 2 * (t[n][0] - r) ** 2 + 4 * (t[n][1] - g) ** 2 + (t[n][2] - b) ** 2)

    def made(self) -> bytes:
        side = SIDE.to_bytes(2, "little")
        out = [b"GIF89a", side, side, b"\xf7\0\0", bytes(v for c in self._table for v in c).ljust(768, b"\0"), b"\x21\xff\x0bNETSCAPE2.0\x03\x01\0\0\0"]
        for part in self._parts:
            out += [b"\x21\xf9\x04\0", max(2, self._speed // 10).to_bytes(2, "little"), b"\0\0\x2c\0\0\0\0", side, side, b"\0", part]
        return b"".join([*out, b"\x3b"])
