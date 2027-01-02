from __future__ import annotations

import copy
import json
import os
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.fileio import atomic_write_text, backup_path, load_json_with_backup, refresh_backup

_CONFIG_WRITE_LOCK = threading.RLock()


class ConfigError(Exception):
    """Raised when configuration is missing or invalid."""


def _parse_int_list(value: str) -> list[int]:
    result: list[int] = []
    for item in value.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        try:
            result.append(int(cleaned))
        except ValueError as exc:
            raise ConfigError(
                f"Invalid integer ID in environment variable: '{cleaned}'"
            ) from exc
    return result


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep merge; the result shares no nested dict with `base` (defaults stay untouched)."""
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


DEFAULT_CONFIG: dict[str, Any] = {
    "telegram": {
        "bot_token": "",
        "admin_ids": [],
        "user_ids": [],
        "operator_ids": [],
        "users_can_add": True,
        "user_requests": True,         # users who may not add can ask an admin instead (v2.30)
        "users_see_own_only": False,   # read-only users see only the torrents they added (v2.30)
        "user_daily_limit": 0,         # torrents a non-admin may add per day, 0 = no limit (v2.30)
        "user_daily_gb": 0,            # gigabytes a non-admin may add per day, 0 = no limit (v2.31)
        "notify_adders": True,
        "poll_timeout": 30,
        "allow_groups": False,
    },
    "qbittorrent": {
        "url": "http://127.0.0.1:9080",
        "username": "admin",
        "password": "",
        "verify_ssl": True,
        "timeout": 15,
        "default_save_path": "",
    },
    "filemanager": {
        # The File Manager (v2.35): browse, download and manage files from Telegram and the web UI.
        # roots lists the directories it may touch; ["/"] means the whole filesystem. allow_write gates
        # rename/move/delete/mkdir (reading and download always work when enabled).
        "enabled": True,
        "roots": ["/"],
        "allow_write": True,
    },
    "web": {
        # Web server for download links and the Mini App; the WebUI runs on it too, with accounts of its own
        # (webui.json). It binds locally and KeenDNS proxies the public HTTPS domain to it. host
        # stays 127.0.0.1 so it is not exposed on the LAN directly; KeenDNS on the same device reaches it.
        "enabled": False,
        "host": "127.0.0.1",
        "port": 7268,
        "password": "",
        "allow_write": True,
        "public_url": "",      # WAN base reached through KeenDNS, e.g. https://xxx.keenetic.link
        "lan_url": "",         # optional LAN base, e.g. http://192.168.1.1:7268 (when the server is on the LAN)
        "link_secret": "",     # HMAC secret for passwordless download links (auto-generated on first use)
        "link_ttl_min": 60,    # how long a shared download link stays valid
        "mini_app": False,     # the Telegram Mini App under <public_url>/app (needs https)
    },
    "servers": {
        "active": "default",
        "profiles": [],
    },
    "bot": {
        "language": "tr",
        "items_per_page": 5,
        "notify_on_complete": True,
        "notify_on_seed_target": True,
        "seed_target_hours": 150,
        "auto_pause_on_seed_target": False,
        "tracker_list_url": "https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt",
        "notify_interval": 30,
        "log_level": "INFO",
        "log_to_file": False,
        "log_file": "logs/qbot.log",
        "timezone": "",
        "update_channel": "stable",
    },
    "scheduler": {
        "enabled": False,
        "check_interval": 60,
        "night_start": "01:00",
        "night_end": "07:00",
        "night_dl_limit_kb": 0,
        "night_ul_limit_kb": 0,
        "day_dl_limit_kb": 3072,
        "day_ul_limit_kb": 512,
        "notify_on_switch": False,
        "day_modes": ["window"] * 7,   # v2.30, Monday first: "window", "day" (all day) or "night" (all day)
    },
    "monitor": {
        "enabled": False,
        "check_interval": 300,
        "disk_paths": [],
        "smart_devices": ["auto"],
        "disk_warn_percent": 90,
        "temp_warn_celsius": 50,
        "alert_cooldown_min": 60,
    },
    "watchdog": {
        "enabled": True,
        "fail_threshold": 3,
        "alert_cooldown_min": 30,
        "restart_command": "",
        "allow_custom_command": False,
        "auto_restart_min": 0,   # restart qBittorrent by itself after this many minutes down (0 = off)
    },
    "smart": {                            # S.M.A.R.T. test history + auto scheduler (v2.41.6, E)
        "history_keep": 20,               # how many past test reports to keep (user-settable)
        "auto_enabled": False,
        "auto_frequency": "weekly",       # daily | weekly | monthly
        "auto_kind": "short",             # short | long
        "auto_device": "",                # /dev/sdX; empty = first S.M.A.R.T.-capable disk
        "auto_hour": 4,                   # hour of day to run (0-23)
        "auto_last_run": "",              # YYYY-MM-DD of the last auto run (guard against repeats)
    },
    "speedtest": {                        # Internet speed-test history + auto scheduler (v2.42.0, B)
        "history_keep": 20,               # how many past results to keep (user-settable)
        "auto_enabled": False,
        "auto_frequency": "weekly",       # daily | weekly | monthly
        "auto_hour": 4,                   # hour of day to run (0-23)
        "auto_last_run": "",              # YYYY-MM-DD of the last auto run (guard against repeats)
        "auto_sources": ["cloudflare"],   # which providers the scheduled test uses (v2.43.0); several run in turn
    },
    "security": {
        "pin_hash": "",
        "one_password": False,
        "pin_grace_min": 5,
        "pin_max_attempts": 5,
        "pin_lock_min": 15,
    },
    "oom_guardian": {
        "enabled": False,
        "check_interval": 60,
        "qbt_rss_limit_mb": 90,
        "ram_warn_percent": 90,
        "ram_warn_mb": 0,
        "swap_warn_percent": 85,
        "swap_warn_mb": 0,
        "auto_restart_qbt": False,
        "cooldown_min": 30,
    },
    "digest": {
        "enabled": False,
        "frequency": "weekly",
        "weekday": 6,
        "time": "21:00",
    },
    "quiet_hours": {
        "enabled": False,
        "start": "00:00",
        "end": "08:00",
    },
    "smart_rules": {
        "enabled": False,
        "ratio_limit": 0.0,
        "stalled_days": 0,
        "action": "notify",
    },
    "auto_tasks": {
        "opkg_enabled": False,
        "opkg_frequency": "weekly",
        "opkg_weekday": 6,
        "opkg_time": "04:00",
        "smart_enabled": False,
        "smart_day_of_month": 1,
        "smart_time": "05:00",
        "wan_ip_enabled": False,
        "wan_ip_interval_min": 15,
        "qbot_update_enabled": False,
        "qbot_update_time": "12:00",
    },
    "disk_guard": {
        "enabled": False,
        "min_free_gb": 5,
        "resume_margin_gb": 2,
        "check_interval": 120,
        "path": "",
        "suggest_cleanup": True,   # v2.30: offer to delete finished torrents when the disk is full
    },
    "traffic": {
        "enabled": False,
        "monthly_cap_gb": 0,   # v2.30: monthly limit of the internet plan (download + upload), 0 = off
        "cap_reset_day": 1,    # v2.31: day of the month the plan's allowance starts again (1–28)
        "cap_action": "none",  # v2.31: "turtle" = switch on qBittorrent's alternative speed limits at 100 %
    },
    "computer": {
        "name": "",
        "mac": "",
        "ip": "",
        "broadcast": "",
        "ssh_user": "",
        "ssh_port": 22,
    },
    "terminal": {
        "enabled": False,
        "idle_minutes": 5,
        "command_timeout": 60,
    },
    "auto_recover": {
        "enabled": False,
        "resume_wait_sec": 90,
    },
    "wan_monitor": {
        "enabled": False,
        "check_interval": 20,
        "fail_threshold": 3,
        "min_outage_sec": 60,
        "targets": ["1.1.1.1:443", "8.8.8.8:53", "9.9.9.9:443"],
    },
    "search": {
        "engines": ["qbt", "apibay", "torrentscsv", "yts", "nyaa", "knaben"],
        "max_results": 25,
        "indexer_kind": "prowlarr",   # Prowlarr / Jackett (v2.30): "prowlarr" or "jackett"
        "indexer_url": "",
        "indexer_key": "",
        "indexer_categories": [],     # v2.31: Newznab top-level categories to search (empty = all)
    },
    "watchlist": {
        "enabled": False,
        "interval_h": 6,
        "items": [],
    },
    "media_server": {
        "enabled": False,
        "kind": "jellyfin",
        "url": "",
        "token": "",
    },
    "menu": {
        "pinned": [],
    },
    "auto_backup": {
        "enabled": False,
        "weekday": 6,
        "time": "04:30",
        "key": "",
        "accounts": False,   # whether encrypted backups hold the WebUI's accounts (webui.json) as well
    },
    "heartbeat": {
        "enabled": False,
        "url": "",
        "interval_min": 5,
    },
    "push": {                  # v2.31: second channel for alerts (ntfy or Gotify)
        "kind": "",            # "ntfy" | "gotify" | "" (off)
        "url": "",             # ntfy: https://ntfy.sh/<topic>; Gotify: https://gotify.example.com
        "token": "",           # ntfy access token (optional) or Gotify application token
        "only_critical": True, # False: every alert, not only the important ones
    },
    "memory": {
        "swappiness": 0,       # v2.48: how early idle programs move to the swap (0 = leave the system's own value)
    },
    "disk_forecast": {
        "enabled": False,
        "alert_hours": 48,
    },
    "computers": {
        "extra": [],
        "schedules": [],
    },
    "category_rules": {
        "enabled": False,
        "rules": [],
    },
    "extras": {                # v2.48: what somebody with little memory may want to do without
        "shows": False,
        "unpack": False,
        "convert": False,
        "movies": False,
        "gate": False,         # v2.49: a Divoom Times Gate on the home network shows qBot's figures
        "frame": False,        # v2.49: the same on a Divoom Times Frame
    },
    "timesgate": {
        "ip": "",
        "token": "",           # the Local Token that the Divoom app shows for the clock
        "faces": ["torrent", "disk", "wolf", "system", "event"],   # from left to right; "" leaves a screen alone
        "wolf_move": True,     # wolf and time in motion, which the clock fetches from qBot; off: pictures at rest, without seconds
        "seconds": True,       # of the time in motion
        "digits": 0,           # the shape of the digits that the clock itself writes (core/divoom/times_gate/live.py)
        "wolf_sec": 45,        # wolf and time in turns: so long the wolf stays
        "time_sec": 15,        # and so long the time
        "power": True,         # the screens are on
        "wake": True,          # they may be on when the power comes back
        "color": "Blue",       # a theme of TDRainmeter, one colour (#rrggbb) or the four colours of a theme
        "follow": True,        # TDRainmeter may change the colour
        "night": False,        # darker at night, or off
        "night_from": "23:00",
        "night_to": "07:00",
        "night_bright": 0,     # per cent; 0 switches the screens off
        "off": False,          # kept by qBot itself: it has switched the screens off
        "day_bright": 0,       # kept by qBot itself: the brightness to go back to after the night
        "early": 0,            # so many seconds the time on the clock is ahead of ours (-60 to 60)
        "alert": True,         # the lamps signal finished downloads and important alerts
        "light": True,         # the lamps of the clock take the colour as well
        "bright": 100,
    },
    "timesframe": {
        "ip": "",
        "token": "",
        "color": "Blue",
        "follow": True,
        "night": False,        # darker at night, or off
        "night_from": "23:00",
        "night_to": "07:00",
        "night_bright": 0,     # per cent; 0 switches the screens off
        "off": False,          # kept by qBot itself: it has switched the screens off
        "day_bright": 0,       # kept by qBot itself: the brightness to go back to after the night
        "power": True,
        "wake": True,
    },
    "flows": {                 # v2.48: the automation engine (core/flows/model.py says what goes in here)
        "max_day": 40,
        "goals": {},
        "rules": [],
    },
}


def update_config_values(
    config_path: Path, updates: dict[tuple[str, str], Any]
) -> None:
    """Thread-safely update selected section/key fields in config.json with chmod 600."""
    cfg_path = Path(config_path)
    with _CONFIG_WRITE_LOCK:
        data: dict[str, Any] = {}
        if cfg_path.exists():
            try:
                raw = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = raw
            except (OSError, json.JSONDecodeError) as exc:
                raise ConfigError(f"Could not read '{cfg_path}': {exc}") from exc
        else:
            data = _deep_merge(DEFAULT_CONFIG, {})

        for (section, field), value in updates.items():
            sec_obj = data.get(section)
            if not isinstance(sec_obj, dict):
                sec_obj = {}
                data[section] = sec_obj
            sec_obj[field] = value

        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        try:
            refresh_backup(cfg_path)   # the last good version, used if a power cut damages the new one
            atomic_write_text(cfg_path, payload)
        except OSError as exc:
            raise ConfigError(f"Failed to save '{cfg_path}': {exc}") from exc


# Start of the load_config() warning that tells main.py config.json had to be restored from its backup.
CONFIG_RESTORED_WARNING = "[config restored]"


# Settings of the second torrent client, which qBot no longer has (v2.44.0).
_REMOVED_SECTIONS = ("torrent", "transmission")
_REMOVED_FIELDS = (("watchdog", "transmission_restart_cmd"), ("watchdog", "secondary_probe_every"))


def _drop_removed_settings(data: dict[str, Any]) -> bool:
    """Remove settings of features that no longer exist (they include a password). True: something was removed."""
    gone = [data.pop(name) for name in _REMOVED_SECTIONS if name in data]
    for section, field in _REMOVED_FIELDS:
        sec = data.get(section)
        if isinstance(sec, dict) and field in sec:
            gone.append(sec.pop(field))
    return bool(gone)


def load_config(config_path: Path) -> tuple[dict[str, Any], list[str]]:
    """Load config from JSON file and apply QBOT_* ENV overrides."""
    warnings: list[str] = []
    file_data: dict[str, Any] = {}

    if config_path.exists():
        if os.name == "posix":
            file_mode = stat.S_IMODE(config_path.stat().st_mode)
            if file_mode & 0o077:
                warnings.append(
                    f"Security warning: '{config_path}' is readable by group/others "
                    f"(mode {oct(file_mode)}). Run: chmod 600 {config_path}"
                )
        try:
            loaded, source = load_json_with_backup(config_path)
        except ValueError as exc:
            raise ConfigError(f"Invalid JSON in '{config_path}': {exc}") from exc
        file_data = loaded if isinstance(loaded, dict) else {}
        if source == "backup":
            try:
                atomic_write_text(config_path, json.dumps(file_data, ensure_ascii=False, indent=2) + "\n")
            except OSError:
                pass
            warnings.append(f"{CONFIG_RESTORED_WARNING} '{config_path}' was damaged and has been restored "
                            f"from '{backup_path(config_path)}'; the damaged file is kept as *.corrupt.")
    elif not os.getenv("QBOT_BOT_TOKEN"):
        raise ConfigError(
            f"Config file '{config_path}' not found. Run 'python3 setup.py' to create it "
            f"or set QBOT_* environment variables."
        )

    if _drop_removed_settings(file_data):
        try:
            atomic_write_text(config_path, json.dumps(file_data, ensure_ascii=False, indent=2) + "\n")
            refresh_backup(config_path)   # the backup would otherwise keep the removed password
        except OSError:
            pass   # read-only config: the settings are ignored all the same
    cfg = _deep_merge(DEFAULT_CONFIG, file_data)

    env_map: list[tuple[str, tuple[str, str], Callable[[str], Any]]] = [
        ("QBOT_BOT_TOKEN", ("telegram", "bot_token"), str),
        ("QBOT_ADMIN_IDS", ("telegram", "admin_ids"), _parse_int_list),
        ("QBOT_USER_IDS", ("telegram", "user_ids"), _parse_int_list),
        ("QBOT_OPERATOR_IDS", ("telegram", "operator_ids"), _parse_int_list),
        ("QBOT_QBT_URL", ("qbittorrent", "url"), str),
        ("QBOT_QBT_USERNAME", ("qbittorrent", "username"), str),
        ("QBOT_QBT_PASSWORD", ("qbittorrent", "password"), str),
        ("QBOT_QBT_VERIFY_SSL", ("qbittorrent", "verify_ssl"), _parse_bool),
        ("QBOT_DEFAULT_SAVE_PATH", ("qbittorrent", "default_save_path"), str),
        ("QBOT_LANGUAGE", ("bot", "language"), str),
        ("QBOT_TIMEZONE", ("bot", "timezone"), str),
        ("QBOT_LOG_LEVEL", ("bot", "log_level"), str),
        ("QBOT_SEED_TARGET_HOURS", ("bot", "seed_target_hours"), int),
    ]
    for env_key, (section, field), parser in env_map:
        raw_val = os.getenv(env_key)
        if raw_val is not None and raw_val.strip() != "":
            try:
                cfg[section][field] = parser(raw_val)
            except ValueError as exc:
                raise ConfigError(
                    f"Invalid value for environment variable '{env_key}': '{raw_val}'"
                ) from exc

    _validate_config(cfg, without_telegram=runs_without_telegram(config_path))
    return cfg, warnings


def runs_without_telegram(path: Path) -> bool:
    """The WebUI has an account, or waits for its first one: then a bot token is a matter of choice."""
    return any(path.with_name(name).is_file() for name in ("webui.json", ".first_run.json"))


def _validate_config(cfg: dict[str, Any], without_telegram: bool = False) -> None:
    token = str(cfg["telegram"].get("bot_token", "")).strip()
    alone = without_telegram and not token
    if not alone and (
        not token
        or "PUT_YOUR_BOT_TOKEN" in token
        or "YOUR_TELEGRAM_BOT_TOKEN" in token
        or ":" not in token
    ):
        raise ConfigError("A valid Telegram 'bot_token' is required.")

    admin_ids = cfg["telegram"].get("admin_ids", [])
    if not isinstance(admin_ids, list) or not admin_ids and not without_telegram:
        raise ConfigError("At least one numeric ID must be set in 'telegram.admin_ids'.")
    if not all(isinstance(uid, int) and not isinstance(uid, bool) for uid in admin_ids):
        raise ConfigError("All entries in 'telegram.admin_ids' must be integers.")

    user_ids = cfg["telegram"].get("user_ids", [])
    if not isinstance(user_ids, list) or not all(
        isinstance(uid, int) and not isinstance(uid, bool) for uid in user_ids
    ):
        raise ConfigError("All entries in 'telegram.user_ids' must be integers.")

    operator_ids = cfg["telegram"].get("operator_ids", [])
    if not isinstance(operator_ids, list) or not all(
        isinstance(uid, int) and not isinstance(uid, bool) for uid in operator_ids
    ):
        raise ConfigError("All entries in 'telegram.operator_ids' must be integers.")

    poll_timeout = cfg["telegram"].get("poll_timeout", 30)
    if not isinstance(poll_timeout, int) or not (5 <= poll_timeout <= 60):
        raise ConfigError("'telegram.poll_timeout' must be an integer between 5 and 60.")

    qbt_url = str(cfg["qbittorrent"].get("url", "")).strip().rstrip("/")
    if not (qbt_url.startswith("http://") or qbt_url.startswith("https://")):
        raise ConfigError("'qbittorrent.url' must start with http:// or https://")
    cfg["qbittorrent"]["url"] = qbt_url

    seed_hours = cfg["bot"].get("seed_target_hours", 150)
    if not isinstance(seed_hours, (int, float)) or isinstance(seed_hours, bool) or seed_hours < 0:
        raise ConfigError("'bot.seed_target_hours' must be a non-negative number.")
