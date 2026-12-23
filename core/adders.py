"""Who added which torrent through the bot: finish notices, "My torrents" and per-user limits.

Kept in state.json under "torrent_adders":
    {info hash (lower-case hex): {"uid": int, "at": epoch, "notified": bool, "gone_at": epoch}}
An entry stays while the torrent exists in qBittorrent, so a user can still see "their" torrents after
the finish notice was sent. prune() forgets a torrent only after it has been missing for a day
("gone_at"), so a list that is incomplete while qBittorrent starts up loses nothing.
"""

from __future__ import annotations

import base64
import re
import time
from collections.abc import Iterable
from datetime import datetime
from typing import Any

STATE_KEY = "torrent_adders"
COUNTS_KEY = "add_counts"
MAX_ENTRIES = 2000
PRUNE_GRACE_SEC = 24 * 3600.0     # a just-added torrent may not be listed by qBittorrent yet
GONE_GRACE_SEC = 24 * 3600.0      # forget a torrent only after it has been missing this long
DAILY_LIMITS = (0, 3, 5, 10, 20)  # Settings → Users cycles through these (0 = no limit)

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
    if not isinstance(raw, dict):
        return {}
    return {h: v for h, v in raw.items() if isinstance(v, dict)}


def _uid(entry: dict[str, Any] | None) -> int | None:
    try:
        return int((entry or {}).get("uid") or 0) or None
    except (TypeError, ValueError):
        return None


def record(state: Any, hashes: Iterable[str], user_id: int, now: float | None = None) -> None:
    if state is None or not user_id:
        return
    now = time.time() if now is None else now
    data = _load(state)
    changed = False
    for raw in hashes:
        h = normalize_hash(raw)
        if h:
            data[h] = {"uid": int(user_id), "at": now, "notified": False}
            changed = True
    if not changed:
        return
    if len(data) > MAX_ENTRIES:
        for old in sorted(data, key=lambda k: float(data[k].get("at") or 0))[: len(data) - MAX_ENTRIES]:
            del data[old]
    state.set(STATE_KEY, data)


def owner(state: Any, info_hash: str) -> int | None:
    """Who added this torrent through the bot (None when unknown)."""
    return _uid(_load(state).get(normalize_hash(info_hash)))


def owned_by(state: Any, user_id: int) -> set[str]:
    """The hashes of the torrents this person added."""
    return {h for h, v in _load(state).items() if _uid(v) == int(user_id)}


def take_notice(state: Any, info_hash: str) -> int | None:
    """The user to tell that this torrent finished, once (the entry itself is kept for "My torrents")."""
    h = normalize_hash(info_hash)
    data = _load(state)
    entry = data.get(h) if h else None
    if entry is None or entry.get("notified"):
        return None
    entry["notified"] = True
    state.set(STATE_KEY, data)
    return _uid(entry)


def prune(state: Any, present: Iterable[str], now: float | None = None) -> int:
    """Forget torrents that have been missing from qBittorrent for a day; returns how many.

    A torrent is first marked as missing ("gone_at") and dropped only when it is still missing
    GONE_GRACE_SEC later, so a partial list (qBittorrent starting up) does not lose anyone's torrents.
    """
    if state is None:
        return 0
    now = time.time() if now is None else now
    keep = {normalize_hash(h) for h in present}
    data = _load(state)
    gone: list[str] = []
    changed = False
    for h, v in data.items():
        if h in keep:
            if "gone_at" in v:
                del v["gone_at"]
                changed = True
            continue
        if now - float(v.get("at") or 0) <= PRUNE_GRACE_SEC:
            continue
        since = float(v.get("gone_at") or 0)
        if not since:
            v["gone_at"] = now
            changed = True
        elif now - since > GONE_GRACE_SEC:
            gone.append(h)
    for h in gone:
        del data[h]
    if gone or changed:
        state.set(STATE_KEY, data)
    return len(gone)


def added_since(state: Any, user_id: int, since: float) -> list[str]:
    """Hashes this person added through the bot at or after `since` (epoch)."""
    return [h for h, v in _load(state).items() if _uid(v) == int(user_id) and float(v.get("at") or 0) >= since]


def start_of_today(now: float | None = None) -> float:
    dt = datetime.fromtimestamp(time.time() if now is None else now)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


# ---- daily limit -----------------------------------------------------------------------------------

def _today(now: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if now is None else now).strftime("%Y-%m-%d")


def added_today(state: Any, user_id: int, now: float | None = None) -> int:
    raw = state.get(COUNTS_KEY) if state is not None else None
    entry = raw.get(str(int(user_id))) if isinstance(raw, dict) else None
    if not isinstance(entry, dict) or entry.get("day") != _today(now):
        return 0
    try:
        return max(0, int(entry.get("n") or 0))
    except (TypeError, ValueError):
        return 0


def count_add(state: Any, user_id: int, amount: int = 1, now: float | None = None) -> int:
    """Count torrents added today by this person; returns the new total. Old days are dropped."""
    if state is None or not user_id:
        return 0
    day = _today(now)
    raw = state.get(COUNTS_KEY)
    data = {k: v for k, v in raw.items() if isinstance(v, dict) and v.get("day") == day} if isinstance(raw, dict) else {}
    total = added_today(state, user_id, now) + max(0, int(amount))
    data[str(int(user_id))] = {"day": day, "n": total}
    state.set(COUNTS_KEY, data)
    return total
