"""When the next episode of a followed series is on (TVmaze, CC BY-SA; no key needed)."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from html import unescape
from typing import Any
from urllib.parse import urlencode

from core.library import ask_json

STATE_KEY = "shows_info"
FRESH_SEC, RETRY_SEC = 12 * 3600, 1800
FAILED_SEC = 120.0     # without a connection the page does not ask again and again
SITE = "https://api.tvmaze.com"


def _episode(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not raw.get("airdate"):
        return None
    return {"s": int(raw.get("season") or 0), "e": int(raw.get("number") or 0), "n": str(raw.get("name") or "")[:120],
            "day": str(raw["airdate"])[:10], "at": str(raw.get("airstamp") or "")[:32]}


def _line(show: dict[str, Any]) -> dict[str, Any]:
    about = unescape(re.sub(r"<[^>]+>", "", str(show.get("summary") or ""))).strip()
    return {"tv": int(show.get("id") or 0), "t": str(show.get("name") or "")[:120], "th": str((show.get("image") or {}).get("medium") or ""),
            "w": str(show.get("url") or ""), "y": str(show.get("premiered") or "")[:4], "st": str(show.get("status") or ""), "d": about[:300]}


def search(text: str) -> list[dict[str, Any]]:
    found = ask_json(f"{SITE}/search/shows?" + urlencode({"q": text}))
    return [_line(r["show"]) for r in found[:10] if isinstance(r, dict) and isinstance(r.get("show"), dict)] if isinstance(found, list) else []


class Shows:
    def __init__(self, state: Any, stopped: Callable[[], bool]) -> None:
        self._state, self._stopped = state, stopped
        self._lock = threading.Lock()
        self.busy = False
        self._failed = -FAILED_SEC   # when the service could not be asked last

    def info(self) -> dict[str, dict[str, Any]]:
        raw = self._state.get(STATE_KEY) if self._state is not None else None
        return dict(raw) if isinstance(raw, dict) else {}

    def old(self, shows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Those whose dates were not asked for lately."""
        known, now = self.info(), time.time()
        return [s for s in shows if now - float((known.get(s["id"]) or {}).get("at") or 0) > (FRESH_SEC if (known.get(s["id"]) or {}).get("tv") else RETRY_SEC)]

    def pick(self, show_id: str, tv: int) -> None:
        """The person says which series it is."""
        known = self.info()
        known[show_id] = {"tv": tv, "at": 0}
        self._state.set(STATE_KEY, known)
        self._failed = -FAILED_SEC

    def failed(self) -> bool:
        return time.monotonic() - self._failed < FAILED_SEC

    def refresh(self, shows: list[dict[str, Any]], keep: set[str]) -> None:
        with self._lock:
            if self.busy:
                return
            self.busy = True
        try:
            for show in shows:
                if self._stopped():
                    return
                tv = int((self.info().get(show["id"]) or {}).get("tv") or 0)
                query = "embed[]=nextepisode&embed[]=previousepisode"
                try:
                    data = ask_json(f"{SITE}/shows/{tv}?{query}" if tv else f"{SITE}/singlesearch/shows?{urlencode({'q': show['name']})}&{query}")
                except (OSError, ValueError):
                    self._failed = time.monotonic()   # no connection, or too many questions
                    return
                row: dict[str, Any] = {"at": time.time()}
                if isinstance(data, dict):
                    more = data.get("_embedded") or {}
                    row = {**row, **_line(data), "next": _episode(more.get("nextepisode")), "prev": _episode(more.get("previousepisode"))}
                known = {k: v for k, v in self.info().items() if k in keep}
                known[show["id"]] = row
                self._state.set(STATE_KEY, known)
                time.sleep(0.6)
        finally:
            self.busy = False
