"""Tell a media server (Jellyfin, Emby or Plex) to rescan its libraries when torrents finish.

Several torrents finishing close together cause one rescan: a refresh is requested and runs
DEBOUNCE_SEC later, collecting everything that finished meanwhile. The token is sent in a header,
never in the URL, so it does not end up in logs.
"""

from __future__ import annotations

import logging
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

KINDS = ("jellyfin", "emby", "plex")
KIND_LABELS = {"jellyfin": "Jellyfin", "emby": "Emby", "plex": "Plex"}
DEBOUNCE_SEC = 120.0


def validate_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("The address must start with http:// or https://")
    if parsed.query or parsed.fragment:
        raise ValueError("The address must not contain ? or #")
    return url


def build_request(kind: str, url: str, token: str) -> urllib.request.Request:
    base = validate_url(url)
    headers = {"User-Agent": "qBot", "Accept": "application/json"}
    if kind == "plex":
        headers["X-Plex-Token"] = token
        return urllib.request.Request(f"{base}/library/sections/all/refresh", headers=headers, method="GET")
    headers["X-Emby-Token"] = token
    headers["X-MediaBrowser-Token"] = token
    return urllib.request.Request(f"{base}/Library/Refresh", data=b"", headers=headers, method="POST")


class MediaRefresher:
    def __init__(self, cfg: dict[str, Any] | None = None, opener: Any = None) -> None:
        self._lock = threading.Lock()
        self._logger = logging.getLogger("qbot.media")
        self._opener = opener
        self._cfg: dict[str, Any] = {"enabled": False, "kind": "jellyfin", "url": "", "token": ""}
        self._timer: threading.Timer | None = None
        self._last: dict[str, Any] = {"at": 0.0, "ok": None, "detail": ""}
        self.update_config(**(cfg or {}))

    def update_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._cfg["enabled"] = bool(kwargs["enabled"])
            if "kind" in kwargs and str(kwargs["kind"]) in KINDS:
                self._cfg["kind"] = str(kwargs["kind"])
            if "url" in kwargs:
                self._cfg["url"] = str(kwargs["url"] or "")
            if "token" in kwargs:
                self._cfg["token"] = str(kwargs["token"] or "")
            return dict(self._cfg)

    def config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._cfg)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._last)

    def ready(self) -> bool:
        cfg = self.config()
        return bool(cfg["enabled"] and cfg["url"] and cfg["token"])

    def request_refresh(self, *_torrent: Any) -> None:
        """Called when a torrent finishes: one rescan DEBOUNCE_SEC later for everything until then."""
        if not self.ready():
            return
        with self._lock:
            if self._timer is not None:
                return
            timer = threading.Timer(DEBOUNCE_SEC, self._timer_fired)
            timer.daemon = True
            timer.name = "qbot-media-refresh"
            self._timer = timer
            timer.start()

    def _timer_fired(self) -> None:
        with self._lock:
            self._timer = None
        self.refresh_now()

    def refresh_now(self) -> tuple[bool, str]:
        cfg = self.config()
        if not cfg["url"] or not cfg["token"]:
            return False, "not configured"
        try:
            req = build_request(cfg["kind"], cfg["url"], cfg["token"])
            open_fn = self._opener.open if self._opener is not None else urllib.request.urlopen
            kwargs: dict[str, Any] = {"timeout": 10}
            if self._opener is None and req.full_url.startswith("https://"):
                kwargs["context"] = ssl.create_default_context()
            with open_fn(req, **kwargs) as resp:
                code = int(getattr(resp, "status", 200) or 200)
            ok, detail = 200 <= code < 300, f"HTTP {code}"
        except urllib.error.HTTPError as exc:
            ok, detail = False, f"HTTP {exc.code}" + (" (token rejected)" if exc.code in (401, 403) else "")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            ok, detail = False, str(getattr(exc, "reason", exc))[:120]
        with self._lock:
            self._last = {"at": time.time(), "ok": ok, "detail": detail}
        if ok:
            self._logger.info("Asked %s to rescan its libraries.", KIND_LABELS.get(cfg["kind"], cfg["kind"]))
        else:
            self._logger.warning("Media server rescan failed: %s", detail)
        return ok, detail

    def cancel(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
