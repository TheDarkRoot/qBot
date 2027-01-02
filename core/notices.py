"""The WebUI's bell: every alert the bot sends is also kept here, whether Telegram can be reached or not."""

from __future__ import annotations

import html
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from core import localize

KEEP = 100
STATE_KEY = "web_notices"
_SEEN_KEY = "web_notices_seen"
_GONE_KEY = "web_notices_gone"
_TAG = re.compile(r"<[^>]+>")


class NoticeLog:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: list[dict[str, Any]] = []
        self._state: Any = None
        self.on_new: Callable[[], None] | None = None   # the WebUI's web push listens here

    def attach(self, state: Any) -> None:
        """Keep the list in state.json from now on."""
        with self._lock:
            self._state = state
            raw = state.get(STATE_KEY)
            old = [r for r in raw if isinstance(r, dict) and isinstance(r.get("id"), int)] if isinstance(raw, list) else []
            shift = old[-1]["id"] if old else 0
            self._rows = (old + [{**r, "id": r["id"] + shift} for r in self._rows])[-KEEP:]

    def add(self, text: str, critical: bool = False, page: str = "") -> None:
        """One alert (Telegram HTML); called once per alert, not once per language."""
        if not localize.first_group():
            return
        plain = re.sub(r"\n{3,}", "\n\n", html.unescape(_TAG.sub("", str(text or "")))).strip()[:1200]
        if not plain:
            return
        with self._lock:
            last = self._rows[-1]["id"] if self._rows else 0
            self._rows = [*self._rows, {"id": last + 1, "t": int(time.time()), "x": plain, "c": bool(critical), "p": page}][-KEEP:]
            if self._state is not None:
                self._state.set(STATE_KEY, self._rows)
        if self.on_new is not None:
            self.on_new()

    def rows(self, after: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._rows if r["id"] > after]

    def seen(self, uid: int) -> int:
        with self._lock:
            raw = self._state.get(_SEEN_KEY) if self._state is not None else None
        return int((raw or {}).get(str(uid), 0)) if isinstance(raw, dict) else 0

    def mark_seen(self, uid: int, number: int) -> None:
        with self._lock:
            if self._state is None:
                return
            raw = self._state.get(_SEEN_KEY)
            kept = raw if isinstance(raw, dict) else {}
            top = self._rows[-1]["id"] if self._rows else 0
            kept[str(uid)] = max(int(kept.get(str(uid), 0)), min(int(number), top))
            self._state.set(_SEEN_KEY, kept)

    def gone(self, uid: int) -> dict[str, Any]:
        """What an account has cleared: everything up to a number, and single ones after it."""
        with self._lock:
            raw = self._state.get(_GONE_KEY) if self._state is not None else None
            one = raw.get(str(uid)) if isinstance(raw, dict) else None
        good = one if isinstance(one, dict) else {}
        return {"upto": int(good.get("upto") or 0), "ids": [i for i in good.get("ids") or [] if isinstance(i, int)]}

    def set_gone(self, uid: int, upto: int, ids: list[int]) -> None:
        with self._lock:
            if self._state is None:
                return
            raw = self._state.get(_GONE_KEY)
            kept = dict(raw) if isinstance(raw, dict) else {}
            top, first = (self._rows[-1]["id"], self._rows[0]["id"]) if self._rows else (0, 0)
            upto = max(0, min(upto, top))
            kept[str(uid)] = {"upto": upto, "ids": sorted({i for i in ids if max(upto, first - 1) < i <= top})}
            self._state.set(_GONE_KEY, kept)


LOG = NoticeLog()
