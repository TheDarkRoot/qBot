"""Per-person settings (v2.31), kept in state.json under "user_prefs":
    {"<user id>": {"category": str, "daily_limit": int, "daily_gb": float, "notify_done": bool}}

* category     — set by an admin: what this person adds goes to this qBittorrent category (and so to
                 its folder); empty = the usual choice in the add dialog.
* daily_limit  — set by an admin: torrents per day for this person (0 = no limit); missing = the
                 global limit of Settings → Users.
* daily_gb     — set by an admin: gigabytes per day for this person (0 = no limit); missing = global.
* notify_done  — set by the person in /me: tell me when my torrents finish (default on).
"""

from __future__ import annotations

from typing import Any

STATE_KEY = "user_prefs"
_TYPES: dict[str, type] = {"category": str, "daily_limit": int, "daily_gb": float, "notify_done": bool}
MAX_CATEGORY_LEN = 100


def _load(state: Any) -> dict[str, dict[str, Any]]:
    raw = state.get(STATE_KEY) if state is not None else None
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)}


def _clean(field: str, value: Any) -> Any:
    kind = _TYPES[field]
    if kind is bool:
        return bool(value)
    if kind is str:
        return str(value or "").strip()[:MAX_CATEGORY_LEN]
    try:
        num = kind(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field}: not a number") from None
    if num != num or num < 0:   # NaN or negative
        raise ValueError(f"{field}: must be 0 or more")
    return min(num, 100_000)


def get(state: Any, user_id: int) -> dict[str, Any]:
    entry = _load(state).get(str(int(user_id))) or {}
    return {k: v for k, v in entry.items() if k in _TYPES}


def update(state: Any, user_id: int, **changes: Any) -> dict[str, Any]:
    """Change fields of one person; a value of None removes the field (back to the default)."""
    if state is None or not user_id:
        return {}
    data = _load(state)
    key = str(int(user_id))
    entry = {k: v for k, v in (data.get(key) or {}).items() if k in _TYPES}
    for field, value in changes.items():
        if field not in _TYPES:
            raise KeyError(field)
        if value is None:
            entry.pop(field, None)
        else:
            entry[field] = _clean(field, value)
    if entry:
        data[key] = entry
    else:
        data.pop(key, None)
    state.set(STATE_KEY, data, durable=True)
    return entry


def notify_done(state: Any, user_id: int) -> bool:
    return bool(get(state, user_id).get("notify_done", True))


def category(state: Any, user_id: int) -> str:
    return str(get(state, user_id).get("category") or "")
