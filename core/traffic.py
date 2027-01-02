"""WAN traffic meter (v2.12.0).

- Reads the RX/TX counters of the default-route interface from /proc/net/dev
  (no subprocess, no Internet access).
- Tells a 4 GiB counter wrap on 32-bit kernels apart from counter resets
  such as a PPPoE reconnect.
- Measures the torrent share from qBittorrent's session counters (dl_info_data / up_info_data).
- Keeps daily (62 days) and monthly (24 months) totals in state.json; writes at most every
  5 minutes so the USB stick does not wear out.
"""

from __future__ import annotations

import copy
import logging
import struct
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any

from api.qbittorrent import QBittorrentError
from monitor.network_info import _read_proc_net_dev, detect_default_route_interface

_STATE_KEY = "traffic_stats"
_CAP_ALERTS_KEY = "traffic_cap_alerts"   # {"month": period key ("2026-12" or "2026-12-15"), "levels": [80, 100]}
CAP_LEVELS = (80, 100)
MAX_CAP_GB = 100_000.0
_WRAP_32 = 2 ** 32
_MAX_PLAUSIBLE_DELTA = 2_500_000_000  # ~1 Gbit/s x 20 sn
_KEEP_DAYS = 62
_KEEP_MONTHS = 24
_FLUSH_SEC = 300
_IS_32BIT = struct.calcsize("P") == 4


def counter_delta(prev: int, cur: int, allow_wrap: bool) -> int:
    """Increase between two counter readings.

    If cur < prev: when a 32-bit wrap is possible and the previous value was close to the 4 GiB
    limit, it is treated as a wrap; otherwise the counter was reset (reconnect/reboot) and the
    increase is 'cur'.
    """
    if cur >= prev:
        return cur - prev
    if allow_wrap and prev > _WRAP_32 - _MAX_PLAUSIBLE_DELTA and cur < _MAX_PLAUSIBLE_DELTA:
        return (_WRAP_32 - prev) + cur
    return cur


def clamp_reset_day(value: Any) -> int:
    """Day of the month the internet plan's allowance starts again (1–28; 1 = calendar month)."""
    try:
        day = int(value or 1)
    except (TypeError, ValueError):
        return 1
    return min(28, max(1, day))


def billing_period(today: date, reset_day: int) -> tuple[date, date]:
    """First and last day of the plan period that contains `today`."""
    if today.day >= reset_day:
        start = today.replace(day=reset_day)
    else:
        prev = today.replace(day=1) - timedelta(days=1)
        start = prev.replace(day=reset_day)
    nxt = (start.replace(day=1) + timedelta(days=32)).replace(day=reset_day)
    return start, nxt - timedelta(days=1)


def clamp_cap(value: Any) -> float:
    try:
        gb = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if gb != gb or gb <= 0 else min(gb, MAX_CAP_GB)   # gb != gb: NaN


class TrafficMeter:
    def __init__(self, state: Any, qbt: Any, enabled: bool = False, cap_gb: Any = 0, reset_day: Any = 1) -> None:
        self._state = state
        self._qbt = qbt
        self._lock = threading.RLock()
        self._logger = logging.getLogger("qbot.traffic")
        self._enabled = bool(enabled)
        self._cap_gb = clamp_cap(cap_gb)
        self._reset_day = clamp_reset_day(reset_day)
        raw = state.get(_STATE_KEY) if state is not None else None
        self._data: dict[str, Any] = copy.deepcopy(raw) if isinstance(raw, dict) else {}
        self._data.setdefault("days", {})
        self._data.setdefault("months", {})
        self._data.setdefault("last", {})
        self._last_flush = time.monotonic()
        self._dirty = False

    # ---- state ----

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, value: bool) -> None:
        with self._lock:
            self._enabled = bool(value)
            # Reset the baseline so the time spent switched off is not counted after re-enabling.
            self._data["last"] = {}
            self._dirty = True
        self.flush(force=True)

    # ---- monthly limit (v2.30) ----

    @property
    def cap_gb(self) -> float:
        with self._lock:
            return self._cap_gb

    def set_cap(self, gb: Any) -> None:
        with self._lock:
            self._cap_gb = clamp_cap(gb)
        if self._state is not None:
            self._state.delete(_CAP_ALERTS_KEY)   # a new limit is warned about again

    @property
    def reset_day(self) -> int:
        with self._lock:
            return self._reset_day

    def set_reset_day(self, day: Any) -> None:
        with self._lock:
            self._reset_day = clamp_reset_day(day)
        if self._state is not None:
            self._state.delete(_CAP_ALERTS_KEY)

    def cap_status(self, today: date | None = None) -> dict[str, Any] | None:
        """WAN traffic (download + upload) of the current plan period against the limit; None while no
        limit is set. The period is the calendar month, or starts on the plan's reset day (v2.31)."""
        d = today or date.today()
        with self._lock:
            if self._cap_gb <= 0:
                return None
            cap = int(self._cap_gb * 1024 ** 3)
            if self._reset_day == 1:
                vals = self._data["months"].get(d.strftime("%Y-%m")) or [0, 0, 0, 0]
                used = int(vals[0]) + int(vals[1])
                period, label = d.strftime("%Y-%m"), d.strftime("%m.%Y")
            else:
                start, end = billing_period(d, self._reset_day)
                used = 0
                day = start
                while day <= d:
                    vals = self._data["days"].get(day.strftime("%Y-%m-%d")) or [0, 0, 0, 0]
                    used += int(vals[0]) + int(vals[1])
                    day += timedelta(days=1)
                period, label = start.isoformat(), f"{start:%d.%m}–{end:%d.%m.%Y}"
        return {"used": used, "cap": cap, "pct": int(used * 100 // cap) if cap else 0, "month": label, "period": period}

    def take_cap_alert(self, today: date | None = None) -> int | None:
        """The highest limit level (80 or 100 %) crossed this period and not yet reported, marked as reported."""
        st = self.cap_status(today)
        if st is None or self._state is None:
            return None
        month = st["period"]
        raw = self._state.get(_CAP_ALERTS_KEY)
        done = [int(x) for x in raw.get("levels") or []] if isinstance(raw, dict) and raw.get("month") == month else []
        crossed = [lvl for lvl in CAP_LEVELS if st["pct"] >= lvl]
        if not crossed or max(crossed) in done:
            return None
        self._state.set(_CAP_ALERTS_KEY, {"month": month, "levels": sorted(set(done) | set(crossed))}, durable=True)
        return max(crossed)

    def reset(self) -> None:
        with self._lock:
            self._data = {"days": {}, "months": {}, "last": {}}
            self._dirty = True
        self.flush(force=True)

    # ---- measuring ----

    def _add(self, day_key: str, month_key: str, values: tuple[int, int, int, int]) -> None:
        for bucket, key in (("days", day_key), ("months", month_key)):
            cur = self._data[bucket].get(key) or [0, 0, 0, 0]
            self._data[bucket][key] = [int(a) + int(b) for a, b in zip(cur, values, strict=True)]

    def _prune(self) -> None:
        days = sorted(self._data["days"])
        for k in days[:-_KEEP_DAYS]:
            self._data["days"].pop(k, None)
        months = sorted(self._data["months"])
        for k in months[:-_KEEP_MONTHS]:
            self._data["months"].pop(k, None)

    def sample(self, now: datetime | None = None) -> None:
        if not self.enabled:
            return
        iface = detect_default_route_interface()
        counters = _read_proc_net_dev().get(iface) if iface else None
        if not counters:
            return
        rx, tx = int(counters[0]), int(counters[1])
        qdl = qul = None
        try:
            info = self._qbt.get_transfer_info() or {}
            qdl, qul = int(info.get("dl_info_data", 0) or 0), int(info.get("up_info_data", 0) or 0)
        except (QBittorrentError, TypeError, ValueError):
            pass

        dt = now or datetime.now()
        with self._lock:
            last = self._data.get("last") or {}
            if rx > _WRAP_32 or tx > _WRAP_32:
                self._data["wide_counters"] = True
            allow_wrap = _IS_32BIT and not self._data.get("wide_counters", False)
            if last.get("iface") == iface and "rx" in last:
                d_rx = counter_delta(int(last["rx"]), rx, allow_wrap)
                d_tx = counter_delta(int(last["tx"]), tx, allow_wrap)
                d_qdl = counter_delta(int(last["qdl"]), qdl, False) if qdl is not None and last.get("qdl") is not None else 0
                d_qul = counter_delta(int(last["qul"]), qul, False) if qul is not None and last.get("qul") is not None else 0
                if d_rx or d_tx or d_qdl or d_qul:
                    self._add(dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m"), (d_rx, d_tx, d_qdl, d_qul))
                    self._dirty = True
            self._data["last"] = {"iface": iface, "rx": rx, "tx": tx, "qdl": qdl, "qul": qul}
            self._data["iface"] = iface
            self._data.setdefault("since", dt.strftime("%d.%m.%Y %H:%M"))
            self._prune()
        self.flush()

    def flush(self, force: bool = False) -> None:
        with self._lock:
            if self._state is None:
                return
            if not force and (not self._dirty or (time.monotonic() - self._last_flush) < _FLUSH_SEC):
                return
            snapshot = copy.deepcopy(self._data)
            self._dirty = False
            self._last_flush = time.monotonic()
        self._state.set(_STATE_KEY, snapshot)

    # ---- summary ----

    def _sum_days(self, start: date, end: date) -> list[int]:
        total = [0, 0, 0, 0]
        cur = start
        while cur <= end:
            vals = self._data["days"].get(cur.strftime("%Y-%m-%d"))
            if vals:
                total = [a + int(b) for a, b in zip(total, vals, strict=True)]
            cur += timedelta(days=1)
        return total

    def summary(self, today: date | None = None) -> dict[str, Any]:
        d = today or date.today()
        first_this = d.replace(day=1)
        prev_month_last = first_this - timedelta(days=1)
        with self._lock:
            months = self._data["months"]
            chart = []
            for i in range(6, -1, -1):
                day = d - timedelta(days=i)
                vals = self._data["days"].get(day.strftime("%Y-%m-%d")) or [0, 0, 0, 0]
                chart.append((day.strftime("%d.%m"), int(vals[0]), int(vals[1])))
            return {
                "iface": str(self._data.get("iface") or "—"),
                "since": str(self._data.get("since") or "—"),
                "today": self._sum_days(d, d),
                "yesterday": self._sum_days(d - timedelta(days=1), d - timedelta(days=1)),
                "week": self._sum_days(d - timedelta(days=6), d),
                "month_key": first_this.strftime("%m.%Y"),
                "month": [int(x) for x in (months.get(first_this.strftime("%Y-%m")) or [0, 0, 0, 0])],
                "prev_month_key": prev_month_last.strftime("%m.%Y"),
                "prev_month": [int(x) for x in (months.get(prev_month_last.strftime("%Y-%m")) or [0, 0, 0, 0])],
                "chart": chart,
            }
