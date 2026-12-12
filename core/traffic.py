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


class TrafficMeter:
    def __init__(self, state: Any, qbt: Any, enabled: bool = False) -> None:
        self._state = state
        self._qbt = qbt
        self._lock = threading.RLock()
        self._logger = logging.getLogger("qbot.traffic")
        self._enabled = bool(enabled)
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
