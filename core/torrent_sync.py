"""Incremental torrent list from qBittorrent's /api/v2/sync/maindata.

The background notifier looks at every torrent every 30 seconds. Downloading the full list each
time (/torrents/info) costs CPU and memory on a router with hundreds of torrents. sync/maindata only
returns what changed since the last response id (`rid`); this class merges those changes into a
local copy and hands out the same list of complete torrent dicts that /torrents/info would.

Any surprise (an error, an unexpected answer, a client without the endpoint) falls back to a full
/torrents/info read and resets the incremental state, so correctness never depends on the diff.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from api.qbittorrent import QBittorrentError


class TorrentSync:
    """Thread-safe merged view of sync/maindata; `torrents()` returns fresh copies."""

    def __init__(self, qbt: Any, full_refresh_every: int = 120) -> None:
        self._qbt = qbt
        self._lock = threading.Lock()
        self._rid = 0
        self._torrents: dict[str, dict[str, Any]] = {}
        self._polls = 0
        self._full_every = max(1, int(full_refresh_every))  # periodic full resync guards against drift
        self._incremental = callable(getattr(qbt, "sync_maindata", None))
        self._logger = logging.getLogger("qbot.sync")

    @property
    def incremental(self) -> bool:
        return self._incremental

    def reset(self) -> None:
        with self._lock:
            self._rid = 0
            self._torrents.clear()

    def torrents(self) -> list[dict[str, Any]]:
        """Current torrents (each with "hash"); raises QBittorrentError when qBittorrent is unreachable."""
        if not self._incremental:
            return list(self._qbt.get_torrents())
        with self._lock:
            self._polls += 1
            if self._polls % self._full_every == 0:
                self._rid = 0
            rid = self._rid
        try:
            data = self._qbt.sync_maindata(rid)
        except QBittorrentError:
            self.reset()
            raise
        if not isinstance(data, dict) or "rid" not in data:
            self._logger.debug("sync/maindata gave an unexpected answer; using /torrents/info")
            self.reset()
            return list(self._qbt.get_torrents())
        with self._lock:
            return self._merge(data)

    def _merge(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        if data.get("full_update") or self._rid == 0:
            self._torrents.clear()
        for t_hash, fields in (data.get("torrents") or {}).items():
            if not isinstance(fields, dict):
                continue
            entry = self._torrents.setdefault(str(t_hash), {"hash": str(t_hash)})
            entry.update(fields)
            entry["hash"] = str(t_hash)
        for t_hash in data.get("torrents_removed") or []:
            self._torrents.pop(str(t_hash), None)
        try:
            self._rid = int(data["rid"])
        except (TypeError, ValueError):
            self._rid = 0
        return [dict(t) for t in self._torrents.values()]
