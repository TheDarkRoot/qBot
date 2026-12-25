"""Memory, swap and temperature of the router over the last 24 hours, for the Mini App's System page.

Read about once a minute and averaged over ten minutes; written to state.json ("device_history") every
half hour, so a USB stick is not worn out by it.
"""

from __future__ import annotations

import threading
import time
from typing import Any

STATE_KEY = "device_history"
SLOT_SEC = 600
SLOTS = 144
FIELDS = ("mem", "swap", "temp")


class DeviceHistory:
    def __init__(self, state: Any = None) -> None:
        self._state = state
        self._lock = threading.Lock()
        self._slots: dict[int, list[float]] = {}   # slot start (epoch) -> [sum, count] for each field in turn
        raw = state.get(STATE_KEY) if state is not None else None
        for key, row in (raw.items() if isinstance(raw, dict) else ()):
            if str(key).isdigit() and isinstance(row, list) and len(row) == 2 * len(FIELDS) and all(isinstance(x, (int, float)) for x in row):
                self._slots[int(key)] = [float(x) for x in row]

    def add(self, values: dict[str, float | None], now: float | None = None) -> None:
        now = time.time() if now is None else now
        slot = int(now // SLOT_SEC * SLOT_SEC)
        snapshot = None
        with self._lock:
            fresh = slot not in self._slots
            row = self._slots.setdefault(slot, [0.0] * (2 * len(FIELDS)))
            for i, name in enumerate(FIELDS):
                value = values.get(name)
                if value is not None:
                    row[2 * i] += float(value)
                    row[2 * i + 1] += 1
            for old in [s for s in self._slots if s <= slot - SLOTS * SLOT_SEC or s > slot]:   # also after a clock jump
                del self._slots[old]
            if fresh and slot % 1800 == 0:
                snapshot = {str(s): [round(x, 1) for x in r] for s, r in self._slots.items() if s != slot}
        if snapshot and self._state is not None:
            self._state.set(STATE_KEY, snapshot)

    def sample(self) -> None:
        """Read the sensors now."""
        from core import clock
        from monitor.system_info import read_load_sample
        if clock.time_trusted():
            self.add(read_load_sample())

    def series(self, now: float | None = None) -> dict[str, Any]:
        """{"start", "step", "mem": [...], "swap": [...], "temp": [...]}, oldest first; None where nothing was read."""
        now = time.time() if now is None else now
        last = int(now // SLOT_SEC * SLOT_SEC)
        start = last - (SLOTS - 1) * SLOT_SEC
        out: dict[str, Any] = {"start": start, "step": SLOT_SEC}
        with self._lock:
            for i, name in enumerate(FIELDS):
                rows = (self._slots.get(s) for s in range(start, last + 1, SLOT_SEC))
                out[name] = [round(r[2 * i] / r[2 * i + 1], 1) if r and r[2 * i + 1] else None for r in rows]
        return out
