"""Heartbeat ("dead man's switch") pings to an external monitor such as healthchecks.io or Uptime Kuma.

While everything is healthy the bot requests the configured URL every `interval_min` minutes. When the
router loses power, the bot hangs or qBittorrent stops answering, the pings stop and the external
service alerts you - the one failure the bot cannot report itself.

"Healthy" means: the Telegram poll loop made progress recently and qBittorrent answers. The URL holds
a secret token, so it is never logged (only its host) and is masked in safe backups.
"""

from __future__ import annotations

import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

INTERVAL_STEPS = (1, 5, 10, 15, 30, 60)
_MAX_URL = 400


def validate_ping_url(url: str) -> str:
    """Return the cleaned URL or raise ValueError (http/https with a host, no spaces, at most 400 chars)."""
    cleaned = str(url or "").strip()
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or len(cleaned) > _MAX_URL or any(c.isspace() for c in cleaned):
        raise ValueError("Enter an http(s):// address, e.g. https://hc-ping.com/<uuid>")
    return cleaned


def url_host(url: str) -> str:
    return urllib.parse.urlsplit(str(url or "")).hostname or "—"


class Heartbeat:
    """Background pinger; `healthy()` decides whether this round's ping is sent."""

    def __init__(
        self,
        cfg: dict[str, Any] | None,
        stop_event: threading.Event,
        healthy: Callable[[], bool],
        user_agent: str = "qBot",
        opener: Callable[..., Any] | None = None,
    ) -> None:
        c = cfg or {}
        self._lock = threading.RLock()
        self._enabled = False
        self._url = ""
        self._interval = 5
        try:
            self.update_config(enabled=c.get("enabled", False), url=c.get("url", ""), interval_min=c.get("interval_min", 5))
        except ValueError:  # a hand-edited, invalid URL: stay off instead of failing at start-up
            self._enabled, self._url = False, ""
        self._stop = stop_event
        self._healthy = healthy
        self._ua = user_agent
        self._open = opener or urllib.request.urlopen
        self._wake = threading.Event()
        self._last: dict[str, Any] = {"at": 0.0, "ok": None, "detail": ""}
        self._logger = logging.getLogger("qbot.heartbeat")
        self._thread = threading.Thread(target=self._run, name="qbot-heartbeat", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float = 5.0) -> None:
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def update_config(self, **changes: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in changes:
                self._enabled = bool(changes["enabled"])
            if "url" in changes:
                raw = str(changes["url"] or "").strip()
                self._url = validate_ping_url(raw) if raw else ""
            if "interval_min" in changes:
                try:
                    self._interval = max(1, min(1440, int(changes["interval_min"])))
                except (TypeError, ValueError):
                    pass
            if hasattr(self, "_wake"):
                self._wake.set()  # apply at once (e.g. ping right after enabling)
            return {"enabled": self._enabled, "url": self._url, "interval_min": self._interval}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"enabled": self._enabled, "url": self._url, "interval_min": self._interval, **self._last}

    def ping_now(self) -> tuple[bool, str]:
        """One ping regardless of health (the panel's "Test" button). Returns (ok, detail)."""
        with self._lock:
            url = self._url
        if not url:
            return False, "no URL"
        return self._ping(url)

    def _ping(self, url: str) -> tuple[bool, str]:
        req = urllib.request.Request(url, headers={"User-Agent": self._ua}, method="GET")
        try:
            with self._open(req, timeout=10) as resp:
                code = int(getattr(resp, "status", 200))
            ok, detail = 200 <= code < 300, f"HTTP {code}"
        except urllib.error.HTTPError as exc:
            ok, detail = False, f"HTTP {exc.code}"
        except (urllib.error.URLError, OSError, ValueError) as exc:
            ok, detail = False, str(getattr(exc, "reason", exc))[:120]
        with self._lock:
            self._last = {"at": time.time(), "ok": ok, "detail": detail}
        if not ok:
            self._logger.warning("Heartbeat ping to %s failed: %s", url_host(url), detail)
        return ok, detail

    def tick(self) -> bool:
        """One scheduling round: ping when enabled and healthy. Returns True when a ping was sent."""
        with self._lock:
            enabled, url = self._enabled, self._url
        if not (enabled and url):
            return False
        try:
            healthy = bool(self._healthy())
        except Exception as exc:  # a failing health probe means "not healthy"
            self._logger.debug("Health probe failed: %s", exc)
            healthy = False
        if not healthy:
            self._logger.info("Heartbeat skipped: the bot or qBittorrent is not healthy.")
            return False
        self._ping(url)
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            self.tick()
            with self._lock:
                wait = self._interval * 60
            self._wake.clear()
            self._wake.wait(wait)
