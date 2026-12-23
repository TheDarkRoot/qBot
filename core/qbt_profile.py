"""qBittorrent settings sized for the router's memory ("router profile").

Connection and queue limits that are fine on a PC can exhaust a router with 128-512 MB of RAM. A
profile sets a handful of qBittorrent preferences; only keys the running qBittorrent reports are
sent, and the previous values are kept so the change can be undone with one tap.
"""

from __future__ import annotations

from typing import Any

# Preference values per profile (qBittorrent WebUI API names).
PROFILES: dict[str, dict[str, Any]] = {
    "low": {
        "queueing_enabled": True,
        "max_active_downloads": 2,
        "max_active_uploads": 3,
        "max_active_torrents": 5,
        "max_connec": 150,
        "max_connec_per_torrent": 40,
        "max_uploads": 15,
        "max_uploads_per_torrent": 4,
        "async_io_threads": 4,
        "checking_memory_use": 16,
        "disk_cache": 16,
    },
    "medium": {
        "queueing_enabled": True,
        "max_active_downloads": 3,
        "max_active_uploads": 5,
        "max_active_torrents": 8,
        "max_connec": 300,
        "max_connec_per_torrent": 80,
        "max_uploads": 30,
        "max_uploads_per_torrent": 6,
        "async_io_threads": 8,
        "checking_memory_use": 32,
        "disk_cache": 64,
    },
    "high": {
        "queueing_enabled": True,
        "max_active_downloads": 5,
        "max_active_uploads": 8,
        "max_active_torrents": 12,
        "max_connec": 500,
        "max_connec_per_torrent": 100,
        "max_uploads": 50,
        "max_uploads_per_torrent": 8,
        "async_io_threads": 10,
        "checking_memory_use": 64,
        "disk_cache": -1,
    },
}
PROFILE_ORDER = ("low", "medium", "high")
STATE_KEY = "qbt_profile_backup"


def recommended_profile(mem_total_bytes: int) -> str:
    mb = mem_total_bytes / (1024 * 1024)
    if mb <= 0:
        return "medium"
    if mb <= 384:
        return "low"
    if mb <= 1536:
        return "medium"
    return "high"


def changes_for(profile: str, current: dict[str, Any]) -> dict[str, Any]:
    """The preferences that differ from the profile (only keys this qBittorrent knows)."""
    target = PROFILES.get(profile, {})
    return {k: v for k, v in target.items() if k in current and current.get(k) != v}


def apply_profile(qbt: Any, state: Any, profile: str) -> dict[str, Any]:
    """Set the profile; returns the values that changed. The old values are saved for undo."""
    current = qbt.get_preferences() or {}
    changes = changes_for(profile, current)
    if not changes:
        return {}
    if state is not None:
        state.set(STATE_KEY, {"profile": profile, "previous": {k: current[k] for k in changes}}, durable=True)
    qbt.set_preferences(changes)
    return changes


def undo(qbt: Any, state: Any) -> dict[str, Any]:
    saved = state.get(STATE_KEY) if state is not None else None
    previous = saved.get("previous") if isinstance(saved, dict) else None
    if not isinstance(previous, dict) or not previous:
        return {}
    qbt.set_preferences(previous)
    state.set(STATE_KEY, None, durable=True)
    return dict(previous)
