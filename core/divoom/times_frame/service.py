"""The loop that keeps the Times Frame up to date: twice a minute, and at once when the colour changes."""

from __future__ import annotations

import time
from typing import Any

from core.divoom.link import DivoomError
from core.divoom.look import colors_of
from core.divoom.loop import Loop
from core.divoom.times_frame.device import Frame
from core.divoom.times_frame.sheet import PARTS, Sheet

EVERY_SEC = 30.0


def _just_booted() -> bool:
    """Whether the device that runs qBot has started a moment ago: then the whole house had no power."""
    try:
        with open("/proc/uptime", encoding="ascii") as fh:
            return float(fh.read().split()[0]) < 900
    except (OSError, ValueError, IndexError):
        return False


class FrameLoop(Loop):
    NAME = "Times Frame"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._sheet: Sheet | None = None
        self._last = b""
        self._met = False

    def picture(self) -> bytes:
        return self._last

    def _closed(self) -> None:
        self._sheet, self._last = None, b""

    def _visit(self, cfg: dict[str, Any]) -> None:
        sheet = self._sheet = self._sheet or Sheet()
        where = (cfg["ip"], cfg["token"])
        frame = Frame(str(cfg["ip"]), str(cfg["token"]))
        frame.there()
        first, self._met = not self._met, True   # the frame does not tell that it has started anew, unlike the Times Gate
        allowed = self.power_back(first and _just_booted())

        def same() -> bool:
            now = self._settings()
            return self.wanted() and (now["ip"], now["token"]) == where
        if not allowed or self.dark():
            self._last = b""
            if not self.rest_in_the_dark(same, frame.power, frame.there, 10):
                return
        elif cfg["off"]:
            frame.power(True)
            self._remember("off", False)
        dimmed: int | None = None
        look, sent = "", b""
        while not self._stop.is_set():
            self._wake.clear()
            cfg = self._settings()
            if not self.wanted():
                try:
                    frame.leave()
                except DivoomError:
                    pass
                return
            if (cfg["ip"], cfg["token"]) != where or self.dark():
                return
            dimmed = self.dim(frame.how_bright, frame.bright, dimmed)
            started = time.monotonic()
            color = str(cfg["color"])
            picture = sheet.picture({part: self.figures(part) for part in PARTS}, color, self._lang())
            if not sent or color != look:
                frame.open(picture, "#{:02x}{:02x}{:02x}".format(*colors_of(color)[1]))
            elif picture != sent:
                frame.show(picture)
            sent = self._last = picture
            look = color
            self.ok, self.error = True, ""
            self._pause(max(5.0, EVERY_SEC - (time.monotonic() - started)))
