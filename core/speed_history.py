"""Download / upload speed over the last 24 hours, for the dashboard's mini chart.

Speeds are sampled about once a minute and averaged per clock hour; the hourly averages (and peaks)
of the last 24 hours are kept in state.json ("speed_history"), written once an hour.
"""

from __future__ import annotations

import threading
import time
from typing import Any

STATE_KEY = "speed_history"
HOURS = 24
_BARS = "▁▂▃▄▅▆▇█"


def sparkline(values: list[float | None]) -> str:
    """One character per value, scaled to the largest; None (no data) is a dot."""
    top = max((v for v in values if v is not None), default=0.0)
    out = []
    for v in values:
        if v is None:
            out.append("·")
        elif top <= 0:
            out.append(_BARS[0])
        else:
            out.append(_BARS[min(len(_BARS) - 1, int(round(v / top * (len(_BARS) - 1))))])
    return "".join(out)


class SpeedHistory:
    def __init__(self, state: Any = None) -> None:
        self._state = state
        self._lock = threading.Lock()
        self._hours: dict[int, list[float]] = {}   # hour start (epoch) -> [dl sum, ul sum, n, dl max, ul max]
        self._load()

    def _load(self) -> None:
        raw = self._state.get(STATE_KEY) if self._state is not None else None
        if not isinstance(raw, dict):
            return
        for key, row in raw.items():
            if str(key).isdigit() and isinstance(row, list) and len(row) == 5:
                try:
                    self._hours[int(key)] = [float(x) for x in row]
                except (TypeError, ValueError):
                    continue

    def add(self, dl: float, ul: float, now: float | None = None) -> None:
        now = time.time() if now is None else now
        hour = int(now // 3600 * 3600)
        with self._lock:
            new_hour = hour not in self._hours
            row = self._hours.setdefault(hour, [0.0, 0.0, 0.0, 0.0, 0.0])
            row[0] += max(0.0, dl)
            row[1] += max(0.0, ul)
            row[2] += 1
            row[3] = max(row[3], dl)
            row[4] = max(row[4], ul)
            cutoff = hour - (HOURS - 1) * 3600
            for old in [h for h in self._hours if h < cutoff]:
                del self._hours[old]
            snapshot = {str(h): list(r) for h, r in self._hours.items()} if new_hour else None
        if snapshot is not None and self._state is not None:
            self._state.set(STATE_KEY, snapshot)

    def series(self, now: float | None = None) -> tuple[list[float | None], list[float | None], float, float]:
        """(dl averages, ul averages, dl peak, ul peak) for the last 24 clock hours, oldest first."""
        now = time.time() if now is None else now
        hour = int(now // 3600 * 3600)
        dl: list[float | None] = []
        ul: list[float | None] = []
        peak_dl = peak_ul = 0.0
        with self._lock:
            for h in range(hour - (HOURS - 1) * 3600, hour + 1, 3600):
                row = self._hours.get(h)
                if not row or not row[2]:
                    dl.append(None)
                    ul.append(None)
                    continue
                dl.append(row[0] / row[2])
                ul.append(row[1] / row[2])
                peak_dl, peak_ul = max(peak_dl, row[3]), max(peak_ul, row[4])
        return dl, ul, peak_dl, peak_ul

    def has_data(self) -> bool:
        with self._lock:
            return sum(1 for r in self._hours.values() if r[2]) >= 2
