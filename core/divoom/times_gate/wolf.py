"""The third screen: the wolf of the Göktürk flag in the middle of TDRainmeter's particle view. The picture moves, and
the clock repeats it by itself; now and then the time stands there instead of the wolf."""

from __future__ import annotations

import math
import random
from collections.abc import Callable

from core.divoom.look import Theme
from core.divoom.paint import Canvas, Color, mix

FRAMES, SPEED = 30, 100                 # the moving wolf: pictures, and how long each stays (ms)
MID = 63.5
Pixel = tuple[int, int, float, float]   # x, y, how much of it is covered, direction (degrees, 0 = right, clockwise)
WHITE: Color = (255, 255, 255)


def _ring(radius: float, width: float) -> list[Pixel]:
    out = []
    reach = math.ceil(radius + width) + 1
    for y in range(64 - reach, 64 + reach):
        for x in range(64 - reach, 64 + reach):
            cover = width / 2 + .5 - abs(math.hypot(x - MID, y - MID) - radius)
            if cover > 0:
                out.append((x, y, min(1.0, cover), math.degrees(math.atan2(y - MID, x - MID)) % 360))
    return out


def _between(angle: float, start: float, length: float, radius: float) -> float:
    """How much of a dot lies on the piece of the ring, with soft ends."""
    away = abs((angle - start - length / 2 + 180) % 360 - 180)
    return min(1.0, max(0.0, (length / 2 - away) * radius * math.pi / 180 + .5))


def _ball(x: float, y: float, size: float) -> list[tuple[int, int, float]]:
    reach = math.ceil(size) + 1
    return [(px, py, min(1.0, size + .5 - math.hypot(px - x, py - y)))
            for py in range(round(y) - reach, round(y) + reach + 1) for px in range(round(x) - reach, round(x) + reach + 1)]


class Wolf:
    OUT, DASH, IN, EDGE = 42.0, 37.5, 33.0, 46.5

    def __init__(self) -> None:
        self._rings = {name: _ring(r, w) for name, r, w in (("glow", self.OUT, 6), ("out", self.OUT, 2), ("dash", self.DASH, 1.7),
                                                            ("in", self.IN, 1.2), ("edge", self.EDGE, .9), ("tick", self.EDGE, 4))}
        luck = random.Random(7)   # noqa: S311 - the same pleasant pattern every time, nothing secret
        # the ways of the particles: direction, where the first one is, size, light, and how many rounds a flight takes.
        # As many particles as rounds follow each other on a way, so that the last picture goes over into the first.
        self._ways = [(luck.uniform(0, 360), luck.random(), luck.uniform(.45, 1.35), luck.uniform(.45, 1), luck.choice((1, 2, 2, 3))) for _ in range(34)]

    def _draw(self, c: Canvas, ring: str, color: Color, share: Callable[[float], float]) -> None:
        c.points(((x, y, cover * share(angle)) for x, y, cover, angle in self._rings[ring]), color)

    def still(self, c: Canvas, t: Theme) -> None:
        """What never moves: the soft light behind it all and the scale at the edge."""
        dots = [(x, y, .2 - .13 * math.hypot(x - MID, y - MID) / self.EDGE) for y in range(128) for x in range(128) if math.hypot(x - MID, y - MID) < self.EDGE]
        c.points(dots, t[0])
        self._draw(c, "edge", t[0], lambda a: .55)
        self._draw(c, "tick", t[1], lambda a: _between(a % 30, 14, 2, self.EDGE) * .9)

    def _rotors(self, c: Canvas, t: Theme, turn: float, *, inner: bool = True) -> None:
        """The rings go round without an end: the three arcs of a ring look alike, so after a third of a turn the first
        picture follows again. The outer ring turns to the right, the inner one to the left, the broken one slower."""
        third, sixth = turn * 120, turn * 60
        for i in range(3):
            start = i * 120 + 155 + third
            self._draw(c, "glow", t[0], lambda a, s=start: _between(a, s, 92, self.OUT) * .28)   # type: ignore[misc]
            self._draw(c, "out", mix(t[0], t[1], .35), lambda a, s=start: _between(a, s, 92, self.OUT))   # type: ignore[misc]
        for i in range(3 if inner else 0):
            start = i * 120 + 118 - third
            self._draw(c, "in", t[1], lambda a, s=start: _between(a, s, 58, self.IN) * .75)   # type: ignore[misc]
        self._draw(c, "dash", mix(t[0], t[2], .55), lambda a: _between((a - sixth) % 12, 2, 7, self.DASH) * (.95 if (a - sixth) % 60 < 36 else .5))
        for i in range(3):
            a = math.radians(i * 120 + 155 + third + 92)
            x, y = MID + self.OUT * math.cos(a), MID + self.OUT * math.sin(a)
            c.points([(px, py, s * .45) for px, py, s in _ball(x, y, 3.2)], t[1])
            c.points(_ball(x, y, 1.7), mix(t[2], WHITE, .6))
            if not inner:
                continue
            a = math.radians(i * 120 + 118 - third)
            c.points(_ball(MID + self.IN * math.cos(a), MID + self.IN * math.sin(a), 1.3), t[3])

    def _particles(self, c: Canvas, t: Theme, turn: float) -> None:
        near: list[tuple[int, int, float]] = []
        far: list[tuple[int, int, float]] = []
        for angle, luck, much, shine, life in self._ways:
            a = math.radians(angle)
            cos, sin = math.cos(a), math.sin(a)
            for n in range(life):
                way = ((turn + n) / life + luck) % 1
                radius = self.EDGE + 2 + way * 34
                long, thick = 2.9 * (1 - way) ** 1.6 * much + .35, (.95 - .5 * way) * (.7 + .3 * much)
                light = min(1.0, way * 9, (1 - way) * 4) * (1 - .3 * way) * shine
                x, y = MID + radius * cos, MID + radius * sin
                reach = math.ceil(long) + 1
                for py in range(round(y) - reach, round(y) + reach + 1):
                    for px in range(round(x) - reach, round(x) + reach + 1):
                        along, across = (px - x) * cos + (py - y) * sin, (py - y) * cos - (px - x) * sin
                        cover = min(1.0, long + .5 - abs(along)) * min(1.0, thick + .5 - abs(across))
                        if abs(along) < long + .5 and abs(across) < thick + .5 and cover > 0:
                            (near if way < .45 else far).append((px, py, cover * light))
        c.points(near, mix(t[1], t[2], .3))
        c.points(far, mix(t[2], WHITE, .5))

    def wolf(self, c: Canvas, t: Theme, i: int) -> None:
        turn = i / FRAMES
        self._rotors(c, t, turn)
        self._particles(c, t, turn)
        self._head(c, t, turn, "")

    @staticmethod
    def _head(c: Canvas, t: Theme, turn: float, size: str) -> None:
        c.stamp("wolfglow" + size, t[0], share=.75 + .25 * math.sin(turn * math.tau))
        c.shade("wolf" + size, lambda h: mix(t[2], t[1], h * 2) if h < .5 else mix(t[1], t[0], (h - .5) * 1.1))
        shine = max(0.0, math.cos((turn - .5) * math.tau)) ** 3   # the eye lights up once in a round
        c.stamp("eye" + size, mix((2, 12, 6), mix(t[3], WHITE, .4), shine))

    def around(self, c: Canvas, t: Theme) -> None:
        """What stands around the time: the same rings and particles, at rest."""
        self._rotors(c, t, 0)
        self._particles(c, t, 0)

    def clock(self, c: Canvas, t: Theme, text: str, seconds: str) -> None:
        c.write(text, 64, 67 if seconds else 74, "digits", mix(t[1], t[2], .3), "m")
        c.write(seconds, 64, 86, "small", mix(t[1], t[2], .5), "m")

    def rings(self, c: Canvas, t: Theme, i: int) -> None:
        """The same in motion, with a free place in the middle: there the clock itself writes the time."""
        self._rotors(c, t, i / FRAMES)
        self._particles(c, t, i / FRAMES)

    def pair(self, c: Canvas, t: Theme, i: int) -> None:
        """A smaller wolf with a free place for the time under it."""
        turn = i / FRAMES
        self._rotors(c, t, turn, inner=False)
        self._particles(c, t, turn)
        self._head(c, t, turn, "2")

    def under(self, c: Canvas, t: Theme, text: str) -> None:
        if len(text) > 5:   # with seconds it reaches over the broken ring, which would run into the digits
            c.rect(30, 73, 68, 15, mix((3, 10, 18), t[0], .1), .9)
        c.write(text, 64, 90 if len(text) < 6 else 87, "small", mix(t[1], t[2], .5), "m")
