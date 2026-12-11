from __future__ import annotations

import json
import os
import shutil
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


def _calc_entry_size(path: Path, max_files: int = 2000) -> int:
    try:
        if path.is_file() or path.is_symlink():
            return int(path.stat().st_size)
    except OSError:
        return 0

    total = 0
    count = 0
    for root, _dirs, files in os.walk(str(path), followlinks=False):
        for fname in files:
            count += 1
            if count > max_files:
                return total
            try:
                total += int(os.path.getsize(os.path.join(root, fname)))
            except OSError:
                continue
    return total


def _top_level_under_root(root_real: str, candidate: str) -> str | None:
    if not candidate:
        return None
    try:
        cand_real = os.path.realpath(candidate)
    except OSError:
        return None
    prefix = root_real.rstrip(os.sep) + os.sep
    if not cand_real.startswith(prefix):
        return None
    rel = cand_real[len(prefix) :]
    first = rel.split(os.sep, 1)[0]
    return first or None


def scan_orphans(
    save_path: str, torrents: list[dict[str, Any]]
) -> dict[str, Any]:
    """Scan save_path for top-level files/folders not owned by any active qBittorrent item."""
    cleaned = str(save_path or "").strip()
    if not cleaned or not Path(cleaned).exists():
        return {"root": cleaned, "exists": False, "items": [], "total_size": 0}

    root_real = os.path.realpath(cleaned)
    active_names: set[str] = set()

    for t in torrents:
        raw_name = str(t.get("name", "")).strip()
        if raw_name:
            active_names.add(raw_name)
            active_names.add(raw_name.split("/")[0].split("\\")[0])

        cpath = str(t.get("content_path", "")).strip()
        top_c = _top_level_under_root(root_real, cpath)
        if top_c:
            active_names.add(top_c)

        spath = str(t.get("save_path", "")).strip()
        if spath and raw_name:
            top_s = _top_level_under_root(root_real, os.path.join(spath, raw_name))
            if top_s:
                active_names.add(top_s)

    orphans: list[dict[str, Any]] = []
    try:
        with os.scandir(root_real) as it:
            for entry in it:
                name = entry.name
                if name.startswith("."):
                    continue
                if name in active_names:
                    continue
                if name.endswith(".!qB") and name[:-4] in active_names:
                    continue

                p = Path(entry.path)
                is_dir = entry.is_dir(follow_symlinks=False)
                size = _calc_entry_size(p)
                orphans.append(
                    {
                        "name": name,
                        "path": str(p),
                        "is_dir": is_dir,
                        "size": size,
                        "is_partial": name.endswith(".!qB"),
                    }
                )
    except OSError:
        return {"root": root_real, "exists": False, "items": [], "total_size": 0}

    orphans.sort(key=lambda x: (-int(x["size"]), x["name"].lower()))
    total_size = sum(int(x["size"]) for x in orphans)
    return {
        "root": root_real,
        "exists": True,
        "items": orphans,
        "total_size": total_size,
    }


def safe_delete_orphan(root_path: str, target_path: str) -> tuple[bool, str]:
    """Delete a verified orphan entry strictly inside root_path.

    Symlinks are deleted as links only, without resolving their targets, so a link inside the
    root that points to another folder can never delete that folder.
    """
    if not root_path or not target_path:
        return False, "Invalid path."

    real_root = os.path.realpath(root_path)
    prefix = real_root.rstrip(os.sep) + os.sep

    target = Path(os.path.abspath(target_path))
    # Resolve only the parent directory, never the last component (it may be a link).
    real_parent = os.path.realpath(str(target.parent))
    candidate = os.path.join(real_parent, target.name)

    if target.name in ("", ".", ".."):
        return False, "Invalid path."
    if real_parent.rstrip(os.sep) != real_root.rstrip(os.sep):
        return False, "Blocked: only top-level entries inside the torrent directory can be deleted."
    if candidate == real_root or not candidate.startswith(prefix):
        return False, "Blocked: path is outside torrent directory."

    p = Path(candidate)
    if not p.exists() and not p.is_symlink():
        return False, "Entry no longer exists."

    try:
        if p.is_symlink() or not p.is_dir():
            p.unlink()
        else:
            shutil.rmtree(str(p))
        return True, ""
    except OSError as exc:
        return False, str(exc)[:180]
