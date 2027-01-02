"""The loop that keeps the five screens up to date. It draws a screen again only when its figures have changed and sends a
picture only when it looks different. Whatever shows the time is drawn beforehand and sent so early that it stands on the
screen when the minute begins."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from core.divoom.link import DivoomError
from core.divoom.look import colors_of, light_of
from core.divoom.loop import Loop
from core.divoom.shelf import Shelf
from core.divoom.times_gate.device import SCREENS, Clock
from core.divoom.times_gate.live import PAUSE_SEC, Live
from core.divoom.times_gate.screens import KINDS, MOVING, Painter

LOG = logging.getLogger("qbot.divoom")
EVERY = {"speed": 4.0, "torrent": 6.0, "disk": 60.0, "system": 10.0, "event": 3.0, "clock": 3.0,
         "queue": 6.0, "recent": 15.0, "traffic": 30.0, "net": 15.0, "pcs": 15.0, "shows": 300.0, "date": 20.0}
GAP_SEC = 0.5        # between two pictures, besides the time that the clock takes for one; faster, and it shows "Loading"
CHECK_SEC = 30.0     # how often it is asked whether it was restarted
SHOW_SEC = 0.3       # from the last part to the picture on the screen
ALERT_SEC = 5.0      # how often it is asked whether the lamps have something to tell
GREEN, RED = "#00ff28", "#ff1400"
LOOKED_SEC = 90.0    # so long after a look at the page the picture there is kept up to date


class Gate(Loop):
    NAME = "Times Gate"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._pictures: dict[int, bytes] = {}
        self._painter: Painter | None = None
        self._lead = 1.5    # how long before the minute the time is sent
        self.pace = 0.0     # seconds that the clock needed for a picture
        self.still = False  # the clock does not fetch moving pictures: everything is sent at rest
        self._shelf: tuple[str, Shelf] | None = None
        self._looked = -LOOKED_SEC

    def wanted(self) -> bool:
        return super().wanted() and any(k in KINDS for k in self._settings().get("faces") or [])

    def pictures(self) -> list[bytes | None]:
        self._looked = time.monotonic()
        return [self._pictures.get(i) for i in range(SCREENS)]

    def _closed(self) -> None:
        self._pictures, self._painter, self.still = {}, None, False
        if self._shelf:
            self._shelf[1].close()
            self._shelf = None

    def shelf(self, ip: str) -> Shelf:
        """Where the clock fetches its moving pictures."""
        if self._shelf is None or self._shelf[0] != ip:
            if self._shelf:
                self._shelf[1].close()
            self._shelf = None
            self._shelf = (ip, Shelf(ip))
        return self._shelf[1]

    def looked_at(self) -> bool:
        return time.monotonic() - self._looked < LOOKED_SEC

    def _faces(self) -> list[str]:
        return [str(k) for k in self._settings()["faces"]][:SCREENS]

    def _visit(self, cfg: dict[str, Any]) -> None:
        clock = Clock(str(cfg["ip"]), str(cfg["token"]))
        where = (cfg["ip"], cfg["token"])

        def same() -> bool:
            now = self._settings()
            return self.wanted() and (now["ip"], now["token"]) == where
        if self._lost is not None:
            self.still = False   # it was away: perhaps it fetches pictures again
        allowed = self.power_back(clock.restarted())
        if not allowed or self.dark():
            self._pictures = {}
            if not self.rest_in_the_dark(same, clock.power, lambda: clock.send("Draw/GetHttpGifId"), CHECK_SEC / 3):
                if not self._stop.is_set() and not self.wanted():
                    clock.leave()
                return
        elif cfg["off"]:
            clock.power(True)
            self._remember("off", False)
        _Show(self, clock, self._painter or Painter(), self._faces(), bool(cfg["wolf_move"])).run(same)

    def keep(self, painter: Painter) -> None:
        self._painter = painter


@dataclass
class _Turn:
    """Where a screen with the wolf or the time at rest is. Kinds: wolf_only, time, wolf (both take turns) and pair (both)."""

    kind: str
    look: tuple[str, str] = ("", "")
    shows: str = ""         # "wolf", "time", or nothing that could stay
    wants: str = "wolf"
    until: float = 0.0      # the other one comes at this moment (wolf and time in turns)


class _Show:
    """One uninterrupted stretch of work with one clock and one choice of screens."""

    def __init__(self, gate: Gate, clock: Clock, painter: Painter, screens: list[str], move: bool) -> None:
        self.g, self.clock, self.painter, self.screens, self.move = gate, clock, painter, screens, move
        gate.keep(painter)
        gate._pictures = {}
        self.stills = [i for i, k in enumerate(screens) if k in KINDS and k not in MOVING]
        moving = {i: k for i, k in enumerate(screens) if k in MOVING}
        self.turns = {i: _Turn(k, wants="time" if k in ("time", "pair") else "wolf") for i, k in moving.items()}
        self.live: Live | None = None
        if move and moving and not gate.still:
            try:
                self.live, self.turns = Live(clock, painter, gate.shelf(clock.ip), moving), {}
            except OSError as exc:
                LOG.warning("Times Gate: no moving pictures, %s", exc)
                gate.still = True
        self.due: dict[int, float] = {}
        self.drawn: dict[int, str] = {}
        self.served = 0.0   # the minute whose time has been sent already
        self.light = ""
        self.dimmed: int | None = None
        self.told: dict[str, Any] | None = None     # what the lamps have signalled already
        self.asked = 0.0
        self.flashes: list[tuple[str, int]] = []    # colour and brightness, one after the other
        self.flash_at = 0.0

    def _look(self) -> tuple[str, str]:
        return str(self.g._settings()["color"]), self.g._lang()

    def _timed(self) -> list[int]:
        """The screens on which the time stands now."""
        return [i for i in self.stills if self.screens[i] == "clock"] + [i for i, turn in self.turns.items() if turn.wants == "time"]

    def _early(self) -> float:
        """How long before the minute its time is sent: the way to the clock."""
        return self.g._lead

    def _now(self) -> float:
        """The time that is to be shown: ours, put right by the seconds from the page."""
        return time.time() + int(self.g._settings()["early"])

    def _hold(self) -> float:
        """So long before a minute begins nothing else is sent any more."""
        return self._early() + max(1.0, 2 * self.clock.pace)

    def _near(self) -> float:
        """The beginning of the next minute, when its time has to be prepared now; otherwise 0."""
        now = self._now()
        minute = (now // 60 + 1) * 60
        return minute if minute != self.served and minute - now <= self._hold() and self._timed() else 0.0

    def _free(self) -> bool:
        return not (self.g._stop.is_set() or self.g._wake.is_set())

    def run(self, same: Any) -> None:
        g, checked = self.g, time.monotonic()
        self.clock.open(len(self.screens) == SCREENS and all(k in KINDS for k in self.screens))
        while not g._stop.is_set():
            g._wake.clear()
            cfg = g._settings()
            if not g.wanted():
                try:
                    self._wipe()
                    self.clock.leave()
                except DivoomError:
                    pass
                return
            if g.dark():
                return
            if not same() or g._faces() != self.screens or bool(cfg["wolf_move"]) != self.move:
                g.still = False   # a new choice: it is tried again
                self._wipe()
                return
            if self.live and self.live.broken:
                g.still = True
                self._wipe()
                return
            dimmed = g.dim(self.clock.how_bright, self.clock.bright, self.dimmed)
            if dimmed != self.dimmed:
                self.dimmed, self.light = dimmed, ""   # the lamps go out with a change of the brightness
            self._signals(cfg)
            self._lamps(cfg)
            if time.monotonic() - checked > CHECK_SEC:
                checked = time.monotonic()
                if self.live and time.monotonic() - self.live.fetched < 2 * CHECK_SEC:
                    self.clock.settle()
                elif self.clock.restarted():
                    return
            minute = self._near()
            if minute:
                self._the_time(minute)
                continue
            self._screens()
            g.ok, g.error, g.pace = True, "", self.clock.pace
            g._pause(self._rest())

    def _wipe(self) -> None:
        if self.live:
            self.live.leave()

    def _rest(self) -> float:
        """Until something is to be done again: at most a second, and not beyond a minute or a change of turns."""
        now = self._now()
        if self.live and self.live.busy():
            return PAUSE_SEC
        moments = [now + 1.0, *(now + left for left in (self.live.next_turn() if self.live else ())), *(turn.until for turn in self.turns.values() if turn.kind == "wolf" and turn.shows)]
        if self._timed():
            moments.append((now // 60 + 1) * 60 - self._hold())
        if self.flashes:
            moments.append(now + self.flash_at - time.monotonic())
        return max(.2, min(moments) - now)

    def _signals(self, cfg: dict[str, Any]) -> None:
        """The lamps tell it for a moment: green for a finished download, red for an important alert or a cut connection."""
        now = time.monotonic()
        if now < self.asked:
            return
        self.asked = now + ALERT_SEC
        if not (cfg["alert"] and cfg["light"]):
            self.told = None
            return
        new, old = self.g.figures("alert"), self.told
        if not new.get("ok", True):
            return
        self.told = new
        if old is None:
            return
        bad = new.get("bad", 0) > old.get("bad", 0) or bool(new.get("cut")) and not old.get("cut")
        if bad or new.get("done", 0) > old.get("done", 0):
            color = RED if bad else GREEN
            self.flashes, self.flash_at = [(color, 100), (color, 5)] * 3 + [(color, 100)] * 2, now

    def _lamps(self, cfg: dict[str, Any]) -> None:
        if self.flashes:
            if time.monotonic() >= self.flash_at:
                color, bright = self.flashes.pop(0)
                self.clock.light(color, bright)
                self.flash_at, self.light = time.monotonic() + .8, "signal"
            return
        if self.light == "signal" and time.monotonic() < self.flash_at:
            return
        bright = int(cfg["bright"]) if self.dimmed is None else min(int(cfg["bright"]), self.dimmed)
        light = f"{light_of(colors_of(str(cfg['color']))[0])} {bright}" if cfg["light"] else ""
        if light != self.light:
            if light:
                self.clock.light(light.split()[0], bright)
            self.light = light

    # ---- the time ----

    def _clock_data(self, i: int, when: float) -> tuple[str, dict[str, Any]]:
        if i in self.turns:
            data = {"clock": time.strftime("%H:%M", time.localtime(when))}
            return "wolf", {**data, "pair": True} if self.turns[i].kind == "pair" else data
        return "clock", self.g.figures("clock", when)

    def _put(self, i: int, when: float, made: bytes, seen: str) -> None:
        """Send a picture with the time of `when` and note what stands there now."""
        self.clock.show(i, made)
        self.g._pictures[i] = made
        turn = self.turns.get(i)
        if turn is None:
            self.drawn[i], self.due[i] = seen, time.monotonic() + max(0.0, when - self._now()) + EVERY["clock"]
            return
        if turn.shows != "time":
            turn.until = max(self._now(), when if when > self._now() else 0) + int(self.g._settings()["time_sec"])
        turn.shows, turn.look = "time", self._look()

    def _the_time(self, minute: float) -> None:
        """Draw what the next minute shows, wait for the right moment and send it."""
        g, (color, lang), jobs = self.g, self._look(), []
        for i in self._timed():
            kind, data = self._clock_data(i, minute)
            jobs.append((i, self.painter.picture(kind, data, color, lang), f"{color} {lang}|{data!r}"))
        while self._free() and minute - self._now() > self._early():
            g._pause(minute - self._now() - self._early())
        if not self._free():
            return
        started = time.monotonic()
        for i, made, seen in jobs:
            self._put(i, minute, made, seen)
        took = time.monotonic() - started + SHOW_SEC
        g._lead = min(8.0, max(.3, g._lead + (took - g._lead) * .6))
        self.served = minute

    # ---- everything else ----

    def _screens(self) -> None:
        color, lang = self._look()
        look = f"{color} {lang}"
        for i in self.stills:
            kind, now = self.screens[i], time.monotonic()
            if now < self.due.get(i, 0) and self.drawn.get(i, "").startswith(look + "|"):
                continue
            self.due[i] = now + EVERY[kind]
            data = self.g.figures(kind, self._now())
            seen = f"{look}|{data!r}"
            if self.drawn.get(i) != seen:
                picture = self.painter.picture(kind, data, color, lang)
                if picture != self.g._pictures.get(i):
                    self.clock.show(i, picture)
                    self.g._pictures[i] = picture
                    self.g._pause(GAP_SEC)
                self.drawn[i] = seen
            if not self._free() or self._near():
                return
        for i, turn in self.turns.items():
            self._turn(i, turn, (color, lang))
            if not self._free() or self._near():
                return
        if self.live:
            self.live.tune(int(self.g._settings()["early"]))
        for i in self.live.places if self.live else ():
            self._moving(i, color, lang)
            if not self._free() or self._near():
                return

    def _moving(self, i: int, color: str, lang: str) -> None:
        """A screen on which the clock itself keeps everything in motion."""
        assert self.live is not None   # noqa: S101 - asked before
        cfg = self.g._settings()
        made = self.live.step(i, color, lang, cfg)
        if made is None and self.g.looked_at():
            made = self.live.page(i, color, lang, cfg)
        if made:
            self.g._pictures[i] = made

    def _turn(self, i: int, turn: _Turn, look: tuple[str, str]) -> None:
        """The wolf and the time at rest."""
        if turn.look != look:
            turn.shows, turn.look = "", look   # the desktop has another colour: what stands there gives way at once
        both, now = turn.kind == "wolf", self._now()
        if both and turn.shows and now >= turn.until:
            turn.wants = "time" if turn.shows == "wolf" else "wolf"
        if turn.wants == turn.shows:
            return
        if turn.wants == "time":
            if not self._near():   # otherwise the next minute is so close that its time comes instead
                kind, data = self._clock_data(i, now)
                self._put(i, now, self.painter.picture(kind, data, *look), "")
            return
        picture = self.painter.picture("wolf", {}, *look)
        self.clock.show(i, picture)
        self.g._pictures[i], turn.shows, turn.until = picture, "wolf", self._now() + int(self.g._settings()["wolf_sec"])
        self.g._pause(GAP_SEC)
