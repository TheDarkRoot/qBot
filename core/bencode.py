from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional, Tuple


class BencodeError(ValueError):
    """Raised when a .torrent file cannot be decoded."""


# Gercek .torrent dosyalari 5-6 seviyeden derin degildir; kotu niyetli/bozuk bir dosyanin
# Python'un ozyineleme sinirina carpip botu cevapsiz birakmasini onlemek icin ust sinir.
MAX_DEPTH = 64


def _decode_item(
    data: bytes, pos: int, capture_info: bool = False, depth: int = 0
) -> Tuple[Any, int, Optional[Tuple[int, int]]]:
    if pos >= len(data):
        raise BencodeError("Unexpected end of bencoded data.")
    if depth > MAX_DEPTH:
        raise BencodeError("Bencode structure is nested too deeply.")

    token = data[pos : pos + 1]
    if token == b"i":
        end = data.index(b"e", pos + 1)
        return int(data[pos + 1 : end]), end + 1, None

    if token == b"l":
        items: List[Any] = []
        cur = pos + 1
        while cur < len(data) and data[cur : cur + 1] != b"e":
            val, cur, _ = _decode_item(data, cur, False, depth + 1)
            items.append(val)
        if cur >= len(data):
            raise BencodeError("Unterminated bencode list.")
        return items, cur + 1, None

    if token == b"d":
        result: Dict[bytes, Any] = {}
        cur = pos + 1
        info_span: Optional[Tuple[int, int]] = None
        while cur < len(data) and data[cur : cur + 1] != b"e":
            key, cur, _ = _decode_item(data, cur, False, depth + 1)
            if not isinstance(key, bytes):
                raise BencodeError("Dictionary key must be bytes.")
            val_start = cur
            val, cur, _ = _decode_item(data, cur, False, depth + 1)
            if capture_info and key == b"info":
                info_span = (val_start, cur)
            result[key] = val
        if cur >= len(data):
            raise BencodeError("Unterminated bencode dictionary.")
        return result, cur + 1, info_span

    if token.isdigit():
        colon = data.index(b":", pos)
        length = int(data[pos:colon])
        start = colon + 1
        end = start + length
        if end > len(data):
            raise BencodeError("Byte string exceeds data length.")
        return data[start:end], end, None

    raise BencodeError(f"Invalid bencode token at offset {pos}.")


def _length(raw: Any) -> int:
    """Dosya boyutu: negatif ya da sayi olmayan degerler bozuk dosya demektir."""
    if raw is None:
        return 0
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        raise BencodeError("Invalid file length in .torrent file.")
    return raw


def _decode_str(raw: Any, fallback: str = "") -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return raw
    return fallback


def parse_torrent_bytes(content: bytes) -> Dict[str, Any]:
    """Parse a .torrent file using stdlib only and extract info_hash, folders, and files."""
    if not isinstance(content, (bytes, bytearray)) or not content:
        raise BencodeError("Empty .torrent payload.")
    try:
        root, _, info_span = _decode_item(bytes(content), 0, capture_info=True)
    except BencodeError:
        raise
    except (ValueError, IndexError, TypeError, RecursionError) as exc:
        raise BencodeError(f"Malformed .torrent payload: {exc}") from exc

    if not isinstance(root, dict) or b"info" not in root or not isinstance(root[b"info"], dict):
        raise BencodeError("Missing 'info' dictionary in .torrent file.")

    info: Dict[bytes, Any] = root[b"info"]
    info_hash = ""
    if info_span is not None:
        start, end = info_span
        info_hash = hashlib.sha1(content[start:end], usedforsecurity=False).hexdigest()  # BitTorrent info-hash standardi.lower()

    torrent_name = _decode_str(info.get(b"name.utf-8") or info.get(b"name"), "torrent")

    files: List[Dict[str, Any]] = []
    folders: List[str] = []
    seen_folders = set()

    raw_files = info.get(b"files")
    if isinstance(raw_files, list):
        idx = 0
        for entry in raw_files:
            if not isinstance(entry, dict):
                continue
            attr = _decode_str(entry.get(b"attr", b""))
            if "p" in attr:
                # Hybrid v2 padding file (not shown in qBittorrent file list)
                continue
            raw_parts = entry.get(b"path.utf-8") or entry.get(b"path") or []
            if not isinstance(raw_parts, list) or not raw_parts:
                continue
            parts = [_decode_str(p) for p in raw_parts if _decode_str(p)]
            if not parts:
                continue
            rel_path = "/".join(parts)
            folder = "/".join(parts[:-1]) if len(parts) > 1 else ""
            if folder and folder not in seen_folders:
                seen_folders.add(folder)
                folders.append(folder)
            files.append(
                {
                    "index": idx,
                    "name": parts[-1],
                    "rel_path": rel_path,
                    "folder": folder,
                    "size": _length(entry.get(b"length")),
                }
            )
            idx += 1
    else:
        files.append(
            {
                "index": 0,
                "name": torrent_name,
                "rel_path": torrent_name,
                "folder": "",
                "size": _length(info.get(b"length")),
            }
        )

    total_size = sum(int(f["size"]) for f in files)
    trackers: List[str] = []
    announce = _decode_str(root.get(b"announce"), "")
    if announce:
        trackers.append(announce)
    tiers = root.get(b"announce-list")
    if isinstance(tiers, list):
        for tier in tiers:
            for url in tier if isinstance(tier, list) else [tier]:
                u = _decode_str(url, "")
                if u and u not in trackers:
                    trackers.append(u)
    return {
        "name": torrent_name,
        "info_hash": info_hash,
        "trackers": trackers,
        "files": files,
        "folders": folders,
        "total_size": total_size,
    }