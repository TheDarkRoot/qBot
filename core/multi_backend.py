"""Run qBittorrent and Transmission at the same time behind one object (v2.34.2).

MultiBackend holds the enabled torrent clients and exposes the same method surface qBot calls on a single
client, so the handlers do not change. Listings from every client are merged and each torrent is tagged
with its ``source``; per-torrent operations are routed to the client that holds the hash; adding a torrent
picks a client (a ``source`` argument, or the primary by default). Anything not overridden here falls back
to the primary client.

It is used only when two or more backends are enabled; with one backend qBot uses that client directly, so
single-client setups are completely unaffected.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from api.qbittorrent import QBittorrentError
from core.backends import Capabilities

_logger = logging.getLogger("qbot.api")

# Methods that take a hashes argument first and return nothing: routed per source.
_HASH_CONTROL = (
    "pause_torrents", "resume_torrents", "recheck_torrents", "reannounce_torrents",
    "set_location", "set_category", "top_priority", "bottom_priority",
    "increase_priority", "decrease_priority",
)


class MultiBackend:
    """A torrent client made of several real clients, keyed by source name."""

    def __init__(self, clients: dict[str, Any], primary: str) -> None:
        if primary not in clients:
            primary = next(iter(clients))
        self._clients = clients
        self._primary_name = primary
        self._index: dict[str, str] = {}   # torrent hash -> source name
        self.multi_source = True

    # ---- basics ----

    @property
    def primary(self) -> Any:
        return self._clients[self._primary_name]

    @property
    def sources(self) -> list[str]:
        return list(self._clients)

    @property
    def capabilities(self) -> Capabilities:
        return self.primary.capabilities

    def caps_for(self, source: str) -> Capabilities:
        return self._clients[source].capabilities

    def source_caps(self, torrent_hash: str) -> Capabilities:
        return self._clients.get(self._index.get(str(torrent_hash), self._primary_name), self.primary).capabilities

    @property
    def is_v5(self) -> bool:
        return bool(getattr(self.primary, "is_v5", True))

    def __getattr__(self, name: str) -> Any:
        # Only reached for attributes not defined above; forward them to the primary client (login state,
        # version, connection info, RSS/search, …). sync_maindata is withheld on purpose, so the sync
        # layer falls back to the merged full get_torrents() instead of going incremental for one client.
        if name == "sync_maindata" or name.startswith("__"):
            raise AttributeError(name)
        clients = self.__dict__.get("_clients")
        if not clients:
            raise AttributeError(name)
        return getattr(clients[self.__dict__["_primary_name"]], name)

    # ---- login across all clients ----

    def login(self) -> None:
        errors = []
        for src, client in self._clients.items():
            try:
                client.login()
            except QBittorrentError as exc:
                errors.append((src, exc))
                _logger.warning("Backend %s failed to log in: %s", src, exc)
        if len(errors) == len(self._clients):   # every client failed
            raise errors[0][1]

    def retry_login(self) -> None:
        self.login()

    # ---- routing helpers ----

    @staticmethod
    def _as_list(hashes: str | Iterable[str]) -> list[str]:
        if isinstance(hashes, str):
            return [h.strip() for h in hashes.split("|") if h.strip()]
        return [str(h).strip() for h in hashes if str(h).strip()]

    def _source_of(self, torrent_hash: str) -> str:
        src = self._index.get(str(torrent_hash))
        if src is not None:
            return src
        for name, client in self._clients.items():   # unknown hash: ask each client once
            try:
                if client.get_torrent(torrent_hash):
                    self._index[str(torrent_hash)] = name
                    return name
            except QBittorrentError:
                continue
        return self._primary_name

    def _group_by_source(self, hashes: str | Iterable[str]) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for h in self._as_list(hashes):
            groups.setdefault(self._source_of(h), []).append(h)
        return groups

    # ---- listing (merged, source-tagged) ----

    def get_torrents(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        for name, client in self._clients.items():
            try:
                items = client.get_torrents(*args, **kwargs)
            except QBittorrentError as exc:
                _logger.warning("Backend %s listing failed: %s", name, exc)
                continue
            for t in items:
                t["source"] = name
                self._index[str(t.get("hash", ""))] = name
            merged.extend(items)
        sort = kwargs.get("sort", "added_on")
        reverse = kwargs.get("reverse", True)
        merged.sort(key=lambda t: t.get(sort, 0) if isinstance(t.get(sort), (int, float)) else 0, reverse=reverse)
        return merged

    def get_torrent(self, torrent_hash: str) -> dict[str, Any] | None:
        src = self._source_of(torrent_hash)
        t = self._clients[src].get_torrent(torrent_hash)
        if t is not None:
            t["source"] = src
        return t

    def get_torrent_trackers(self, torrent_hash: str) -> list[dict[str, Any]]:
        return self._clients[self._source_of(torrent_hash)].get_torrent_trackers(torrent_hash)

    def get_torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        return self._clients[self._source_of(torrent_hash)].get_torrent_files(torrent_hash)

    def get_torrent_peers(self, torrent_hash: str) -> dict[str, Any]:
        return self._clients[self._source_of(torrent_hash)].get_torrent_peers(torrent_hash)

    # ---- per-hash control, routed by source ----

    def _routed(self, method: str, hashes: str | Iterable[str], *args: Any, **kwargs: Any) -> None:
        for src, group in self._group_by_source(hashes).items():
            getattr(self._clients[src], method)(group, *args, **kwargs)

    def delete_torrents(self, hashes: str | Iterable[str], delete_files: bool = False) -> None:
        self._routed("delete_torrents", hashes, delete_files=delete_files)

    def force_start_torrents(self, hashes: str | Iterable[str], value: bool = True) -> None:
        self._routed("force_start_torrents", hashes, value=value)

    def add_tags(self, hashes: str | Iterable[str], tags: str | Iterable[str]) -> None:
        self._routed("add_tags", hashes, tags)

    def remove_tags(self, hashes: str | Iterable[str], tags: str | Iterable[str]) -> None:
        self._routed("remove_tags", hashes, tags)

    def set_torrent_download_limit(self, hashes: str | Iterable[str], limit_bytes_per_sec: int) -> None:
        self._routed("set_torrent_download_limit", hashes, limit_bytes_per_sec)

    def set_torrent_upload_limit(self, hashes: str | Iterable[str], limit_bytes_per_sec: int) -> None:
        self._routed("set_torrent_upload_limit", hashes, limit_bytes_per_sec)

    # single-hash operations
    def rename_torrent(self, torrent_hash: str, name: str) -> None:
        self._clients[self._source_of(torrent_hash)].rename_torrent(torrent_hash, name)

    def set_file_priority(self, torrent_hash: str, file_ids: Iterable[int], priority: int) -> None:
        self._clients[self._source_of(torrent_hash)].set_file_priority(torrent_hash, file_ids, priority)

    def add_trackers(self, torrent_hash: str, urls: Iterable[str]) -> None:
        self._clients[self._source_of(torrent_hash)].add_trackers(torrent_hash, urls)

    def export_torrent(self, torrent_hash: str) -> bytes:
        return self._clients[self._source_of(torrent_hash)].export_torrent(torrent_hash)

    # ---- adding: pick a client ----

    def _pick(self, source: str | None) -> Any:
        return self._clients[source] if source in self._clients else self.primary

    def add_magnet(self, urls: str, *args: Any, source: str | None = None, **kwargs: Any) -> bool:
        return bool(self._pick(source).add_magnet(urls, *args, **kwargs))

    def add_torrent_file(self, filename: str, content: bytes, *args: Any, source: str | None = None, **kwargs: Any) -> bool:
        return bool(self._pick(source).add_torrent_file(filename, content, *args, **kwargs))

    # ---- global aggregates ----

    def get_transfer_info(self) -> dict[str, Any]:
        totals = {"dl_info_speed": 0, "up_info_speed": 0, "dl_info_data": 0, "up_info_data": 0, "dht_nodes": 0}
        status = "disconnected"
        for client in self._clients.values():
            try:
                info = client.get_transfer_info()
            except QBittorrentError:
                continue
            for key in totals:
                totals[key] += int(info.get(key, 0) or 0)
            if info.get("connection_status") == "connected":
                status = "connected"
        return {**totals, "connection_status": status}

    def get_speed_limits_mode(self) -> bool:
        return any(c.get_speed_limits_mode() for c in self._clients.values())

    def toggle_speed_limits_mode(self) -> None:
        for client in self._clients.values():
            client.toggle_speed_limits_mode()

    def set_global_download_limit(self, limit_bytes_per_sec: int) -> None:
        for client in self._clients.values():
            client.set_global_download_limit(limit_bytes_per_sec)

    def set_global_upload_limit(self, limit_bytes_per_sec: int) -> None:
        for client in self._clients.values():
            client.set_global_upload_limit(limit_bytes_per_sec)

    # ---- per-source global settings (A.5): act on one client, not all ----

    def source_set_download_limit(self, source: str, limit_bytes_per_sec: int) -> None:
        self._clients[source].set_global_download_limit(limit_bytes_per_sec)

    def source_set_upload_limit(self, source: str, limit_bytes_per_sec: int) -> None:
        self._clients[source].set_global_upload_limit(limit_bytes_per_sec)

    def source_speed_limits_mode(self, source: str) -> bool:
        return bool(self._clients[source].get_speed_limits_mode())

    def source_toggle_speed_limits_mode(self, source: str) -> None:
        self._clients[source].toggle_speed_limits_mode()

    def source_transfer_info(self, source: str) -> dict[str, Any]:
        return self._clients[source].get_transfer_info()

    def get_categories(self) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for client in self._clients.values():
            try:
                merged.update(client.get_categories() or {})
            except QBittorrentError:
                continue
        return merged

    def get_tags(self) -> list[str]:
        tags: set[str] = set()
        for client in self._clients.values():
            try:
                tags.update(client.get_tags() or [])
            except QBittorrentError:
                continue
        return sorted(tags)


# pause/resume/recheck/reannounce/set_location/set_category/priorities share the same routed shape.
def _make_routed(method: str) -> Any:
    def _fn(self: MultiBackend, hashes: str | Iterable[str], *args: Any, **kwargs: Any) -> None:
        self._routed(method, hashes, *args, **kwargs)
    _fn.__name__ = method
    return _fn


for _m in _HASH_CONTROL:
    setattr(MultiBackend, _m, _make_routed(_m))
