"""Disk-full forecast for the download disk.

Free space is sampled every 15 minutes and kept for 3 days in state.json (at most 288 small points).
A least-squares line through the last 24 hours (or what is available, at least 6 hours) gives the
fill rate; dividing the free space above the reserve (the Disk Guard minimum, or 0) by that rate
gives the time left. Deleting files or a stalled download simply shows up as a flatter or rising line.
"""

from __future__ import annotations

import threading
import time
from typing import Any

SAMPLE_EVERY = 15 * 60
KEEP_SECONDS = 72 * 3600
FIT_WINDOW = 24 * 3600
MIN_SPAN = 6 * 3600
MIN_POINTS = 6
STATE_KEY = "disk_forecast_samples"
ALERT_STEPS = (12, 24, 48, 72, 168)


def fit_slope(points: list[tuple[float, float]]) -> float | None:
    """Least-squares slope (y per x) or None for fewer than two distinct x values."""
    n = len(points)
    if n < 2:
        return None
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    sxx = sum((p[0] - mx) ** 2 for p in points)
    if sxx <= 0:
        return None
    return sum((p[0] - mx) * (p[1] - my) for p in points) / sxx


class DiskForecaster:
    """Collect free-space samples and estimate when the disk will be full."""

    def __init__(self, state: Any | None = None) -> None:
        self._state = state
        self._lock = threading.Lock()
        raw = state.get(STATE_KEY, []) if state is not None else []
        self._samples: list[tuple[float, int]] = []
        self._path = ""
        if isinstance(raw, dict):
            self._path = str(raw.get("path") or "")
            raw = raw.get("points", [])
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, list | tuple) and len(item) == 2:
                    try:
                        self._samples.append((float(item[0]), int(item[1])))
                    except (TypeError, ValueError):
                        continue

    def sample_due(self, now: float | None = None) -> bool:
        ts = time.time() if now is None else float(now)
        with self._lock:
            return not self._samples or ts - self._samples[-1][0] >= SAMPLE_EVERY

    def add_sample(self, path: str, free_bytes: int, now: float | None = None) -> bool:
        """Record one sample (at most one per 15 minutes; a new path starts over). True when stored."""
        ts = time.time() if now is None else float(now)
        with self._lock:
            if path != self._path:
                self._path, self._samples = path, []
            if self._samples and ts - self._samples[-1][0] < SAMPLE_EVERY:
                return False
            self._samples.append((ts, int(free_bytes)))
            self._samples = [s for s in self._samples if ts - s[0] <= KEEP_SECONDS]
            snapshot = {"path": self._path, "points": [[round(t), f] for t, f in self._samples]}
        if self._state is not None:
            self._state.set(STATE_KEY, snapshot)
        return True

    def forecast(self, reserve_bytes: int = 0, now: float | None = None) -> dict[str, Any] | None:
        """{'hours': float|None, 'rate_per_day': bytes (negative = filling), 'free': bytes, 'span_h': float}.

        None while there is not enough history yet. hours=None means the disk is not filling up.
        """
        ts = time.time() if now is None else float(now)
        with self._lock:
            window = [(t, f) for t, f in self._samples if ts - t <= FIT_WINDOW]
        if len(window) < MIN_POINTS or window[-1][0] - window[0][0] < MIN_SPAN:
            return None
        slope = fit_slope([(t, float(f)) for t, f in window])
        if slope is None:
            return None
        free = window[-1][1]
        rate_per_day = slope * 86400
        result: dict[str, Any] = {"hours": None, "rate_per_day": rate_per_day, "free": free,
                                  "span_h": (window[-1][0] - window[0][0]) / 3600}
        if slope < 0:
            usable = max(0, free - max(0, int(reserve_bytes)))
            result["hours"] = usable / -slope / 3600
        return result
