"""Download / upload speed over the last 24 hours and the last 30 days, for the dashboard's chart.

Speeds are sampled about once a minute and averaged per clock hour; the hourly averages (and peaks)
of the last 24 hours are kept in state.json ("speed_history"), the daily ones of a month in "speed_days"; both
are written once an hour. Averages of ten minutes cover the last 12 hours ("speed_tens").
"""

from __future__ import annotations

import threading
import time
from datetime import date, timedelta
from typing import Any

STATE_KEY = "speed_history"
HOURS = 24
DAYS_KEY = "speed_days"
DAYS = 30
TENS_KEY = "speed_tens"
TEN, TENS = 600, 72   # seconds of a step, steps in 12 hours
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
        self._days: dict[str, list[float]] = {}    # "2026-12-27" -> [dl sum, ul sum, n]
        self._tens: dict[int, list[float]] = {}    # start of ten minutes (epoch) -> [dl sum, ul sum, n]
        self._load()

    def _load(self) -> None:
        raw = self._state.get(STATE_KEY) if self._state is not None else None
        days = self._state.get(DAYS_KEY) if self._state is not None else None
        if isinstance(days, dict):
            self._days = {str(k): [float(x) for x in v] for k, v in days.items()
                          if isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v)}
        tens = self._state.get(TENS_KEY) if self._state is not None else None
        if isinstance(tens, dict):
            self._tens = {int(k): [float(x) for x in v] for k, v in tens.items()
                          if str(k).isdigit() and isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v)}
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
            step = int(now // TEN * TEN)
            ten = self._tens.setdefault(step, [0.0, 0.0, 0.0])
            ten[0], ten[1], ten[2] = ten[0] + max(0.0, dl), ten[1] + max(0.0, ul), ten[2] + 1
            for early in [t for t in self._tens if t <= step - TENS * TEN]:
                del self._tens[early]
            tens = {str(t): [round(x) for x in v] for t, v in self._tens.items()} if new_hour else None
            today = date.fromtimestamp(now)
            day = self._days.setdefault(today.isoformat(), [0.0, 0.0, 0.0])
            day[0] += max(0.0, dl)
            day[1] += max(0.0, ul)
            day[2] += 1
            first = (today - timedelta(days=DAYS - 1)).isoformat()
            for gone in [d for d in self._days if d < first]:
                del self._days[gone]
            days = {d: [round(x) for x in v] for d, v in self._days.items()} if new_hour else None
            cutoff = hour - (HOURS - 1) * 3600
            for old in [h for h in self._hours if h < cutoff]:
                del self._hours[old]
            snapshot = {str(h): list(r) for h, r in self._hours.items()} if new_hour else None
        if snapshot is not None and self._state is not None:
            self._state.set(STATE_KEY, snapshot)
            self._state.set(DAYS_KEY, days)
            self._state.set(TENS_KEY, tens)

    def days(self, now: float | None = None) -> tuple[list[float], list[float]]:
        """(dl averages, ul averages) of the last 30 days, oldest first, from the first day that was measured."""
        today = date.fromtimestamp(time.time() if now is None else now)
        with self._lock:
            rows = [self._days.get((today - timedelta(days=i)).isoformat()) for i in range(DAYS - 1, -1, -1)]
        while rows and rows[0] is None:
            rows.pop(0)
        mean = [(r[0] / r[2], r[1] / r[2]) if r and r[2] else (0.0, 0.0) for r in rows]
        return [d for d, _u in mean], [u for _d, u in mean]

    def half_day(self, now: float | None = None) -> tuple[list[float], list[float]]:
        """(dl, ul) of the last 12 hours in steps of ten minutes, oldest first. Where the fine figures are missing,
        as after a restart, the average of the hour stands in."""
        now = time.time() if now is None else now
        last = int(now // TEN * TEN)
        out: tuple[list[float], list[float]] = ([], [])
        with self._lock:
            for step in range(last - (TENS - 1) * TEN, last + 1, TEN):
                row = self._tens.get(step) or self._hours.get(step // 3600 * 3600)
                for side in (0, 1):
                    out[side].append(row[side] / row[2] if row and row[2] else 0.0)
        return out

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
