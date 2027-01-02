from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from api.qbittorrent import QBittorrentClient


def build_export_backup(qbt: QBittorrentClient) -> tuple[str, bytes, int]:
    """Build an in-memory JSON backup of all active torrents (magnet links, categories, paths)."""
    torrents = qbt.get_torrents()
    entries: list[dict[str, Any]] = []
    for t in torrents:
        entries.append(
            {
                "name": str(t.get("name", "")),
                "hash": str(t.get("hash", "")),
                "magnet_uri": str(t.get("magnet_uri", "")),
                "category": str(t.get("category", "")),
                "save_path": str(t.get("save_path", "")),
                "size": int(t.get("size", 0) or 0),
                "progress": round(float(t.get("progress", 0.0) or 0.0), 4),
                "state": str(t.get("state", "")),
                "added_on": int(t.get("added_on", 0) or 0),
            }
        )

    now = datetime.now()
    payload = {
        "exported_at": now.isoformat(timespec="seconds"),
        "count": len(entries),
        "torrents": entries,
    }
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    filename = f"qbot_backup_{now.strftime('%Y%m%d_%H%M')}.json"
    return filename, raw, len(entries)


def read_bot_log_tail(
    candidate_paths: Iterable[Path],
    max_lines: int = 30,
    secrets: Iterable[str] | None = None,
) -> tuple[str, str]:
    """Read the last N lines of the bot log without loading large files into RAM."""
    chosen: Path | None = None
    seen: set[str] = set()
    for p in candidate_paths:
        key = str(p)
        if not key or key in seen:
            continue
        seen.add(key)
        if p.exists() and p.is_file():
            chosen = p
            break

    if chosen is None:
        return "", ""

    try:
        size = chosen.stat().st_size
        with chosen.open("rb") as fh:
            if size > 32_768:
                fh.seek(size - 32_768)
            chunk = fh.read()
    except OSError:
        return str(chosen), ""

    text = chunk.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if size > 32_768 and len(lines) > 1:
        lines = lines[1:]
    tail = "\n".join(lines[-max_lines:])

    for sec in secrets or ():
        if sec and len(sec) >= 4 and sec in tail:
            tail = tail.replace(sec, "[REDACTED]")

    return str(chosen), tail
