"""Torrent requests from read-only users that wait for an admin's approval.

Kept in state.json under "add_requests":
    {request id: {"uid": int, "kind": "links" | "file", "label": str, "links": [...],
                  "file_id": str, "filename": str, "at": epoch}}
A .torrent file is not stored: only Telegram's file_id, which the bot can download again on approval.
"""

from __future__ import annotations

import secrets
import time
from typing import Any

STATE_KEY = "add_requests"
MAX_PENDING = 50             # all users together
MAX_PER_USER = 5
MAX_AGE_SEC = 7 * 24 * 3600.0


def _load(state: Any, now: float | None = None) -> dict[str, dict[str, Any]]:
    raw = state.get(STATE_KEY) if state is not None else None
    if not isinstance(raw, dict):
        return {}
    now = time.time() if now is None else now
    return {rid: v for rid, v in raw.items()
            if isinstance(v, dict) and now - float(v.get("at") or 0) < MAX_AGE_SEC}


def pending_for(state: Any, user_id: int, now: float | None = None) -> int:
    return sum(1 for v in _load(state, now).values() if int(v.get("uid") or 0) == int(user_id))


def create(state: Any, user_id: int, kind: str, label: str, links: list[str] | None = None,
           file_id: str = "", filename: str = "", now: float | None = None) -> str | None:
    """Store a request; None when this person (or everyone together) already has too many waiting."""
    if state is None:
        return None
    now = time.time() if now is None else now
    data = _load(state, now)
    if len(data) >= MAX_PENDING or pending_for(state, user_id, now) >= MAX_PER_USER:
        return None
    rid = secrets.token_hex(4)
    while rid in data:
        rid = secrets.token_hex(4)
    data[rid] = {"uid": int(user_id), "kind": "file" if kind == "file" else "links", "label": str(label)[:120],
                 "links": [str(x) for x in (links or [])][:10], "file_id": str(file_id), "filename": str(filename)[:120],
                 "at": now}
    state.set(STATE_KEY, data, durable=True)
    return rid


def get(state: Any, rid: str) -> dict[str, Any] | None:
    entry = _load(state).get(str(rid))
    return dict(entry) if entry else None


def close(state: Any, rid: str) -> dict[str, Any] | None:
    """Remove a request and return it (None when it was already handled or has expired)."""
    data = _load(state)
    entry = data.pop(str(rid), None)
    if entry is not None or len(data) != len(state.get(STATE_KEY) or {}):
        state.set(STATE_KEY, data, durable=True)
    return entry
