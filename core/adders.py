"""Who added which torrent through the bot, so that person hears when it finishes.

Kept in state.json under "torrent_adders": {info hash (lower-case hex): {"uid": int, "at": epoch}}.
Entries are removed when the finish notice is sent and expire after MAX_AGE_SEC otherwise.
"""

from __future__ import annotations

import base64
import re
import time
from collections.abc import Iterable
from typing import Any

STATE_KEY = "torrent_adders"
MAX_ENTRIES = 500
MAX_AGE_SEC = 60 * 24 * 3600.0

_BTIH_RE = re.compile(r"xt=urn:btih:([0-9a-fA-F]{40}|[A-Za-z2-7]{32})(?=$|&)")


def normalize_hash(value: str) -> str:
    """40-char hex or 32-char base32 info hash -> lower-case hex ("" when neither)."""
    value = (value or "").strip()
    if re.fullmatch(r"[0-9a-fA-F]{40}", value):
        return value.lower()
    if re.fullmatch(r"[A-Za-z2-7]{32}", value):
        try:
            return base64.b32decode(value.upper()).hex()
        except ValueError:
            return ""
    return ""


def hashes_from_links(links: Iterable[str]) -> list[str]:
    out: list[str] = []
    for link in links:
        m = _BTIH_RE.search(link or "")
        h = normalize_hash(m.group(1)) if m else ""
        if h and h not in out:
            out.append(h)
    return out


def _load(state: Any) -> dict[str, dict[str, Any]]:
    raw = state.get(STATE_KEY) if state is not None else None
    return raw if isinstance(raw, dict) else {}


def record(state: Any, hashes: Iterable[str], user_id: int, now: float | None = None) -> None:
    if state is None:
        return
    now = time.time() if now is None else now
    data = {h: v for h, v in _load(state).items() if isinstance(v, dict) and now - float(v.get("at") or 0) < MAX_AGE_SEC}
    changed = False
    for raw in hashes:
        h = normalize_hash(raw)
        if h:
            data[h] = {"uid": int(user_id), "at": now}
            changed = True
    if not changed:
        return
    if len(data) > MAX_ENTRIES:
        for old in sorted(data, key=lambda k: float(data[k].get("at") or 0))[: len(data) - MAX_ENTRIES]:
            del data[old]
    state.set(STATE_KEY, data)


def pop(state: Any, info_hash: str) -> int | None:
    """The user who added this torrent (and forget the entry), or None."""
    h = normalize_hash(info_hash)
    data = _load(state)
    entry = data.pop(h, None) if h else None
    if entry is None:
        return None
    state.set(STATE_KEY, data)
    try:
        return int(entry.get("uid") or 0) or None
    except (TypeError, ValueError):
        return None
