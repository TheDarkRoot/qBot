"""The screens with the wolf and the time while they move. The clock fetches one moving picture, repeats it by itself and
writes the time over it, so that nothing has to be sent until something else is to stand there. The time is ours: qBot
puts the clock right, and a clock that does not keep it asks qBot for it every second."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.divoom.link import DivoomError
from core.divoom.look import colors_of
from core.divoom.paint import mix
from core.divoom.shelf import Shelf

if TYPE_CHECKING:
    from core.divoom.times_gate.device import Clock
    from core.divoom.times_gate.screens import Painter

LOG = logging.getLogger("qbot.divoom")
FETCH_SEC = 20.0    # so long the clock may take to fetch a picture
PAUSE_SEC = .1      # between two pictures that are drawn, for everything else that runs on the device
CHECK_SEC = 30.0    # how often the time of the clock is compared with ours
OFTEN = 4, 600.0    # a clock that has to be put right more than so many times in so many seconds does not keep our time
PAGE_SEC = 5.0      # how often the picture on the page is drawn again while somebody looks at it
STYLES = 5
Font = tuple[int, int, int]   # the number of a writing that the clock has for digits, the width of a letter and its height
# the time alone: hours and minutes, and the seconds under them; without the latter all stands in one line
DIGITS: tuple[tuple[Font, Font | None], ...] = (((232, 11, 20), (28, 6, 14)), ((602, 13, 30), (22, 7, 11)), ((416, 14, 26), (28, 6, 14)), ((90, 8, 11), (22, 7, 11)),
                                                ((28, 6, 14), None))
UNDER: tuple[Font, ...] = ((28, 6, 14), (20, 6, 14), (22, 7, 11), (46, 5, 13), (90, 8, 11))   # under the wolf
WOLF_LINE = 82      # the middle of the time under the wolf
SHAPES = {"hm": (5, 5, "%H:%M"), "s": (1, 2, "%S"), "hms": (6, 8, "%H:%M:%S")}   # the clock's number for it, its letters, and how we write it


def writing(face: str, style: int, seconds: bool) -> list[tuple[str, Font, int]]:
    """What stands on the picture: a key of SHAPES, its writing and its upper edge."""
    style = style if 0 <= style < STYLES else 0
    if face == "pair":
        return [("hms" if seconds else "hm", UNDER[style], WOLF_LINE - UNDER[style][2] // 2)]
    large, small = DIGITS[style]
    if not seconds or small is None:
        return [("hms" if seconds else "hm", large, 64 - large[2] // 2)]
    top = 64 - (large[2] + 4 + small[2]) // 2
    return [("hm", large, top), ("s", small, top + large[2] + 4)]


@dataclass
class Place:
    """One such screen. Kinds: wolf_only, time, pair (both at once) and wolf (both take turns)."""

    kind: str
    face: str = ""          # what stands there: wolf, time or pair
    color: str = ""
    how: tuple[int, bool, bool] = (0, True, False)   # the shape of the digits, whether with seconds, and whether it asks us for them
    still: str = ""         # the colour of the picture at rest that was sent until the moving one is ready
    asked: str = ""         # the address from which the clock is fetching now
    late: float = 0.0       # when it should have done so (this and `until` by the monotonic clock)
    turn: str = "wolf"      # of the two that take turns
    until: float = 0.0

    def wants(self) -> str:
        return {"wolf_only": "wolf", "wolf": self.turn}.get(self.kind, self.kind)

    def faces(self) -> tuple[str, ...]:
        return ("wolf", "time") if self.kind == "wolf" else (self.wants(),)


class Live:
    def __init__(self, clock: Clock, painter: Painter, shelf: Shelf, kinds: dict[int, str]) -> None:
        self._clock, self._painter, self._shelf = clock, painter, shelf
        self.places = {i: Place(kind) for i, kind in kinds.items()}
        self.fetched = 0.0   # when the clock has last taken a picture
        self.broken = False  # the clock does not fetch anything: it has to go on with pictures at rest
        self._ahead = 0      # so many seconds the time is to be ahead of ours
        self._new = True     # it has to be set in any case: its answer knows only whole seconds
        self._asks = False   # the clock does not keep our time: it asks us for it every second
        self._urls: dict[str, str] = {}
        self._right: list[float] = []   # when its time was put right
        self._check = self._drawn = 0.0

    def busy(self) -> bool:
        """Whether there is something to draw or to wait for."""
        return any(not p.face or p.asked for p in self.places.values())

    def next_turn(self) -> list[float]:
        """In how many seconds a screen changes."""
        return [p.until - time.monotonic() for p in self.places.values() if p.kind == "wolf" and p.face]

    def still(self, i: int, color: str, lang: str, *, seconds: bool = False) -> bytes:
        """What the screen shows, as a picture at rest."""
        face, now = self.places[i].wants(), time.localtime(time.time() + self._ahead)
        data: dict[str, Any] = {} if face == "wolf" else {"clock": time.strftime("%H:%M", now), "pair": face == "pair", "sec": time.strftime("%S", now) if seconds else ""}
        return self._painter.picture("wolf", data, color, lang)

    def page(self, i: int, color: str, lang: str, cfg: dict[str, Any]) -> bytes | None:
        """The same for the page, now and then."""
        if not self.places[i].face or time.monotonic() - self._drawn < PAGE_SEC:
            return None
        if i == max(self.places):
            self._drawn = time.monotonic()
        return self.still(i, color, lang, seconds=bool(cfg["seconds"]))

    # ---- the time ----

    def tune(self, ahead: int) -> None:
        """The clock counts the seconds by itself, but by our time: it is compared with it and put right now and then."""
        if ahead != self._ahead:
            self._ahead, self._check, self._right, self._new = ahead, 0.0, [], True
        now = time.monotonic()
        if self._asks or now < self._check or not any(p.face in ("time", "pair") for p in self.places.values()):
            return
        self._check = now + CHECK_SEC
        off = self._off()
        if off is not None and abs(off) <= 1 and not self._new:
            return
        self._new = False
        if off is None or abs(off) > 1800 or not self._clock.set_time(ahead):
            self._asks = True
        else:
            again = self._off()
            self._right = [t for t in self._right if now - t < OFTEN[1]] + [now]
            self._asks = again is None or abs(again) > 1.5 or len(self._right) > OFTEN[0]
        LOG.info("Times Gate: its time was off by %s seconds%s", "?" if off is None else round(off, 1), ", it asks for it now" if self._asks else "")

    def _off(self) -> float | None:
        before = time.time()
        its = self._clock.time()
        return None if its is None else its + .5 - ((before + time.time()) / 2 + self._ahead)

    def _items(self, face: str, how: tuple[int, bool, bool], color: str) -> list[dict[str, Any]]:
        """The writing in the words of the clock."""
        theme, out = colors_of(color), []
        for key, (font, wide, high), top in writing(face, *how[:2]):
            kind, letters, shape = SHAPES[key]
            room = min(104, wide * letters + 8) // 2 * 2
            item: dict[str, Any] = {"TextId": kind, "type": kind, "x": 64 - room // 2, "y": top, "dir": 0, "font": font, "TextWidth": room, "Textheight": high + 2, "speed": 100,
                                    "align": 3, "TextString": "", "color": "#{:02x}{:02x}{:02x}".format(*mix(theme[1], theme[2], .3))}
            if how[2]:
                if key not in self._urls:
                    self._urls[key] = self._shelf.tell(key, lambda shape=shape: time.strftime(shape, time.localtime(time.time() + self._ahead)))   # type: ignore[misc]
                item.update(type=23, TextString=self._urls[key], update_time=1)
            out.append(item)
        return out

    # ---- the pictures ----

    def step(self, i: int, color: str, lang: str, cfg: dict[str, Any]) -> bytes | None:
        """One small piece of the work for a screen. Gives the picture at rest when something new stands there."""
        p, how = self.places[i], (int(cfg["digits"]), bool(cfg["seconds"]), self._asks)
        try:
            if p.asked:
                return self._waited(i, p, color, lang, cfg)
            if p.kind == "wolf" and p.face and time.monotonic() >= p.until:
                p.turn = "time" if p.face == "wolf" else "wolf"
            if (p.face, p.color) == (p.wants(), color):
                if p.face != "wolf" and p.how != how:
                    self._rewrite(i, p, how, color, lang)
                    return None
                for face in p.faces():   # the other one is made ready before its turn comes
                    if not self._painter.film(face, color, lang):
                        return None
                return None
            if p.color != color and p.still != color:   # drawing takes a few seconds: the new colour is there at once
                if p.face != "wolf":   # also when it is not known what an earlier run has left there
                    self._clock.wipe(i)
                picture = self.still(i, color, lang)
                self._clock.show(i, picture)
                p.still, p.face = color, ""
                return picture
            film = self._painter.film(p.wants(), color, lang)
            if film:
                self._ask(i, p, film, how, color)
            return None
        except DivoomError as exc:
            if str(exc) != "refused":
                raise
            self._give_up("it refuses the command")
            return None

    def _rewrite(self, i: int, p: Place, how: tuple[int, bool, bool], color: str, lang: str) -> None:
        """Other digits over the same picture. Only when a line goes away the picture has to come again."""
        items = self._items(p.face, how, color)
        if {x["TextId"] for x in items} == {x["TextId"] for x in self._items(p.face, p.how, color)}:
            self._clock.tell_time(i, items)
            p.how = how
        else:
            film = self._painter.film(p.face, color, lang)
            if film:
                self._ask(i, p, film, how, color)

    def _ask(self, i: int, p: Place, film: bytes, how: tuple[int, bool, bool], color: str) -> None:
        """Have the clock fetch the picture. What is written there goes away first, or it gets stuck on "Loading"."""
        face = p.wants()
        address = self._shelf.put(i, film)
        if face == "wolf":
            if p.face in ("time", "pair"):
                self._clock.wipe(i)
            self._clock.play(i, address)
        else:
            self._clock.tell_time(i, self._items(face, how, color), address)
        p.asked, p.late, p.color, p.how = address, time.monotonic() + FETCH_SEC, color, how

    def _waited(self, i: int, p: Place, color: str, lang: str, cfg: dict[str, Any]) -> bytes | None:
        if self._shelf.taken(p.asked):
            p.asked, p.face, p.still = "", p.wants(), ""
            p.until = time.monotonic() + int(cfg["wolf_sec" if p.face == "wolf" else "time_sec"])
            self.fetched = time.monotonic()
            self._clock.settle()
            return self.still(i, color, lang)
        if time.monotonic() > p.late:
            self._give_up("it did not fetch the picture")
        return None

    def _give_up(self, why: str) -> None:
        self.broken = True
        LOG.warning("Times Gate: no moving pictures, %s", why)

    def leave(self) -> None:
        """Take all writing away, before something else comes to these screens."""
        for i, p in self.places.items():
            if p.face in ("time", "pair") or p.asked:
                self._clock.wipe(i)
