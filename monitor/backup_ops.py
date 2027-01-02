from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core.backup_crypto import FORMAT_V2, decrypt_document, encrypt_document
from core.config import DEFAULT_CONFIG, ConfigError, _deep_merge, _validate_config, runs_without_telegram
from core.fileio import atomic_write_text
from core.security import _derive
from core.webui_store import FILE_NAME as ACCOUNTS_FILE
from core.webui_store import WebUiStore, sound_accounts

FULL_BACKUP_FORMAT = "qbot_full_backup_v1"
ENCRYPTED_BACKUP_FORMAT = "qbot_encrypted_backup_v1"
MASK = "__QBOT_MASKED__"
MIN_BACKUP_PASSWORD_LEN = 8

# =============================================================================
# SECRET MASKING
# =============================================================================

_SECRET_FIELDS = (
    ("telegram", "bot_token"),
    ("qbittorrent", "password"),
    ("security", "pin_hash"),
    ("auto_backup", "key"),
    ("heartbeat", "url"),
    ("media_server", "token"),
    ("search", "indexer_key"),
    ("push", "url"),       # an ntfy topic in the address works like a password
    ("push", "token"),
    ("timesgate", "token"),
    ("timesframe", "token"),
)


def mask_secrets(cfg: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Replace token / password / PIN hash values in a config copy with MASK."""
    out = copy.deepcopy(cfg) if isinstance(cfg, dict) else {}
    count = 0
    for sec, key in _SECRET_FIELDS:
        section = out.get(sec)
        if isinstance(section, dict) and section.get(key):
            section[key] = MASK
            count += 1
    profiles = (out.get("servers") or {}).get("profiles") if isinstance(out.get("servers"), dict) else None
    if isinstance(profiles, list):
        for prof in profiles:
            if isinstance(prof, dict) and prof.get("password"):
                prof["password"] = MASK
                count += 1
    return out, count


def has_masked_secrets(cfg: Any) -> bool:
    return MASK in json.dumps(cfg, ensure_ascii=False) if isinstance(cfg, dict) else False


def fill_masked_secrets(cfg: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Fill the masked fields with the current config values on this device."""
    out = copy.deepcopy(cfg)
    cur = current if isinstance(current, dict) else {}
    for sec, key in _SECRET_FIELDS:
        section = out.get(sec)
        if isinstance(section, dict) and section.get(key) == MASK:
            section[key] = str((cur.get(sec) or {}).get(key) or "") if isinstance(cur.get(sec), dict) else ""
    cur_profiles = (cur.get("servers") or {}).get("profiles") if isinstance(cur.get("servers"), dict) else None
    by_name = {
        str(p.get("name")): str(p.get("password") or "")
        for p in (cur_profiles if isinstance(cur_profiles, list) else [])
        if isinstance(p, dict) and p.get("name")
    }
    profiles = (out.get("servers") or {}).get("profiles") if isinstance(out.get("servers"), dict) else None
    if isinstance(profiles, list):
        for prof in profiles:
            if isinstance(prof, dict) and prof.get("password") == MASK:
                prof["password"] = by_name.get(str(prof.get("name")), "")
    return out


# =============================================================================
# PASSWORD ENCRYPTION
#   New backups use format v2 (core/backup_crypto.py: scrypt / PBKDF2-SHA512, HMAC-SHA512).
#   Format v1 below (PBKDF2-HMAC-SHA256 100k, HMAC-SHA256 PRF-CTR, encrypt-then-MAC) is kept
#   only so that older backups can still be opened.
# =============================================================================


def _enc_keys(password: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    master = _derive(password, salt, iterations)
    enc_key = hmac.new(master, b"qbot-backup-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"qbot-backup-mac-v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _keystream_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    if not data:
        return b""
    blocks = (len(data) + 31) // 32
    stream = b"".join(
        hmac.new(key, nonce + i.to_bytes(8, "big"), hashlib.sha256).digest() for i in range(blocks)
    )[: len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(len(data), "big")


def _mac_input(iterations: int, salt: bytes, nonce: bytes, ct: bytes) -> bytes:
    return b"|".join([ENCRYPTED_BACKUP_FORMAT.encode(), str(iterations).encode(), salt, nonce, ct])


def decrypt_payload(doc: dict[str, Any], password: str) -> bytes:
    """Raises ValueError for a wrong password or a corrupted file."""
    try:
        iterations = int(doc["iterations"])
        salt = bytes.fromhex(str(doc["salt"]))
        nonce = bytes.fromhex(str(doc["nonce"]))
        ct = base64.b64decode(str(doc["ciphertext"]), validate=True)
        tag = str(doc["mac"])
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError("Corrupted encrypted backup") from exc
    if not (10_000 <= iterations <= 2_000_000):
        raise ValueError("Unsupported encryption parameters")
    enc_key, mac_key = _enc_keys(password, salt, iterations)
    expected = hmac.new(mac_key, _mac_input(iterations, salt, nonce, ct), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, tag):
        raise ValueError("Wrong password or corrupted file")
    return _keystream_xor(enc_key, nonce, ct)


def _atomic_write_json(path: Path, data: dict[str, Any], mode: int | None = None) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", mode=mode if mode is not None else 0o600)


def _read_bundle(config_path: Path, state_path: Path, app_version: str) -> dict[str, Any]:
    cfg_data: dict[str, Any] = {}
    state_data: dict[str, Any] = {}
    if config_path.is_file():
        cfg_data = json.loads(config_path.read_text(encoding="utf-8"))
    if state_path.is_file():
        try:
            raw_state = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(raw_state, dict):
                state_data = raw_state
        except (OSError, json.JSONDecodeError):
            state_data = {}
    return {
        "format": FULL_BACKUP_FORMAT,
        "app_version": app_version,
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "config": cfg_data,
        "state": state_data,
    }


def build_full_bot_backup(
    config_path: Path, state_path: Path, app_version: str = "2.6.0", masked: bool = True
) -> tuple[str, bytes]:
    """Backup of config.json + state.json. Default: secrets masked."""
    bundle = _read_bundle(config_path, state_path, app_version)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    if masked:
        bundle["config"], _count = mask_secrets(bundle["config"])
        bundle["masked"] = True
        filename = f"qbot_backup_safe_{stamp}.json"
    else:
        filename = f"qbot_full_backup_{stamp}.json"
    content = (json.dumps(bundle, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return filename, content


def build_encrypted_backup(
    config_path: Path,
    state_path: Path,
    password: str | None = None,
    app_version: str = "2.6.0",
    key_record: str | None = None,
    prefix: str = "qbot_backup_encrypted",
) -> tuple[str, bytes]:
    """Encrypt the full backup (everything included) in format v2, with a password or a key record. The accounts of
    the WebUI are in it only if auto_backup.accounts says so; they are never in a backup without a password."""
    if key_record is None and len(password or "") < MIN_BACKUP_PASSWORD_LEN:
        raise ValueError(f"Password must be at least {MIN_BACKUP_PASSWORD_LEN} characters")
    bundle = _read_bundle(config_path, state_path, app_version)
    wanted = bundle["config"].get("auto_backup")
    if isinstance(wanted, dict) and wanted.get("accounts") is True:
        accounts = WebUiStore(config_path.with_name(ACCOUNTS_FILE))
        if not accounts.empty:
            bundle["accounts"] = accounts.export()
    plaintext = json.dumps(bundle, ensure_ascii=False).encode("utf-8")
    meta = {"app_version": app_version, "exported_at": bundle["exported_at"]}
    doc = encrypt_document(plaintext, meta, password=password, key_record=key_record)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    return f"{prefix}_{stamp}.json", (json.dumps(doc, indent=2) + "\n").encode("utf-8")


def decrypt_backup_document(parsed: dict[str, Any], password: str) -> dict[str, Any]:
    """Decrypt an encrypted backup (v1 or v2) and parse it as a full backup.

    BackupCryptoError (a ValueError): wrong password or damaged file; InsufficientMemoryError: this
    device cannot run the backup's key derivation right now.
    """
    doc = parsed.get("doc") or {}
    if doc.get("format") == FORMAT_V2:
        plaintext = decrypt_document(doc, password)
    else:
        plaintext = decrypt_payload(doc, password)
    inner = parse_backup_document(plaintext)
    if inner.get("kind") != "bot_full":
        raise ValueError("Decrypted content is not a qBot full backup")
    try:   # accounts count only out of an encrypted backup: whoever made it knew its password
        inner["accounts"] = sound_accounts(json.loads(plaintext.decode("utf-8")).get("accounts"))
    except ValueError:
        inner["accounts"] = []
    return inner


def _extract_torrent_entries(raw: Any) -> list[dict[str, str]]:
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

    parsed: list[dict[str, str]] = []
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


def parse_backup_document(content: bytes) -> dict[str, Any]:
    """Identify whether uploaded JSON bytes are a full bot backup or a torrent export."""
    try:
        data = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"kind": "invalid", "error": f"Invalid JSON: {exc}"}

    if isinstance(data, dict) and data.get("format") in (ENCRYPTED_BACKUP_FORMAT, FORMAT_V2):
        if not data.get("ciphertext") or not data.get("mac"):
            return {"kind": "invalid", "error": "Encrypted backup is incomplete."}
        return {
            "kind": "bot_encrypted",
            "app_version": str(data.get("app_version") or "?"),
            "exported_at": str(data.get("exported_at") or "—"),
            "doc": data,
        }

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
            "masked": bool(data.get("masked")) or has_masked_secrets(cfg),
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
    parsed: dict[str, Any],
    default_save_path: str = "",
    start_paused: bool = False,
) -> dict[str, Any]:
    """Import magnet links from a parsed /export backup, skipping already existing hashes."""
    entries: list[dict[str, str]] = list(parsed.get("entries") or [])
    existing_hashes = {
        str(t.get("hash") or "").strip().lower()
        for t in qbt.get_torrents()
        if t.get("hash")
    }
    existing_cats = set(qbt.get_categories().keys())

    added = 0
    skipped = 0
    failed = 0
    errors: list[str] = []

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
    parsed: dict[str, Any],
    config_path: Path,
    state_path: Path,
    requester_id: int | None = None,
    home_url: str = "",
) -> dict[str, Any]:
    """Validate, then atomically restore config.json (chmod 600) and state.json.

    - The backed-up config is not written unless it passes the start-up validation
      (a broken backup cannot leave the bot unable to start).
    - With requester_id, the restore is refused when that id is not in the backup's
      admin_ids (protection against locking yourself out of the bot).
    - The current config.json is kept as config.json.bak first.
    """
    cfg = parsed.get("config")
    state = parsed.get("state")
    if not isinstance(cfg, dict):
        return {"ok": False, "error": "Invalid config object"}

    if has_masked_secrets(cfg):
        current: dict[str, Any] = {}
        try:
            if config_path.is_file():
                loaded = json.loads(config_path.read_text(encoding="utf-8"))
                current = loaded if isinstance(loaded, dict) else {}
        except (OSError, json.JSONDecodeError):
            current = {}
        cfg = fill_masked_secrets(cfg, current)

    try:
        merged = _deep_merge(DEFAULT_CONFIG, cfg)
        _validate_config(merged, without_telegram=runs_without_telegram(config_path))
    except (ConfigError, KeyError, TypeError, ValueError) as exc:
        return {"ok": False, "error": f"Backup config is invalid: {str(exc)[:150]}"}

    if requester_id is not None:
        admin_ids = merged["telegram"].get("admin_ids") or []
        if int(requester_id) not in admin_ids:
            return {
                "ok": False,
                "error": "Blocked: your Telegram ID is not an admin in this backup (lockout protection).",
            }

    try:
        if config_path.is_file():
            bak = config_path.with_name(config_path.name + ".bak")
            _atomic_write_json(bak, json.loads(config_path.read_text(encoding="utf-8")), mode=0o600)
    except (OSError, json.JSONDecodeError):
        pass

    try:
        web = cfg.get("web")
        if home_url and not (web or {}).get("lan_url"):   # this device's way in, which an older backup may not know
            cfg["web"] = {**(web or {}), "lan_url": home_url}
        _atomic_write_json(config_path, cfg, mode=0o600)
        if isinstance(state, dict) and state:
            _atomic_write_json(state_path, state, mode=0o600)
        return {"ok": True, "error": ""}
    except OSError as exc:
        return {"ok": False, "error": str(exc)[:180]}
