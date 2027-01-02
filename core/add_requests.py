"""Torrent requests from read-only users that wait for an admin's approval.

Kept in state.json under "add_requests":
    {request id: {"uid": int, "kind": "links" | "file", "label": str, "links": [...],
                  "file_id": str, "filename": str, "at": epoch, "msgs": {"<admin id>": message id}}}
A .torrent file is not stored: only Telegram's file_id, which the bot can download again on approval.
"msgs" remembers the request message each admin got, so all of them can be updated once one admin
decides (v2.31). Requests that wait longer than MAX_AGE_SEC are taken out by expire(), and the person
who asked is told.
"""

from __future__ import annotations

import secrets
import time
from typing import Any

STATE_KEY = "add_requests"
MAX_PENDING = 50             # all users together
MAX_PER_USER = 5
MAX_AGE_SEC = 7 * 24 * 3600.0


def _raw(state: Any) -> dict[str, dict[str, Any]]:
    raw = state.get(STATE_KEY) if state is not None else None
    if not isinstance(raw, dict):
        return {}
    return {str(rid): v for rid, v in raw.items() if isinstance(v, dict)}


def _load(state: Any, now: float | None = None) -> dict[str, dict[str, Any]]:
    """The requests that are still waiting (expired ones are left for expire() to report)."""
    now = time.time() if now is None else now
    return {rid: v for rid, v in _raw(state).items() if now - float(v.get("at") or 0) < MAX_AGE_SEC}


def pending_for(state: Any, user_id: int, now: float | None = None) -> int:
    return sum(1 for v in _load(state, now).values() if int(v.get("uid") or 0) == int(user_id))


def pending_count(state: Any) -> int:
    return len(_load(state))


def pending(state: Any, user_id: int | None = None, now: float | None = None) -> list[tuple[str, dict[str, Any]]]:
    """Waiting requests, oldest first; only this person's when user_id is given."""
    items = [(rid, dict(v)) for rid, v in _load(state, now).items()
             if user_id is None or int(v.get("uid") or 0) == int(user_id)]
    return sorted(items, key=lambda kv: float(kv[1].get("at") or 0))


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
    raw = _raw(state)
    raw[rid] = {"uid": int(user_id), "kind": "file" if kind == "file" else "links", "label": str(label)[:120],
                "links": [str(x) for x in (links or [])][:10], "file_id": str(file_id), "filename": str(filename)[:120],
                "at": now, "msgs": {}}
    state.set(STATE_KEY, raw, durable=True)
    return rid


def set_messages(state: Any, rid: str, msgs: dict[int, int]) -> None:
    """Remember which message each admin got for this request."""
    raw = _raw(state)
    if str(rid) in raw:
        raw[str(rid)]["msgs"] = {str(int(k)): int(v) for k, v in msgs.items() if v}
        state.set(STATE_KEY, raw, durable=True)


def get(state: Any, rid: str) -> dict[str, Any] | None:
    entry = _load(state).get(str(rid))
    return dict(entry) if entry else None


def close(state: Any, rid: str, user_id: int | None = None) -> dict[str, Any] | None:
    """Remove a waiting request and return it (None when it was already handled or has expired).
    With user_id, only that person's own request is closed (cancelled from /me)."""
    raw = _raw(state)
    entry = _load(state).get(str(rid))
    if entry is None or (user_id is not None and int(entry.get("uid") or 0) != int(user_id)):
        return None
    raw.pop(str(rid), None)
    state.set(STATE_KEY, raw, durable=True)
    return entry


def expire(state: Any, now: float | None = None) -> list[tuple[str, dict[str, Any]]]:
    """Take out the requests that waited longer than MAX_AGE_SEC and return them."""
    if state is None:
        return []
    now = time.time() if now is None else now
    raw = _raw(state)
    old = [(rid, v) for rid, v in raw.items() if now - float(v.get("at") or 0) >= MAX_AGE_SEC]
    if old:
        for rid, _v in old:
            raw.pop(rid, None)
        state.set(STATE_KEY, raw, durable=True)
    return old


def admin_messages(entry: dict[str, Any]) -> dict[int, int]:
    msgs = entry.get("msgs") if isinstance(entry.get("msgs"), dict) else {}
    out: dict[int, int] = {}
    for k, v in (msgs or {}).items():
        try:
            out[int(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out
