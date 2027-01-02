"""The thread behind a device. It starts when the extra is on and an address is known, waits longer and longer while the
device does not answer, and looks at changed settings at once."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from core.divoom.link import DivoomError, good_address

LOG = logging.getLogger("qbot.divoom")
WAITS = (10.0, 30.0, 60.0, 120.0)
WAITS_AWAY = (3.0, 5.0, 5.0, 10.0)   # a device without power: it has to be met soon after it is back
AWAY_SEC = 12.0   # who was gone that long had no power


class Loop:
    NAME = ""

    def __init__(self, settings: Callable[[], dict[str, Any]], enabled: Callable[[], bool], collect: Callable[[str, float], dict[str, Any]],
                 lang: Callable[[], str], stop: threading.Event, remember: Callable[[str, Any], None]) -> None:
        """`collect` gives the figures of a screen for a moment (seconds of the epoch); `remember` keeps a setting."""
        self._settings, self._enabled, self._collect, self._lang, self._stop, self._remember = settings, enabled, collect, lang, stop, remember
        self._lost: float | None = None   # since when the device does not answer
        self._lock, self._wake = threading.Lock(), threading.Event()
        self._thread: threading.Thread | None = None
        self.ok: bool | None = None
        self.error = ""
        self._missing: set[str] = set()   # kinds whose figures could not be read, each reported once

    def wanted(self) -> bool:
        return self._enabled() and good_address(str(self._settings().get("ip") or ""))

    def apply(self) -> None:
        """Called after a change of the settings: start, or have the running loop look at them at once."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                self._wake.set()
            elif self.wanted() and not self._stop.is_set():
                self.ok, self.error = None, ""
                self._wake.clear()
                self._thread = threading.Thread(target=self._run, name=f"qbot-{self.NAME.lower().replace(' ', '-')}", daemon=True)
                self._thread.start()

    def power_back(self, restarted: bool = False) -> bool:
        """To be asked first on every visit: did the device have no power, and may it be on now? The answer is kept, so that
        the page shows it too. True: the screens are to be on."""
        gone, self._lost = self._lost, None
        cfg = self._settings()
        if restarted or gone is not None and time.monotonic() - gone >= AWAY_SEC:
            if cfg["power"] != cfg["wake"]:
                LOG.info("%s: power is back, %s", self.NAME, "on again" if cfg["wake"] else "stays off")
                self._remember("power", cfg["wake"])
            return bool(cfg["wake"])
        return bool(cfg["power"])

    def night(self) -> int | None:
        """How bright it may be now because it is night (0: the screens are off), or None by day."""
        cfg = self._settings()
        if not cfg["night"]:
            return None
        now = time.localtime()
        at = f"{now.tm_hour:02d}:{now.tm_min:02d}"
        start, end = str(cfg["night_from"]), str(cfg["night_to"])
        inside = start <= at < end if start <= end else at >= start or at < end
        return int(cfg["night_bright"]) if inside else None

    def dark(self) -> bool:
        return not self._settings()["power"] or self.night() == 0

    def rest_in_the_dark(self, same: Callable[[], bool], switch: Callable[[bool], None], ask: Callable[[], Any], every: float) -> bool:
        """Keep the screens off until they may be on again. False: there is nothing to do here any more."""
        self._remember("off", True)   # first: should qBot end in between, it still switches them on again later
        switch(False)
        self.ok, self.error = True, ""
        while not self._stop.is_set() and same() and self.dark():
            self._wake.clear()
            self._pause(every)
            ask()   # notices a power cut: then this fails
        if self._stop.is_set():
            return False
        switch(True)
        self._remember("off", False)
        return same()

    def dim(self, read: Callable[[], int], write: Callable[[int], None], last: int | None) -> int | None:
        """Darker at night, and by day as bright as before. Gives what is set now; `last` is what this gave before."""
        level, day = self.night(), int(self._settings()["day_bright"])
        if level is not None and level != last:
            if not day:
                self._remember("day_bright", read() or 100)
            write(level)
        elif level is None and day:
            write(day)
            self._remember("day_bright", 0)
        return level

    def figures(self, kind: str, when: float = 0) -> dict[str, Any]:
        """What is to be shown. When something cannot be read, only this part says so and the others go on."""
        try:
            data = self._collect(kind, when or time.time())
            self._missing.discard(kind)
            return data
        except Exception as exc:
            if kind not in self._missing:
                self._missing.add(kind)
                LOG.exception("%s: no figures for %s: %s", self.NAME, kind, exc)
            return {"ok": False}

    def _pause(self, seconds: float) -> None:
        """Wait, but not through a change of the settings or the end of the bot."""
        end = time.monotonic() + seconds
        while not self._stop.is_set() and not self._wake.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return
            self._wake.wait(min(left, 1.0))

    def _run(self) -> None:
        failed = 0
        while not self._stop.is_set():
            self._wake.clear()
            if not self.wanted():
                with self._lock:
                    if not self._wake.is_set():
                        self.ok, self._thread = None, None
                        self._closed()
                        return
                continue
            try:
                self._visit(self._settings())
                failed = 0
            except DivoomError as exc:
                failed = failed + 1 if self.ok is not True else 1
                if self.ok is not False or self.error != str(exc):
                    LOG.warning("%s: %s", self.NAME, exc)
                self.ok, self.error = False, str(exc)
                waits = WAITS
                if self.error == "unreachable":
                    waits, self._lost = WAITS_AWAY, self._lost or time.monotonic()
                self._pause(waits[min(failed, len(waits)) - 1])
            except Exception as exc:
                LOG.exception("%s stopped for a moment: %s", self.NAME, exc)
                self.ok, self.error = False, "failed"
                self._pause(WAITS[-1])

    def _visit(self, cfg: dict[str, Any]) -> None:
        """Serve the device until its address changes or the extra is switched off."""
        raise NotImplementedError

    def _closed(self) -> None:
        """Give back what is only needed while the device is served."""
