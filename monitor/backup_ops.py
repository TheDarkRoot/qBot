from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from api.qbittorrent import QBittorrentClient, QBittorrentError

FULL_BACKUP_FORMAT = "qbot_full_backup_v1"


def _atomic_write_json(path: Path, data: Dict[str, Any], mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name == "posix" and mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def build_full_bot_backup(
    config_path: Path, state_path: Path, app_version: str = "2.6.0"
) -> Tuple[str, bytes]:
    """Bundle config.json and state.json into an in-memory JSON backup file."""
    cfg_data: Dict[str, Any] = {}
    state_data: Dict[str, Any] = {}

    if config_path.is_file():
        cfg_data = json.loads(config_path.read_text(encoding="utf-8"))
    if state_path.is_file():
        try:
            raw_state = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(raw_state, dict):
                state_data = raw_state
        except (OSError, json.JSONDecodeError):
            state_data = {}

    bundle = {
        "format": FULL_BACKUP_FORMAT,
        "app_version": app_version,
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "config": cfg_data,
        "state": state_data,
    }
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    filename = f"qbot_full_backup_{stamp}.json"
    content = (json.dumps(bundle, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return filename, content


def _extract_torrent_entries(raw: Any) -> List[Dict[str, str]]:
    """Extract normalized torrent records from /export JSON backups."""
    candidates: Any = None
    if isinstance(raw, list):
        candidates = raw
    elif isinstance(raw, dict):
        for key in ("torrents", "items", "entries", "data"):
            if isinstance(raw.get(key), list):
                candidates = raw[key]
                break

    if not isinstance(candidates, list):
        return []

    parsed: List[Dict[str, str]] = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        magnet = str(
            item.get("magnet_uri")
            or item.get("magnet")
            or item.get("uri")
            or item.get("url")
            or ""
        ).strip()
        info_hash = str(item.get("hash") or item.get("info_hash") or "").strip().lower()
        if not magnet and len(info_hash) == 40:
            magnet = f"magnet:?xt=urn:btih:{info_hash}"
        if not magnet:
            continue
        parsed.append(
            {
                "name": str(item.get("name") or info_hash[:12] or "Torrent").strip(),
                "hash": info_hash,
                "magnet": magnet,
                "category": str(item.get("category") or "").strip(),
                "save_path": str(item.get("save_path") or "").strip(),
                "tags": str(item.get("tags") or "").strip(),
            }
        )
    return parsed


def parse_backup_document(content: bytes) -> Dict[str, Any]:
    """Identify whether uploaded JSON bytes are a full bot backup or a torrent export."""
    try:
        data = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"kind": "invalid", "error": f"Invalid JSON: {exc}"}

    if isinstance(data, dict) and data.get("format") == FULL_BACKUP_FORMAT:
        cfg = data.get("config")
        if not isinstance(cfg, dict) or "telegram" not in cfg or "qbittorrent" not in cfg:
            return {"kind": "invalid", "error": "Missing telegram/qbittorrent sections in bot backup."}
        return {
            "kind": "bot_full",
            "app_version": str(data.get("app_version") or "?"),
            "exported_at": str(data.get("exported_at") or "—"),
            "config": cfg,
            "state": data.get("state") if isinstance(data.get("state"), dict) else {},
        }

    entries = _extract_torrent_entries(data)
    if entries:
        return {
            "kind": "torrents_export",
            "count": len(entries),
            "exported_at": str(data.get("exported_at") or data.get("created_at") or "—") if isinstance(data, dict) else "—",
            "entries": entries,
        }

    return {"kind": "invalid", "error": "Unrecognized qBot backup JSON structure."}


def restore_torrents_from_backup(
    qbt: QBittorrentClient,
    parsed: Dict[str, Any],
    default_save_path: str = "",
    start_paused: bool = False,
) -> Dict[str, Any]:
    """Import magnet links from a parsed /export backup, skipping already existing hashes."""
    entries: List[Dict[str, str]] = list(parsed.get("entries") or [])
    existing_hashes = {
        str(t.get("hash") or "").strip().lower()
        for t in qbt.get_torrents()
        if t.get("hash")
    }
    existing_cats = set(qbt.get_categories().keys())

    added = 0
    skipped = 0
    failed = 0
    errors: List[str] = []

    for item in entries:
        h = item.get("hash", "").lower()
        if h and h in existing_hashes:
            skipped += 1
            continue

        cat = item.get("category", "").strip()
        spath = item.get("save_path", "").strip() or default_save_path

        if cat and cat not in existing_cats:
            try:
                qbt.create_category(cat, save_path="")
                existing_cats.add(cat)
            except QBittorrentError:
                pass

        try:
            ok = qbt.add_magnet(
                urls=item["magnet"],
                save_path=spath,
                category=cat,
                paused=start_paused,
            )
            if ok:
                added += 1
                if h:
                    existing_hashes.add(h)
                    if item.get("tags"):
                        try:
                            time.sleep(0.15)
                            qbt.add_tags(h, item["tags"])
                        except QBittorrentError:
                            pass
            else:
                failed += 1
                errors.append(item["name"][:40])
        except QBittorrentError as exc:
            failed += 1
            errors.append(f"{item['name'][:30]}: {str(exc)[:50]}")

    return {
        "total": len(entries),
        "added": added,
        "skipped": skipped,
        "failed": failed,
        "errors": errors[:5],
    }


def restore_full_bot_backup(
    parsed: Dict[str, Any], config_path: Path, state_path: Path
) -> Dict[str, Any]:
    """Atomically restore config.json (chmod 600) and state.json from a full bot backup."""
    cfg = parsed.get("config")
    state = parsed.get("state")
    if not isinstance(cfg, dict):
        return {"ok": False, "error": "Invalid config object"}

    try:
        _atomic_write_json(config_path, cfg, mode=0o600)
        if isinstance(state, dict) and state:
            _atomic_write_json(state_path, state, mode=0o600)
        return {"ok": True, "error": ""}
    except OSError as exc:
        return {"ok": False, "error": str(exc)[:180]}