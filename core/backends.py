"""Torrent-backend abstraction (v2.34).

qBot talks to a torrent client through one small contract so a second client (Transmission) can be added
without rewriting the handlers. Each backend declares which optional features it supports; the UI hides
what a backend cannot do rather than faking it — qBot's behaviour follows the client that is in use.

This module is deliberately import-light: it must not import the backends at module load (that would make
a cycle, since each backend imports ``Capabilities`` from here). ``build_backend`` imports lazily.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class BackendError(Exception):
    """Raised when the configured torrent backend cannot be built."""


@dataclass(frozen=True)
class Capabilities:
    """What a torrent backend can do. qBot gates optional UI on these flags (features are never faked).

    The flags cover only things that differ between clients. Everything qBot implements on its own side
    (its own RSS engine, its own search, seed-target watching, smart rules, auto re-announce scheduling)
    works with any backend and is not listed here.
    """

    name: str                          # stable id, e.g. "qbittorrent"
    label: str                         # human label, e.g. "qBittorrent"
    categories: bool = False           # qBittorrent-style categories (Transmission has labels instead)
    tags: bool = False                 # free-form tags
    native_rss: bool = False           # the client's own RSS (qBot's RSS works regardless)
    native_search: bool = False        # the client's own search plugins
    sequential_download: bool = False
    per_file_priority: bool = False    # choose which files to download
    tracker_edit: bool = False         # add/replace trackers on a torrent
    force_start: bool = False
    priority_queue: bool = False       # move up/down/top/bottom in the queue
    peer_management: bool = False       # list/ban peers
    alt_speed: bool = False             # an alternate (turtle) speed mode
    speed_schedule: bool = False        # a built-in on/off speed schedule
    export_torrent: bool = False        # export the .torrent file
    reannounce: bool = True
    set_location: bool = True
    rename: bool = True
    recheck: bool = True


# qBittorrent supports everything qBot uses.
QBITTORRENT_CAPS = Capabilities(
    name="qbittorrent",
    label="qBittorrent",
    categories=True,
    tags=True,
    native_rss=True,
    native_search=True,
    sequential_download=True,
    per_file_priority=True,
    tracker_edit=True,
    force_start=True,
    priority_queue=True,
    peer_management=True,
    alt_speed=True,
    speed_schedule=True,
    export_torrent=True,
    reannounce=True,
    set_location=True,
    rename=True,
    recheck=True,
)

# Transmission's RPC covers the core torrent operations; it has labels (not categories), no built-in RSS
# or search (qBot provides both), no per-tracker replace, no queue-priority buttons in the same shape, and
# no .torrent export. The real client lands in v2.34.1; the capabilities are declared here so the UI work
# can be built against them.
TRANSMISSION_CAPS = Capabilities(
    name="transmission",
    label="Transmission",
    categories=False,
    tags=True,                 # Transmission "labels"
    native_rss=False,
    native_search=False,
    sequential_download=False,
    per_file_priority=True,
    tracker_edit=False,
    force_start=True,
    priority_queue=True,
    peer_management=False,
    alt_speed=True,
    speed_schedule=True,
    export_torrent=False,
    reannounce=True,
    set_location=True,
    rename=True,
    recheck=True,
)

_CAPS_BY_NAME = {c.name: c for c in (QBITTORRENT_CAPS, TRANSMISSION_CAPS)}

# One place for how each source is shown in the UI: (icon, human name).
SOURCE_DISPLAY = {
    "qbittorrent": ("🔵", "qBittorrent"),
    "transmission": ("🟠", "Transmission"),
}


def source_icon(name: str | None) -> str:
    return SOURCE_DISPLAY.get(str(name or ""), ("", ""))[0]


def source_label(name: str | None) -> str:
    return SOURCE_DISPLAY.get(str(name or ""), ("", str(name or "")))[1]

# Accept a few friendly aliases for the config value.
_ALIASES = {
    "": "qbittorrent", "qbittorrent": "qbittorrent", "qbt": "qbittorrent", "qb": "qbittorrent",
    "transmission": "transmission", "tr": "transmission", "transmission-daemon": "transmission",
}


def normalize_backend_name(raw: str) -> str:
    """Map a configured backend value to a known backend id, or raise BackendError."""
    key = str(raw or "").strip().lower()
    name = _ALIASES.get(key)
    if name is None:
        raise BackendError(f"unknown torrent backend: {raw!r} (expected 'qbittorrent' or 'transmission')")
    return name


def capabilities_for(name: str) -> Capabilities:
    return _CAPS_BY_NAME[normalize_backend_name(name)]


def enabled_backends(cfg: dict[str, Any]) -> list[str]:
    """The backend names qBot should run, in order; the first is the primary. Honors the legacy single
    `torrent.backend` and the newer `torrent.backends` list, de-duplicated."""
    torrent = cfg.get("torrent", {}) or {}
    raw = torrent.get("backends")
    if not raw:
        raw = [torrent.get("backend", "qbittorrent")]
    names: list[str] = []
    for item in raw:
        name = normalize_backend_name(item)
        if name not in names:
            names.append(name)
    primary = torrent.get("primary")
    if primary:
        pname = normalize_backend_name(primary)
        if pname in names:
            names.remove(pname)
            names.insert(0, pname)
    return names or ["qbittorrent"]


def build_backends(cfg: dict[str, Any]) -> Any:
    """Build the torrent client(s) qBot will use: a single client when one backend is enabled, or a
    MultiBackend wrapping them when two or more are. Single-client setups are unaffected (v2.34.2)."""
    names = enabled_backends(cfg)
    if len(names) == 1:
        return build_backend(cfg, names[0])
    from core.multi_backend import MultiBackend

    clients = {name: build_backend(cfg, name) for name in names}
    return MultiBackend(clients, primary=names[0])


def build_backend(cfg: dict[str, Any], name: str | None = None) -> Any:
    """Build one torrent client (the qBittorrent one by default). Returns an object exposing the methods
    qBot uses (the same surface as QBittorrentClient) and a ``capabilities`` attribute. Imports are lazy
    so this module stays free of client import cycles."""
    name = normalize_backend_name(name if name is not None else cfg.get("torrent", {}).get("backend", "qbittorrent"))
    if name == "qbittorrent":
        from api.qbittorrent import QBittorrentClient

        qc = cfg["qbittorrent"]
        return QBittorrentClient(
            base_url=qc["url"],
            username=qc["username"],
            password=qc["password"],
            verify_ssl=qc["verify_ssl"],
            timeout=qc["timeout"],
        )
    if name == "transmission":
        from api.transmission import TransmissionClient

        tc = cfg.get("transmission") or {}
        return TransmissionClient(
            base_url=tc.get("url", "http://127.0.0.1:9091/transmission/rpc"),
            username=tc.get("username", ""),
            password=tc.get("password", ""),
            verify_ssl=tc.get("verify_ssl", True),
            timeout=tc.get("timeout", 15),
        )
    raise BackendError(f"unsupported backend: {name}")
