from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import shlex
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote_plus

from api.qbittorrent import QBittorrentAuthError, QBittorrentClient, QBittorrentError
from core.auth import AuthManager, Role
from core.automation import AutomationService
from core.bencode import BencodeError, parse_torrent_bytes
from core.config import ConfigError, update_config_values
from core.formatters import (
    format_eta,
    format_limit,
    format_size,
    format_speed,
    format_state,
    format_tracker_status,
    is_paused_state,
    safe_category,
    safe_tracker_host,
    truncate,
)
from core.i18n import Translator, get_language_label, is_supported_language
from core.notifier import CompletionNotifier
from core.scheduler import SpeedScheduler
from core.state import StateStore
from handlers.v25_panels import V25Panels
from handlers.v26_panels import PINNABLE_MAP, V26Panels
from monitor.network_info import collect_network_snapshot
from monitor.health_watcher import HealthWatcher
from monitor.maintenance import (
    build_export_backup,
    read_bot_log_tail,
    safe_delete_orphan,
    scan_orphans,
)
from monitor.system_info import collect_system_snapshot
from telegram.client import TelegramClient, TelegramError, escape_html

_MAGNET_RE = re.compile(r"magnet:\?xt=urn:[^\s]+", re.IGNORECASE)
_BTIH_RE = re.compile(r"xt=urn:btih:([A-Za-z0-9]{32,40})", re.IGNORECASE)
_TORRENT_URL_RE = re.compile(r"https?://[^\s]+\.torrent(?:\?[^\s]*)?", re.IGNORECASE)
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_FILTERS: Dict[str, Tuple[Optional[str], str]] = {
    "all": (None, "filter_all"),
    "dl": ("downloading", "filter_dl"),
    "up": ("seeding", "filter_up"),
    "cp": ("completed", "filter_cp"),
    "ps": ("paused", "filter_ps"),
    "er": ("errored", "filter_er"),
}

_SORT_MODES: Dict[str, Tuple[str, bool, str]] = {
    "ad": ("added_on", True, "sort_added"),
    "sp": ("dlspeed", True, "sort_speed"),
    "sz": ("size", True, "sort_size"),
    "pr": ("progress", True, "sort_progress"),
    "rt": ("ratio", True, "sort_ratio"),
    "sd": ("seeding_time", True, "sort_seed_time"),
}
_SORT_ORDER = ("ad", "sp", "sz", "pr", "rt", "sd")

_GLOBAL_DL_PRESETS_KB = [0, 1024, 2048, 5120, 10240]
_GLOBAL_UL_PRESETS_KB = [0, 256, 512, 1024, 2048]
_TORRENT_PRESETS_KB = [0, 512, 1024, 3072, 5120]

_VIDEO_EXTS = {
    ".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv",
    ".webm", ".ts", ".m2ts", ".flv", ".mpg", ".mpeg",
}
_JUNK_EXTS = {
    ".nfo", ".txt", ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".url", ".htm", ".html", ".sfv", ".md5", ".exe", ".diz",
}

_FILES_PER_PAGE = 6
_FOLDERS_PER_PAGE = 8
_ORPHANS_PER_PAGE = 6
_PENDING_TTL_SEC = 600
_INPUT_TTL_SEC = 180
_MAX_PENDING_ADDS = 10
_LIVE_DURATION_SEC = 60
_LIVE_INTERVAL_SEC = 8.0
_ENTWARE_INIT_SCRIPT = Path("/opt/etc/init.d/S99qbot")


def _parse_semver(ver: str) -> Tuple[int, ...]:
    nums: List[int] = []
    for part in str(ver or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            nums.append(int(digits))
        else:
            break
    return tuple(nums) if nums else (0, 0, 0)


def _is_forced_state(torrent: Dict[str, Any]) -> bool:
    return bool(torrent.get("force_start")) or str(torrent.get("state", "")).startswith("forced")


def _is_video_file(file_entry: Dict[str, Any]) -> bool:
    return Path(str(file_entry.get("name") or "").lower()).suffix in _VIDEO_EXTS


def _is_junk_or_sample(file_entry: Dict[str, Any]) -> bool:
    name = str(file_entry.get("name") or "").lower()
    folder = str(file_entry.get("folder") or "").lower()
    if Path(name).suffix in _JUNK_EXTS or "sample" in name:
        return True
    return bool(folder and any("sample" in seg for seg in folder.split("/")))


def _prio_icon(prio: int) -> str:
    return "⬜" if prio <= 0 else ("🔥" if prio >= 6 else "✅")


def _qbt_log_icon(log_type: int) -> str:
    return "🔴" if log_type == 8 else ("⚠️" if log_type == 4 else "ℹ️")


def _colored_torrent_bar(progress: float, state: str, width: int = 8) -> str:
    pct = max(0.0, min(1.0, float(progress or 0.0)))
    filled = int(round(pct * width))
    st = str(state or "")
    if st in ("error", "missingFiles"):
        r = max(1, filled)
        return "🟥" * r + "⬛" * (width - r)
    if pct <= 0.0 and st not in ("downloading", "forcedDL", "metaDL", "checkingDL", "allocating"):
        return "⬛" * width
    if is_paused_state(st) or st in ("stalledDL", "queuedDL", "checkingResumeData"):
        return "🟨" * filled + "⬜" * (width - filled)
    if pct >= 1.0 or st in ("uploading", "forcedUP", "stalledUP", "queuedUP", "checkingUP"):
        return "🟦" * filled + "⬜" * (width - filled)
    return "🟩" * filled + "⬜" * (width - filled)


def _storage_usage_bar(used_pct: float, width: int = 8) -> str:
    pct = max(0.0, min(100.0, float(used_pct or 0.0)))
    filled = int(round((pct / 100.0) * width))
    ch = "🟥" if pct >= 90.0 else ("🟨" if pct >= 75.0 else "🟩")
    return ch * filled + "⬜" * (width - filled)


def _temp_indicator(temp_c: Optional[int]) -> str:
    if temp_c is None:
        return "⚪"
    return "🔴" if temp_c >= 49 else ("🟡" if temp_c >= 40 else "🟢")


def _format_timestamp(ts: Any) -> str:
    try:
        val = int(ts or 0)
        return datetime.fromtimestamp(val).strftime("%d.%m.%Y %H:%M") if val > 0 else "—"
    except (ValueError, OSError, OverflowError):
        return "—"


def _format_duration(seconds: Any) -> str:
    try:
        sec = int(seconds or 0)
    except (TypeError, ValueError):
        return "—"
    if sec <= 0:
        return "—"
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m" if mins > 0 else f"{secs}s"


def _format_hours_duration(seconds: Any) -> str:
    try:
        sec = int(seconds or 0)
    except (TypeError, ValueError):
        return "—"
    if sec <= 0:
        return "—"
    total_hours, rem = divmod(sec, 3600)
    mins, secs = divmod(rem, 60)
    if total_hours >= 24:
        days, rem_h = divmod(total_hours, 24)
        return f"{total_hours}h {mins}m ({days}d {rem_h}h)"
    if total_hours > 0:
        return f"{total_hours}h {mins}m"
    return f"{mins}m" if mins > 0 else f"{secs}s"


def _extract_magnet_hash(link: str) -> str:
    m = _BTIH_RE.search(link or "")
    if not m:
        return ""
    raw = m.group(1).strip()
    if len(raw) == 40:
        return raw.lower()
    if len(raw) == 32:
        try:
            return base64.b32decode(raw.upper()).hex().lower()
        except Exception:
            return ""
    return ""


def _get_free_bytes(path_str: str) -> Optional[int]:
    cleaned = str(path_str or "").strip()
    if not cleaned:
        return None
    p = Path(cleaned)
    while not p.exists() and p.parent != p:
        p = p.parent
    if not p.exists():
        return None
    try:
        if hasattr(os, "statvfs"):
            st = os.statvfs(str(p))
            return int(st.f_bavail * st.f_frsize)
        return int(shutil.disk_usage(str(p)).free)
    except OSError:
        return None


class BotRouter:
    """Routes Telegram messages and inline callback queries to qBittorrent & Entware actions."""

    def __init__(
        self,
        tg: TelegramClient,
        qbt: QBittorrentClient,
        auth: AuthManager,
        translator: Translator,
        default_save_path: str = "",
        items_per_page: int = 5,
        scheduler: Optional[SpeedScheduler] = None,
        disk_paths: Optional[List[str]] = None,
        smart_devices: Optional[List[str]] = None,
        watcher: Optional[HealthWatcher] = None,
        state: Optional[StateStore] = None,
        log_file: Optional[Path] = None,
        secrets: Optional[List[str]] = None,
        seed_target_hours: float = 150,
        watchdog_restart_cmd: str = "",
        app_version: str = "2.6.0",
        github_repo: str = "TheDarkRoot/qBot",
        on_language_change: Optional[Callable[[], None]] = None,
        config_path: Optional[Path] = None,
        notifier: Optional[CompletionNotifier] = None,
        cfg: Optional[Dict[str, Any]] = None,
        automation: Optional[AutomationService] = None,
    ) -> None:
        self._tg = tg
        self._qbt = qbt
        self._auth = auth
        self._tr = translator
        self._default_save_path = default_save_path
        self._per_page = max(1, min(15, int(items_per_page)))
        self._scheduler = scheduler
        self._disk_paths = list(disk_paths or [])
        self._smart_devices = list(smart_devices) if smart_devices is not None else ["auto"]
        self._watcher = watcher
        self._state = state
        self._log_file = log_file
        self._secrets = list(secrets or [])
        self._seed_target_hours = max(0.0, float(seed_target_hours or 0.0))
        self._watchdog_restart_cmd = str(watchdog_restart_cmd or "").strip()
        self._app_version = str(app_version or "2.6.0").lstrip("vV")
        self._github_repo = github_repo if _REPO_RE.match(github_repo or "") else "TheDarkRoot/qBot"
        self._on_language_change = on_language_change
        self._config_path = config_path
        self._notifier = notifier
        self._cfg = cfg if isinstance(cfg, dict) else {}
        self._automation = automation
        self._logger = logging.getLogger("qbot.router")

        self._lock = threading.RLock()
        self._shutdown_event = threading.Event()
        self._pending_adds: Dict[str, Dict[str, Any]] = {}
        self._pending_inputs: Dict[int, Dict[str, Any]] = {}
        self._orphan_scans: Dict[str, Dict[str, Any]] = {}
        self._find_cache: Dict[str, Dict[str, Any]] = {}
        self._batch_cats: Dict[int, List[str]] = {}
        self._sort_prefs: Dict[int, str] = {}
        self._last_msg_id: Dict[int, int] = {}
        raw_panels = self._state.get("active_panel_ids", {}) if self._state is not None else {}
        self._active_panels: Dict[str, int] = (
            {str(k): int(v) for k, v in raw_panels.items() if str(k) and isinstance(v, int)}
            if isinstance(raw_panels, dict)
            else {}
        )
        self._hash_cache: Dict[str, str] = {}
        self._live_tracks: Dict[int, Dict[str, Any]] = {}
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="qbot-worker")
        self._v25 = V25Panels(self)
        self._v26 = V26Panels(self)
        if not getattr(self._tg, "_qbot_tracked", False):
            _orig_send = self._tg.send_message
            def _tracked_send(*args: Any, **kwargs: Any) -> Any:
                res = _orig_send(*args, **kwargs)
                if isinstance(res, dict) and res.get("message_id"):
                    cid = (res.get("chat") or {}).get("id")
                    if cid is not None:
                        self._track_msg(int(cid), res["message_id"])
                return res
            self._tg.send_message = _tracked_send  # type: ignore[method-assign]
            _orig_doc = self._tg.send_document
            def _tracked_doc(*args: Any, **kwargs: Any) -> Any:
                res = _orig_doc(*args, **kwargs)
                if isinstance(res, dict) and res.get("message_id"):
                    cid = (res.get("chat") or {}).get("id")
                    if cid is not None:
                        self._track_msg(int(cid), res["message_id"])
                return res
            self._tg.send_document = _tracked_doc  # type: ignore[method-assign]
            setattr(self._tg, "_qbot_tracked", True)

    def shutdown(self) -> None:
        self._shutdown_event.set()
        with self._lock:
            for entry in list(self._live_tracks.values()):
                entry["stop"].set()
            self._live_tracks.clear()
        self._executor.shutdown(wait=False)

    def _run_bg(self, fn: Callable[..., Any], *args: Any) -> None:
        def _wrapped() -> None:
            try:
                fn(*args)
            except (TelegramError, QBittorrentError) as exc:
                self._logger.error("Background task %s failed: %s", fn.__name__, exc)
            except Exception as exc:
                self._logger.exception("Unexpected error in %s: %s", fn.__name__, exc)

        self._executor.submit(_wrapped)

    def _stop_live_track(self, chat_id: int) -> bool:
        with self._lock:
            entry = self._live_tracks.pop(chat_id, None)
        if entry is not None:
            entry["stop"].set()
            return True
        return False

    def _get_sort(self, chat_id: int) -> str:
        with self._lock:
            saved = self._sort_prefs.get(chat_id)
        if saved in _SORT_MODES:
            return saved
        if self._state is not None:
            persisted = str(self._state.get("list_sort") or "")
            if persisted in _SORT_MODES:
                return persisted
        return "ad"

    def _set_sort(self, chat_id: int, code: str) -> str:
        valid = code if code in _SORT_MODES else "ad"
        with self._lock:
            self._sort_prefs[chat_id] = valid
        if self._state is not None:
            self._state.set("list_sort", valid)
        return valid

    def _track_msg(self, chat_id: int, msg_id: Any) -> None:
        try:
            mid = int(msg_id)
        except (TypeError, ValueError):
            return
        with self._lock:
            if mid > self._last_msg_id.get(chat_id, 0):
                self._last_msg_id[chat_id] = mid

    def _send_msg(
        self, chat_id: int, text: str, reply_markup: Optional[Dict[str, Any]] = None
    ) -> int:
        res = self._tg.send_message(chat_id, text, reply_markup=reply_markup)
        if isinstance(res, dict) and res.get("message_id"):
            mid = int(res["message_id"])
            self._track_msg(chat_id, mid)
            return mid
        return 0

    def _clear_old_buttons(self, chat_id: int, msg_id: int) -> None:
        try:
            self._tg.edit_message_reply_markup(chat_id, msg_id, reply_markup={"inline_keyboard": []})
        except TelegramError:
            pass

    def _delete_or_clear(self, chat_id: int, msg_id: int) -> None:
        if not msg_id:
            return
        try:
            self._tg.delete_message(chat_id, msg_id)
            return
        except TelegramError:
            pass
        self._clear_old_buttons(chat_id, msg_id)

    def _set_active_panel(self, chat_id: int, new_msg_id: int) -> Optional[int]:
        if not new_msg_id:
            return None
        key = str(chat_id)
        with self._lock:
            old_id = self._active_panels.get(key)
            self._active_panels[key] = int(new_msg_id)
            snapshot = dict(self._active_panels)
        if self._state is not None:
            self._state.set("active_panel_ids", snapshot)
        return old_id if (old_id and old_id != new_msg_id) else None

    def _send_panel(
        self, chat_id: int, text: str, reply_markup: Optional[Dict[str, Any]] = None
    ) -> int:
        new_id = self._send_msg(chat_id, text, reply_markup=reply_markup)
        if new_id:
            old_id = self._set_active_panel(chat_id, new_id)
            if old_id:
                self._delete_or_clear(chat_id, old_id)
        return new_id

    def _update_msg(
        self, chat_id: int, msg_id: int, text: str, reply_markup: Optional[Dict[str, Any]] = None
    ) -> int:
        with self._lock:
            last_id = self._last_msg_id.get(chat_id, 0)
        if last_id > msg_id:
            new_id = self._send_msg(chat_id, text, reply_markup=reply_markup)
            if new_id:
                old_id = self._set_active_panel(chat_id, new_id)
                if old_id and old_id != msg_id:
                    self._delete_or_clear(chat_id, old_id)
                self._delete_or_clear(chat_id, msg_id)
            else:
                self._clear_old_buttons(chat_id, msg_id)
            return new_id or msg_id
        self._track_msg(chat_id, msg_id)
        self._tg.edit_message_text(chat_id, msg_id, text, reply_markup=reply_markup)
        return msg_id

    def _remember_hash(self, full_hash: str) -> str:
        h = str(full_hash or "")
        short = h[:12]
        if short and len(h) > 12:
            with self._lock:
                if len(self._hash_cache) > 500:
                    self._hash_cache.clear()
                self._hash_cache[short] = h
        return short

    def _find_by_short_hash(self, short_hash: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            cached_full = self._hash_cache.get(short_hash)
        if cached_full:
            found = self._qbt.get_torrent(cached_full)
            if found is not None:
                return found
            with self._lock:
                self._hash_cache.pop(short_hash, None)
        for t in self._qbt.get_torrents():
            h = str(t.get("hash", ""))
            if h.startswith(short_hash):
                self._remember_hash(h)
                return t
        return None

    def send_pending_update_report(self, qbt_ver: str = "") -> None:
        """Send a post-restart update completion report if /update triggered this restart."""
        if self._state is None:
            return
        pending = self._state.get("pending_update_report")
        if not isinstance(pending, dict):
            return
        self._state.set("pending_update_report", None)

        chat_id = pending.get("chat_id")
        if not isinstance(chat_id, int):
            return

        from_ver = str(pending.get("from_version") or "?").lstrip("vV")
        to_ver = self._app_version
        started_ts = float(pending.get("started_at") or time.time())
        started_str = str(pending.get("started_str") or "—")
        finished_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        elapsed_sec = max(1, int(round(time.time() - started_ts)))
        mins, secs = divmod(elapsed_sec, 60)
        elapsed_str = f"{mins}m {secs}s" if mins > 0 else f"{secs}s"

        text = self._tr.t(
            "update_report_msg",
            old_ver=f"v{escape_html(from_ver)}",
            new_ver=f"v{escape_html(to_ver)}",
            started=escape_html(started_str),
            finished=escape_html(finished_str),
            elapsed=elapsed_str,
            qbt_ver=escape_html(qbt_ver or "—"),
        )
        mk = {"inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:new"}]]}
        try:
            self._send_msg(chat_id, text, reply_markup=mk)
        except TelegramError as exc:
            self._logger.warning("Failed to send post-update report to %s: %s", chat_id, exc)

    def handle_update(self, update: Dict[str, Any]) -> None:
        if "message" in update:
            self._handle_message(update["message"])
        elif "callback_query" in update:
            self._handle_callback(update["callback_query"])

    # =========================================================================
    # TAM KAPSAMLI BOT ICI AYARLAR (/settings)
    # =========================================================================

    def _render_settings_home(self) -> Tuple[str, Dict[str, Any]]:
        text = self._tr.t("settings_title", version=f"v{self._app_version}")
        rows = [
            [
                {"text": f"🔐 {self._tr.t('settings_cat_sec')}", "callback_data": "cf:c:sec"},
                {"text": f"⚡ {self._tr.t('settings_cat_dl')}", "callback_data": "cf:c:dl"},
            ],
            [
                {"text": f"🖥 {self._tr.t('settings_cat_sys')}", "callback_data": "cf:c:sys"},
                {"text": f"🧹 {self._tr.t('settings_cat_mnt')}", "callback_data": "cf:c:mnt"},
            ],
            [{"text": f"📌 {self._tr.t('settings_btn_pins')}", "callback_data": "mp:m"}],
            [
                {"text": f"⬆️ {self._tr.t('menu_btn_update')}", "callback_data": "up:ck"},
                {"text": f"🌐 {self._tr.t('menu_btn_lang')}", "callback_data": "ln:open"},
            ],
            [{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    def _render_settings_category(self, cat: str) -> Tuple[str, Dict[str, Any]]:
        if cat == "sec":
            text = self._tr.t("settings_cat_sec_msg")
            rows = [
                [
                    {"text": f"🔑 {self._tr.t('settings_btn_security')}", "callback_data": "cf:sec"},
                    {"text": f"👥 {self._tr.t('settings_btn_users')}", "callback_data": "us:m"},
                ],
                [{"text": f"🖥 {self._tr.t('menu_btn_profiles')}", "callback_data": "pf:m"}],
                [
                    {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:m"},
                    {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                ],
            ]
            return text, {"inline_keyboard": rows}
        if cat == "dl":
            text = self._tr.t("settings_cat_dl_msg")
            try:
                t_on = self._qbt.get_speed_limits_mode()
                ts = self._tr.t("turtle_on" if t_on else "turtle_off")
                turtle_txt = f"🐢 {self._tr.t('btn_turtle_toggle')}: {ts}"
            except QBittorrentError:
                turtle_txt = f"🐢 {self._tr.t('btn_turtle_toggle')}"
            rows = [
                [
                    {"text": f"🔎 {self._tr.t('menu_btn_search')}", "callback_data": "sr:m"},
                    {"text": f"🏷 {self._tr.t('menu_btn_categories')}", "callback_data": "ct:m"},
                ],
                [
                    {"text": f"⚡ {self._tr.t('btn_speed')}", "callback_data": "sp:m"},
                    {"text": turtle_txt, "callback_data": "cf:tu"},
                ],
                [
                    {"text": f"⏰ {self._tr.t('menu_btn_schedule')}", "callback_data": "sc:rf"},
                    {"text": f"⚙️ {self._tr.t('settings_btn_sched')}", "callback_data": "ss:m"},
                ],
                [
                    {"text": f"📡 {self._tr.t('menu_btn_rss')}", "callback_data": "rs:fd"},
                    {"text": f"🧠 {self._tr.t('settings_btn_rules')}", "callback_data": "rl:m"},
                ],
                [{"text": f"🛠 {self._tr.t('settings_btn_general')}", "callback_data": "cf:gen"}],
                [
                    {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:m"},
                    {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                ],
            ]
            return text, {"inline_keyboard": rows}
        if cat == "sys":
            text = self._tr.t("settings_cat_sys_msg")
            rows = [
                [
                    {"text": f"🧩 {self._tr.t('menu_btn_services')}", "callback_data": "sv:ls"},
                    {"text": f"📦 {self._tr.t('menu_btn_opkg')}", "callback_data": "op:ck"},
                ],
                [
                    {"text": f"🛡 {self._tr.t('settings_btn_oom')}", "callback_data": "om:m"},
                    {"text": f"🌡 {self._tr.t('settings_btn_monitor')}", "callback_data": "ms:m"},
                ],
                [{"text": f"🤖 {self._tr.t('settings_btn_autotasks')}", "callback_data": "at:m"}],
                [
                    {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:m"},
                    {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                ],
            ]
            return text, {"inline_keyboard": rows}
        if cat == "mnt":
            text = self._tr.t("settings_cat_mnt_msg")
            rows = [
                [
                    {"text": f"💾 {self._tr.t('menu_btn_backup')}", "callback_data": "bk:m"},
                    {"text": f"📜 {self._tr.t('menu_btn_logs')}", "callback_data": "lg:qbot"},
                ],
                [
                    {"text": f"🧹 {self._tr.t('menu_btn_cleanup')}", "callback_data": "cl:sc"},
                    {"text": f"📈 {self._tr.t('settings_btn_digest')}", "callback_data": "dg:m"},
                ],
                [{"text": f"🌙 {self._tr.t('settings_btn_quiet')}", "callback_data": "qh:m"}],
                [
                    {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:m"},
                    {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                ],
            ]
            return text, {"inline_keyboard": rows}
        return self._render_settings_home()

    def _render_settings_security(self) -> Tuple[str, Dict[str, Any]]:
        info = self._qbt.get_connection_info()
        wd_lbl = escape_html(self._watchdog_restart_cmd) if self._watchdog_restart_cmd else "—"
        text = self._tr.t(
            "settings_sec_msg",
            url=escape_html(info["url"]),
            username=escape_html(info["username"]),
            password="••••••••" if info["has_password"] else "—",
            watchdog_cmd=wd_lbl,
        )
        rows = [
            [
                {"text": f"🔑 {self._tr.t('btn_set_pass')}", "callback_data": "cf:in:pass"},
                {"text": f"👤 {self._tr.t('btn_set_user')}", "callback_data": "cf:in:user"},
            ],
            [
                {"text": f"🌐 {self._tr.t('btn_set_url')}", "callback_data": "cf:in:url"},
                {"text": f"🔄 {self._tr.t('btn_set_wd')}", "callback_data": "cf:in:wd"},
            ],
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:sec"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _render_settings_general(self) -> Tuple[str, Dict[str, Any]]:
        save_lbl = escape_html(self._default_save_path) if self._default_save_path else "qBittorrent default"
        seed_lbl = (
            f"{int(self._seed_target_hours)}h"
            if self._seed_target_hours > 0
            else self._tr.t("off_label")
        )
        ap_on = self._notifier.global_auto_pause if self._notifier is not None else False
        ap_lbl = self._tr.t("on_label" if ap_on else "off_label")
        text = self._tr.t(
            "settings_gen_msg",
            save_path=save_lbl,
            seed_hours=seed_lbl,
            language=escape_html(self._tr.native_label),
        )
        text += f"\n⏸ {self._tr.t('btn_set_autopause')}: <b>{ap_lbl}</b>"
        rows = [
            [
                {"text": f"📁 {self._tr.t('btn_set_path')}", "callback_data": "cf:in:path"},
                {"text": f"🏆 {self._tr.t('btn_set_seed')}", "callback_data": "cf:in:seed"},
            ],
            [
                {"text": f"{'✅' if ap_on else '⬜'} {self._tr.t('btn_set_autopause')}: {ap_lbl}", "callback_data": "cf:ap"}
            ],
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:dl"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_settings_callback(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: List[str]
    ) -> None:
        sub = parts[1]
        if sub == "m":
            text, markup = self._render_settings_home()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "c" and len(parts) >= 3:
            text, markup = self._render_settings_category(parts[2])
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "sec":
            text, markup = self._render_settings_security()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "gen":
            text, markup = self._render_settings_general()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "tu":
            self._qbt.toggle_speed_limits_mode()
            toast = self._tr.t(
                "turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off"
            )
            text, markup = self._render_settings_category("dl")
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=toast)
            return

        if sub == "ap":
            if self._notifier is not None:
                nv = not self._notifier.global_auto_pause
                self._notifier.set_global_auto_pause(nv)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("bot", "auto_pause_on_seed_target"): nv})
                self._cfg.setdefault("bot", {})["auto_pause_on_seed_target"] = nv
            text, markup = self._render_settings_general()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("settings_saved"))
            return

        if sub == "cx":
            text, markup = self._render_settings_home()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("btn_cancel"))
            return

        if sub == "in" and len(parts) >= 3:
            field = parts[2]
            prompt_map = {
                "pass": "settings_prompt_pass",
                "user": "settings_prompt_user",
                "url": "settings_prompt_url",
                "wd": "settings_prompt_wd",
                "path": "settings_prompt_path",
                "seed": "settings_prompt_seed",
            }
            if field not in prompt_map:
                self._tg.answer_callback_query(cb_id)
                return

            with self._lock:
                self._pending_inputs[chat_id] = {
                    "user_id": user_id,
                    "field": field,
                    "msg_id": msg_id,
                    "meta": {},
                    "created_at": time.monotonic(),
                }
            back_cb = "cf:gen" if field in ("path", "seed") else "cf:sec"
            text = self._tr.t(prompt_map[field])
            markup = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": back_cb}]]}
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        self._tg.answer_callback_query(cb_id)

    def _consume_pending_input(
        self, chat_id: int, user_id: int, user_msg_id: Any, text: str
    ) -> bool:
        """Handle admin reply for active settings or v2.5 panel inputs."""
        with self._lock:
            pending = self._pending_inputs.get(chat_id)
            if not pending or pending["user_id"] != user_id:
                return False
            if (time.monotonic() - pending["created_at"]) > _INPUT_TTL_SEC:
                self._pending_inputs.pop(chat_id, None)
                return False
            self._pending_inputs.pop(chat_id, None)

        field = str(pending["field"])
        panel_msg_id = int(pending["msg_id"])
        meta = pending.get("meta") if isinstance(pending.get("meta"), dict) else {}

        if field in ("pass", "user", "url", "wd", "v26:pf_add") and user_msg_id:
            try:
                self._tg.delete_message(chat_id, int(user_msg_id))
            except TelegramError:
                pass

        val = text.strip()
        if field.startswith("v25:"):
            return self._v25.consume_input(chat_id, field, panel_msg_id, val, meta)
        if field.startswith("v26:"):
            return self._v26.consume_input(chat_id, field, panel_msg_id, val, meta)

        if val.lower() in ("/cancel", "/iptal"):
            t_out, mk = (
                self._render_settings_general()
                if field in ("path", "seed")
                else self._render_settings_security()
            )
            self._update_msg(chat_id, panel_msg_id, t_out, reply_markup=mk)
            return True

        try:
            if field == "pass":
                ver = self._qbt.test_and_update_credentials(password=val)
                if val and val not in self._secrets:
                    self._secrets.append(val)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("qbittorrent", "password"): val})
                self._cfg.setdefault("qbittorrent", {})["password"] = val
                banner = self._tr.t("settings_saved_qbt", ver=escape_html(ver))
                t_out, mk = self._render_settings_security()
            elif field == "user":
                ver = self._qbt.test_and_update_credentials(username=val)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("qbittorrent", "username"): val})
                self._cfg.setdefault("qbittorrent", {})["username"] = val
                banner = self._tr.t("settings_saved_qbt", ver=escape_html(ver))
                t_out, mk = self._render_settings_security()
            elif field == "url":
                if not (val.startswith("http://") or val.startswith("https://")):
                    raise ValueError("URL must start with http:// or https://")
                clean_url = val.rstrip("/")
                ver = self._qbt.test_and_update_credentials(base_url=clean_url)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("qbittorrent", "url"): clean_url})
                self._cfg.setdefault("qbittorrent", {})["url"] = clean_url
                banner = self._tr.t("settings_saved_qbt", ver=escape_html(ver))
                t_out, mk = self._render_settings_security()
            elif field == "wd":
                cleaned_wd = "" if val in ("-", "none", "off", "0") else val
                self._watchdog_restart_cmd = cleaned_wd
                if self._notifier is not None:
                    self._notifier.set_watchdog_restart_cmd(cleaned_wd)
                if self._automation is not None:
                    self._automation.set_watchdog_restart_cmd(cleaned_wd)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("watchdog", "restart_command"): cleaned_wd})
                self._cfg.setdefault("watchdog", {})["restart_command"] = cleaned_wd
                banner = self._tr.t("settings_saved")
                t_out, mk = self._render_settings_security()
            elif field == "path":
                cleaned_path = "" if val in ("-", "none", "default") else val
                self._default_save_path = cleaned_path
                if self._automation is not None:
                    self._automation.set_default_save_path(cleaned_path)
                if self._config_path is not None:
                    update_config_values(self._config_path, {("qbittorrent", "default_save_path"): cleaned_path})
                self._cfg.setdefault("qbittorrent", {})["default_save_path"] = cleaned_path
                banner = self._tr.t("settings_saved")
                t_out, mk = self._render_settings_general()
            elif field == "seed":
                hours = int(val)
                if hours < 0:
                    raise ValueError("Must be >= 0")
                self._seed_target_hours = float(hours)
                if self._notifier is not None:
                    self._notifier.set_seed_target_hours(float(hours))
                if self._config_path is not None:
                    update_config_values(
                        self._config_path,
                        {
                            ("bot", "seed_target_hours"): hours,
                            ("bot", "notify_on_seed_target"): hours > 0,
                        },
                    )
                self._cfg.setdefault("bot", {})["seed_target_hours"] = hours
                banner = self._tr.t("settings_saved")
                t_out, mk = self._render_settings_general()
            else:
                return True

            self._update_msg(chat_id, panel_msg_id, f"{banner}\n\n{t_out}", reply_markup=mk)
        except (QBittorrentAuthError, QBittorrentError, ConfigError, ValueError) as exc:
            err_banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
            t_out, mk = (
                self._render_settings_general()
                if field in ("path", "seed")
                else self._render_settings_security()
            )
            self._update_msg(chat_id, panel_msg_id, f"{err_banner}\n\n{t_out}", reply_markup=mk)
        return True

    # =========================================================================
    # DIL SECIM ARACI (ILK ACILIS + /lang)
    # =========================================================================

    def _build_lang_keyboard(self, include_menu_back: bool = True) -> Dict[str, Any]:
        cur = self._tr.language
        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for code, flag, native_name in self._tr.available_languages():
            mark = "• " if (include_menu_back and code == cur) else ""
            row.append({"text": f"{mark}{flag} {native_name}", "callback_data": f"ln:set:{code}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if include_menu_back:
            rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:m"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return {"inline_keyboard": rows}

    def send_initial_language_prompt(self, admin_ids: Iterable[int]) -> None:
        text = (
            "🌐 <b>Select Language / Dil Seçin</b>\n\n"
            "Welcome to <b>qBot</b>! Please choose your language below.\n"
            "You can change it anytime with <code>/lang</code>."
        )
        markup = self._build_lang_keyboard(include_menu_back=False)
        for chat_id in admin_ids:
            try:
                self._send_msg(int(chat_id), text, reply_markup=markup)
            except TelegramError as exc:
                self._logger.warning("Failed to send initial language prompt to %s: %s", chat_id, exc)

    def _render_lang_picker(self) -> Tuple[str, Dict[str, Any]]:
        return (
            self._tr.t("lang_title", current=escape_html(self._tr.native_label)),
            self._build_lang_keyboard(include_menu_back=True),
        )

    def _handle_lang_callback(
        self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]
    ) -> None:
        sub = parts[1]
        if sub == "open":
            text, markup = self._render_lang_picker()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        if sub == "set" and len(parts) >= 3:
            code = parts[2].strip().lower()
            if not is_supported_language(code):
                self._tg.answer_callback_query(cb_id)
                return
            applied = self._tr.set_language(code)
            if self._state is not None:
                self._state.set("language", applied)
                self._state.set("language_selected", True)
            if self._on_language_change is not None:
                self._run_bg(self._on_language_change)
            label = get_language_label(applied)
            text = self._tr.t("lang_changed", label=escape_html(label))
            markup = {
                "inline_keyboard": [
                    [
                        {"text": f"🌐 {self._tr.t('menu_btn_lang')}", "callback_data": "ln:open"},
                        {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                    ]
                ]
            }
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=label)
            return
        self._tg.answer_callback_query(cb_id)

    # =========================================================================
    # HIZLI ARAMA (/find) & GITHUB GUNCELLEME (/update + RAPORLU YENIDEN BASLATMA)
    # =========================================================================

    def _run_find_command(self, chat_id: int, query: str) -> None:
        cleaned = query.strip()
        if not cleaned:
            self._send_msg(chat_id, self._tr.t("find_usage"))
            return
        needle = cleaned.lower()
        matches = [
            t for t in self._qbt.get_torrents()
            if needle in f"{t.get('name', '')} {t.get('category', '')} {t.get('tags', '')}".lower()
        ]
        if not matches:
            self._send_msg(chat_id, self._tr.t("find_empty", query=escape_html(cleaned)))
            return
        sid = uuid.uuid4().hex[:6]
        with self._lock:
            if len(self._find_cache) >= 8:
                oldest = min(self._find_cache, key=lambda k: self._find_cache[k]["created_at"])
                del self._find_cache[oldest]
            self._find_cache[sid] = {
                "query": cleaned,
                "hashes": [str(t.get("hash", "")) for t in matches if t.get("hash")],
                "created_at": time.monotonic(),
            }
        text, markup = self._render_find_results(sid, 0)
        self._send_panel(chat_id, text, reply_markup=markup)

    def _render_find_results(self, sid: str, page: int) -> Tuple[str, Dict[str, Any]]:
        with self._lock:
            entry = self._find_cache.get(sid)
        if not entry:
            return self._tr.t("find_expired"), {"inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]}
        torrents = self._qbt.get_torrents(hashes=entry["hashes"]) if entry["hashes"] else []
        total = len(torrents)
        if total == 0:
            return self._tr.t("find_empty", query=escape_html(entry["query"])), {"inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]}
        total_pages = max(1, math.ceil(total / self._per_page))
        page = max(0, min(page, total_pages - 1))
        start = page * self._per_page
        chunk = torrents[start : start + self._per_page]
        lines = [self._tr.t("find_header", query=escape_html(entry["query"]), total=total, page=page + 1, pages=total_pages), ""]
        rows: List[List[Dict[str, str]]] = []
        for idx, t in enumerate(chunk, start=start + 1):
            progress = float(t.get("progress", 0.0))
            pct = progress * 100.0
            st = str(t.get("state", ""))
            lines.append(f"<b>{idx}.</b> {escape_html(truncate(str(t.get('name', 'Unknown')), 48))}")
            lines.append(f"   {format_state(st)} | {_colored_torrent_bar(progress, st, 8)} <b>{pct:.1f}%</b> ({format_size(t.get('size', 0))})")
            lines.append(f"   ⬇️ {format_speed(t.get('dlspeed', 0))}  ⬆️ {format_speed(t.get('upspeed', 0))}\n")
            short_hash = self._remember_hash(str(t.get("hash", "")))
            rows.append([{"text": f"{idx}. {truncate(str(t.get('name', '')), 26)} ({pct:.1f}%)", "callback_data": f"dt:{short_hash}:all:0"}])
        nav: List[Dict[str, str]] = []
        if page > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"fn:{sid}:{page - 1}"})
        nav.append({"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"})
        if page + 1 < total_pages:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"fn:{sid}:{page + 1}"})
        rows.append(nav)
        return "\n".join(lines).strip(), {"inline_keyboard": rows}

    def _fetch_latest_github_version(self) -> Tuple[Optional[str], str]:
        ctx = ssl.create_default_context()
        headers = {"User-Agent": f"qbot/{self._app_version}", "Accept": "application/vnd.github+json"}
        for url in (
            f"https://api.github.com/repos/{self._github_repo}/releases/latest",
            f"https://api.github.com/repos/{self._github_repo}/tags?per_page=5",
        ):
            req = urllib.request.Request(url=url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("tag_name"):
                    return str(data["tag_name"]).strip(), ""
                if isinstance(data, list) and data:
                    best = max((str(x.get("name", "")).strip() for x in data if isinstance(x, dict) and x.get("name")), key=_parse_semver, default="")
                    if best:
                        return best, ""
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    continue
                return None, f"HTTP {exc.code}"
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                return None, str(exc)[:140]
        return None, "No tags/releases found"

    def _render_update_panel(self) -> Tuple[str, Dict[str, Any]]:
        latest_tag, err = self._fetch_latest_github_version()
        cur_display = f"v{self._app_version}"
        has_entware = _ENTWARE_INIT_SCRIPT.exists()
        rows: List[List[Dict[str, str]]] = []
        if latest_tag is None:
            text = self._tr.t("update_check_fail", current=cur_display, error=escape_html(err))
        elif _parse_semver(latest_tag) > _parse_semver(self._app_version):
            text = self._tr.t("update_available", current=cur_display, latest=escape_html(latest_tag))
            if has_entware:
                rows.append([{"text": f"⬆️ {self._tr.t('btn_update_now')}", "callback_data": "up:go"}])
        else:
            text = self._tr.t("update_up_to_date", current=cur_display, latest=escape_html(latest_tag))
            if has_entware:
                rows.append([{"text": f"♻️ {self._tr.t('btn_update_reinstall')}", "callback_data": "up:go"}])
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:m"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "up:ck"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return text, {"inline_keyboard": rows}

    def _send_update_check(self, chat_id: int, msg_id: Optional[int], cb_id: Optional[str] = None) -> None:
        text, markup = self._render_update_panel()
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_panel(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))

    def _trigger_self_update(self, chat_id: int, msg_id: int) -> None:
        if not _ENTWARE_INIT_SCRIPT.exists():
            self._update_msg(chat_id, msg_id, self._tr.t("update_unsupported"))
            return
        if self._state is not None:
            self._state.set(
                "pending_update_report",
                {
                    "chat_id": int(chat_id),
                    "from_version": self._app_version,
                    "started_at": time.time(),
                    "started_str": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
                },
            )
        self._update_msg(chat_id, msg_id, self._tr.t("update_running"))
        script = (
            "sleep 2; export SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt; "
            f"curl -fsSL \"https://raw.githubusercontent.com/{self._github_repo}/main/install.sh?t=$(date +%s)\" | sh; "
            "find /opt/share/qbot -name '__pycache__' -type d -exec rm -rf {} +; /opt/etc/init.d/S99qbot restart"
        )
        try:
            subprocess.Popen(["sh", "-c", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            if self._state is not None:
                self._state.set("pending_update_report", None)
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))

    # =========================================================================
    # MESAJ ISLEME
    # =========================================================================

    def _handle_message(self, msg: Dict[str, Any]) -> None:
        from_user = msg.get("from") or {}
        user_id = from_user.get("id")
        chat_id = (msg.get("chat") or {}).get("id")
        if user_id is None or chat_id is None:
            return

        role = self._auth.get_role(user_id)
        if role is Role.UNAUTHORIZED:
            if self._auth.should_notify_unauthorized(user_id):
                self._logger.warning("Unauthorized message blocked from user_id=%s", user_id)
                self._send_msg(chat_id, self._tr.t("unauthorized", user_id=user_id))
            return

        msg_id = msg.get("message_id")
        self._stop_live_track(chat_id)

        text = (msg.get("text") or "").strip()
        if text and role is Role.ADMIN:
            if self._consume_pending_input(chat_id, int(user_id), msg_id, text):
                return

        self._track_msg(chat_id, msg_id)

        document = msg.get("document")
        if isinstance(document, dict):
            self._handle_document_upload(chat_id, int(user_id), role is Role.ADMIN, document)
            return

        if not text:
            return

        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].split("@")[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            self._dispatch_command(chat_id, int(user_id), role, cmd, arg)
            return

        magnets = _MAGNET_RE.findall(text)
        torrent_urls = _TORRENT_URL_RE.findall(text)
        links = magnets + [u for u in torrent_urls if u not in magnets]
        if links:
            self._open_preadd_for_links(chat_id, int(user_id), links)

    def _send_sysinfo_bg(self, chat_id: int, tab: str) -> None:
        text, markup = self._render_sysinfo(tab=tab, chat_id=chat_id)
        self._send_panel(chat_id, text, reply_markup=markup)

    def _dispatch_command(self, chat_id: int, user_id: int, role: Role, cmd: str, arg: str) -> None:
        is_admin = role is Role.ADMIN
        try:
            if cmd == "/start":
                torrents = self._qbt.get_torrents()
                self._send_msg(
                    chat_id,
                    self._tr.t(
                        "welcome_msg",
                        role=self._tr.t("role_admin" if is_admin else "role_user"),
                        user_id=user_id,
                        qbt_ver=escape_html(self._qbt.get_app_version()),
                        count=len(torrents),
                    ),
                )
            elif cmd == "/menu":
                text, markup = self._render_menu(is_admin=is_admin)
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/help":
                self._send_msg(chat_id, self._tr.t("help_msg"))
            elif cmd == "/status":
                text, markup = self._render_status(is_admin=is_admin)
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/find":
                self._run_find_command(chat_id, arg)
            elif cmd == "/search":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                if arg:
                    self._run_bg(self._v26.run_search_bg, chat_id, None, arg)
                else:
                    text, markup = self._v26.render_search_home()
                    self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/categories", "/cats"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v26.render_categories_panel(chat_id)
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/profiles", "/servers"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v26.render_profiles_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/backup", "/import"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v26.render_backup_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/quiet":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v26.render_quiet_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/rules":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v26.render_smart_rules_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/autotasks":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v26.render_auto_tasks_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/pins":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v26.render_menu_pins_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/list", "/all"):
                self._send_list(chat_id, "all", 0, is_admin=is_admin)
            elif cmd in ("/downloading", "/dl"):
                self._send_list(chat_id, "dl", 0, is_admin=is_admin)
            elif cmd in ("/seeding", "/up"):
                self._send_list(chat_id, "up", 0, is_admin=is_admin)
            elif cmd in ("/completed", "/done"):
                self._send_list(chat_id, "cp", 0, is_admin=is_admin)
            elif cmd in ("/paused", "/stopped"):
                self._send_list(chat_id, "ps", 0, is_admin=is_admin)
            elif cmd in ("/errored", "/errors"):
                self._send_list(chat_id, "er", 0, is_admin=is_admin)
            elif cmd == "/add":
                if not arg:
                    self._send_msg(chat_id, self._tr.t("help_msg"))
                    return
                self._open_preadd_for_links(chat_id, user_id, [arg])
            elif cmd in ("/settings", "/ayarlar"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._render_settings_home()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/services", "/servisler"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self._v25.send_services_bg, chat_id, None, None)
            elif cmd == "/opkg":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self._v25.send_opkg_check_bg, chat_id, None, None)
            elif cmd == "/oom":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v25.render_oom_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/digest", "/ozet"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._v25.render_digest_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/lang", "/language"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._render_lang_picker()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/update":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self._send_update_check, chat_id, None, None)
            elif cmd == "/sysinfo":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self._send_sysinfo_bg, chat_id, "dsk" if arg.strip().lower() in ("disk", "disks", "smart") else "sum")
            elif cmd == "/export":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self._send_export_backup, chat_id)
            elif cmd == "/logs":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._render_logs(src="qbt" if arg.strip().lower() in ("qbt", "qbittorrent") else "qbot")
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/cleanup":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self._send_cleanup_scan, chat_id, None)
            elif cmd == "/rss":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._handle_rss_command(chat_id, arg)
            elif cmd == "/schedule":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._handle_schedule_command(chat_id, arg)
            elif cmd == "/speed":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._handle_speed_command(chat_id, arg)
            elif cmd == "/turtle":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._qbt.toggle_speed_limits_mode()
                self._send_msg(chat_id, self._tr.t("turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off"))
            elif cmd == "/pauseall":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._qbt.pause_torrents("all")
                self._send_msg(chat_id, self._tr.t("action_paused_all"))
            elif cmd == "/resumeall":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._qbt.resume_torrents("all")
                self._send_msg(chat_id, self._tr.t("action_resumed_all"))
        except QBittorrentError as exc:
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))

    def _handle_speed_command(self, chat_id: int, arg: str) -> None:
        if not arg:
            text, markup = self._render_speed_panel()
            self._send_panel(chat_id, text, reply_markup=markup)
            return
        tokens = arg.split()
        if len(tokens) != 2 or tokens[0].lower() not in ("dl", "ul"):
            self._send_msg(chat_id, self._tr.t("speed_usage"))
            return
        try:
            mb_val = float(tokens[1].replace(",", "."))
            if mb_val < 0:
                raise ValueError
        except ValueError:
            self._send_msg(chat_id, self._tr.t("speed_usage"))
            return
        limit_bytes = int(round(mb_val * 1_048_576))
        if tokens[0].lower() == "dl":
            self._qbt.set_global_download_limit(limit_bytes)
        else:
            self._qbt.set_global_upload_limit(limit_bytes)
        text, markup = self._render_speed_panel()
        self._send_panel(chat_id, text, reply_markup=markup)

    def _restart_qbt_bg(self, chat_id: int) -> None:
        cmd = self._watchdog_restart_cmd
        if not cmd:
            self._send_msg(chat_id, self._tr.t("watchdog_no_cmd"))
            return
        try:
            proc = subprocess.run(shlex.split(cmd), capture_output=True, text=True, timeout=30, check=False)
            if proc.returncode != 0:
                err_out = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                self._send_msg(chat_id, self._tr.t("watchdog_restart_fail", error=escape_html(err_out[:200])))
                return
            time.sleep(3.5)
            self._qbt.login()
            self._send_msg(chat_id, self._tr.t("watchdog_restart_ok", version=escape_html(self._qbt.get_app_version())))
        except (OSError, ValueError, subprocess.TimeoutExpired, QBittorrentError) as exc:
            self._send_msg(chat_id, self._tr.t("watchdog_restart_fail", error=escape_html(str(exc)[:200])))

    def _render_menu(self, is_admin: bool) -> Tuple[str, Dict[str, Any]]:
        rows: List[List[Dict[str, str]]] = [
            [{"text": f"📊 {self._tr.t('menu_btn_status')}", "callback_data": "st:ref"}, {"text": f"📋 {self._tr.t('menu_btn_list')}", "callback_data": "ls:all:0"}],
        ]
        if is_admin:
            pin_row: List[Dict[str, str]] = []
            for code in self._v26.get_pinned_shortcuts():
                emoji, lkey, cb = PINNABLE_MAP[code]
                pin_row.append({"text": f"{emoji} {self._tr.t(lkey)}", "callback_data": cb})
                if len(pin_row) == 2:
                    rows.append(pin_row)
                    pin_row = []
            if pin_row:
                rows.append(pin_row)
            rows.append(
                [
                    {"text": f"🖥 {self._tr.t('menu_btn_sysinfo')}", "callback_data": "sy:sum"},
                    {"text": f"⚙️ {self._tr.t('menu_btn_settings')}", "callback_data": "cf:m"},
                ]
            )
        return self._tr.t("menu_title"), {"inline_keyboard": rows}

    # =========================================================================
    # EKLEME ONCESI SIHIRBAZ + AKILLI FILTRELER + KLASOR GEZGINI
    # =========================================================================

    def _prune_pending(self) -> None:
        now = time.monotonic()
        with self._lock:
            for pid in [k for k, v in self._pending_adds.items() if (now - v["created_at"]) > _PENDING_TTL_SEC]:
                del self._pending_adds[pid]
            while len(self._pending_adds) >= _MAX_PENDING_ADDS:
                del self._pending_adds[min(self._pending_adds, key=lambda k: self._pending_adds[k]["created_at"])]

    def _create_pending(
        self, user_id: int, kind: str, label: str, links: Optional[List[str]] = None, filename: str = "", content: bytes = b""
    ) -> str:
        self._prune_pending()
        pid = uuid.uuid4().hex[:8]
        cat_paths: Dict[str, str] = {}
        try:
            raw_cats = self._qbt.get_categories()
            cats = sorted(raw_cats.keys())
            for cname, cinfo in raw_cats.items():
                if isinstance(cinfo, dict) and cinfo.get("savePath"):
                    cat_paths[cname] = str(cinfo["savePath"]).strip()
        except QBittorrentError:
            cats = []

        info_hash, files, folders, selected = "", [], [], set()
        if kind == "file" and content:
            try:
                parsed = parse_torrent_bytes(content)
                info_hash, files, folders = parsed["info_hash"], parsed["files"], parsed["folders"]
                selected = {int(f["index"]) for f in files}
                if parsed.get("name"):
                    label = truncate(str(parsed["name"]), 54)
            except BencodeError:
                pass
        elif kind == "links" and links and len(links) == 1:
            info_hash = _extract_magnet_hash(links[0])

        is_dup = False
        if info_hash:
            try:
                is_dup = self._qbt.get_torrent(info_hash) is not None
            except QBittorrentError:
                pass

        with self._lock:
            self._pending_adds[pid] = {
                "user_id": user_id, "kind": kind, "label": label, "links": links or [], "filename": filename,
                "content": content, "info_hash": info_hash, "is_duplicate": is_dup, "already_added_hash": "",
                "fetching": False, "files": files, "folders": folders, "selected": selected, "category": "",
                "categories": cats[:16], "cat_paths": cat_paths, "sequential": False, "paused": False,
                "created_at": time.monotonic(),
            }
        return pid

    def _open_preadd_for_links(self, chat_id: int, user_id: int, links: List[str]) -> None:
        label = self._extract_magnet_name(links[0]) if len(links) == 1 else f"{len(links)} link"
        pid = self._create_pending(user_id=user_id, kind="links", label=label, links=links)
        text, markup = self._render_preadd(pid)
        self._send_msg(chat_id, text, reply_markup=markup)

    @staticmethod
    def _extract_magnet_name(link: str) -> str:
        m = re.search(r"[?&]dn=([^&]+)", link)
        return truncate(unquote_plus(m.group(1)), 54) if m else truncate(link, 54)

    def _handle_document_upload(self, chat_id: int, user_id: int, is_admin: bool, document: Dict[str, Any]) -> None:
        filename = str(document.get("file_name") or "")
        if filename.lower().endswith(".json"):
            if not is_admin:
                self._send_msg(chat_id, self._tr.t("admin_only"))
                return
            if int(document.get("file_size") or 0) > 2_097_152:
                self._send_msg(chat_id, self._tr.t("file_too_large"))
                return
            try:
                file_path = str(self._tg.get_file(str(document["file_id"])).get("file_path") or "")
                if not file_path:
                    return
                content = self._tg.download_file(file_path, max_size_bytes=2_097_152)
                self._v26.handle_json_backup_document(chat_id, user_id, filename, content)
            except TelegramError as exc:
                self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))
            return
        self._handle_torrent_document(chat_id, user_id, document)

    def _handle_torrent_document(self, chat_id: int, user_id: int, document: Dict[str, Any]) -> None:
        filename = str(document.get("file_name") or "file.torrent")
        if not (filename.lower().endswith(".torrent") or str(document.get("mime_type") or "") == "application/x-bittorrent"):
            return
        if int(document.get("file_size") or 0) > 2_097_152:
            self._send_msg(chat_id, self._tr.t("file_too_large"))
            return
        try:
            file_path = str(self._tg.get_file(str(document["file_id"])).get("file_path") or "")
            if not file_path:
                self._send_msg(chat_id, self._tr.t("add_failed"))
                return
            content = self._tg.download_file(file_path, max_size_bytes=2_097_152)
            pid = self._create_pending(user_id=user_id, kind="file", label=truncate(filename, 54), filename=filename, content=content)
            text, markup = self._render_preadd(pid)
            self._send_msg(chat_id, text, reply_markup=markup)
        except TelegramError as exc:
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))

    def _preadd_target_dir(self, item: Dict[str, Any]) -> str:
        cat = item.get("category") or ""
        if cat and (item.get("cat_paths") or {}).get(cat):
            return item["cat_paths"][cat]
        return self._default_save_path

    def _render_preadd(self, pid: str) -> Tuple[str, Dict[str, Any]]:
        item = self._pending_adds[pid]
        target_dir = self._preadd_target_dir(item)
        text = self._tr.t(
            "preadd_msg",
            label=escape_html(item["label"]),
            category=escape_html(item["category"]) if item["category"] else self._tr.t("cat_none"),
            sequential=self._tr.t("on_label" if item["sequential"] else "off_label"),
            paused=self._tr.t("on_label" if item["paused"] else "off_label"),
            save_path=escape_html(target_dir) if target_dir else "qBittorrent default",
        )
        files, selected = item["files"], item["selected"]
        if files:
            sel_b = sum(int(f["size"]) for f in files if f["index"] in selected)
            tot_b = sum(int(f["size"]) for f in files)
            f_info = f" • {len(item['folders'])} 📁" if item["folders"] else ""
            text += f"\n📂 <b>{len(selected)}/{len(files)}</b>{f_info} (<b>{format_size(sel_b)}</b> / {format_size(tot_b)})"
            free_b = _get_free_bytes(target_dir)
            if free_b is not None and sel_b > free_b:
                text += "\n" + self._tr.t("preadd_low_space_warn", needed=format_size(sel_b), free=format_size(free_b))
        if item.get("is_duplicate"):
            text += "\n" + self._tr.t("preadd_duplicate_warn")

        rows: List[List[Dict[str, str]]] = [
            [{"text": f"🏷 {self._tr.t('btn_category')}: {item['category'] or '—'}", "callback_data": f"pa:{pid}:cm"}]
        ]
        if len(files) > 1:
            pr = [{"text": f"📂 {self._tr.t('btn_preadd_files')} ({len(selected)}/{len(files)})", "callback_data": f"pa:{pid}:fm:0"}]
            if item["folders"]:
                pr.append({"text": f"📁 {self._tr.t('btn_folders')} ({len(item['folders'])})", "callback_data": f"pa:{pid}:dr:0"})
            rows.append(pr)
        elif item["kind"] == "links" and len(item["links"]) == 1 and item["info_hash"] and not item["already_added_hash"]:
            rows.append([{"text": f"📂 {self._tr.t('btn_preadd_magnet_files')}", "callback_data": f"pa:{pid}:mg"}])

        rows.append([
            {"text": f"{'✅' if item['sequential'] else '⬜'} {self._tr.t('btn_sequential')}", "callback_data": f"pa:{pid}:sq"},
            {"text": f"{'✅' if item['paused'] else '⬜'} {self._tr.t('btn_start_paused')}", "callback_data": f"pa:{pid}:ps"},
        ])
        rows.append([
            {"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"},
            {"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"pa:{pid}:no"},
        ])
        return text, {"inline_keyboard": rows}

    def _render_preadd_files(self, pid: str, fpage: int) -> Tuple[str, Dict[str, Any]]:
        item = self._pending_adds[pid]
        files, folders, selected = item["files"], item["folders"], item["selected"]
        total_pages = max(1, math.ceil(len(files) / _FILES_PER_PAGE))
        fpage = max(0, min(fpage, total_pages - 1))
        start = fpage * _FILES_PER_PAGE
        sel_b = sum(int(f["size"]) for f in files if f["index"] in selected)
        tot_b = sum(int(f["size"]) for f in files)
        lines = [self._tr.t("preadd_files_header", name=escape_html(truncate(item["label"], 46)), selected=len(selected), total=len(files), sel_size=format_size(sel_b), tot_size=format_size(tot_b), page=fpage + 1, pages=total_pages)]
        free_b = _get_free_bytes(self._preadd_target_dir(item))
        if free_b is not None and sel_b > free_b:
            lines.append(self._tr.t("preadd_low_space_warn", needed=format_size(sel_b), free=format_size(free_b)))
        lines.append("")
        rows: List[List[Dict[str, str]]] = [[
            {"text": f"🎬 {self._tr.t('btn_filter_video')}", "callback_data": f"pa:{pid}:fv:{fpage}"},
            {"text": f"🚫 {self._tr.t('btn_filter_nojunk')}", "callback_data": f"pa:{pid}:fj:{fpage}"},
        ]]
        if folders:
            rows.append([{"text": f"📁 {self._tr.t('btn_folders')} ({len(folders)})", "callback_data": f"pa:{pid}:dr:0"}])
        for pos, f in enumerate(files[start : start + _FILES_PER_PAGE], start=start):
            idx = int(f["index"])
            ic = "✅" if idx in selected else "⬜"
            sz = format_size(f["size"])
            dp = f"{f['folder'].split('/')[-1]}/" if f["folder"] else ""
            lines.append(f"{ic} <b>{pos + 1}.</b> {escape_html(truncate(dp + f['name'], 42))} ({sz})")
            rows.append([{"text": f"{ic} {pos + 1}. {truncate(f['name'], 24)} ({sz})", "callback_data": f"pa:{pid}:ft:{fpage}:{idx}"}])
        rows.append([{"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"pa:{pid}:fa:1:{fpage}"}, {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"pa:{pid}:fa:0:{fpage}"}])
        nav: List[Dict[str, str]] = []
        if fpage > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"pa:{pid}:fm:{fpage - 1}"})
        nav.append({"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"pa:{pid}:bk"})
        if fpage + 1 < total_pages:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"pa:{pid}:fm:{fpage + 1}"})
        rows.append(nav)
        rows.append([{"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"}, {"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"pa:{pid}:no"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_preadd_folders(self, pid: str, dpage: int) -> Tuple[str, Dict[str, Any]]:
        item = self._pending_adds[pid]
        files, folders, selected = item["files"], item["folders"], item["selected"]
        total_pages = max(1, math.ceil(len(folders) / _FOLDERS_PER_PAGE))
        dpage = max(0, min(dpage, total_pages - 1))
        start = dpage * _FOLDERS_PER_PAGE
        sel_b = sum(int(f["size"]) for f in files if f["index"] in selected)
        tot_b = sum(int(f["size"]) for f in files)
        lines = [self._tr.t("preadd_folders_header", name=escape_html(truncate(item["label"], 46)), selected=len(selected), total=len(files), sel_size=format_size(sel_b), tot_size=format_size(tot_b), page=dpage + 1, pages=total_pages)]
        free_b = _get_free_bytes(self._preadd_target_dir(item))
        if free_b is not None and sel_b > free_b:
            lines.append(self._tr.t("preadd_low_space_warn", needed=format_size(sel_b), free=format_size(free_b)))
        lines.append("")
        rows: List[List[Dict[str, str]]] = []
        btn_row: List[Dict[str, str]] = []
        for off, fn in enumerate(folders[start : start + _FOLDERS_PER_PAGE]):
            fidx = start + off
            inf = [f for f in files if f["folder"] == fn]
            dids = [int(f["index"]) for f in inf]
            si = sum(1 for i in dids if i in selected)
            ic = "✅" if si == len(dids) else ("⬜" if si == 0 else "◐")
            lines.append(f"{ic} <b>{fidx + 1}.</b> 📁 {escape_html(truncate(fn, 38))} ({si}/{len(dids)} • {format_size(sum(int(f['size']) for f in inf))})")
            btn_row.append({"text": f"{ic} {fidx + 1}. {truncate(fn.split('/')[-1], 14)} ({si}/{len(dids)})", "callback_data": f"pa:{pid}:dt:{dpage}:{fidx}"})
            if len(btn_row) == 2:
                rows.append(btn_row)
                btn_row = []
        if btn_row:
            rows.append(btn_row)
        rows.append([{"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"pa:{pid}:da:1:{dpage}"}, {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"pa:{pid}:da:0:{dpage}"}])
        nav: List[Dict[str, str]] = []
        if dpage > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"pa:{pid}:dr:{dpage - 1}"})
        nav.append({"text": f"📄 {self._tr.t('btn_files_list')}", "callback_data": f"pa:{pid}:fm:0"})
        if dpage + 1 < total_pages:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"pa:{pid}:dr:{dpage + 1}"})
        rows.append(nav)
        rows.append([{"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"}, {"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"pa:{pid}:no"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_preadd_categories(self, pid: str) -> Tuple[str, Dict[str, Any]]:
        item = self._pending_adds[pid]
        rows: List[List[Dict[str, str]]] = [[{"text": f"{'• ' if not item['category'] else ''}{self._tr.t('cat_none')}", "callback_data": f"pa:{pid}:cs:-1"}]]
        row: List[Dict[str, str]] = []
        for idx, cat in enumerate(item["categories"]):
            row.append({"text": f"{'• ' if item['category'] == cat else ''}{truncate(cat, 22)}", "callback_data": f"pa:{pid}:cs:{idx}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"pa:{pid}:bk"}])
        return self._tr.t("preadd_cat_msg"), {"inline_keyboard": rows}

    def _wait_for_torrent_files(self, info_hash: str, timeout_sec: float = 4.0) -> Tuple[str, List[Dict[str, Any]]]:
        deadline = time.monotonic() + timeout_sec
        target = info_hash.lower()
        while time.monotonic() < deadline:
            t = self._qbt.get_torrent(target) if len(target) == 40 else None
            if t is not None:
                h = str(t.get("hash", ""))
                self._remember_hash(h)
                files = self._qbt.get_torrent_files(h)
                if files:
                    return h, files
            else:
                for cand in self._qbt.get_torrents():
                    h = str(cand.get("hash", ""))
                    if target and h.lower().startswith(target):
                        self._remember_hash(h)
                        files = self._qbt.get_torrent_files(h)
                        if files:
                            return h, files
            time.sleep(0.4)
        return "", []

    def _apply_preadd_selection_to_qbt(self, full_hash: str, qbt_files: List[Dict[str, Any]], item: Dict[str, Any]) -> None:
        sel = item["selected"]
        pf = item["files"]
        off_rel = {f["rel_path"].replace("\\", "/").lstrip("/") for f in pf if f["index"] not in sel}
        on_rel = {f["rel_path"].replace("\\", "/").lstrip("/") for f in pf if f["index"] in sel}
        off_ids, on_ids = [], []
        for pos, qf in enumerate(qbt_files):
            qidx = int(qf.get("index", pos))
            qn = str(qf.get("name", "")).replace("\\", "/").lstrip("/")
            mo = any(qn == rp or qn.endswith("/" + rp) for rp in off_rel)
            mn = any(qn == rp or qn.endswith("/" + rp) for rp in on_rel)
            if mo and not mn:
                off_ids.append(qidx)
            elif mn and not mo:
                on_ids.append(qidx)
            elif len(qbt_files) == len(pf):
                (on_ids if pos in sel else off_ids).append(qidx)
        if off_ids:
            self._qbt.set_file_priority(full_hash, off_ids, 0)
        if on_ids:
            self._qbt.set_file_priority(full_hash, on_ids, 1)

    def _fetch_magnet_metadata_for_picker(self, chat_id: int, msg_id: int, pid: str) -> None:
        with self._lock:
            item = self._pending_adds.get(pid)
            if not item:
                return
            info_hash, links, cat, seq = item["info_hash"], list(item["links"]), item["category"], item["sequential"]
        msg_id = self._update_msg(chat_id, msg_id, self._tr.t("preadd_fetching_meta"))
        ok = self._qbt.add_magnet(urls="\n".join(links), save_path="" if cat else self._default_save_path, category=cat, paused=False, sequential=seq, first_last_piece_prio=seq)
        if not ok:
            with self._lock:
                self._pending_adds.pop(pid, None)
            self._update_msg(chat_id, msg_id, self._tr.t("add_failed"))
            return
        full_hash, qbt_files = self._wait_for_torrent_files(info_hash, timeout_sec=15.0)
        if not full_hash or not qbt_files:
            t = self._find_by_short_hash(info_hash[:12]) if info_hash else None
            if t:
                self._qbt.pause_torrents(str(t["hash"]))
            with self._lock:
                self._pending_adds.pop(pid, None)
            self._update_msg(chat_id, msg_id, self._tr.t("preadd_meta_timeout"))
            return
        self._qbt.pause_torrents(full_hash)
        parsed_files, folders, seen_f = [], [], set()
        for pos, qf in enumerate(qbt_files):
            qidx = int(qf.get("index", pos))
            rp = str(qf.get("name", f"file_{qidx}")).replace("\\", "/").lstrip("/")
            pts = [p for p in rp.split("/") if p]
            rel_p = pts[1:] if len(pts) > 1 else pts
            folder = "/".join(rel_p[:-1]) if len(rel_p) > 1 else ""
            if folder and folder not in seen_f:
                seen_f.add(folder)
                folders.append(folder)
            parsed_files.append({"index": qidx, "name": pts[-1] if pts else rp, "rel_path": rp, "folder": folder, "size": int(qf.get("size", 0) or 0)})
        with self._lock:
            item = self._pending_adds.get(pid)
            if not item:
                return
            item.update({"already_added_hash": full_hash, "fetching": False, "files": parsed_files, "folders": folders, "selected": {int(f["index"]) for f in parsed_files}})
            text, markup = self._render_preadd_files(pid, 0)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _toggle_preadd_folder(self, item: Dict[str, Any], didx: int) -> None:
        if 0 <= didx < len(item["folders"]):
            td = item["folders"][didx]
            dids = [int(f["index"]) for f in item["files"] if f["folder"] == td]
            if all(i in item["selected"] for i in dids):
                item["selected"].difference_update(dids)
            else:
                item["selected"].update(dids)

    def _handle_preadd_callback(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, role: Role, parts: List[str]) -> None:
        self._prune_pending()
        pid, act = parts[1], parts[2]
        with self._lock:
            item = self._pending_adds.get(pid)
        if not item:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_expired"), show_alert=True)
            return
        if item["user_id"] != user_id and role is not Role.ADMIN:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
            return
        if item.get("fetching"):
            self._tg.answer_callback_query(cb_id)
            return

        if act == "sq":
            item["sequential"] = not item["sequential"]
            text, markup = self._render_preadd(pid)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "ps":
            item["paused"] = not item["paused"]
            text, markup = self._render_preadd(pid)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "cm":
            text, markup = self._render_preadd_categories(pid)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "cs" and len(parts) >= 4:
            item["category"] = "" if parts[3] == "-1" else (item["categories"][int(parts[3])] if parts[3].isdigit() and int(parts[3]) < len(item["categories"]) else item["category"])
            text, markup = self._render_preadd(pid)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "fm" and len(parts) >= 4:
            text, markup = self._render_preadd_files(pid, int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "ft" and len(parts) >= 5:
            fp, fi = (int(parts[3]) if parts[3].isdigit() else 0), (int(parts[4]) if parts[4].isdigit() else -1)
            item["selected"].discard(fi) if fi in item["selected"] else item["selected"].add(fi)
            text, markup = self._render_preadd_files(pid, fp)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "fv" and len(parts) >= 4:
            vids = {int(f["index"]) for f in item["files"] if _is_video_file(f)}
            if not vids:
                self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_no_video"), show_alert=True)
                return
            item["selected"] = vids
            text, markup = self._render_preadd_files(pid, int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_video_applied", count=len(vids)))
        elif act == "fj" and len(parts) >= 4:
            jids = {int(f["index"]) for f in item["files"] if _is_junk_or_sample(f)}
            rem = len(item["selected"] & jids)
            if rem == 0:
                self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_nojunk_none"))
                return
            item["selected"] -= jids
            text, markup = self._render_preadd_files(pid, int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_nojunk_applied", count=rem))
        elif act == "dr" and len(parts) >= 4:
            text, markup = self._render_preadd_folders(pid, int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "dt" and len(parts) >= 5:
            dp, di = (int(parts[3]) if parts[3].isdigit() else 0), (int(parts[4]) if parts[4].isdigit() else -1)
            self._toggle_preadd_folder(item, di)
            text, markup = self._render_preadd_folders(pid, dp)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "da" and len(parts) >= 5:
            item["selected"] = {int(f["index"]) for f in item["files"]} if parts[3] == "1" else set()
            text, markup = self._render_preadd_folders(pid, int(parts[4]) if parts[4].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "fd" and len(parts) >= 5:
            self._toggle_preadd_folder(item, int(parts[4]) if parts[4].isdigit() else -1)
            text, markup = self._render_preadd_files(pid, int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "fa" and len(parts) >= 5:
            item["selected"] = {int(f["index"]) for f in item["files"]} if parts[3] == "1" else set()
            text, markup = self._render_preadd_files(pid, int(parts[4]) if parts[4].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "mg":
            item["fetching"] = True
            self._tg.answer_callback_query(cb_id)
            self._run_bg(self._fetch_magnet_metadata_for_picker, chat_id, msg_id, pid)
        elif act == "bk":
            text, markup = self._render_preadd(pid)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "no":
            ah = item.get("already_added_hash", "")
            with self._lock:
                self._pending_adds.pop(pid, None)
            if ah:
                try:
                    self._qbt.delete_torrents(ah, delete_files=True)
                except QBittorrentError:
                    pass
            self._update_msg(chat_id, msg_id, self._tr.t("preadd_cancelled"))
            self._tg.answer_callback_query(cb_id)
        elif act == "ok":
            files, selected = item["files"], item["selected"]
            if files and not selected:
                self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_select_one"), show_alert=True)
                return
            with self._lock:
                self._pending_adds.pop(pid, None)
            ah = item.get("already_added_hash", "")
            if ah:
                self._apply_preadd_selection_to_qbt(ah, self._qbt.get_torrent_files(ah), item)
                if not item["paused"]:
                    self._qbt.resume_torrents(ah)
                self._update_msg(chat_id, msg_id, self._tr.t("preadd_added_selective", selected=len(selected), total=len(files)))
                self._tg.answer_callback_query(cb_id)
                return
            save_path = "" if item["category"] else self._default_save_path
            partial = bool(files) and (len(selected) < len(files))
            if item["kind"] == "links":
                ok = self._qbt.add_magnet(urls="\n".join(item["links"]), save_path=save_path, category=item["category"], paused=item["paused"], sequential=item["sequential"], first_last_piece_prio=item["sequential"])
                done = self._tr.t("added_magnet", count=len(item["links"])) if ok else self._tr.t("add_failed")
            else:
                ok = self._qbt.add_torrent_file(filename=item["filename"], content=item["content"], save_path=save_path, category=item["category"], paused=True if partial else item["paused"], sequential=item["sequential"], first_last_piece_prio=item["sequential"])
                if ok and partial and item["info_hash"]:
                    fh, qf = self._wait_for_torrent_files(item["info_hash"], timeout_sec=5.0)
                    if fh and qf:
                        self._apply_preadd_selection_to_qbt(fh, qf, item)
                        if not item["paused"]:
                            self._qbt.resume_torrents(fh)
                        done = self._tr.t("preadd_added_selective", selected=len(selected), total=len(files))
                    else:
                        done = self._tr.t("added_file", filename=escape_html(item["filename"]))
                else:
                    done = self._tr.t("added_file", filename=escape_html(item["filename"])) if ok else self._tr.t("add_failed")
            self._update_msg(chat_id, msg_id, done)
            self._tg.answer_callback_query(cb_id)

    # =========================================================================
    # CALLBACK YONLENDIRME
    # =========================================================================

    def _handle_callback(self, cb: Dict[str, Any]) -> None:
        cb_id = str(cb["id"])
        user_id = (cb.get("from") or {}).get("id")
        role = self._auth.get_role(user_id)
        if role is Role.UNAUTHORIZED:
            self._tg.answer_callback_query(cb_id, text="Unauthorized", show_alert=True)
            return

        data = str(cb.get("data") or "")
        cb_msg = cb.get("message") or {}
        chat_id = (cb_msg.get("chat") or {}).get("id")
        msg_id = cb_msg.get("message_id")
        if not chat_id or not msg_id:
            self._tg.answer_callback_query(cb_id)
            return

        parts = data.split(":")
        kind = parts[0] if parts else ""
        is_admin = role is Role.ADMIN

        if kind != "lv":
            self._stop_live_track(chat_id)
        with self._lock:
            self._pending_inputs.pop(chat_id, None)

        try:
            if self._v25.handle_callback(kind, cb_id, chat_id, msg_id, int(user_id), parts, is_admin):
                return
            if self._v26.handle_callback(kind, cb_id, chat_id, msg_id, int(user_id), parts, is_admin):
                return
            if kind == "nf" and len(parts) >= 3:
                self._handle_notify_action_callback(cb_id, chat_id, parts[1], parts[2], is_admin)
                return

            if kind == "cf" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_settings_callback(cb_id, chat_id, msg_id, int(user_id), parts)
            elif kind == "ln" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_lang_callback(cb_id, chat_id, msg_id, parts)
            elif kind == "fn" and len(parts) >= 3:
                text, markup = self._render_find_results(parts[1], int(parts[2]) if parts[2].isdigit() else 0)
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
            elif kind == "so" and len(parts) >= 4:
                self._handle_sort_callback(cb_id, chat_id, msg_id, parts, is_admin=is_admin)
            elif kind == "up" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                if parts[1] == "ck":
                    self._run_bg(self._send_update_check, chat_id, msg_id, cb_id)
                elif parts[1] == "go":
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("update_starting"))
                    self._run_bg(self._trigger_self_update, chat_id, msg_id)
                else:
                    self._tg.answer_callback_query(cb_id)
            elif kind == "wd" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                if parts[1] == "rs":
                    if not self._watchdog_restart_cmd:
                        self._tg.answer_callback_query(cb_id, text=self._tr.t("watchdog_no_cmd"), show_alert=True)
                        return
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("watchdog_restarting"))
                    self._run_bg(self._restart_qbt_bg, chat_id)
                else:
                    self._tg.answer_callback_query(cb_id)
            elif kind == "mn" and len(parts) >= 2:
                if parts[1] == "home":
                    text, markup = self._render_menu(is_admin=is_admin)
                    self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                    self._tg.answer_callback_query(cb_id)
                elif parts[1] == "new":
                    text, markup = self._render_menu(is_admin=is_admin)
                    self._clear_old_buttons(chat_id, msg_id)
                    self._send_panel(chat_id, text, reply_markup=markup)
                    self._tg.answer_callback_query(cb_id)
                elif parts[1] == "ex":
                    if not is_admin:
                        self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                        return
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("export_preparing"))
                    self._run_bg(self._send_export_backup, chat_id)
                else:
                    self._tg.answer_callback_query(cb_id)
            elif kind == "lg" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                text, markup = self._render_logs(src="qbt" if parts[1] == "qbt" else "qbot")
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))
            elif kind == "cl" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_cleanup_callback(cb_id, chat_id, msg_id, parts)
            elif kind == "ba" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_batch_callback(cb_id, chat_id, msg_id, parts)
            elif kind == "pa" and len(parts) >= 3:
                self._handle_preadd_callback(cb_id, chat_id, msg_id, int(user_id), role, parts)
            elif kind == "sy" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._run_bg(self._handle_sysinfo_callback, cb_id, chat_id, msg_id, parts)
            elif kind == "st":
                text, markup = self._render_status(is_admin=is_admin)
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))
            elif kind == "gl" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                notice = ""
                if parts[1] == "pa":
                    self._qbt.pause_torrents("all")
                    time.sleep(0.4)
                    notice = self._tr.t("action_paused_all")
                elif parts[1] == "ra":
                    self._qbt.resume_torrents("all")
                    time.sleep(0.4)
                    notice = self._tr.t("action_resumed_all")
                elif parts[1] == "tu":
                    self._qbt.toggle_speed_limits_mode()
                    notice = self._tr.t("turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off")
                text, markup = self._render_status(is_admin=True)
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=notice)
            elif kind == "sp" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_speed_callback(cb_id, chat_id, msg_id, parts)
            elif kind == "sc" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_schedule_callback(cb_id, chat_id, msg_id, parts[1])
            elif kind == "ls" and len(parts) >= 3:
                flt = parts[1] if parts[1] in _FILTERS else "all"
                page = max(0, int(parts[2])) if parts[2].isdigit() else 0
                text, markup = self._render_list(flt, page, is_admin=is_admin, sort_code=self._get_sort(chat_id))
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id)
            elif kind == "dt" and len(parts) >= 4:
                self._show_detail(cb_id, chat_id, msg_id, parts[1], parts[2] if parts[2] in _FILTERS else "all", max(0, int(parts[3])) if parts[3].isdigit() else 0, is_admin)
            elif kind == "lv" and len(parts) >= 5:
                flt = parts[3] if parts[3] in _FILTERS else "all"
                page = max(0, int(parts[4])) if parts[4].isdigit() else 0
                if parts[1] == "on":
                    self._start_live_track(cb_id, chat_id, msg_id, parts[2], flt, page, is_admin)
                else:
                    self._stop_live_track(chat_id)
                    self._show_detail(cb_id, chat_id, msg_id, parts[2], flt, page, is_admin, toast=self._tr.t("live_stopped"))
            elif kind == "fl" and len(parts) >= 5:
                self._show_files(cb_id, chat_id, msg_id, parts[1], parts[2], int(parts[3]) if parts[3].isdigit() else 0, int(parts[4]) if parts[4].isdigit() else 0, is_admin)
            elif kind == "ft" and len(parts) >= 6:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._toggle_file_priority(cb_id, chat_id, msg_id, parts[1], parts[2], int(parts[3]) if parts[3].isdigit() else 0, int(parts[4]) if parts[4].isdigit() else 0, int(parts[5]) if parts[5].isdigit() else -1)
            elif kind == "fa" and len(parts) >= 6:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._set_all_files_priority(cb_id, chat_id, msg_id, parts[2], parts[3], int(parts[4]) if parts[4].isdigit() else 0, int(parts[5]) if parts[5].isdigit() else 0, enable=(parts[1] == "1"))
            elif kind == "tr" and len(parts) >= 4:
                self._show_trackers(cb_id, chat_id, msg_id, parts[1], parts[2], int(parts[3]) if parts[3].isdigit() else 0, is_admin)
            elif kind == "tl" and len(parts) >= 4:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._show_torrent_limits(cb_id, chat_id, msg_id, parts[1], parts[2], int(parts[3]) if parts[3].isdigit() else 0)
            elif kind == "ts" and len(parts) >= 6:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._apply_torrent_limit(cb_id, chat_id, msg_id, parts[1], int(parts[2]) * 1024 if parts[2].isdigit() else 0, parts[3], parts[4], int(parts[5]) if parts[5].isdigit() else 0)
            elif kind == "ac" and len(parts) >= 5:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._run_torrent_action(cb_id, chat_id, msg_id, parts[1], parts[2], parts[3], int(parts[4]) if parts[4].isdigit() else 0)
            elif kind == "dc" and len(parts) >= 5:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._run_delete_confirmed(cb_id, chat_id, msg_id, parts[1], parts[2], parts[3], int(parts[4]) if parts[4].isdigit() else 0)
            else:
                self._tg.answer_callback_query(cb_id)
        except QBittorrentError as exc:
            self._tg.answer_callback_query(cb_id, text=str(exc)[:180], show_alert=True)

    # =========================================================================
    # SIRALAMA, BAKIM, TOPLU ISLEM, DURUM, LISTE, DETAY, SISTEM, RSS, ZAMANLAYICI
    # =========================================================================

    def _render_sort_picker(self, chat_id: int, flt: str, page: int) -> Tuple[str, Dict[str, Any]]:
        cur = self._get_sort(chat_id)
        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for code in _SORT_ORDER:
            row.append({"text": f"{'• ' if code == cur else ''}{self._tr.t(_SORT_MODES[code][2])}", "callback_data": f"so:s:{code}:{flt}:{page}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"ls:{flt}:{page}"}])
        return self._tr.t("sort_title", current=escape_html(self._tr.t(_SORT_MODES[cur][2]))), {"inline_keyboard": rows}

    def _handle_sort_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str], is_admin: bool) -> None:
        if parts[1] == "m" and len(parts) >= 4:
            text, markup = self._render_sort_picker(chat_id, parts[2] if parts[2] in _FILTERS else "all", int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif parts[1] == "s" and len(parts) >= 5:
            code = self._set_sort(chat_id, parts[2])
            text, markup = self._render_list(parts[3] if parts[3] in _FILTERS else "all", 0, is_admin=is_admin, sort_code=code)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t(_SORT_MODES[code][2]))
        else:
            self._tg.answer_callback_query(cb_id)

    def _send_export_backup(self, chat_id: int) -> None:
        fn, content, cnt = build_export_backup(self._qbt)
        if cnt == 0:
            self._send_msg(chat_id, self._tr.t("export_empty"))
            return
        res = self._tg.send_document(chat_id=chat_id, filename=fn, content=content, caption=self._tr.t("export_caption", count=cnt, size=format_size(len(content))))
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, res["message_id"])

    def _render_logs(self, src: str = "qbot") -> Tuple[str, Dict[str, Any]]:
        if src == "qbt":
            recent = self._qbt.get_main_log()[-20:]
            if not recent:
                body = self._tr.t("logs_empty")
            else:
                lines = []
                for it in recent:
                    ts = it.get("timestamp", 0)
                    if isinstance(ts, (int, float)) and ts > 10_000_000_000:
                        ts = int(ts // 1000)
                    lines.append(f"{_qbt_log_icon(int(it.get('type', 1)))} [{_format_timestamp(ts)}] {truncate(str(it.get('message', '')).strip(), 120)}")
                raw_txt = "\n".join(lines)
                body = f"<pre>{escape_html('…\n' + raw_txt[-3390:] if len(raw_txt) > 3400 else raw_txt)}</pre>"
            text = self._tr.t("logs_header_qbt", count=len(recent)) + "\n\n" + body
        else:
            cands = ([self._log_file] if self._log_file is not None else []) + [Path("/tmp/qbot.log"), Path("logs/qbot.log")]
            lp, tail = read_bot_log_tail(cands, max_lines=30, secrets=self._secrets)
            body = self._tr.t("logs_empty") if not tail else f"<pre>{escape_html('…\n' + tail[-3390:] if len(tail) > 3400 else tail)}</pre>"
            text = self._tr.t("logs_header_qbot", path=escape_html(lp or "—")) + "\n\n" + body
        markup = {"inline_keyboard": [[{"text": f"{'• ' if src == 'qbot' else ''}🤖 qBot", "callback_data": "lg:qbot"}, {"text": f"{'• ' if src == 'qbt' else ''}🌀 qBittorrent", "callback_data": "lg:qbt"}], [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:mnt"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"lg:{src}"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]}
        return text, markup

    def _resolve_cleanup_root(self) -> str:
        if self._default_save_path and Path(self._default_save_path).exists():
            return self._default_save_path
        try:
            pp = str(self._qbt.get_preferences().get("save_path", "")).strip()
            if pp and Path(pp).exists():
                return pp
        except QBittorrentError:
            pass
        return self._default_save_path

    def _create_orphan_scan(self) -> str:
        res = scan_orphans(self._resolve_cleanup_root(), self._qbt.get_torrents())
        sid = uuid.uuid4().hex[:6]
        with self._lock:
            if len(self._orphan_scans) >= 6:
                del self._orphan_scans[min(self._orphan_scans, key=lambda k: self._orphan_scans[k]["created_at"])]
            self._orphan_scans[sid] = {**res, "created_at": time.monotonic()}
        return sid

    def _render_cleanup_list(self, sid: str, page: int) -> Tuple[str, Dict[str, Any]]:
        with self._lock:
            scan = self._orphan_scans.get(sid)
        if not scan:
            return self._tr.t("cleanup_expired"), {"inline_keyboard": [[{"text": f"🔍 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"}]]}
        rl = escape_html(truncate(str(scan["root"] or "—"), 42))
        if not scan["exists"]:
            return self._tr.t("cleanup_no_path", path=rl), {"inline_keyboard": [[{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:mnt"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]}
        items = scan["items"]
        if not items:
            return self._tr.t("cleanup_empty", path=rl), {"inline_keyboard": [[{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:mnt"}, {"text": f"🔄 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]}
        tp = max(1, math.ceil(len(items) / _ORPHANS_PER_PAGE))
        page = max(0, min(page, tp - 1))
        st = page * _ORPHANS_PER_PAGE
        lines = [self._tr.t("cleanup_header", path=rl, count=len(items), total_size=format_size(scan["total_size"]), page=page + 1, pages=tp), ""]
        rows: List[List[Dict[str, str]]] = []
        for idx, e in enumerate(items[st : st + _ORPHANS_PER_PAGE], start=st):
            ic = "📁" if e["is_dir"] else ("🧩" if e["is_partial"] else "📄")
            sz = format_size(e["size"])
            lines.append(f"{ic} <b>{idx + 1}.</b> {escape_html(truncate(e['name'], 38))} (<b>{sz}</b>)")
            rows.append([{"text": f"🗑 {idx + 1}. {truncate(e['name'], 24)} ({sz})", "callback_data": f"cl:cf:{sid}:{idx}:{page}"}])
        nav: List[Dict[str, str]] = []
        if page > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"cl:ls:{sid}:{page - 1}"})
        nav.append({"text": f"🔄 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"})
        if page + 1 < tp:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"cl:ls:{sid}:{page + 1}"})
        rows.extend([nav, [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:mnt"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _send_cleanup_scan(self, chat_id: int, msg_id: Optional[int], cb_id: Optional[str] = None) -> None:
        text, markup = self._render_cleanup_list(self._create_orphan_scan(), 0)
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_panel(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))

    def _handle_cleanup_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        sub = parts[1]
        if sub == "sc":
            self._run_bg(self._send_cleanup_scan, chat_id, msg_id, cb_id)
        elif sub == "ls" and len(parts) >= 4:
            text, markup = self._render_cleanup_list(parts[2], int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif sub in ("cf", "ok") and len(parts) >= 5:
            sid, idx, page = parts[2], (int(parts[3]) if parts[3].isdigit() else -1), (int(parts[4]) if parts[4].isdigit() else 0)
            with self._lock:
                scan = self._orphan_scans.get(sid)
            if not scan or not (0 <= idx < len(scan["items"])):
                self._tg.answer_callback_query(cb_id, text=self._tr.t("cleanup_expired"), show_alert=True)
                return
            entry = scan["items"][idx]
            if sub == "cf":
                text = self._tr.t("cleanup_confirm", name=escape_html(entry["name"]), size=format_size(entry["size"]))
                mk = {"inline_keyboard": [[{"text": f"🔥 {self._tr.t('btn_cleanup_confirm')}", "callback_data": f"cl:ok:{sid}:{idx}:{page}"}], [{"text": f"↩️ {self._tr.t('btn_cancel')}", "callback_data": f"cl:ls:{sid}:{page}"}]]}
                self._update_msg(chat_id, msg_id, text, reply_markup=mk)
                self._tg.answer_callback_query(cb_id)
            else:
                ok, err = safe_delete_orphan(scan["root"], entry["path"])
                if not ok:
                    self._tg.answer_callback_query(cb_id, text=f"Error: {err[:160]}", show_alert=True)
                    return
                text, markup = self._render_cleanup_list(self._create_orphan_scan(), 0)
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("cleanup_deleted", name=truncate(entry["name"], 28)))
        else:
            self._tg.answer_callback_query(cb_id)

    def _render_batch_panel(self, chat_id: int, flt: str, page: int) -> Tuple[str, Dict[str, Any]]:
        torrents = self._qbt.get_torrents()
        comp = [t for t in torrents if float(t.get("progress", 0.0)) >= 1.0 and not is_paused_state(str(t.get("state", "")))]
        errs = [t for t in torrents if t.get("state") in ("error", "missingFiles")]
        cats = sorted({str(t.get("category", "")).strip() for t in torrents if str(t.get("category", "")).strip()})
        with self._lock:
            self._batch_cats[chat_id] = cats[:8]
        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"⏸ {self._tr.t('btn_pause_all')}", "callback_data": f"ba:pa:{flt}:{page}"},
                {"text": f"▶️ {self._tr.t('btn_resume_all')}", "callback_data": f"ba:rs:{flt}:{page}"},
            ],
            [{"text": f"⏸ {self._tr.t('btn_batch_pause_done')} ({len(comp)})", "callback_data": f"ba:pc:{flt}:{page}"}],
            [{"text": f"🔍 {self._tr.t('btn_batch_recheck_err')} ({len(errs)})", "callback_data": f"ba:re:{flt}:{page}"}],
            [{"text": f"📡 {self._tr.t('btn_batch_reannounce_all')}", "callback_data": f"ba:ra:{flt}:{page}"}],
        ]
        for idx, cn in enumerate(cats[:8]):
            rows.append([{"text": f"⏸ 🏷 {truncate(cn, 14)}", "callback_data": f"ba:cp:{idx}:{flt}:{page}"}, {"text": f"▶️ 🏷 {truncate(cn, 14)}", "callback_data": f"ba:cr:{idx}:{flt}:{page}"}])
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"ls:{flt}:{page}"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return self._tr.t("batch_title", total=len(torrents), seeding=len(comp), errored=len(errs)), {"inline_keyboard": rows}

    def _handle_batch_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        sub = parts[1]
        if sub == "m" and len(parts) >= 4:
            text, markup = self._render_batch_panel(chat_id, parts[2] if parts[2] in _FILTERS else "all", int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        toast, flt, page = self._tr.t("batch_none_affected"), "all", 0
        if sub == "pa" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            self._qbt.pause_torrents("all")
            time.sleep(0.4)
            toast = self._tr.t("action_paused_all")
        elif sub == "rs" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            self._qbt.resume_torrents("all")
            time.sleep(0.4)
            toast = self._tr.t("action_resumed_all")
        elif sub == "pc" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            hs = [str(t["hash"]) for t in self._qbt.get_torrents() if float(t.get("progress", 0.0)) >= 1.0 and not is_paused_state(str(t.get("state", "")))]
            if hs:
                self._qbt.pause_torrents(hs)
                time.sleep(0.3)
                toast = self._tr.t("batch_paused_done", count=len(hs))
        elif sub == "re" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            hs = [str(t["hash"]) for t in self._qbt.get_torrents() if t.get("state") in ("error", "missingFiles")]
            if hs:
                self._qbt.recheck_torrents(hs)
                time.sleep(0.3)
                toast = self._tr.t("batch_rechecked_err", count=len(hs))
        elif sub == "ra" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            self._qbt.reannounce_torrents("all")
            toast = self._tr.t("batch_reannounced_all")
        elif sub in ("cp", "cr") and len(parts) >= 5:
            cidx, flt, page = (int(parts[2]) if parts[2].isdigit() else -1), parts[3], (int(parts[4]) if parts[4].isdigit() else 0)
            with self._lock:
                cats = list(self._batch_cats.get(chat_id, []))
            if 0 <= cidx < len(cats):
                cn = cats[cidx]
                hs = [str(t["hash"]) for t in self._qbt.get_torrents(category=cn)]
                if hs:
                    self._qbt.pause_torrents(hs) if sub == "cp" else self._qbt.resume_torrents(hs)
                    time.sleep(0.3)
                    toast = self._tr.t("batch_cat_paused" if sub == "cp" else "batch_cat_resumed", cat=cn, count=len(hs))
        text, markup = self._render_batch_panel(chat_id, flt, page)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    def _render_status(self, is_admin: bool) -> Tuple[str, Dict[str, Any]]:
        app_ver, transfer, turtle_on, torrents = self._qbt.get_app_version(), self._qbt.get_transfer_info(), self._qbt.get_speed_limits_mode(), self._qbt.get_torrents()
        dl_c = sum(1 for t in torrents if t.get("state") in ("downloading", "forcedDL", "metaDL", "stalledDL"))
        up_c = sum(1 for t in torrents if t.get("state") in ("uploading", "forcedUP", "stalledUP"))
        ps_c = sum(1 for t in torrents if is_paused_state(str(t.get("state", ""))))
        er_c = sum(1 for t in torrents if t.get("state") in ("error", "missingFiles"))
        text = self._tr.t(
            "status_msg", qbt_ver=escape_html(app_ver), dl=format_speed(transfer.get("dl_info_speed", 0)), ul=format_speed(transfer.get("up_info_speed", 0)),
            dl_session=format_size(transfer.get("dl_info_data", 0)), ul_session=format_size(transfer.get("up_info_data", 0)),
            turtle=self._tr.t("turtle_on" if turtle_on else "turtle_off"), total=len(torrents), downloading=dl_c, seeding=up_c, paused=ps_c, errored=er_c,
        )
        cm = {"connected": self._tr.t("conn_connected"), "firewalled": self._tr.t("conn_firewalled"), "disconnected": self._tr.t("conn_disconnected")}
        text += "\n" + self._tr.t("status_net_line", conn=cm.get(str(transfer.get("connection_status") or "").lower(), "—"), dht=int(transfer.get("dht_nodes", 0) or 0))
        rows: List[List[Dict[str, str]]] = [
            [{"text": f"📋 {self._tr.t('filter_all')}", "callback_data": "ls:all:0"}],
            [{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "st:ref"}],
        ]
        return text, {"inline_keyboard": rows}

    def _preset_label(self, kb: int) -> str:
        return "∞" if kb == 0 else (f"{kb // 1024}M" if kb >= 1024 else f"{kb}K")

    def _render_speed_panel(self) -> Tuple[str, Dict[str, Any]]:
        trf, t_on, unlim = self._qbt.get_transfer_info(), self._qbt.get_speed_limits_mode(), self._tr.t("unlimited")
        ts = self._tr.t("turtle_on" if t_on else "turtle_off")
        text = self._tr.t("speed_msg", dl=format_speed(trf.get("dl_info_speed", 0)), ul=format_speed(trf.get("up_info_speed", 0)), dl_limit=format_limit(trf.get("dl_rate_limit", 0), unlim), ul_limit=format_limit(trf.get("up_rate_limit", 0), unlim), turtle=ts)
        rows = [
            [{"text": f"⬇️ {self._preset_label(kb)}", "callback_data": f"sp:dl:{kb}"} for kb in _GLOBAL_DL_PRESETS_KB],
            [{"text": f"⬆️ {self._preset_label(kb)}", "callback_data": f"sp:ul:{kb}"} for kb in _GLOBAL_UL_PRESETS_KB],
            [{"text": f"🐢 {self._tr.t('btn_turtle_toggle')}: {ts}", "callback_data": "sp:tu"}],
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:dl"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "sp:m"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_speed_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        toast = self._tr.t("callback_refreshed")
        if parts[1] == "dl" and len(parts) >= 3 and parts[2].isdigit():
            self._qbt.set_global_download_limit(int(parts[2]) * 1024)
            toast = self._tr.t("speed_updated")
        elif parts[1] == "ul" and len(parts) >= 3 and parts[2].isdigit():
            self._qbt.set_global_upload_limit(int(parts[2]) * 1024)
            toast = self._tr.t("speed_updated")
        elif parts[1] == "tu":
            self._qbt.toggle_speed_limits_mode()
            toast = self._tr.t("turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off")
        text, markup = self._render_speed_panel()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    def _send_list(self, chat_id: int, flt: str, page: int, is_admin: bool = True) -> None:
        text, markup = self._render_list(flt, page, is_admin=is_admin, sort_code=self._get_sort(chat_id))
        self._send_panel(chat_id, text, reply_markup=markup)

    def _render_list(self, flt: str, page: int, is_admin: bool = True, sort_code: str = "ad") -> Tuple[str, Dict[str, Any]]:
        api_filter, title_key = _FILTERS.get(flt, (None, "filter_all"))
        title = self._tr.t(title_key)
        sf, sr, sk = _SORT_MODES.get(sort_code, _SORT_MODES["ad"])
        torrents = self._qbt.get_torrents(filter_state=api_filter, sort=sf, reverse=sr)
        total = len(torrents)
        _flt_specs = (
            ("all", "📋"),
            ("dl", "⬇️"),
            ("up", "🌱"),
            ("cp", "✅"),
            ("ps", "⏸"),
            ("er", "❌"),
        )
        _flt_btns = [
            {
                "text": f"{'• ' if c == flt else ''}{ic} {self._tr.t(_FILTERS[c][1])}",
                "callback_data": f"ls:{c}:0",
            }
            for c, ic in _flt_specs
        ]
        rows: List[List[Dict[str, str]]] = [_flt_btns[:3], _flt_btns[3:]]
        if total == 0:
            rows.append([{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"ls:{flt}:0"}])
            return self._tr.t("list_empty", title=title), {"inline_keyboard": rows}
        tp = max(1, math.ceil(total / self._per_page))
        page = max(0, min(page, tp - 1))
        st = page * self._per_page
        chunk = torrents[st : st + self._per_page]
        lines = [self._tr.t("list_header", title=title, shown=len(chunk), total=total, page=page + 1, pages=tp), f"🔀 <i>{escape_html(self._tr.t(sk))}</i>", ""]
        for idx, t in enumerate(chunk, start=st + 1):
            p = float(t.get("progress", 0.0))
            pct, srw = p * 100.0, str(t.get("state", ""))
            lines.append(f"<b>{idx}.</b> {escape_html(truncate(str(t.get('name', 'Unknown')), 48))}")
            lines.append(f"   {format_state(srw)} | {_colored_torrent_bar(p, srw, 8)} <b>{pct:.1f}%</b> ({format_size(t.get('size', 0))})")
            sp = f"   ⬇️ {format_speed(t.get('dlspeed', 0))}  ⬆️ {format_speed(t.get('upspeed', 0))}"
            if sort_code == "sd":
                sp += f"  🌱 <b>{_format_hours_duration(t.get('seeding_time', 0))}</b>"
            elif sort_code == "rt":
                sp += f"  📊 <b>{float(t.get('ratio', 0.0)):.2f}</b>"
            lines.append(sp + "\n")
            sh = self._remember_hash(str(t.get("hash", "")))
            rows.append([{"text": f"{idx}. {truncate(str(t.get('name', '')), 26)} ({pct:.1f}%)", "callback_data": f"dt:{sh}:{flt}:{page}"}])
        nav: List[Dict[str, str]] = []
        if page > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"ls:{flt}:{page - 1}"})
        nav.append({"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"ls:{flt}:{page}"})
        if page + 1 < tp:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"ls:{flt}:{page + 1}"})
        rows.append(nav)
        ft = [{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}, {"text": f"🔀 {self._tr.t('btn_sort')}", "callback_data": f"so:m:{flt}:{page}"}]
        if is_admin:
            ft.append({"text": f"⚙️ {self._tr.t('btn_batch')}", "callback_data": f"ba:m:{flt}:{page}"})
        rows.append(ft)
        return "\n".join(lines).strip(), {"inline_keyboard": rows}

    def _wait_torrent_state(self, short_hash: str, pred: Callable[[Dict[str, Any]], bool], timeout_sec: float = 2.0) -> Optional[Dict[str, Any]]:
        dl = time.monotonic() + timeout_sec
        latest = None
        while time.monotonic() < dl:
            time.sleep(0.25)
            latest = self._find_by_short_hash(short_hash)
            if latest is None or pred(latest):
                return latest
        return latest

    def _build_detail_view(self, torrent: Dict[str, Any], short_hash: str, flt: str, page: int, is_admin: bool, live_remaining: Optional[int] = None) -> Tuple[str, Dict[str, Any]]:
        state, progress = str(torrent.get("state", "")), float(torrent.get("progress", 0.0))
        full_hash = str(torrent.get("hash", ""))
        text = self._tr.t(
            "detail_msg", name=escape_html(str(torrent.get("name", "Unknown"))), state=format_state(state), bar=_colored_torrent_bar(progress, state, 10),
            progress=f"{progress * 100.0:.1f}", downloaded=format_size(torrent.get("completed", 0)), size=format_size(torrent.get("size", 0)),
            dl=format_speed(torrent.get("dlspeed", 0)), ul=format_speed(torrent.get("upspeed", 0)), eta=format_eta(int(torrent.get("eta", -1))),
            ratio=f"{float(torrent.get('ratio', 0.0)):.2f}", seeds=f"{torrent.get('num_seeds', 0)}/{torrent.get('num_complete', 0)}",
            peers=f"{torrent.get('num_leechs', 0)}/{torrent.get('num_incomplete', 0)}", category=safe_category(torrent.get("category")), save_path=escape_html(str(torrent.get("save_path", ""))),
        )
        ta, st = int(torrent.get("time_active", 0) or 0), int(torrent.get("seeding_time", 0) or 0)
        sd_str = _format_hours_duration(st)
        if self._seed_target_hours > 0:
            tl = str(int(self._seed_target_hours)) if self._seed_target_hours.is_integer() else f"{self._seed_target_hours:.1f}"
            ap_tag = " [⏸ Auto]" if (self._notifier is not None and self._notifier.is_auto_pause_enabled(full_hash)) else ""
            sd_disp = f"{'✅ ' if (progress >= 0.9999 and st >= int(round(self._seed_target_hours * 3600))) else ''}{sd_str} / {tl}h{ap_tag}"
        else:
            sd_disp = sd_str
        tl_lines = [
            "", self._tr.t("detail_time_added", val=_format_timestamp(torrent.get("added_on"))),
            self._tr.t("detail_time_completed", val=_format_timestamp(torrent.get("completion_on"))),
            self._tr.t("detail_time_leech", leech=_format_hours_duration(max(0, ta - st)), uploaded=format_size(torrent.get("uploaded", 0))),
            self._tr.t("detail_time_seed", seed=sd_disp),
            self._tr.t("detail_time_last", val=_format_timestamp(torrent.get("last_activity"))),
        ]
        if live_remaining is not None:
            tl_lines.extend(["", self._tr.t("live_tracking_banner", sec=max(1, int(live_remaining)))])
        text += "\n" + "\n".join(tl_lines)
        top_row = [{"text": f"📂 {self._tr.t('btn_files')}", "callback_data": f"fl:{short_hash}:{flt}:{page}:0"}, {"text": f"📡 {self._tr.t('btn_trackers')}", "callback_data": f"tr:{short_hash}:{flt}:{page}"}]
        if is_admin:
            top_row.append({"text": f"👥 {self._tr.t('btn_peers')}", "callback_data": f"pr:ls:{short_hash}:{flt}:{page}:0"})
        rows: List[List[Dict[str, str]]] = [top_row]
        if is_admin:
            pb = {"text": f"▶️ {self._tr.t('btn_resume')}", "callback_data": f"ac:rs:{short_hash}:{flt}:{page}"} if is_paused_state(state) else {"text": f"⏸ {self._tr.t('btn_pause')}", "callback_data": f"ac:ps:{short_hash}:{flt}:{page}"}
            fb = {"text": f"🔄 {self._tr.t('btn_normal_mode')}", "callback_data": f"ac:nf:{short_hash}:{flt}:{page}"} if _is_forced_state(torrent) else {"text": f"⚡ {self._tr.t('btn_force')}", "callback_data": f"ac:fs:{short_hash}:{flt}:{page}"}
            rows.extend(
                [
                    [pb, fb],
                    [{"text": f"🔍 {self._tr.t('btn_recheck')}", "callback_data": f"ac:rc:{short_hash}:{flt}:{page}"}, {"text": f"🎚 {self._tr.t('btn_limit')}", "callback_data": f"tl:{short_hash}:{flt}:{page}"}],
                    [{"text": f"🧰 {self._tr.t('btn_manage')}", "callback_data": f"tm:m:{short_hash}:{flt}:{page}"}],
                ]
            )
        lb = {"text": f"⏹ {self._tr.t('btn_live_stop')}", "callback_data": f"lv:off:{short_hash}:{flt}:{page}"} if live_remaining is not None else {"text": f"📡 {self._tr.t('btn_live_start')}", "callback_data": f"lv:on:{short_hash}:{flt}:{page}"}
        rows.append([lb, {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"ac:dl:{short_hash}:{flt}:{page}"}] if is_admin else [lb])
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"ls:{flt}:{page}"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}])
        return text, {"inline_keyboard": rows}

    def _handle_notify_action_callback(
        self, cb_id: str, chat_id: int, action: str, short_hash: str, is_admin: bool
    ) -> None:
        if action in ("tm", "ps", "rs", "dl") and not is_admin:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
            return
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        fh = str(torrent["hash"])
        toast: Optional[str] = None
        if action == "tm":
            text, markup = self._v25.render_torrent_manage(torrent, short_hash, "all", 0)
            self._send_panel(chat_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        if action == "dl":
            mk = {
                "inline_keyboard": [
                    [{"text": f"📄 {self._tr.t('btn_del_keep')}", "callback_data": f"dc:k:{short_hash}:all:0"}],
                    [{"text": f"🔥 {self._tr.t('btn_del_files')}", "callback_data": f"dc:f:{short_hash}:all:0"}],
                    [{"text": f"↩️ {self._tr.t('btn_cancel')}", "callback_data": f"dt:{short_hash}:all:0"}],
                ]
            }
            self._send_panel(
                chat_id,
                self._tr.t("delete_confirm_msg", name=escape_html(str(torrent.get("name", "Unknown")))),
                reply_markup=mk,
            )
            self._tg.answer_callback_query(cb_id)
            return
        if action == "ps":
            self._qbt.pause_torrents(fh)
            toast = self._tr.t("action_paused")
            torrent = self._wait_torrent_state(short_hash, lambda t: is_paused_state(str(t.get("state", "")))) or torrent
        elif action == "rs":
            self._qbt.resume_torrents(fh)
            toast = self._tr.t("action_resumed")
            torrent = self._wait_torrent_state(short_hash, lambda t: not is_paused_state(str(t.get("state", "")))) or torrent
        text, markup = self._build_detail_view(torrent, short_hash, "all", 0, is_admin)
        self._send_panel(chat_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    def _show_detail(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, is_admin: bool, toast: Optional[str] = None, torrent: Optional[Dict[str, Any]] = None) -> None:
        if torrent is None:
            torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            text, markup = self._render_list(flt, page, is_admin=is_admin, sort_code=self._get_sort(chat_id))
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        text, markup = self._build_detail_view(torrent, short_hash, flt, page, is_admin)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    def _start_live_track(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, is_admin: bool) -> None:
        self._stop_live_track(chat_id)
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        text, markup = self._build_detail_view(torrent, short_hash, flt, page, is_admin, live_remaining=_LIVE_DURATION_SEC)
        tmid = self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=self._tr.t("live_started"))
        inc = float(torrent.get("progress", 0.0)) < 1.0
        sev, tok = threading.Event(), uuid.uuid4().hex[:8]
        with self._lock:
            self._live_tracks[chat_id] = {"token": tok, "msg_id": tmid, "short_hash": short_hash, "stop": sev}

        def _loop() -> None:
            et = time.monotonic() + _LIVE_DURATION_SEC
            try:
                while not sev.is_set() and not self._shutdown_event.is_set():
                    if sev.wait(_LIVE_INTERVAL_SEC) or self._shutdown_event.is_set():
                        return
                    with self._lock:
                        cur = self._live_tracks.get(chat_id)
                        if not cur or cur["token"] != tok or self._last_msg_id.get(chat_id, 0) > tmid:
                            return
                    t = self._find_by_short_hash(short_hash)
                    if t is None:
                        return
                    rem = int(round(et - time.monotonic()))
                    done = rem <= 0 or is_paused_state(str(t.get("state", ""))) or (inc and float(t.get("progress", 0.0)) >= 1.0)
                    nt, nm = self._build_detail_view(t, short_hash, flt, page, is_admin, live_remaining=None if done else rem)
                    self._tg.edit_message_text(chat_id, tmid, nt, reply_markup=nm)
                    if done:
                        return
            except (TelegramError, QBittorrentError):
                pass
            finally:
                with self._lock:
                    cur = self._live_tracks.get(chat_id)
                    if cur and cur["token"] == tok:
                        self._live_tracks.pop(chat_id, None)

        threading.Thread(target=_loop, name="qbot-live", daemon=True).start()

    def _show_files(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, fpage: int, is_admin: bool, toast: Optional[str] = None) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        files = self._qbt.get_torrent_files(str(torrent["hash"]))
        tn = escape_html(truncate(str(torrent.get("name", "Unknown")), 44))
        if not files:
            self._update_msg(chat_id, msg_id, self._tr.t("files_empty", name=tn), reply_markup={"inline_keyboard": [[{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"fl:{short_hash}:{flt}:{page}:0"}]]})
            self._tg.answer_callback_query(cb_id, text=toast)
            return
        tp = max(1, math.ceil(len(files) / _FILES_PER_PAGE))
        fpage = max(0, min(fpage, tp - 1))
        st = fpage * _FILES_PER_PAGE
        sel_c = sum(1 for f in files if int(f.get("priority", 1)) > 0)
        lines = [self._tr.t("files_header", name=tn, selected=sel_c, total=len(files), page=fpage + 1, pages=tp), self._tr.t("files_prio_legend"), ""]
        rows: List[List[Dict[str, str]]] = []
        for pos, f in enumerate(files[st : st + _FILES_PER_PAGE], start=st):
            fi, ic = int(f.get("index", pos)), _prio_icon(int(f.get("priority", 1)))
            rn, sz, pct = str(f.get("name", f"File {fi}")).split("/")[-1], format_size(f.get("size", 0)), float(f.get("progress", 0.0)) * 100.0
            lines.append(f"{ic} <b>{pos + 1}.</b> {escape_html(truncate(rn, 40))} ({sz} • {pct:.0f}%)")
            if is_admin:
                rows.append([{"text": f"{ic} {pos + 1}. {truncate(rn, 26)} ({sz})", "callback_data": f"ft:{short_hash}:{flt}:{page}:{fpage}:{fi}"}])
        if is_admin:
            rows.append([{"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"fa:1:{short_hash}:{flt}:{page}:{fpage}"}, {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"fa:0:{short_hash}:{flt}:{page}:{fpage}"}])
        nav: List[Dict[str, str]] = []
        if fpage > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"fl:{short_hash}:{flt}:{page}:{fpage - 1}"})
        nav.append({"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"})
        if fpage + 1 < tp:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"fl:{short_hash}:{flt}:{page}:{fpage + 1}"})
        rows.append(nav)
        self._update_msg(chat_id, msg_id, "\n".join(lines), reply_markup={"inline_keyboard": rows})
        self._tg.answer_callback_query(cb_id, text=toast)

    def _toggle_file_priority(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, fpage: int, file_idx: int) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        fh = str(torrent["hash"])
        cp = next((int(f.get("priority", 1)) for pos, f in enumerate(self._qbt.get_torrent_files(fh)) if int(f.get("index", pos)) == file_idx), 1)
        np, toast = (1, self._tr.t("file_prio_on")) if cp <= 0 else ((6, self._tr.t("file_prio_high")) if cp < 6 else (0, self._tr.t("file_prio_off")))
        self._qbt.set_file_priority(fh, [file_idx], np)
        self._show_files(cb_id, chat_id, msg_id, short_hash, flt, page, fpage, is_admin=True, toast=toast)

    def _set_all_files_priority(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, fpage: int, enable: bool) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        fh = str(torrent["hash"])
        fids = [int(f.get("index", pos)) for pos, f in enumerate(self._qbt.get_torrent_files(fh))]
        if fids:
            self._qbt.set_file_priority(fh, fids, 1 if enable else 0)
        self._show_files(cb_id, chat_id, msg_id, short_hash, flt, page, fpage, is_admin=True, toast=self._tr.t("files_all_on" if enable else "files_all_off"))

    def _show_trackers(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, is_admin: bool) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        trks = self._qbt.get_torrent_trackers(str(torrent["hash"]))
        lines = [self._tr.t("trackers_header", name=escape_html(truncate(str(torrent.get("name", "Unknown")), 44)), count=len(trks)), ""]
        if not trks:
            lines.append(self._tr.t("trackers_empty"))
        else:
            for trk in trks[:15]:
                s, p = int(trk.get("num_seeds", -1)), int(trk.get("num_peers", -1))
                lines.append(f"• <code>{safe_tracker_host(str(trk.get('url', '')))}</code>\n  {format_tracker_status(int(trk.get('status', 0)))} | S: <b>{s if s >= 0 else '—'}</b> • P: <b>{p if p >= 0 else '—'}</b>")
                if str(trk.get("msg", "")).strip():
                    lines.append(f"  <i>{escape_html(truncate(str(trk['msg']).strip(), 60))}</i>")
        rows: List[List[Dict[str, str]]] = (
            [
                [
                    {"text": f"📡 {self._tr.t('btn_reannounce')}", "callback_data": f"ac:ra:{short_hash}:{flt}:{page}"},
                    {"text": f"➕ {self._tr.t('btn_tm_inject_trk')}", "callback_data": f"tm:tk:{short_hash}:{flt}:{page}"},
                ]
            ]
            if is_admin
            else []
        )
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"tr:{short_hash}:{flt}:{page}"}])
        self._update_msg(chat_id, msg_id, "\n".join(lines), reply_markup={"inline_keyboard": rows})
        self._tg.answer_callback_query(cb_id)

    def _show_torrent_limits(self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, toast: Optional[str] = None) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        u = self._tr.t("unlimited")
        text = self._tr.t("tlimit_msg", name=escape_html(truncate(str(torrent.get("name", "Unknown")), 48)), dl_limit=format_limit(torrent.get("dl_limit", 0), u), ul_limit=format_limit(torrent.get("up_limit", 0), u))
        rows = [
            [{"text": f"⬇️ {self._preset_label(kb)}", "callback_data": f"ts:d:{kb}:{short_hash}:{flt}:{page}"} for kb in _TORRENT_PRESETS_KB],
            [{"text": f"⬆️ {self._preset_label(kb)}", "callback_data": f"ts:u:{kb}:{short_hash}:{flt}:{page}"} for kb in _TORRENT_PRESETS_KB],
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}],
        ]
        self._update_msg(chat_id, msg_id, text, reply_markup={"inline_keyboard": rows})
        self._tg.answer_callback_query(cb_id, text=toast)

    def _apply_torrent_limit(self, cb_id: str, chat_id: int, msg_id: int, direction: str, limit_bytes: int, short_hash: str, flt: str, page: int) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        fh = str(torrent["hash"])
        self._qbt.set_torrent_download_limit(fh, limit_bytes) if direction == "d" else self._qbt.set_torrent_upload_limit(fh, limit_bytes)
        self._show_torrent_limits(cb_id, chat_id, msg_id, short_hash, flt, page, toast=self._tr.t("tlimit_updated"))

    def _run_torrent_action(self, cb_id: str, chat_id: int, msg_id: int, action: str, short_hash: str, flt: str, page: int) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        fh = str(torrent["hash"])
        if action == "dl":
            mk = {"inline_keyboard": [[{"text": f"📄 {self._tr.t('btn_del_keep')}", "callback_data": f"dc:k:{short_hash}:{flt}:{page}"}], [{"text": f"🔥 {self._tr.t('btn_del_files')}", "callback_data": f"dc:f:{short_hash}:{flt}:{page}"}], [{"text": f"↩️ {self._tr.t('btn_cancel')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}]]}
            self._update_msg(chat_id, msg_id, self._tr.t("delete_confirm_msg", name=escape_html(str(torrent.get("name", "Unknown")))), reply_markup=mk)
            self._tg.answer_callback_query(cb_id)
            return
        toast, upd = "", None
        if action == "ps":
            self._qbt.pause_torrents(fh)
            toast, upd = self._tr.t("action_paused"), self._wait_torrent_state(short_hash, lambda t: is_paused_state(str(t.get("state", ""))))
        elif action == "rs":
            self._qbt.resume_torrents(fh)
            toast, upd = self._tr.t("action_resumed"), self._wait_torrent_state(short_hash, lambda t: not is_paused_state(str(t.get("state", ""))))
        elif action == "fs":
            self._qbt.force_start_torrents(fh, value=True)
            toast, upd = self._tr.t("action_force_started"), self._wait_torrent_state(short_hash, _is_forced_state)
        elif action == "nf":
            self._qbt.force_start_torrents(fh, value=False)
            toast, upd = self._tr.t("action_normal_mode"), self._wait_torrent_state(short_hash, lambda t: not _is_forced_state(t))
        elif action == "rc":
            self._qbt.recheck_torrents(fh)
            toast = self._tr.t("action_rechecked")
            time.sleep(0.3)
        elif action == "ra":
            self._qbt.reannounce_torrents(fh)
            toast = self._tr.t("action_reannounced")
        self._show_detail(cb_id, chat_id, msg_id, short_hash, flt, page, is_admin=True, toast=toast, torrent=upd)

    def _run_delete_confirmed(self, cb_id: str, chat_id: int, msg_id: int, mode: str, short_hash: str, flt: str, page: int) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        df = mode == "f"
        self._qbt.delete_torrents(str(torrent["hash"]), delete_files=df)
        with self._lock:
            self._hash_cache.pop(short_hash, None)
        time.sleep(0.3)
        text, markup = self._render_list(flt, page, is_admin=True, sort_code=self._get_sort(chat_id))
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=self._tr.t("deleted_files" if df else "deleted_keep"))

    def _render_sysinfo(self, tab: str = "sum", chat_id: int = 0) -> Tuple[str, Dict[str, Any]]:
        snap = collect_system_snapshot(disk_paths=self._disk_paths, smart_devices=self._smart_devices, preferred_save_path=self._default_save_path, skip_standby=False)
        lines: List[str] = []
        disk_action_rows: List[List[Dict[str, str]]] = []
        if tab == "dsk":
            lines.append(self._tr.t("sysinfo_disks_title"))
            sl = snap.get("smart") or []
            if not sl:
                lines.extend(["", self._tr.t("sysinfo_no_disks")])
            else:
                devs: List[str] = []
                for idx, s in enumerate(sl):
                    dev_path = str(s.get("device") or "")
                    devs.append(dev_path)
                    mt = s.get("media_type") or ""
                    ic = "💿" if mt == "HDD" else ("💽" if mt == "SSD" else "🔌")
                    ml = "HDD" if mt == "HDD" else ("SSD" if mt == "SSD" else (self._tr.t("sysinfo_media_usb") if mt == "USB_FLASH" else ""))
                    tp = [p for p in (s.get("vendor", "").strip(), s.get("model", "").strip()) if p and (not s.get("model") or p.lower() not in s["model"].lower() or p == s["model"].strip())]
                    mb = [b for b in (ml, f"{s['rpm']} RPM" if s.get("rpm") else "") if b]
                    lines.append(f"\n{ic} <code>{escape_html(dev_path)}</code> — <b>{escape_html(truncate(' '.join(tp) if tp else 'Disk', 28))}</b>{escape_html(f' ({' • '.join(mb)})' if mb else '')}")
                    fw = f" | FW: <code>{escape_html(s['firmware'])}</code>" if s.get("firmware") else ""
                    lines.append(f"   • {self._tr.t('sysinfo_serial')}: <code>{escape_html(s['serial']) if s.get('serial') else '—'}</code>{fw}")
                    meta = [x for x in (f"{self._tr.t('sysinfo_conn')}: {escape_html(s['usb_speed'])}" if s.get("usb_speed") else "", f"{self._tr.t('sysinfo_cap')}: <b>{format_size(s['physical_bytes'])}</b>" if s.get("physical_bytes", 0) > 0 else "") if x]
                    if meta:
                        lines.append("   • " + " | ".join(meta))
                    if s.get("smart_supported"):
                        hl = "🟢 OK" if s.get("passed") is True else ("🔴 FAIL" if s.get("passed") is False else "⚪ —")
                        tc, pw = s.get("temp_c"), s.get("power_state")
                        ps = f" | ⚡ {self._tr.t('sysinfo_power_active')}" if pw == "active" else (f" | 💤 {self._tr.t('sysinfo_power_standby')}" if pw == "standby" else "")
                        lines.append(f"   • {self._tr.t('sysinfo_health')}: {hl} | {_temp_indicator(tc)} <b>{f'{tc}°C' if tc is not None else '—'}</b>{ps}")
                        ub = []
                        if s.get("power_on_hours") is not None:
                            h = int(s["power_on_hours"])
                            ub.append(self._tr.t("sysinfo_poh", hours=f"{h:,}", days=h // 24))
                        if s.get("power_cycles") is not None:
                            ub.append(self._tr.t("sysinfo_cycles", cycles=f"{int(s['power_cycles']):,}"))
                        if ub:
                            lines.append("   • " + " | ".join(ub))
                        if any(s.get(k) is not None for k in ("reallocated", "pending", "uncorrectable", "crc_errors")):
                            lines.append("   • " + self._tr.t("sysinfo_sectors", reall=s.get("reallocated", 0), pend=s.get("pending", 0), uncorr=s.get("uncorrectable", 0), crc=s.get("crc_errors", 0)))
                        if idx < 6 and dev_path:
                            dshort = dev_path.split("/")[-1]
                            disk_action_rows.append(
                                [
                                    {"text": f"🩺 {self._tr.t('btn_smart_test')} ({dshort})", "callback_data": f"sm:st:{idx}"},
                                    {"text": f"💤 {self._tr.t('btn_disk_standby')} ({dshort})", "callback_data": f"sm:sp:{idx}"},
                                ]
                            )
                    else:
                        lines.append(f"   • {self._tr.t('sysinfo_smart_unsupported')}")
                if chat_id:
                    self._v25.set_smart_devices_cache(chat_id, devs)
        else:
            lines.extend([self._tr.t("sysinfo_header", os_name=escape_html(snap["os_name"]), uptime=_format_duration(snap["uptime_sec"]), load=escape_html(snap["load"])), ""])
            if snap.get("thermals"):
                lines.append(self._tr.t("sysinfo_soc_temp", temps=" | ".join(f"{escape_html(z['name'])}: <b>{z['temp_c']:.1f}°C</b>" for z in snap["thermals"][:3])))
            if snap["mem_total"] > 0:
                lines.append(self._tr.t("sysinfo_mem", used=format_size(snap["mem_used"]), total=format_size(snap["mem_total"]), pct=f"{snap['mem_used'] / snap['mem_total'] * 100.0:.1f}"))
            if snap["swap_total"] > 0:
                lines.append(self._tr.t("sysinfo_swap", used=format_size(snap["swap_used"]), total=format_size(snap["swap_total"]), pct=f"{snap['swap_used'] / snap['swap_total'] * 100.0:.1f}"))
                for sw in snap.get("swaps") or []:
                    lines.append(f"   • <code>{escape_html(sw['name'])}</code>: {format_size(sw['used'])} / {format_size(sw['total'])} (<b>{sw['used_pct']:.1f}%</b>)")
            if snap["bot_rss"] > 0:
                lines.append(self._tr.t("sysinfo_bot_rss", rss=format_size(snap["bot_rss"])))
            if snap.get("qbt_rss", 0) > 0:
                lines.append(self._tr.t("sysinfo_qbt_rss", rss=format_size(snap["qbt_rss"])))
            net_snap = collect_network_snapshot(sample_sec=0.35)
            if net_snap.get("supported") and net_snap.get("interfaces"):
                lines.extend(["", self._tr.t("sysinfo_net_title")])
                for nic in net_snap["interfaces"][:3]:
                    tag = "🌐" if nic["is_default"] else "•"
                    lines.append(
                        f"{tag} <code>{escape_html(nic['name'])}</code>: "
                        f"⬇️ {format_speed(nic['rx_bps'])} ({format_size(nic['rx_bytes'])}) • "
                        f"⬆️ {format_speed(nic['tx_bps'])} ({format_size(nic['tx_bytes'])})"
                    )
                if self._state is not None:
                    wan_ip = str(self._state.get("last_wan_ip") or "").strip()
                    if wan_ip:
                        lines.append(f"🌍 WAN IP: <code>{escape_html(wan_ip)}</code>")
            if snap.get("disks"):
                lines.extend(["", self._tr.t("sysinfo_storage_title")])
                for d in snap["disks"]:
                    lbl = escape_html(str(d.get("label") or (self._tr.t(d["label_key"]) if d.get("label_key") else d["path"])))
                    dp = escape_html(truncate(str(d.get("display_path") or d["path"]), 32))
                    if not d.get("exists"):
                        lines.append(f"• <b>{lbl}</b> (<code>{dp}</code>): —")
                        continue
                    lines.append(f"\n📁 <b>{lbl}</b> (<code>{dp}</code>)\n   {_storage_usage_bar(float(d['used_pct']), 8)} <b>{d['used_pct']:.1f}%</b>")
                    lines.append(self._tr.t("sysinfo_dev_line", dev=escape_html(str(d.get("device") or "—")), fs=escape_html(str(d.get("fstype") or "—")), total=format_size(d["total"])))
                    lines.append(self._tr.t("sysinfo_usage_line", used=format_size(d["used"]), used_pct=f"{d['used_pct']:.1f}", free=format_size(d["free"]), free_pct=f"{d['free_pct']:.1f}"))
        rows: List[List[Dict[str, str]]] = [[{"text": f"{'• ' if tab == 'sum' else ''}📊 {self._tr.t('sysinfo_tab_summary')}", "callback_data": "sy:sum"}, {"text": f"{'• ' if tab == 'dsk' else ''}🩺 {self._tr.t('sysinfo_tab_disks')}", "callback_data": "sy:dsk"}]]
        rows.extend(disk_action_rows)
        br: List[Dict[str, str]] = []
        if self._watcher is not None:
            br.append({"text": f"{'🔔' if self._watcher.enabled else '🔕'} {self._tr.t('btn_alerts')}: {self._tr.t('on_label' if self._watcher.enabled else 'off_label')}", "callback_data": f"sy:tg:{tab}"})
        br.append({"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"sy:{tab}"})
        rows.extend([br, [{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]])
        msg = "\n".join(lines)
        return (msg[:3990] + "\n…" if len(msg) > 4000 else msg), {"inline_keyboard": rows}

    def _handle_sysinfo_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        toast, tab = self._tr.t("callback_refreshed"), "sum"
        if parts[1] == "tg":
            tab = parts[2] if len(parts) >= 3 and parts[2] in ("sum", "dsk") else "sum"
            if self._watcher is not None:
                ns = not self._watcher.enabled
                self._watcher.set_enabled(ns)
                if self._state is not None:
                    self._state.set("alerts_enabled", ns)
                toast = self._tr.t("alerts_toggled_on" if ns else "alerts_toggled_off")
        elif parts[1] in ("sum", "dsk"):
            tab = parts[1]
        text, markup = self._render_sysinfo(tab=tab, chat_id=chat_id)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    def _handle_rss_command(self, chat_id: int, arg: str) -> None:
        if not arg:
            text, markup = self._v25.render_rss_panel(chat_id, tab="feeds")
            self._send_panel(chat_id, text, reply_markup=markup)
            return
        pts = arg.split(maxsplit=1)
        sub, rest = pts[0].lower(), (pts[1].strip() if len(pts) > 1 else "")
        if sub == "rules":
            text, markup = self._v25.render_rss_panel(chat_id, tab="rules")
            self._send_panel(chat_id, text, reply_markup=markup)
        elif sub == "add" and rest:
            ap = rest.split()
            if not (ap[0].startswith("http://") or ap[0].startswith("https://")):
                self._send_msg(chat_id, self._tr.t("rss_usage"))
                return
            self._qbt.add_rss_feed(url=ap[0], path=ap[1] if len(ap) > 1 else "")
            self._send_msg(chat_id, self._tr.t("rss_added", name=escape_html(ap[1] if len(ap) > 1 else ap[0])))
        elif sub in ("del", "remove") and rest:
            self._qbt.remove_rss_item(rest)
            self._send_msg(chat_id, self._tr.t("rss_removed", name=escape_html(rest)))
        elif sub == "rule" and rest:
            try:
                rname = self._v25.create_rss_rule_from_line(rest)
                self._send_msg(chat_id, self._tr.t("rss_rule_added", name=escape_html(rname)))
            except ValueError as exc:
                self._send_msg(chat_id, self._tr.t("settings_save_fail", error=escape_html(str(exc))))
        else:
            self._send_msg(chat_id, self._tr.t("rss_usage"))

    def _render_schedule_panel(self) -> Tuple[str, Dict[str, Any]]:
        if self._scheduler is None:
            return self._tr.t("sched_unavailable"), {"inline_keyboard": []}
        info, u = self._scheduler.get_summary(), self._tr.t("unlimited")
        sl = self._tr.t("on_label" if info["enabled"] else "off_label")
        text = self._tr.t(
            "sched_msg", state=sl, current=self._tr.t("sched_profile_night" if info["current_profile"] == "night" else "sched_profile_day"),
            night_start=info["night_start"], night_end=info["night_end"], night_dl=format_limit(info["night_dl_bytes"], u), night_ul=format_limit(info["night_ul_bytes"], u),
            day_dl=format_limit(info["day_dl_bytes"], u), day_ul=format_limit(info["day_ul_bytes"], u),
        )
        rows = [
            [{"text": f"{'⏸' if info['enabled'] else '▶️'} {self._tr.t('btn_sched_toggle')}: {sl}", "callback_data": "sc:tg"}],
            [{"text": f"⚡ {self._tr.t('btn_sched_apply')}", "callback_data": "sc:ap"}, {"text": f"⚙️ {self._tr.t('menu_btn_settings')}", "callback_data": "ss:m"}],
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:dl"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "sc:rf"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_schedule_command(self, chat_id: int, arg: str) -> None:
        if self._scheduler is None:
            self._send_msg(chat_id, self._tr.t("sched_unavailable"))
            return
        sub = arg.strip().lower()
        if sub in ("on", "enable", "1"):
            self._scheduler.set_enabled(True)
            if self._state is not None:
                self._state.set("scheduler_enabled", True)
        elif sub in ("off", "disable", "0"):
            self._scheduler.set_enabled(False)
            if self._state is not None:
                self._state.set("scheduler_enabled", False)
        elif sub == "apply":
            self._scheduler.apply_now(notify=False)
        text, markup = self._render_schedule_panel()
        self._send_panel(chat_id, text, reply_markup=markup)

    def _handle_schedule_callback(self, cb_id: str, chat_id: int, msg_id: int, action: str) -> None:
        if self._scheduler is None:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("sched_unavailable"), show_alert=True)
            return
        toast = self._tr.t("callback_refreshed")
        if action == "tg":
            ns = not self._scheduler.enabled
            self._scheduler.set_enabled(ns)
            if self._state is not None:
                self._state.set("scheduler_enabled", ns)
            toast = self._tr.t("sched_toggled_on" if ns else "sched_toggled_off")
        elif action == "ap":
            self._scheduler.apply_now(notify=False)
            toast = self._tr.t("sched_applied")
        text, markup = self._render_schedule_panel()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)