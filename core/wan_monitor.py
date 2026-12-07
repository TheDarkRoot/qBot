"""WAN kesinti izleyici (v2.13.0).

- Birkac bilinen adrese (varsayilan 1.1.1.1:443, 8.8.8.8:53, 9.9.9.9:443) kisa TCP
  baglantisi dener; DNS gerekmez. Herhangi biri basariliysa baglanti var sayilir.
- Art arda `fail_threshold` basarisiz denemede kesinti baslar (baslangic = ilk
  basarisiz deneme). Baglanti donunce kesinti kapanir; `min_outage_sec` uzerindeyse
  gecmise yazilir ve olay dondurulur (bildirim baglanti donunce gonderilebilir).
- Suren kesinti state.json'da tutulur; bot yeniden baslasa da kaybolmaz.
"""

from __future__ import annotations

import socket
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

_ACTIVE_KEY = "wan_outage_active"
_HISTORY_KEY = "wan_outages"
_MAX_HISTORY = 50
DEFAULT_TARGETS = ["1.1.1.1:443", "8.8.8.8:53", "9.9.9.9:443"]


def fmt_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    hours, rem = divmod(sec, 3600)
    mins, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {mins:02d}m"
    if mins:
        return f"{mins}m {secs:02d}s"
    return f"{secs}s"


def fmt_range(start: float, end: float) -> str:
    a, b = datetime.fromtimestamp(start), datetime.fromtimestamp(end)
    if a.date() == b.date():
        return f"{a:%d.%m} {a:%H:%M}–{b:%H:%M}"
    return f"{a:%d.%m %H:%M} – {b:%d.%m %H:%M}"


def _parse_targets(raw: Any) -> List[Tuple[str, int]]:
    out: List[Tuple[str, int]] = []
    for item in raw if isinstance(raw, list) else DEFAULT_TARGETS:
        host, _, port = str(item).strip().rpartition(":")
        if host and port.isdigit() and 0 < int(port) < 65536:
            out.append((host.strip("[]"), int(port)))
    return out or [(h, int(p)) for h, p in (t.rsplit(":", 1) for t in DEFAULT_TARGETS)]


def tcp_probe(targets: List[Tuple[str, int]], timeout: float = 3.0) -> bool:
    for host, port in targets:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


class WanMonitor:
    def __init__(
        self,
        state: Any,
        cfg: Optional[Dict[str, Any]] = None,
        probe: Optional[Callable[[], bool]] = None,
    ) -> None:
        c = cfg or {}
        self._state = state
        self._lock = threading.RLock()
        self._enabled = bool(c.get("enabled", False))
        self._interval = max(10, int(c.get("check_interval", 20) or 20))
        self._threshold = max(1, int(c.get("fail_threshold", 3) or 3))
        self._min_outage = max(0, int(c.get("min_outage_sec", 60) or 0))
        targets = _parse_targets(c.get("targets"))
        self._probe = probe or (lambda: tcp_probe(targets))
        self._fails = 0
        self._first_fail_ts: Optional[float] = None
        self._last_check = float("-inf")
        active = state.get(_ACTIVE_KEY) if state is not None else None
        self._outage_start: Optional[float] = float(active) if isinstance(active, (int, float)) else None

    # ---- ayarlar ----

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, value: bool) -> None:
        with self._lock:
            self._enabled = bool(value)
            self._fails = 0
            self._first_fail_ts = None
            if not value and self._outage_start is not None:
                self._outage_start = None
                if self._state is not None:
                    self._state.set(_ACTIVE_KEY, None)

    def history(self) -> List[Dict[str, float]]:
        raw = self._state.get(_HISTORY_KEY, []) if self._state is not None else []
        return [h for h in raw if isinstance(h, dict) and "start" in h and "end" in h] if isinstance(raw, list) else []

    def clear_history(self) -> None:
        if self._state is not None:
            self._state.set(_HISTORY_KEY, [])

    def stats(self, days: int = 30, now: Optional[float] = None) -> Tuple[int, float]:
        cutoff = (now or time.time()) - days * 86400
        recent = [h for h in self.history() if float(h["end"]) >= cutoff]
        return len(recent), sum(float(h["end"]) - float(h["start"]) for h in recent)

    def outage_since(self) -> Optional[float]:
        with self._lock:
            return self._outage_start

    # ---- denetim ----

    def due(self) -> bool:
        with self._lock:
            return self._enabled and (time.monotonic() - self._last_check) >= self._interval

    def check(self, now: Optional[float] = None) -> Optional[Dict[str, float]]:
        """Bir deneme yap; kapanan ve kaydedilen kesinti varsa olayi dondur."""
        with self._lock:
            if not self._enabled:
                return None
            self._last_check = time.monotonic()
        ok = bool(self._probe())
        ts = float(now if now is not None else time.time())
        with self._lock:
            if ok:
                self._fails = 0
                self._first_fail_ts = None
                if self._outage_start is None:
                    return None
                start, self._outage_start = self._outage_start, None
                if self._state is not None:
                    self._state.set(_ACTIVE_KEY, None)
                if ts - start < self._min_outage:
                    return None
                event = {"start": start, "end": ts}
                if self._state is not None:
                    hist = self.history()
                    hist.append(event)
                    self._state.set(_HISTORY_KEY, hist[-_MAX_HISTORY:])
                return event
            if self._fails == 0:
                self._first_fail_ts = ts
            self._fails += 1
            if self._outage_start is None and self._fails >= self._threshold:
                self._outage_start = self._first_fail_ts or ts
                if self._state is not None:
                    self._state.set(_ACTIVE_KEY, self._outage_start)
            return None
