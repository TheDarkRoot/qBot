"""Helpers for building magnet links (v2.14.0)."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Iterable

_HASH_RE = re.compile(r"^[0-9a-fA-F]{40}$")
COPY_TEXT_LIMIT = 256  # limit of Telegram's copy_text button


def build_magnet(info_hash: str, name: str = "", trackers: Iterable[str] = ()) -> str:
    h = str(info_hash or "").strip().lower()
    if not _HASH_RE.match(h):
        raise ValueError("Invalid info hash")
    parts = [f"xt=urn:btih:{h}"]
    if name:
        parts.append("dn=" + urllib.parse.quote(str(name), safe=""))
    seen = set()
    for tr in trackers:
        t = str(tr or "").strip()
        if t and t not in seen and t.lower().startswith(("http://", "https://", "udp://", "wss://")):
            seen.add(t)
            parts.append("tr=" + urllib.parse.quote(t, safe=""))
    return "magnet:?" + "&".join(parts)


def short_magnet(info_hash: str, name: str = "", limit: int = COPY_TEXT_LIMIT) -> str:
    """Short magnet (hash + shortened name) that fits Telegram's 'copy' button."""
    base = build_magnet(info_hash)
    if not name:
        return base
    cut = str(name)
    while cut:
        cand = build_magnet(info_hash, cut)
        if len(cand) <= limit:
            return cand
        cut = cut[: max(0, len(cut) - max(4, len(cut) // 5))]
    return base


