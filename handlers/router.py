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
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import unquote_plus

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core.auth import AuthManager, Role
from core.bencode import BencodeError, parse_torrent_bytes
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
from core.scheduler import SpeedScheduler
from core.state import StateStore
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
    if prio <= 0:
        return "⬜"
    return "🔥" if prio >= 6 else "✅"


def _qbt_log_icon(log_type: int) -> str:
    if log_type == 8:
        return "🔴"
    return "⚠️" if log_type == 4 else "ℹ️"


def _colored_torrent_bar(progress: float, state: str, width: int = 8) -> str:
    pct = max(0.0, min(1.0, float(progress or 0.0)))
    filled = int(round(pct * width))
    st = str(state or "")

    if st in ("error", "missingFiles"):
        red_cnt = max(1, filled)
        return "🟥" * red_cnt + "⬛" * (width - red_cnt)

    active_dl = ("downloading", "forcedDL", "metaDL", "checkingDL", "allocating")
    if pct <= 0.0 and st not in active_dl:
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
    """Routes Telegram messages and inline callback queries to qBittorrent actions."""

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
        app_version: str = "2.4.0",
        github_repo: str = "TheDarkRoot/qBot",
        on_language_change: Optional[Callable[[], None]] = None,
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
        self._app_version = str(app_version or "2.4.0").lstrip("vV")
        self._github_repo = github_repo if _REPO_RE.match(github_repo or "") else "TheDarkRoot/qBot"
        self._on_language_change = on_language_change
        self._logger = logging.getLogger("qbot.router")

        self._lock = threading.RLock()
        self._shutdown_event = threading.Event()
        self._pending_adds: Dict[str, Dict[str, Any]] = {}
        self._orphan_scans: Dict[str, Dict[str, Any]] = {}
        self._find_cache: Dict[str, Dict[str, Any]] = {}
        self._batch_cats: Dict[int, List[str]] = {}
        self._sort_prefs: Dict[int, str] = {}
        self._last_msg_id: Dict[int, int] = {}
        self._hash_cache: Dict[str, str] = {}
        self._live_tracks: Dict[int, Dict[str, Any]] = {}
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="qbot-worker")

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
        self,
        chat_id: int,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> int:
        res = self._tg.send_message(chat_id, text, reply_markup=reply_markup)
        if isinstance(res, dict) and res.get("message_id"):
            mid = int(res["message_id"])
            self._track_msg(chat_id, mid)
            return mid
        return 0

    def _clear_old_buttons(self, chat_id: int, msg_id: int) -> None:
        try:
            self._tg.edit_message_reply_markup(
                chat_id, msg_id, reply_markup={"inline_keyboard": []}
            )
        except TelegramError:
            pass

    def _update_msg(
        self,
        chat_id: int,
        msg_id: int,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> int:
        with self._lock:
            last_id = self._last_msg_id.get(chat_id, 0)

        if last_id > msg_id:
            new_id = self._send_msg(chat_id, text, reply_markup=reply_markup)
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

    def handle_update(self, update: Dict[str, Any]) -> None:
        if "message" in update:
            self._handle_message(update["message"])
        elif "callback_query" in update:
            self._handle_callback(update["callback_query"])

    # =========================================================================
    # DIL SECIM ARACI (ILK ACILIS + /lang + YANLIS TIKLAMA KORUMASI)
    # =========================================================================

    def _build_lang_keyboard(self, include_menu_back: bool = True) -> Dict[str, Any]:
        cur = self._tr.language
        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for code, flag, native_name in self._tr.available_languages():
            mark = "• " if (include_menu_back and code == cur) else ""
            row.append(
                {
                    "text": f"{mark}{flag} {native_name}",
                    "callback_data": f"ln:set:{code}",
                }
            )
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if include_menu_back:
            rows.append([{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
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
        text = self._tr.t("lang_title", current=escape_html(self._tr.native_label))
        return text, self._build_lang_keyboard(include_menu_back=True)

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
    # HIZLI ARAMA (/find <kelime>)
    # =========================================================================

    def _run_find_command(self, chat_id: int, query: str) -> None:
        cleaned = query.strip()
        if not cleaned:
            self._send_msg(chat_id, self._tr.t("find_usage"))
            return

        needle = cleaned.lower()
        matches: List[Dict[str, Any]] = []
        for t in self._qbt.get_torrents():
            haystack = " ".join(
                (
                    str(t.get("name", "")),
                    str(t.get("category", "")),
                    str(t.get("tags", "")),
                )
            ).lower()
            if needle in haystack:
                matches.append(t)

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
        self._send_msg(chat_id, text, reply_markup=markup)

    def _render_find_results(self, sid: str, page: int) -> Tuple[str, Dict[str, Any]]:
        with self._lock:
            entry = self._find_cache.get(sid)
        if not entry:
            return self._tr.t("find_expired"), {
                "inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]
            }

        hashes: List[str] = entry["hashes"]
        torrents = self._qbt.get_torrents(hashes=hashes) if hashes else []
        total = len(torrents)
        if total == 0:
            return self._tr.t("find_empty", query=escape_html(entry["query"])), {
                "inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]
            }

        total_pages = max(1, math.ceil(total / self._per_page))
        page = max(0, min(page, total_pages - 1))
        start = page * self._per_page
        chunk = torrents[start : start + self._per_page]

        lines = [
            self._tr.t(
                "find_header",
                query=escape_html(entry["query"]),
                total=total,
                page=page + 1,
                pages=total_pages,
            ),
            "",
        ]
        rows: List[List[Dict[str, str]]] = []
        for idx, t in enumerate(chunk, start=start + 1):
            name = escape_html(truncate(str(t.get("name", "Unknown")), 48))
            progress = float(t.get("progress", 0.0))
            pct = progress * 100.0
            state_raw = str(t.get("state", ""))
            bar = _colored_torrent_bar(progress, state_raw, width=8)
            lines.append(f"<b>{idx}.</b> {name}")
            lines.append(f"   {format_state(state_raw)} | {bar} <b>{pct:.1f}%</b> ({format_size(t.get('size', 0))})")
            lines.append(f"   ⬇️ {format_speed(t.get('dlspeed', 0))}  ⬆️ {format_speed(t.get('upspeed', 0))}")
            lines.append("")

            short_hash = self._remember_hash(str(t.get("hash", "")))
            btn_label = f"{idx}. {truncate(str(t.get('name', '')), 26)} ({pct:.1f}%)"
            rows.append([{"text": btn_label, "callback_data": f"dt:{short_hash}:all:0"}])

        nav: List[Dict[str, str]] = []
        if page > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"fn:{sid}:{page - 1}"})
        nav.append({"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"})
        if page + 1 < total_pages:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"fn:{sid}:{page + 1}"})
        rows.append(nav)
        return "\n".join(lines).strip(), {"inline_keyboard": rows}

    # =========================================================================
    # GITHUB SURUM DENETIMI VE TEK TIKLA GUNCELLEME (/update)
    # =========================================================================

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
                    best = max(
                        (str(x.get("name", "")).strip() for x in data if isinstance(x, dict) and x.get("name")),
                        key=_parse_semver,
                        default="",
                    )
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
        else:
            newer = _parse_semver(latest_tag) > _parse_semver(self._app_version)
            if newer:
                text = self._tr.t(
                    "update_available",
                    current=cur_display,
                    latest=escape_html(latest_tag),
                )
                if has_entware:
                    rows.append([{"text": f"⬆️ {self._tr.t('btn_update_now')}", "callback_data": "up:go"}])
            else:
                text = self._tr.t(
                    "update_up_to_date",
                    current=cur_display,
                    latest=escape_html(latest_tag),
                )
                if has_entware:
                    rows.append([{"text": f"♻️ {self._tr.t('btn_update_reinstall')}", "callback_data": "up:go"}])

        rows.append(
            [
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "up:ck"},
            ]
        )
        return text, {"inline_keyboard": rows}

    def _send_update_check(
        self, chat_id: int, msg_id: Optional[int], cb_id: Optional[str] = None
    ) -> None:
        text, markup = self._render_update_panel()
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_msg(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))

    def _trigger_self_update(self, chat_id: int, msg_id: int) -> None:
        if not _ENTWARE_INIT_SCRIPT.exists():
            self._update_msg(chat_id, msg_id, self._tr.t("update_unsupported"))
            return

        self._update_msg(chat_id, msg_id, self._tr.t("update_running"))
        script = (
            "sleep 2; "
            "export SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt; "
            f"curl -fsSL \"https://raw.githubusercontent.com/{self._github_repo}/main/install.sh?t=$(date +%s)\" | sh; "
            "find /opt/share/qbot -name '__pycache__' -type d -exec rm -rf {} +; "
            "/opt/etc/init.d/S99qbot restart"
        )
        try:
            subprocess.Popen(
                ["sh", "-c", script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))

    # =========================================================================
    # MESAJ ISLEME (Komutlar, Magnet Linkleri, .torrent Dosyalari)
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

        self._track_msg(chat_id, msg.get("message_id"))
        self._stop_live_track(chat_id)

        document = msg.get("document")
        if isinstance(document, dict):
            self._handle_torrent_document(chat_id, user_id, document)
            return

        text = (msg.get("text") or "").strip()
        if not text:
            return

        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].split("@")[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
            self._dispatch_command(chat_id, user_id, role, cmd, arg)
            return

        magnets = _MAGNET_RE.findall(text)
        torrent_urls = _TORRENT_URL_RE.findall(text)
        links = magnets + [u for u in torrent_urls if u not in magnets]
        if links:
            self._open_preadd_for_links(chat_id, user_id, links)

    def _send_sysinfo_bg(self, chat_id: int, tab: str) -> None:
        text, markup = self._render_sysinfo(tab=tab)
        self._send_msg(chat_id, text, reply_markup=markup)

    def _dispatch_command(
        self, chat_id: int, user_id: int, role: Role, cmd: str, arg: str
    ) -> None:
        is_admin = role is Role.ADMIN
        try:
            if cmd == "/start":
                role_label = self._tr.t("role_admin" if is_admin else "role_user")
                torrents = self._qbt.get_torrents()
                self._send_msg(
                    chat_id,
                    self._tr.t(
                        "welcome_msg",
                        role=role_label,
                        user_id=user_id,
                        qbt_ver=escape_html(self._qbt.get_app_version()),
                        count=len(torrents),
                    ),
                )
            elif cmd == "/menu":
                text, markup = self._render_menu(is_admin=is_admin)
                self._send_msg(chat_id, text, reply_markup=markup)
            elif cmd == "/help":
                self._send_msg(chat_id, self._tr.t("help_msg"))
            elif cmd == "/status":
                text, markup = self._render_status(is_admin=is_admin)
                self._send_msg(chat_id, text, reply_markup=markup)
            elif cmd in ("/find", "/search"):
                self._run_find_command(chat_id, arg)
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
            elif cmd in ("/lang", "/language"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._render_lang_picker()
                self._send_msg(chat_id, text, reply_markup=markup)
            elif cmd == "/update":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self._send_update_check, chat_id, None, None)
            elif cmd == "/sysinfo":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                tab = "dsk" if arg.strip().lower() in ("disk", "disks", "smart") else "sum"
                self._run_bg(self._send_sysinfo_bg, chat_id, tab)
            elif cmd == "/export":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self._send_export_backup, chat_id)
            elif cmd == "/logs":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                src = "qbt" if arg.strip().lower() in ("qbt", "qbittorrent") else "qbot"
                text, markup = self._render_logs(src=src)
                self._send_msg(chat_id, text, reply_markup=markup)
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
                active = self._qbt.get_speed_limits_mode()
                self._send_msg(chat_id, self._tr.t("turtle_toggled_on" if active else "turtle_toggled_off"))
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
            self._send_msg(chat_id, text, reply_markup=markup)
            return

        tokens = arg.split()
        if len(tokens) != 2 or tokens[0].lower() not in ("dl", "ul"):
            self._send_msg(chat_id, self._tr.t("speed_usage"))
            return

        direction = tokens[0].lower()
        try:
            mb_val = float(tokens[1].replace(",", "."))
            if mb_val < 0:
                raise ValueError
        except ValueError:
            self._send_msg(chat_id, self._tr.t("speed_usage"))
            return

        limit_bytes = int(round(mb_val * 1_048_576))
        if direction == "dl":
            self._qbt.set_global_download_limit(limit_bytes)
        else:
            self._qbt.set_global_upload_limit(limit_bytes)

        text, markup = self._render_speed_panel()
        self._send_msg(chat_id, text, reply_markup=markup)

    # =========================================================================
    # WATCHDOG SERVIS YENIDEN BASLATMA
    # =========================================================================

    def _restart_qbt_bg(self, chat_id: int) -> None:
        cmd = self._watchdog_restart_cmd
        if not cmd:
            self._send_msg(chat_id, self._tr.t("watchdog_no_cmd"))
            return
        try:
            proc = subprocess.run(
                shlex.split(cmd), capture_output=True, text=True, timeout=30, check=False
            )
            if proc.returncode != 0:
                err_out = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                self._send_msg(
                    chat_id,
                    self._tr.t("watchdog_restart_fail", error=escape_html(err_out[:200])),
                )
                return

            time.sleep(3.5)
            self._qbt.login()
            ver = self._qbt.get_app_version()
            self._send_msg(chat_id, self._tr.t("watchdog_restart_ok", version=escape_html(ver)))
        except (OSError, ValueError, subprocess.TimeoutExpired, QBittorrentError) as exc:
            self._send_msg(
                chat_id, self._tr.t("watchdog_restart_fail", error=escape_html(str(exc)[:200]))
            )

    # =========================================================================
    # ANA KONTROL PANELI (/menu)
    # =========================================================================

    def _render_menu(self, is_admin: bool) -> Tuple[str, Dict[str, Any]]:
        text = self._tr.t("menu_title")
        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"📊 {self._tr.t('menu_btn_status')}", "callback_data": "st:ref"},
                {"text": f"📋 {self._tr.t('menu_btn_list')}", "callback_data": "ls:all:0"},
            ],
            [
                {"text": f"⬇️ {self._tr.t('filter_dl')}", "callback_data": "ls:dl:0"},
                {"text": f"🌱 {self._tr.t('filter_up')}", "callback_data": "ls:up:0"},
            ],
        ]
        if is_admin:
            rows.extend(
                [
                    [
                        {"text": f"⚡ {self._tr.t('btn_speed')}", "callback_data": "sp:m"},
                        {"text": f"⏰ {self._tr.t('menu_btn_schedule')}", "callback_data": "sc:rf"},
                    ],
                    [
                        {"text": f"🖥 {self._tr.t('menu_btn_sysinfo')}", "callback_data": "sy:sum"},
                        {"text": f"⚙️ {self._tr.t('btn_batch')}", "callback_data": "ba:m:all:0"},
                    ],
                    [
                        {"text": f"💾 {self._tr.t('menu_btn_export')}", "callback_data": "mn:ex"},
                        {"text": f"📜 {self._tr.t('menu_btn_logs')}", "callback_data": "lg:qbot"},
                    ],
                    [
                        {"text": f"🧹 {self._tr.t('menu_btn_cleanup')}", "callback_data": "cl:sc"},
                        {"text": f"⬆️ {self._tr.t('menu_btn_update')}", "callback_data": "up:ck"},
                    ],
                    [
                        {"text": f"🌐 {self._tr.t('menu_btn_lang')}", "callback_data": "ln:open"},
                    ],
                ]
            )
        return text, {"inline_keyboard": rows}

    # =========================================================================
    # EKLEME ONCESI SIHIRBAZ + AKILLI FILTRELER + SAYFALI KLASOR GEZGINI
    # =========================================================================

    def _prune_pending(self) -> None:
        now = time.monotonic()
        with self._lock:
            expired = [pid for pid, item in self._pending_adds.items() if (now - item["created_at"]) > _PENDING_TTL_SEC]
            for pid in expired:
                del self._pending_adds[pid]
            while len(self._pending_adds) >= _MAX_PENDING_ADDS:
                oldest = min(self._pending_adds, key=lambda k: self._pending_adds[k]["created_at"])
                del self._pending_adds[oldest]

    def _create_pending(
        self,
        user_id: int,
        kind: str,
        label: str,
        links: Optional[List[str]] = None,
        filename: str = "",
        content: bytes = b"",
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

        info_hash = ""
        files: List[Dict[str, Any]] = []
        folders: List[str] = []
        selected: Set[int] = set()

        if kind == "file" and content:
            try:
                parsed = parse_torrent_bytes(content)
                info_hash = parsed["info_hash"]
                files = parsed["files"]
                folders = parsed["folders"]
                selected = {int(f["index"]) for f in files}
                if parsed.get("name"):
                    label = truncate(str(parsed["name"]), 54)
            except BencodeError as exc:
                self._logger.debug("Pre-add bencode parse skipped: %s", exc)
        elif kind == "links" and links and len(links) == 1:
            info_hash = _extract_magnet_hash(links[0])

        is_duplicate = False
        if info_hash:
            try:
                is_duplicate = self._qbt.get_torrent(info_hash) is not None
            except QBittorrentError:
                is_duplicate = False

        with self._lock:
            self._pending_adds[pid] = {
                "user_id": user_id,
                "kind": kind,
                "label": label,
                "links": links or [],
                "filename": filename,
                "content": content,
                "info_hash": info_hash,
                "is_duplicate": is_duplicate,
                "already_added_hash": "",
                "fetching": False,
                "files": files,
                "folders": folders,
                "selected": selected,
                "category": "",
                "categories": cats[:16],
                "cat_paths": cat_paths,
                "sequential": False,
                "paused": False,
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
        match = re.search(r"[?&]dn=([^&]+)", link)
        return truncate(unquote_plus(match.group(1)), 54) if match else truncate(link, 54)

    def _handle_torrent_document(self, chat_id: int, user_id: int, document: Dict[str, Any]) -> None:
        filename = str(document.get("file_name") or "file.torrent")
        mime_type = str(document.get("mime_type") or "")
        file_size = int(document.get("file_size") or 0)

        if not (filename.lower().endswith(".torrent") or mime_type == "application/x-bittorrent"):
            return
        if file_size > 2_097_152:
            self._send_msg(chat_id, self._tr.t("file_too_large"))
            return

        try:
            file_info = self._tg.get_file(str(document["file_id"]))
            file_path = str(file_info.get("file_path") or "")
            if not file_path:
                self._send_msg(chat_id, self._tr.t("add_failed"))
                return
            content = self._tg.download_file(file_path, max_size_bytes=2_097_152)
            pid = self._create_pending(
                user_id=user_id, kind="file", label=truncate(filename, 54), filename=filename, content=content
            )
            text, markup = self._render_preadd(pid)
            self._send_msg(chat_id, text, reply_markup=markup)
        except TelegramError as exc:
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))

    def _preadd_target_dir(self, item: Dict[str, Any]) -> str:
        cat = item.get("category") or ""
        if cat:
            cat_path = (item.get("cat_paths") or {}).get(cat, "")
            if cat_path:
                return cat_path
        return self._default_save_path

    def _render_preadd(self, pid: str) -> Tuple[str, Dict[str, Any]]:
        item = self._pending_adds[pid]
        cat_label = escape_html(item["category"]) if item["category"] else self._tr.t("cat_none")
        seq_lbl = self._tr.t("on_label" if item["sequential"] else "off_label")
        ps_lbl = self._tr.t("on_label" if item["paused"] else "off_label")
        target_dir = self._preadd_target_dir(item)
        save_lbl = escape_html(target_dir) if target_dir else "qBittorrent default"

        text = self._tr.t(
            "preadd_msg",
            label=escape_html(item["label"]),
            category=cat_label,
            sequential=seq_lbl,
            paused=ps_lbl,
            save_path=save_lbl,
        )

        files: List[Dict[str, Any]] = item["files"]
        selected: Set[int] = item["selected"]
        if files:
            sel_bytes = sum(int(f["size"]) for f in files if f["index"] in selected)
            tot_bytes = sum(int(f["size"]) for f in files)
            folder_cnt = len(item["folders"])
            folder_info = f" • {folder_cnt} 📁" if folder_cnt else ""
            text += f"\n📂 <b>{len(selected)}/{len(files)}</b>{folder_info} (<b>{format_size(sel_bytes)}</b> / {format_size(tot_bytes)})"
            free_bytes = _get_free_bytes(target_dir)
            if free_bytes is not None and sel_bytes > free_bytes:
                text += "\n" + self._tr.t("preadd_low_space_warn", needed=format_size(sel_bytes), free=format_size(free_bytes))

        if item.get("is_duplicate"):
            text += "\n" + self._tr.t("preadd_duplicate_warn")

        rows: List[List[Dict[str, str]]] = [
            [{"text": f"🏷 {self._tr.t('btn_category')}: {item['category'] or '—'}", "callback_data": f"pa:{pid}:cm"}]
        ]

        if len(files) > 1:
            picker_row = [{"text": f"📂 {self._tr.t('btn_preadd_files')} ({len(selected)}/{len(files)})", "callback_data": f"pa:{pid}:fm:0"}]
            if item["folders"]:
                picker_row.append({"text": f"📁 {self._tr.t('btn_folders')} ({len(item['folders'])})", "callback_data": f"pa:{pid}:dr:0"})
            rows.append(picker_row)
        elif item["kind"] == "links" and len(item["links"]) == 1 and item["info_hash"] and not item["already_added_hash"]:
            rows.append([{"text": f"📂 {self._tr.t('btn_preadd_magnet_files')}", "callback_data": f"pa:{pid}:mg"}])

        rows.append(
            [
                {"text": f"{'✅' if item['sequential'] else '⬜'} {self._tr.t('btn_sequential')}", "callback_data": f"pa:{pid}:sq"},
                {"text": f"{'✅' if item['paused'] else '⬜'} {self._tr.t('btn_start_paused')}", "callback_data": f"pa:{pid}:ps"},
            ]
        )
        rows.append(
            [
                {"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"},
                {"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"pa:{pid}:no"},
            ]
        )
        return text, {"inline_keyboard": rows}

    def _render_preadd_files(self, pid: str, fpage: int) -> Tuple[str, Dict[str, Any]]:
        item = self._pending_adds[pid]
        files: List[Dict[str, Any]] = item["files"]
        folders: List[str] = item["folders"]
        selected: Set[int] = item["selected"]

        total = len(files)
        total_pages = max(1, math.ceil(total / _FILES_PER_PAGE))
        fpage = max(0, min(fpage, total_pages - 1))
        start = fpage * _FILES_PER_PAGE
        chunk = files[start : start + _FILES_PER_PAGE]

        sel_bytes = sum(int(f["size"]) for f in files if f["index"] in selected)
        tot_bytes = sum(int(f["size"]) for f in files)

        lines = [
            self._tr.t(
                "preadd_files_header",
                name=escape_html(truncate(item["label"], 46)),
                selected=len(selected),
                total=total,
                sel_size=format_size(sel_bytes),
                tot_size=format_size(tot_bytes),
                page=fpage + 1,
                pages=total_pages,
            )
        ]
        free_bytes = _get_free_bytes(self._preadd_target_dir(item))
        if free_bytes is not None and sel_bytes > free_bytes:
            lines.append(self._tr.t("preadd_low_space_warn", needed=format_size(sel_bytes), free=format_size(free_bytes)))
        lines.append("")

        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"🎬 {self._tr.t('btn_filter_video')}", "callback_data": f"pa:{pid}:fv:{fpage}"},
                {"text": f"🚫 {self._tr.t('btn_filter_nojunk')}", "callback_data": f"pa:{pid}:fj:{fpage}"},
            ]
        ]
        if folders:
            rows.append([{"text": f"📁 {self._tr.t('btn_folders')} ({len(folders)})", "callback_data": f"pa:{pid}:dr:0"}])

        for pos, f in enumerate(chunk, start=start):
            idx = int(f["index"])
            icon = "✅" if idx in selected else "⬜"
            size_lbl = format_size(f["size"])
            dir_prefix = f"{f['folder'].split('/')[-1]}/" if f["folder"] else ""
            lines.append(f"{icon} <b>{pos + 1}.</b> {escape_html(truncate(dir_prefix + f['name'], 42))} ({size_lbl})")
            rows.append([{"text": f"{icon} {pos + 1}. {truncate(f['name'], 24)} ({size_lbl})", "callback_data": f"pa:{pid}:ft:{fpage}:{idx}"}])

        rows.append(
            [
                {"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"pa:{pid}:fa:1:{fpage}"},
                {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"pa:{pid}:fa:0:{fpage}"},
            ]
        )

        nav_row: List[Dict[str, str]] = []
        if fpage > 0:
            nav_row.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"pa:{pid}:fm:{fpage - 1}"})
        nav_row.append({"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"pa:{pid}:bk"})
        if fpage + 1 < total_pages:
            nav_row.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"pa:{pid}:fm:{fpage + 1}"})
        rows.append(nav_row)
        rows.append(
            [
                {"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"},
                {"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"pa:{pid}:no"},
            ]
        )
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_preadd_folders(self, pid: str, dpage: int) -> Tuple[str, Dict[str, Any]]:
        item = self._pending_adds[pid]
        files: List[Dict[str, Any]] = item["files"]
        folders: List[str] = item["folders"]
        selected: Set[int] = item["selected"]

        total_pages = max(1, math.ceil(len(folders) / _FOLDERS_PER_PAGE))
        dpage = max(0, min(dpage, total_pages - 1))
        start = dpage * _FOLDERS_PER_PAGE
        chunk = folders[start : start + _FOLDERS_PER_PAGE]

        sel_bytes = sum(int(f["size"]) for f in files if f["index"] in selected)
        tot_bytes = sum(int(f["size"]) for f in files)

        lines = [
            self._tr.t(
                "preadd_folders_header",
                name=escape_html(truncate(item["label"], 46)),
                selected=len(selected),
                total=len(files),
                sel_size=format_size(sel_bytes),
                tot_size=format_size(tot_bytes),
                page=dpage + 1,
                pages=total_pages,
            )
        ]
        free_bytes = _get_free_bytes(self._preadd_target_dir(item))
        if free_bytes is not None and sel_bytes > free_bytes:
            lines.append(self._tr.t("preadd_low_space_warn", needed=format_size(sel_bytes), free=format_size(free_bytes)))
        lines.append("")

        rows: List[List[Dict[str, str]]] = []
        btn_row: List[Dict[str, str]] = []
        for offset, folder_name in enumerate(chunk):
            fidx = start + offset
            in_folder = [f for f in files if f["folder"] == folder_name]
            dir_ids = [int(f["index"]) for f in in_folder]
            sel_in = sum(1 for i in dir_ids if i in selected)
            dir_bytes = sum(int(f["size"]) for f in in_folder)
            f_icon = "✅" if sel_in == len(dir_ids) else ("⬜" if sel_in == 0 else "◐")
            lines.append(
                f"{f_icon} <b>{fidx + 1}.</b> 📁 {escape_html(truncate(folder_name, 38))} ({sel_in}/{len(dir_ids)} • {format_size(dir_bytes)})"
            )
            btn_row.append(
                {
                    "text": f"{f_icon} {fidx + 1}. {truncate(folder_name.split('/')[-1], 14)} ({sel_in}/{len(dir_ids)})",
                    "callback_data": f"pa:{pid}:dt:{dpage}:{fidx}",
                }
            )
            if len(btn_row) == 2:
                rows.append(btn_row)
                btn_row = []
        if btn_row:
            rows.append(btn_row)

        rows.append(
            [
                {"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"pa:{pid}:da:1:{dpage}"},
                {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"pa:{pid}:da:0:{dpage}"},
            ]
        )

        nav_row: List[Dict[str, str]] = []
        if dpage > 0:
            nav_row.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"pa:{pid}:dr:{dpage - 1}"})
        nav_row.append({"text": f"📄 {self._tr.t('btn_files_list')}", "callback_data": f"pa:{pid}:fm:0"})
        if dpage + 1 < total_pages:
            nav_row.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"pa:{pid}:dr:{dpage + 1}"})
        rows.append(nav_row)
        rows.append(
            [
                {"text": f"🚀 {self._tr.t('btn_confirm_add')}", "callback_data": f"pa:{pid}:ok"},
                {"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": f"pa:{pid}:no"},
            ]
        )
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_preadd_categories(self, pid: str) -> Tuple[str, Dict[str, Any]]:
        item = self._pending_adds[pid]
        rows: List[List[Dict[str, str]]] = [
            [{"text": f"{'• ' if not item['category'] else ''}{self._tr.t('cat_none')}", "callback_data": f"pa:{pid}:cs:-1"}]
        ]
        row: List[Dict[str, str]] = []
        for idx, cat in enumerate(item["categories"]):
            mark = "• " if item["category"] == cat else ""
            row.append({"text": f"{mark}{truncate(cat, 22)}", "callback_data": f"pa:{pid}:cs:{idx}"})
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

    def _apply_preadd_selection_to_qbt(
        self, full_hash: str, qbt_files: List[Dict[str, Any]], item: Dict[str, Any]
    ) -> None:
        selected_indices: Set[int] = item["selected"]
        parsed_files: List[Dict[str, Any]] = item["files"]
        deselected_rel = {f["rel_path"].replace("\\", "/").lstrip("/") for f in parsed_files if f["index"] not in selected_indices}
        selected_rel = {f["rel_path"].replace("\\", "/").lstrip("/") for f in parsed_files if f["index"] in selected_indices}

        off_ids: List[int] = []
        on_ids: List[int] = []
        for pos, qf in enumerate(qbt_files):
            qidx = int(qf.get("index", pos))
            qname = str(qf.get("name", "")).replace("\\", "/").lstrip("/")
            matched_off = any(qname == rp or qname.endswith("/" + rp) for rp in deselected_rel)
            matched_on = any(qname == rp or qname.endswith("/" + rp) for rp in selected_rel)
            if matched_off and not matched_on:
                off_ids.append(qidx)
            elif matched_on and not matched_off:
                on_ids.append(qidx)
            elif len(qbt_files) == len(parsed_files):
                (on_ids if pos in selected_indices else off_ids).append(qidx)

        if off_ids:
            self._qbt.set_file_priority(full_hash, off_ids, 0)
        if on_ids:
            self._qbt.set_file_priority(full_hash, on_ids, 1)

    def _fetch_magnet_metadata_for_picker(self, chat_id: int, msg_id: int, pid: str) -> None:
        with self._lock:
            item = self._pending_adds.get(pid)
            if not item:
                return
            info_hash, links, category, sequential = (
                item["info_hash"], list(item["links"]), item["category"], item["sequential"]
            )

        msg_id = self._update_msg(chat_id, msg_id, self._tr.t("preadd_fetching_meta"))
        save_path = "" if category else self._default_save_path
        ok = self._qbt.add_magnet(
            urls="\n".join(links), save_path=save_path, category=category,
            paused=False, sequential=sequential, first_last_piece_prio=sequential,
        )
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
        parsed_files: List[Dict[str, Any]] = []
        folders: List[str] = []
        seen_folders: Set[str] = set()
        for pos, qf in enumerate(qbt_files):
            qidx = int(qf.get("index", pos))
            raw_path = str(qf.get("name", f"file_{qidx}")).replace("\\", "/").lstrip("/")
            parts = [p for p in raw_path.split("/") if p]
            rel_parts = parts[1:] if len(parts) > 1 else parts
            folder = "/".join(rel_parts[:-1]) if len(rel_parts) > 1 else ""
            if folder and folder not in seen_folders:
                seen_folders.add(folder)
                folders.append(folder)
            parsed_files.append(
                {
                    "index": qidx,
                    "name": parts[-1] if parts else raw_path,
                    "rel_path": raw_path,
                    "folder": folder,
                    "size": int(qf.get("size", 0) or 0),
                }
            )

        with self._lock:
            item = self._pending_adds.get(pid)
            if not item:
                return
            item["already_added_hash"] = full_hash
            item["fetching"] = False
            item["files"] = parsed_files
            item["folders"] = folders
            item["selected"] = {int(f["index"]) for f in parsed_files}
            text, markup = self._render_preadd_files(pid, 0)

        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _toggle_preadd_folder(self, item: Dict[str, Any], didx: int) -> None:
        if 0 <= didx < len(item["folders"]):
            target_dir = item["folders"][didx]
            dir_ids = [int(f["index"]) for f in item["files"] if f["folder"] == target_dir]
            if all(i in item["selected"] for i in dir_ids):
                item["selected"].difference_update(dir_ids)
            else:
                item["selected"].update(dir_ids)

    def _handle_preadd_callback(
        self, cb_id: str, chat_id: int, msg_id: int, user_id: int, role: Role, parts: List[str]
    ) -> None:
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
            val = parts[3]
            if val == "-1":
                item["category"] = ""
            elif val.isdigit() and int(val) < len(item["categories"]):
                item["category"] = item["categories"][int(val)]
            text, markup = self._render_preadd(pid)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "fm" and len(parts) >= 4:
            fpage = int(parts[3]) if parts[3].isdigit() else 0
            text, markup = self._render_preadd_files(pid, fpage)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "ft" and len(parts) >= 5:
            fpage = int(parts[3]) if parts[3].isdigit() else 0
            fidx = int(parts[4]) if parts[4].isdigit() else -1
            if fidx in item["selected"]:
                item["selected"].discard(fidx)
            else:
                item["selected"].add(fidx)
            text, markup = self._render_preadd_files(pid, fpage)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "fv" and len(parts) >= 4:
            fpage = int(parts[3]) if parts[3].isdigit() else 0
            video_ids = {int(f["index"]) for f in item["files"] if _is_video_file(f)}
            if not video_ids:
                self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_no_video"), show_alert=True)
                return
            item["selected"] = video_ids
            text, markup = self._render_preadd_files(pid, fpage)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_video_applied", count=len(video_ids)))
        elif act == "fj" and len(parts) >= 4:
            fpage = int(parts[3]) if parts[3].isdigit() else 0
            junk_ids = {int(f["index"]) for f in item["files"] if _is_junk_or_sample(f)}
            removed = len(item["selected"] & junk_ids)
            if removed == 0:
                self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_nojunk_none"))
                return
            item["selected"] -= junk_ids
            text, markup = self._render_preadd_files(pid, fpage)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t("preadd_nojunk_applied", count=removed))
        elif act == "dr" and len(parts) >= 4:
            dpage = int(parts[3]) if parts[3].isdigit() else 0
            text, markup = self._render_preadd_folders(pid, dpage)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "dt" and len(parts) >= 5:
            dpage = int(parts[3]) if parts[3].isdigit() else 0
            didx = int(parts[4]) if parts[4].isdigit() else -1
            self._toggle_preadd_folder(item, didx)
            text, markup = self._render_preadd_folders(pid, dpage)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "da" and len(parts) >= 5:
            enable = parts[3] == "1"
            dpage = int(parts[4]) if parts[4].isdigit() else 0
            item["selected"] = {int(f["index"]) for f in item["files"]} if enable else set()
            text, markup = self._render_preadd_folders(pid, dpage)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "fd" and len(parts) >= 5:
            fpage = int(parts[3]) if parts[3].isdigit() else 0
            didx = int(parts[4]) if parts[4].isdigit() else -1
            self._toggle_preadd_folder(item, didx)
            text, markup = self._render_preadd_files(pid, fpage)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
        elif act == "fa" and len(parts) >= 5:
            enable = parts[3] == "1"
            fpage = int(parts[4]) if parts[4].isdigit() else 0
            item["selected"] = {int(f["index"]) for f in item["files"]} if enable else set()
            text, markup = self._render_preadd_files(pid, fpage)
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
            already_hash = item.get("already_added_hash", "")
            with self._lock:
                self._pending_adds.pop(pid, None)
            if already_hash:
                try:
                    self._qbt.delete_torrents(already_hash, delete_files=True)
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
            already_hash = item.get("already_added_hash", "")
            if already_hash:
                qbt_files = self._qbt.get_torrent_files(already_hash)
                self._apply_preadd_selection_to_qbt(already_hash, qbt_files, item)
                if not item["paused"]:
                    self._qbt.resume_torrents(already_hash)
                self._update_msg(chat_id, msg_id, self._tr.t("preadd_added_selective", selected=len(selected), total=len(files)))
                self._tg.answer_callback_query(cb_id)
                return

            save_path = "" if item["category"] else self._default_save_path
            partial = bool(files) and (len(selected) < len(files))

            if item["kind"] == "links":
                ok = self._qbt.add_magnet(
                    urls="\n".join(item["links"]), save_path=save_path, category=item["category"],
                    paused=item["paused"], sequential=item["sequential"], first_last_piece_prio=item["sequential"],
                )
                done_msg = self._tr.t("added_magnet", count=len(item["links"])) if ok else self._tr.t("add_failed")
            else:
                ok = self._qbt.add_torrent_file(
                    filename=item["filename"], content=item["content"], save_path=save_path, category=item["category"],
                    paused=True if partial else item["paused"], sequential=item["sequential"], first_last_piece_prio=item["sequential"],
                )
                if ok and partial and item["info_hash"]:
                    full_hash, qbt_files = self._wait_for_torrent_files(item["info_hash"], timeout_sec=5.0)
                    if full_hash and qbt_files:
                        self._apply_preadd_selection_to_qbt(full_hash, qbt_files, item)
                        if not item["paused"]:
                            self._qbt.resume_torrents(full_hash)
                        done_msg = self._tr.t("preadd_added_selective", selected=len(selected), total=len(files))
                    else:
                        done_msg = self._tr.t("added_file", filename=escape_html(item["filename"]))
                else:
                    done_msg = self._tr.t("added_file", filename=escape_html(item["filename"])) if ok else self._tr.t("add_failed")

            self._update_msg(chat_id, msg_id, done_msg)
            self._tg.answer_callback_query(cb_id)

    # =========================================================================
    # SATIR ICI BUTON (CALLBACK QUERY) YONLENDIRME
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

        try:
            if kind == "ln" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_lang_callback(cb_id, chat_id, msg_id, parts)

            elif kind == "fn" and len(parts) >= 3:
                sid = parts[1]
                page = int(parts[2]) if parts[2].isdigit() else 0
                text, markup = self._render_find_results(sid, page)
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
                    active = self._qbt.get_speed_limits_mode()
                    notice = self._tr.t("turtle_toggled_on" if active else "turtle_toggled_off")
                else:
                    notice = ""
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
                short_hash = parts[1]
                flt = parts[2] if parts[2] in _FILTERS else "all"
                page = max(0, int(parts[3])) if parts[3].isdigit() else 0
                self._show_detail(cb_id, chat_id, msg_id, short_hash, flt, page, is_admin)

            elif kind == "lv" and len(parts) >= 5:
                mode, short_hash = parts[1], parts[2]
                flt = parts[3] if parts[3] in _FILTERS else "all"
                page = max(0, int(parts[4])) if parts[4].isdigit() else 0
                if mode == "on":
                    self._start_live_track(cb_id, chat_id, msg_id, short_hash, flt, page, is_admin)
                else:
                    self._stop_live_track(chat_id)
                    self._show_detail(cb_id, chat_id, msg_id, short_hash, flt, page, is_admin, toast=self._tr.t("live_stopped"))

            elif kind == "fl" and len(parts) >= 5:
                short_hash, flt = parts[1], parts[2]
                page = max(0, int(parts[3])) if parts[3].isdigit() else 0
                fpage = max(0, int(parts[4])) if parts[4].isdigit() else 0
                self._show_files(cb_id, chat_id, msg_id, short_hash, flt, page, fpage, is_admin)

            elif kind == "ft" and len(parts) >= 6:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                short_hash, flt = parts[1], parts[2]
                page = max(0, int(parts[3])) if parts[3].isdigit() else 0
                fpage = max(0, int(parts[4])) if parts[4].isdigit() else 0
                file_idx = int(parts[5]) if parts[5].isdigit() else -1
                self._toggle_file_priority(cb_id, chat_id, msg_id, short_hash, flt, page, fpage, file_idx)

            elif kind == "fa" and len(parts) >= 6:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                mode, short_hash, flt = parts[1], parts[2], parts[3]
                page = max(0, int(parts[4])) if parts[4].isdigit() else 0
                fpage = max(0, int(parts[5])) if parts[5].isdigit() else 0
                self._set_all_files_priority(cb_id, chat_id, msg_id, short_hash, flt, page, fpage, enable=(mode == "1"))

            elif kind == "tr" and len(parts) >= 4:
                short_hash, flt = parts[1], parts[2]
                page = max(0, int(parts[3])) if parts[3].isdigit() else 0
                self._show_trackers(cb_id, chat_id, msg_id, short_hash, flt, page, is_admin)

            elif kind == "tl" and len(parts) >= 4:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                short_hash, flt = parts[1], parts[2]
                page = max(0, int(parts[3])) if parts[3].isdigit() else 0
                self._show_torrent_limits(cb_id, chat_id, msg_id, short_hash, flt, page)

            elif kind == "ts" and len(parts) >= 6:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                direction, kb_str, short_hash, flt = parts[1], parts[2], parts[3], parts[4]
                page = max(0, int(parts[5])) if parts[5].isdigit() else 0
                limit_bytes = int(kb_str) * 1024 if kb_str.isdigit() else 0
                self._apply_torrent_limit(cb_id, chat_id, msg_id, direction, limit_bytes, short_hash, flt, page)

            elif kind == "ac" and len(parts) >= 5:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                action, short_hash, flt = parts[1], parts[2], parts[3]
                page = max(0, int(parts[4])) if parts[4].isdigit() else 0
                self._run_torrent_action(cb_id, chat_id, msg_id, action, short_hash, flt, page)

            elif kind == "dc" and len(parts) >= 5:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                mode, short_hash, flt = parts[1], parts[2], parts[3]
                page = max(0, int(parts[4])) if parts[4].isdigit() else 0
                self._run_delete_confirmed(cb_id, chat_id, msg_id, mode, short_hash, flt, page)
            else:
                self._tg.answer_callback_query(cb_id)

        except QBittorrentError as exc:
            self._tg.answer_callback_query(cb_id, text=str(exc)[:180], show_alert=True)

    # =========================================================================
    # LISTE SIRALAMA SECICI
    # =========================================================================

    def _render_sort_picker(self, chat_id: int, flt: str, page: int) -> Tuple[str, Dict[str, Any]]:
        cur = self._get_sort(chat_id)
        text = self._tr.t("sort_title", current=escape_html(self._tr.t(_SORT_MODES[cur][2])))
        rows: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for code in _SORT_ORDER:
            lbl = self._tr.t(_SORT_MODES[code][2])
            mark = "• " if code == cur else ""
            row.append({"text": f"{mark}{lbl}", "callback_data": f"so:s:{code}:{flt}:{page}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"ls:{flt}:{page}"}])
        return text, {"inline_keyboard": rows}

    def _handle_sort_callback(
        self, cb_id: str, chat_id: int, msg_id: int, parts: List[str], is_admin: bool
    ) -> None:
        sub = parts[1]
        if sub == "m" and len(parts) >= 4:
            flt = parts[2] if parts[2] in _FILTERS else "all"
            page = int(parts[3]) if parts[3].isdigit() else 0
            text, markup = self._render_sort_picker(chat_id, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        if sub == "s" and len(parts) >= 5:
            code = self._set_sort(chat_id, parts[2])
            flt = parts[3] if parts[3] in _FILTERS else "all"
            text, markup = self._render_list(flt, 0, is_admin=is_admin, sort_code=code)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=self._tr.t(_SORT_MODES[code][2]))
            return

        self._tg.answer_callback_query(cb_id)

    # =========================================================================
    # BAKIM: /export, /logs, /cleanup
    # =========================================================================

    def _send_export_backup(self, chat_id: int) -> None:
        filename, content, count = build_export_backup(self._qbt)
        if count == 0:
            self._send_msg(chat_id, self._tr.t("export_empty"))
            return
        caption = self._tr.t("export_caption", count=count, size=format_size(len(content)))
        res = self._tg.send_document(chat_id=chat_id, filename=filename, content=content, caption=caption)
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, res["message_id"])

    def _render_logs(self, src: str = "qbot") -> Tuple[str, Dict[str, Any]]:
        if src == "qbt":
            recent = self._qbt.get_main_log()[-20:]
            if not recent:
                body = self._tr.t("logs_empty")
            else:
                lines: List[str] = []
                for item in recent:
                    ts = item.get("timestamp", 0)
                    if isinstance(ts, (int, float)) and ts > 10_000_000_000:
                        ts = int(ts // 1000)
                    lines.append(f"{_qbt_log_icon(int(item.get('type', 1)))} [{_format_timestamp(ts)}] {truncate(str(item.get('message', '')).strip(), 120)}")
                raw_txt = "\n".join(lines)
                if len(raw_txt) > 3400:
                    raw_txt = "…\n" + raw_txt[-3390:]
                body = f"<pre>{escape_html(raw_txt)}</pre>"
            text = self._tr.t("logs_header_qbt", count=len(recent)) + "\n\n" + body
        else:
            candidates = ([self._log_file] if self._log_file is not None else []) + [Path("/tmp/qbot.log"), Path("logs/qbot.log")]
            log_path, tail = read_bot_log_tail(candidates, max_lines=30, secrets=self._secrets)
            if not tail:
                body = self._tr.t("logs_empty")
            else:
                if len(tail) > 3400:
                    tail = "…\n" + tail[-3390:]
                body = f"<pre>{escape_html(tail)}</pre>"
            text = self._tr.t("logs_header_qbot", path=escape_html(log_path or "—")) + "\n\n" + body

        markup = {
            "inline_keyboard": [
                [
                    {"text": f"{'• ' if src == 'qbot' else ''}🤖 qBot", "callback_data": "lg:qbot"},
                    {"text": f"{'• ' if src == 'qbt' else ''}🌀 qBittorrent", "callback_data": "lg:qbt"},
                ],
                [
                    {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                    {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"lg:{src}"},
                ],
            ]
        }
        return text, markup

    def _resolve_cleanup_root(self) -> str:
        if self._default_save_path and Path(self._default_save_path).exists():
            return self._default_save_path
        try:
            pref_path = str(self._qbt.get_preferences().get("save_path", "")).strip()
            if pref_path and Path(pref_path).exists():
                return pref_path
        except QBittorrentError:
            pass
        return self._default_save_path

    def _create_orphan_scan(self) -> str:
        result = scan_orphans(self._resolve_cleanup_root(), self._qbt.get_torrents())
        sid = uuid.uuid4().hex[:6]
        with self._lock:
            if len(self._orphan_scans) >= 6:
                oldest = min(self._orphan_scans, key=lambda k: self._orphan_scans[k]["created_at"])
                del self._orphan_scans[oldest]
            self._orphan_scans[sid] = {**result, "created_at": time.monotonic()}
        return sid

    def _render_cleanup_list(self, sid: str, page: int) -> Tuple[str, Dict[str, Any]]:
        with self._lock:
            scan = self._orphan_scans.get(sid)
        if not scan:
            return self._tr.t("cleanup_expired"), {"inline_keyboard": [[{"text": f"🔍 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"}]]}

        root_lbl = escape_html(truncate(str(scan["root"] or "—"), 42))
        if not scan["exists"]:
            return self._tr.t("cleanup_no_path", path=root_lbl), {"inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]}

        items: List[Dict[str, Any]] = scan["items"]
        if not items:
            return self._tr.t("cleanup_empty", path=root_lbl), {
                "inline_keyboard": [
                    [
                        {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                        {"text": f"🔄 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"},
                    ]
                ]
            }

        total_pages = max(1, math.ceil(len(items) / _ORPHANS_PER_PAGE))
        page = max(0, min(page, total_pages - 1))
        start = page * _ORPHANS_PER_PAGE
        chunk = items[start : start + _ORPHANS_PER_PAGE]

        lines = [
            self._tr.t(
                "cleanup_header", path=root_lbl, count=len(items),
                total_size=format_size(scan["total_size"]), page=page + 1, pages=total_pages,
            ),
            "",
        ]
        rows: List[List[Dict[str, str]]] = []
        for idx, entry in enumerate(chunk, start=start):
            icon = "📁" if entry["is_dir"] else ("🧩" if entry["is_partial"] else "📄")
            sz = format_size(entry["size"])
            lines.append(f"{icon} <b>{idx + 1}.</b> {escape_html(truncate(entry['name'], 38))} (<b>{sz}</b>)")
            rows.append([{"text": f"🗑 {idx + 1}. {truncate(entry['name'], 24)} ({sz})", "callback_data": f"cl:cf:{sid}:{idx}:{page}"}])

        nav_row: List[Dict[str, str]] = []
        if page > 0:
            nav_row.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"cl:ls:{sid}:{page - 1}"})
        nav_row.append({"text": f"🔄 {self._tr.t('btn_rescan')}", "callback_data": "cl:sc"})
        if page + 1 < total_pages:
            nav_row.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"cl:ls:{sid}:{page + 1}"})
        rows.append(nav_row)
        rows.append([{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _send_cleanup_scan(self, chat_id: int, msg_id: Optional[int], cb_id: Optional[str] = None) -> None:
        sid = self._create_orphan_scan()
        text, markup = self._render_cleanup_list(sid, 0)
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_msg(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))

    def _handle_cleanup_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        sub = parts[1]
        if sub == "sc":
            self._run_bg(self._send_cleanup_scan, chat_id, msg_id, cb_id)
            return
        if sub == "ls" and len(parts) >= 4:
            text, markup = self._render_cleanup_list(parts[2], int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        if sub == "cf" and len(parts) >= 5:
            sid, idx, page = parts[2], (int(parts[3]) if parts[3].isdigit() else -1), (int(parts[4]) if parts[4].isdigit() else 0)
            with self._lock:
                scan = self._orphan_scans.get(sid)
            if not scan or not (0 <= idx < len(scan["items"])):
                self._tg.answer_callback_query(cb_id, text=self._tr.t("cleanup_expired"), show_alert=True)
                return
            entry = scan["items"][idx]
            text = self._tr.t("cleanup_confirm", name=escape_html(entry["name"]), size=format_size(entry["size"]))
            markup = {
                "inline_keyboard": [
                    [{"text": f"🔥 {self._tr.t('btn_cleanup_confirm')}", "callback_data": f"cl:ok:{sid}:{idx}:{page}"}],
                    [{"text": f"↩️ {self._tr.t('btn_cancel')}", "callback_data": f"cl:ls:{sid}:{page}"}],
                ]
            }
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        if sub == "ok" and len(parts) >= 5:
            sid, idx = parts[2], (int(parts[3]) if parts[3].isdigit() else -1)
            with self._lock:
                scan = self._orphan_scans.get(sid)
            if not scan or not (0 <= idx < len(scan["items"])):
                self._tg.answer_callback_query(cb_id, text=self._tr.t("cleanup_expired"), show_alert=True)
                return
            entry = scan["items"][idx]
            ok, err = safe_delete_orphan(scan["root"], entry["path"])
            if not ok:
                self._tg.answer_callback_query(cb_id, text=f"Error: {err[:160]}", show_alert=True)
                return
            toast = self._tr.t("cleanup_deleted", name=truncate(entry["name"], 28))
            text, markup = self._render_cleanup_list(self._create_orphan_scan(), 0)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=toast)
            return
        self._tg.answer_callback_query(cb_id)

    # =========================================================================
    # TOPLU ISLEMLER CEKMECESI
    # =========================================================================

    def _render_batch_panel(self, chat_id: int, flt: str, page: int) -> Tuple[str, Dict[str, Any]]:
        torrents = self._qbt.get_torrents()
        comp_active = [t for t in torrents if float(t.get("progress", 0.0)) >= 1.0 and not is_paused_state(str(t.get("state", "")))]
        errored = [t for t in torrents if t.get("state") in ("error", "missingFiles")]
        cats = sorted({str(t.get("category", "")).strip() for t in torrents if str(t.get("category", "")).strip()})
        with self._lock:
            self._batch_cats[chat_id] = cats[:8]

        text = self._tr.t("batch_title", total=len(torrents), seeding=len(comp_active), errored=len(errored))
        rows: List[List[Dict[str, str]]] = [
            [{"text": f"⏸ {self._tr.t('btn_batch_pause_done')} ({len(comp_active)})", "callback_data": f"ba:pc:{flt}:{page}"}],
            [{"text": f"🔍 {self._tr.t('btn_batch_recheck_err')} ({len(errored)})", "callback_data": f"ba:re:{flt}:{page}"}],
            [{"text": f"📡 {self._tr.t('btn_batch_reannounce_all')}", "callback_data": f"ba:ra:{flt}:{page}"}],
        ]
        for idx, cname in enumerate(cats[:8]):
            rows.append(
                [
                    {"text": f"⏸ 🏷 {truncate(cname, 14)}", "callback_data": f"ba:cp:{idx}:{flt}:{page}"},
                    {"text": f"▶️ 🏷 {truncate(cname, 14)}", "callback_data": f"ba:cr:{idx}:{flt}:{page}"},
                ]
            )
        rows.append(
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"ls:{flt}:{page}"},
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            ]
        )
        return text, {"inline_keyboard": rows}

    def _handle_batch_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        sub = parts[1]
        if sub == "m" and len(parts) >= 4:
            flt = parts[2] if parts[2] in _FILTERS else "all"
            page = int(parts[3]) if parts[3].isdigit() else 0
            text, markup = self._render_batch_panel(chat_id, flt, page)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        toast, flt, page = self._tr.t("batch_none_affected"), "all", 0
        if sub == "pc" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            hashes = [str(t["hash"]) for t in self._qbt.get_torrents() if float(t.get("progress", 0.0)) >= 1.0 and not is_paused_state(str(t.get("state", "")))]
            if hashes:
                self._qbt.pause_torrents(hashes)
                time.sleep(0.3)
                toast = self._tr.t("batch_paused_done", count=len(hashes))
        elif sub == "re" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            hashes = [str(t["hash"]) for t in self._qbt.get_torrents() if t.get("state") in ("error", "missingFiles")]
            if hashes:
                self._qbt.recheck_torrents(hashes)
                time.sleep(0.3)
                toast = self._tr.t("batch_rechecked_err", count=len(hashes))
        elif sub == "ra" and len(parts) >= 4:
            flt, page = parts[2], int(parts[3]) if parts[3].isdigit() else 0
            self._qbt.reannounce_torrents("all")
            toast = self._tr.t("batch_reannounced_all")
        elif sub in ("cp", "cr") and len(parts) >= 5:
            cidx = int(parts[2]) if parts[2].isdigit() else -1
            flt, page = parts[3], int(parts[4]) if parts[4].isdigit() else 0
            with self._lock:
                cats = list(self._batch_cats.get(chat_id, []))
            if 0 <= cidx < len(cats):
                cname = cats[cidx]
                hashes = [str(t["hash"]) for t in self._qbt.get_torrents(category=cname)]
                if hashes:
                    if sub == "cp":
                        self._qbt.pause_torrents(hashes)
                        toast = self._tr.t("batch_cat_paused", cat=cname, count=len(hashes))
                    else:
                        self._qbt.resume_torrents(hashes)
                        toast = self._tr.t("batch_cat_resumed", cat=cname, count=len(hashes))
                    time.sleep(0.3)

        text, markup = self._render_batch_panel(chat_id, flt, page)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    # =========================================================================
    # DURUM (DHT & PORT DURUMU DAHIL) VE GLOBAL HIZ LIMITI
    # =========================================================================

    def _render_status(self, is_admin: bool) -> Tuple[str, Dict[str, Any]]:
        app_ver = self._qbt.get_app_version()
        transfer = self._qbt.get_transfer_info()
        turtle_on = self._qbt.get_speed_limits_mode()
        torrents = self._qbt.get_torrents()

        dl_cnt = sum(1 for t in torrents if t.get("state") in ("downloading", "forcedDL", "metaDL", "stalledDL"))
        up_cnt = sum(1 for t in torrents if t.get("state") in ("uploading", "forcedUP", "stalledUP"))
        ps_cnt = sum(1 for t in torrents if is_paused_state(str(t.get("state", ""))))
        er_cnt = sum(1 for t in torrents if t.get("state") in ("error", "missingFiles"))

        text = self._tr.t(
            "status_msg",
            qbt_ver=escape_html(app_ver),
            dl=format_speed(transfer.get("dl_info_speed", 0)),
            ul=format_speed(transfer.get("up_info_speed", 0)),
            dl_session=format_size(transfer.get("dl_info_data", 0)),
            ul_session=format_size(transfer.get("up_info_data", 0)),
            turtle=self._tr.t("turtle_on" if turtle_on else "turtle_off"),
            total=len(torrents), downloading=dl_cnt, seeding=up_cnt, paused=ps_cnt, errored=er_cnt,
        )

        conn_raw = str(transfer.get("connection_status") or "").lower()
        conn_map = {
            "connected": self._tr.t("conn_connected"),
            "firewalled": self._tr.t("conn_firewalled"),
            "disconnected": self._tr.t("conn_disconnected"),
        }
        text += "\n" + self._tr.t(
            "status_net_line",
            conn=conn_map.get(conn_raw, "—"),
            dht=int(transfer.get("dht_nodes", 0) or 0),
        )

        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"📋 {self._tr.t('filter_all')}", "callback_data": "ls:all:0"},
                {"text": f"⬇️ {self._tr.t('filter_dl')}", "callback_data": "ls:dl:0"},
            ]
        ]
        if is_admin:
            t_state = self._tr.t("turtle_on" if turtle_on else "turtle_off")
            rows.append(
                [
                    {"text": f"🐢 {self._tr.t('btn_turtle_toggle')}: {t_state}", "callback_data": "gl:tu"},
                    {"text": f"⚡ {self._tr.t('btn_speed')}", "callback_data": "sp:m"},
                ]
            )
            rows.append(
                [
                    {"text": f"⏸ {self._tr.t('btn_pause_all')}", "callback_data": "gl:pa"},
                    {"text": f"▶️ {self._tr.t('btn_resume_all')}", "callback_data": "gl:ra"},
                ]
            )
        rows.append(
            [
                {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "st:ref"},
            ]
        )
        return text, {"inline_keyboard": rows}

    def _preset_label(self, kb: int) -> str:
        return "∞" if kb == 0 else (f"{kb // 1024}M" if kb >= 1024 else f"{kb}K")

    def _render_speed_panel(self) -> Tuple[str, Dict[str, Any]]:
        transfer = self._qbt.get_transfer_info()
        turtle_on = self._qbt.get_speed_limits_mode()
        unlim = self._tr.t("unlimited")
        text = self._tr.t(
            "speed_msg",
            dl=format_speed(transfer.get("dl_info_speed", 0)),
            ul=format_speed(transfer.get("up_info_speed", 0)),
            dl_limit=format_limit(transfer.get("dl_rate_limit", 0), unlim),
            ul_limit=format_limit(transfer.get("up_rate_limit", 0), unlim),
            turtle=self._tr.t("turtle_on" if turtle_on else "turtle_off"),
        )
        t_state = self._tr.t("turtle_on" if turtle_on else "turtle_off")
        rows = [
            [{"text": f"⬇️ {self._preset_label(kb)}", "callback_data": f"sp:dl:{kb}"} for kb in _GLOBAL_DL_PRESETS_KB],
            [{"text": f"⬆️ {self._preset_label(kb)}", "callback_data": f"sp:ul:{kb}"} for kb in _GLOBAL_UL_PRESETS_KB],
            [{"text": f"🐢 {self._tr.t('btn_turtle_toggle')}: {t_state}", "callback_data": "sp:tu"}],
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "st:ref"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "sp:m"},
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_speed_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        sub = parts[1]
        toast = self._tr.t("callback_refreshed")
        if sub == "dl" and len(parts) >= 3 and parts[2].isdigit():
            self._qbt.set_global_download_limit(int(parts[2]) * 1024)
            toast = self._tr.t("speed_updated")
        elif sub == "ul" and len(parts) >= 3 and parts[2].isdigit():
            self._qbt.set_global_upload_limit(int(parts[2]) * 1024)
            toast = self._tr.t("speed_updated")
        elif sub == "tu":
            self._qbt.toggle_speed_limits_mode()
            toast = self._tr.t("turtle_toggled_on" if self._qbt.get_speed_limits_mode() else "turtle_toggled_off")

        text, markup = self._render_speed_panel()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    # =========================================================================
    # LISTE (DINAMIK SIRALAMA), DETAY (LEECH/SEED) VE CANLI TAKIP
    # =========================================================================

    def _send_list(self, chat_id: int, flt: str, page: int, is_admin: bool = True) -> None:
        text, markup = self._render_list(flt, page, is_admin=is_admin, sort_code=self._get_sort(chat_id))
        self._send_msg(chat_id, text, reply_markup=markup)

    def _render_list(
        self, flt: str, page: int, is_admin: bool = True, sort_code: str = "ad"
    ) -> Tuple[str, Dict[str, Any]]:
        api_filter, title_key = _FILTERS.get(flt, (None, "filter_all"))
        title = self._tr.t(title_key)
        sort_field, sort_rev, sort_key = _SORT_MODES.get(sort_code, _SORT_MODES["ad"])
        torrents = self._qbt.get_torrents(filter_state=api_filter, sort=sort_field, reverse=sort_rev)
        total = len(torrents)

        rows: List[List[Dict[str, str]]] = [
            [{"text": f"{'• ' if code == flt else ''}{self._tr.t(_FILTERS[code][1])}", "callback_data": f"ls:{code}:0"} for code in ("all", "dl", "up", "ps", "er")]
        ]
        if total == 0:
            rows.append(
                [
                    {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
                    {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"ls:{flt}:0"},
                ]
            )
            return self._tr.t("list_empty", title=title), {"inline_keyboard": rows}

        total_pages = max(1, math.ceil(total / self._per_page))
        page = max(0, min(page, total_pages - 1))
        start = page * self._per_page
        chunk = torrents[start : start + self._per_page]

        lines = [
            self._tr.t("list_header", title=title, shown=len(chunk), total=total, page=page + 1, pages=total_pages),
            f"🔀 <i>{escape_html(self._tr.t(sort_key))}</i>",
            "",
        ]
        for idx, t in enumerate(chunk, start=start + 1):
            name = escape_html(truncate(str(t.get("name", "Unknown")), 48))
            progress = float(t.get("progress", 0.0))
            pct = progress * 100.0
            state_raw = str(t.get("state", ""))
            lines.append(f"<b>{idx}.</b> {name}")
            lines.append(f"   {format_state(state_raw)} | {_colored_torrent_bar(progress, state_raw, 8)} <b>{pct:.1f}%</b> ({format_size(t.get('size', 0))})")
            spd_line = f"   ⬇️ {format_speed(t.get('dlspeed', 0))}  ⬆️ {format_speed(t.get('upspeed', 0))}"
            if sort_code == "sd":
                spd_line += f"  🌱 <b>{_format_hours_duration(t.get('seeding_time', 0))}</b>"
            elif sort_code == "rt":
                spd_line += f"  📊 <b>{float(t.get('ratio', 0.0)):.2f}</b>"
            lines.append(spd_line)
            lines.append("")

            short_hash = self._remember_hash(str(t.get("hash", "")))
            rows.append([{"text": f"{idx}. {truncate(str(t.get('name', '')), 26)} ({pct:.1f}%)", "callback_data": f"dt:{short_hash}:{flt}:{page}"}])

        nav_row: List[Dict[str, str]] = []
        if page > 0:
            nav_row.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"ls:{flt}:{page - 1}"})
        nav_row.append({"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"ls:{flt}:{page}"})
        if page + 1 < total_pages:
            nav_row.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"ls:{flt}:{page + 1}"})
        rows.append(nav_row)

        footer = [
            {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
            {"text": f"🔀 {self._tr.t('btn_sort')}", "callback_data": f"so:m:{flt}:{page}"},
        ]
        if is_admin:
            footer.append({"text": f"⚙️ {self._tr.t('btn_batch')}", "callback_data": f"ba:m:{flt}:{page}"})
        rows.append(footer)
        return "\n".join(lines).strip(), {"inline_keyboard": rows}

    def _wait_torrent_state(
        self, short_hash: str, predicate: Callable[[Dict[str, Any]], bool], timeout_sec: float = 2.0
    ) -> Optional[Dict[str, Any]]:
        deadline = time.monotonic() + timeout_sec
        latest: Optional[Dict[str, Any]] = None
        while time.monotonic() < deadline:
            time.sleep(0.25)
            latest = self._find_by_short_hash(short_hash)
            if latest is None or predicate(latest):
                return latest
        return latest

    def _build_detail_view(
        self, torrent: Dict[str, Any], short_hash: str, flt: str, page: int, is_admin: bool, live_remaining: Optional[int] = None
    ) -> Tuple[str, Dict[str, Any]]:
        state = str(torrent.get("state", ""))
        progress = float(torrent.get("progress", 0.0))
        text = self._tr.t(
            "detail_msg",
            name=escape_html(str(torrent.get("name", "Unknown"))),
            state=format_state(state),
            bar=_colored_torrent_bar(progress, state, width=10),
            progress=f"{progress * 100.0:.1f}",
            downloaded=format_size(torrent.get("completed", 0)),
            size=format_size(torrent.get("size", 0)),
            dl=format_speed(torrent.get("dlspeed", 0)),
            ul=format_speed(torrent.get("upspeed", 0)),
            eta=format_eta(int(torrent.get("eta", -1))),
            ratio=f"{float(torrent.get('ratio', 0.0)):.2f}",
            seeds=f"{torrent.get('num_seeds', 0)}/{torrent.get('num_complete', 0)}",
            peers=f"{torrent.get('num_leechs', 0)}/{torrent.get('num_incomplete', 0)}",
            category=safe_category(torrent.get("category")),
            save_path=escape_html(str(torrent.get("save_path", ""))),
        )

        time_active = int(torrent.get("time_active", 0) or 0)
        seeding_time = int(torrent.get("seeding_time", 0) or 0)
        leech_time = max(0, time_active - seeding_time)
        seed_dur_str = _format_hours_duration(seeding_time)

        if self._seed_target_hours > 0:
            target_sec = int(round(self._seed_target_hours * 3600))
            target_lbl = str(int(self._seed_target_hours)) if self._seed_target_hours.is_integer() else f"{self._seed_target_hours:.1f}"
            hit = progress >= 0.9999 and seeding_time >= target_sec
            seed_display = f"{'✅ ' if hit else ''}{seed_dur_str} / {target_lbl}h"
        else:
            seed_display = seed_dur_str

        time_lines = [
            "",
            self._tr.t("detail_time_added", val=_format_timestamp(torrent.get("added_on"))),
            self._tr.t("detail_time_completed", val=_format_timestamp(torrent.get("completion_on"))),
            self._tr.t("detail_time_leech", leech=_format_hours_duration(leech_time), uploaded=format_size(torrent.get("uploaded", 0))),
            self._tr.t("detail_time_seed", seed=seed_display),
            self._tr.t("detail_time_last", val=_format_timestamp(torrent.get("last_activity"))),
        ]
        if live_remaining is not None:
            time_lines.extend(["", self._tr.t("live_tracking_banner", sec=max(1, int(live_remaining)))])
        text += "\n" + "\n".join(time_lines)

        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"📂 {self._tr.t('btn_files')}", "callback_data": f"fl:{short_hash}:{flt}:{page}:0"},
                {"text": f"📡 {self._tr.t('btn_trackers')}", "callback_data": f"tr:{short_hash}:{flt}:{page}"},
            ]
        ]
        if is_admin:
            p_btn = {"text": f"▶️ {self._tr.t('btn_resume')}", "callback_data": f"ac:rs:{short_hash}:{flt}:{page}"} if is_paused_state(state) else {"text": f"⏸ {self._tr.t('btn_pause')}", "callback_data": f"ac:ps:{short_hash}:{flt}:{page}"}
            f_btn = {"text": f"🔄 {self._tr.t('btn_normal_mode')}", "callback_data": f"ac:nf:{short_hash}:{flt}:{page}"} if _is_forced_state(torrent) else {"text": f"⚡ {self._tr.t('btn_force')}", "callback_data": f"ac:fs:{short_hash}:{flt}:{page}"}
            rows.append([p_btn, f_btn])
            rows.append(
                [
                    {"text": f"🔍 {self._tr.t('btn_recheck')}", "callback_data": f"ac:rc:{short_hash}:{flt}:{page}"},
                    {"text": f"🎚 {self._tr.t('btn_limit')}", "callback_data": f"tl:{short_hash}:{flt}:{page}"},
                ]
            )

        live_btn = (
            {"text": f"⏹ {self._tr.t('btn_live_stop')}", "callback_data": f"lv:off:{short_hash}:{flt}:{page}"}
            if live_remaining is not None
            else {"text": f"📡 {self._tr.t('btn_live_start')}", "callback_data": f"lv:on:{short_hash}:{flt}:{page}"}
        )
        if is_admin:
            rows.append([live_btn, {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"ac:dl:{short_hash}:{flt}:{page}"}])
        else:
            rows.append([live_btn])

        rows.append(
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"ls:{flt}:{page}"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"},
            ]
        )
        return text, {"inline_keyboard": rows}

    def _show_detail(
        self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int,
        is_admin: bool, toast: Optional[str] = None, torrent: Optional[Dict[str, Any]] = None,
    ) -> None:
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

    def _start_live_track(
        self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, is_admin: bool
    ) -> None:
        self._stop_live_track(chat_id)
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return

        text, markup = self._build_detail_view(torrent, short_hash, flt, page, is_admin, live_remaining=_LIVE_DURATION_SEC)
        target_msg_id = self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=self._tr.t("live_started"))

        started_incomplete = float(torrent.get("progress", 0.0)) < 1.0
        stop_ev = threading.Event()
        token = uuid.uuid4().hex[:8]
        with self._lock:
            self._live_tracks[chat_id] = {"token": token, "msg_id": target_msg_id, "short_hash": short_hash, "stop": stop_ev}

        def _loop() -> None:
            end_time = time.monotonic() + _LIVE_DURATION_SEC
            try:
                while not stop_ev.is_set() and not self._shutdown_event.is_set():
                    if stop_ev.wait(_LIVE_INTERVAL_SEC) or self._shutdown_event.is_set():
                        return
                    with self._lock:
                        cur = self._live_tracks.get(chat_id)
                        if not cur or cur["token"] != token or self._last_msg_id.get(chat_id, 0) > target_msg_id:
                            return
                    t = self._find_by_short_hash(short_hash)
                    if t is None:
                        return
                    rem = int(round(end_time - time.monotonic()))
                    auto_done = rem <= 0 or is_paused_state(str(t.get("state", ""))) or (started_incomplete and float(t.get("progress", 0.0)) >= 1.0)
                    new_text, new_markup = self._build_detail_view(t, short_hash, flt, page, is_admin, live_remaining=None if auto_done else rem)
                    self._tg.edit_message_text(chat_id, target_msg_id, new_text, reply_markup=new_markup)
                    if auto_done:
                        return
            except (TelegramError, QBittorrentError) as exc:
                self._logger.debug("Live tracking ended for %s: %s", short_hash, exc)
            finally:
                with self._lock:
                    cur = self._live_tracks.get(chat_id)
                    if cur and cur["token"] == token:
                        self._live_tracks.pop(chat_id, None)

        threading.Thread(target=_loop, name="qbot-live", daemon=True).start()

    # =========================================================================
    # SECICI DOSYA INDIRME (3 KADEMELI ONCELIK)
    # =========================================================================

    def _show_files(
        self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int,
        fpage: int, is_admin: bool, toast: Optional[str] = None,
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return

        files = self._qbt.get_torrent_files(str(torrent["hash"]))
        t_name = escape_html(truncate(str(torrent.get("name", "Unknown")), 44))
        if not files:
            markup = {"inline_keyboard": [[{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"fl:{short_hash}:{flt}:{page}:0"}]]}
            self._update_msg(chat_id, msg_id, self._tr.t("files_empty", name=t_name), reply_markup=markup)
            self._tg.answer_callback_query(cb_id, text=toast)
            return

        total = len(files)
        total_pages = max(1, math.ceil(total / _FILES_PER_PAGE))
        fpage = max(0, min(fpage, total_pages - 1))
        start = fpage * _FILES_PER_PAGE
        chunk = files[start : start + _FILES_PER_PAGE]
        selected_cnt = sum(1 for f in files if int(f.get("priority", 1)) > 0)

        lines = [
            self._tr.t("files_header", name=t_name, selected=selected_cnt, total=total, page=fpage + 1, pages=total_pages),
            self._tr.t("files_prio_legend"),
            "",
        ]
        rows: List[List[Dict[str, str]]] = []
        for pos, f in enumerate(chunk, start=start):
            file_idx = int(f.get("index", pos))
            icon = _prio_icon(int(f.get("priority", 1)))
            raw_name = str(f.get("name", f"File {file_idx}")).split("/")[-1]
            size_lbl = format_size(f.get("size", 0))
            pct = float(f.get("progress", 0.0)) * 100.0
            lines.append(f"{icon} <b>{pos + 1}.</b> {escape_html(truncate(raw_name, 40))} ({size_lbl} • {pct:.0f}%)")
            if is_admin:
                rows.append([{"text": f"{icon} {pos + 1}. {truncate(raw_name, 26)} ({size_lbl})", "callback_data": f"ft:{short_hash}:{flt}:{page}:{fpage}:{file_idx}"}])

        if is_admin:
            rows.append(
                [
                    {"text": f"✅ {self._tr.t('btn_select_all')}", "callback_data": f"fa:1:{short_hash}:{flt}:{page}:{fpage}"},
                    {"text": f"⬜ {self._tr.t('btn_deselect_all')}", "callback_data": f"fa:0:{short_hash}:{flt}:{page}:{fpage}"},
                ]
            )
        nav_row: List[Dict[str, str]] = []
        if fpage > 0:
            nav_row.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"fl:{short_hash}:{flt}:{page}:{fpage - 1}"})
        nav_row.append({"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"})
        if fpage + 1 < total_pages:
            nav_row.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"fl:{short_hash}:{flt}:{page}:{fpage + 1}"})
        rows.append(nav_row)

        self._update_msg(chat_id, msg_id, "\n".join(lines), reply_markup={"inline_keyboard": rows})
        self._tg.answer_callback_query(cb_id, text=toast)

    def _toggle_file_priority(
        self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, fpage: int, file_idx: int
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        full_hash = str(torrent["hash"])
        current_prio = 1
        for pos, f in enumerate(self._qbt.get_torrent_files(full_hash)):
            if int(f.get("index", pos)) == file_idx:
                current_prio = int(f.get("priority", 1))
                break
        if current_prio <= 0:
            new_prio, toast = 1, self._tr.t("file_prio_on")
        elif current_prio < 6:
            new_prio, toast = 6, self._tr.t("file_prio_high")
        else:
            new_prio, toast = 0, self._tr.t("file_prio_off")

        self._qbt.set_file_priority(full_hash, [file_idx], new_prio)
        self._show_files(cb_id, chat_id, msg_id, short_hash, flt, page, fpage, is_admin=True, toast=toast)

    def _set_all_files_priority(
        self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, fpage: int, enable: bool
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        full_hash = str(torrent["hash"])
        file_ids = [int(f.get("index", pos)) for pos, f in enumerate(self._qbt.get_torrent_files(full_hash))]
        if file_ids:
            self._qbt.set_file_priority(full_hash, file_ids, 1 if enable else 0)
        self._show_files(
            cb_id, chat_id, msg_id, short_hash, flt, page, fpage,
            is_admin=True, toast=self._tr.t("files_all_on" if enable else "files_all_off"),
        )

    # =========================================================================
    # IZLEYICILER, TORRENT LIMITLERI, AKSIYONLAR VE SILME
    # =========================================================================

    def _show_trackers(
        self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, is_admin: bool
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return

        trackers = self._qbt.get_torrent_trackers(str(torrent["hash"]))
        lines = [self._tr.t("trackers_header", name=escape_html(truncate(str(torrent.get("name", "Unknown")), 44)), count=len(trackers)), ""]
        if not trackers:
            lines.append(self._tr.t("trackers_empty"))
        else:
            for trk in trackers[:15]:
                seeds, peers = int(trk.get("num_seeds", -1)), int(trk.get("num_peers", -1))
                lines.append(f"• <code>{safe_tracker_host(str(trk.get('url', '')))}</code>")
                lines.append(f"  {format_tracker_status(int(trk.get('status', 0)))} | S: <b>{seeds if seeds >= 0 else '—'}</b> • P: <b>{peers if peers >= 0 else '—'}</b>")
                err_msg = str(trk.get("msg", "")).strip()
                if err_msg:
                    lines.append(f"  <i>{escape_html(truncate(err_msg, 60))}</i>")

        rows: List[List[Dict[str, str]]] = []
        if is_admin:
            rows.append([{"text": f"📡 {self._tr.t('btn_reannounce')}", "callback_data": f"ac:ra:{short_hash}:{flt}:{page}"}])
        rows.append(
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"tr:{short_hash}:{flt}:{page}"},
            ]
        )
        self._update_msg(chat_id, msg_id, "\n".join(lines), reply_markup={"inline_keyboard": rows})
        self._tg.answer_callback_query(cb_id)

    def _show_torrent_limits(
        self, cb_id: str, chat_id: int, msg_id: int, short_hash: str, flt: str, page: int, toast: Optional[str] = None
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        unlim = self._tr.t("unlimited")
        text = self._tr.t(
            "tlimit_msg",
            name=escape_html(truncate(str(torrent.get("name", "Unknown")), 48)),
            dl_limit=format_limit(torrent.get("dl_limit", 0), unlim),
            ul_limit=format_limit(torrent.get("up_limit", 0), unlim),
        )
        rows = [
            [{"text": f"⬇️ {self._preset_label(kb)}", "callback_data": f"ts:d:{kb}:{short_hash}:{flt}:{page}"} for kb in _TORRENT_PRESETS_KB],
            [{"text": f"⬆️ {self._preset_label(kb)}", "callback_data": f"ts:u:{kb}:{short_hash}:{flt}:{page}"} for kb in _TORRENT_PRESETS_KB],
            [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}],
        ]
        self._update_msg(chat_id, msg_id, text, reply_markup={"inline_keyboard": rows})
        self._tg.answer_callback_query(cb_id, text=toast)

    def _apply_torrent_limit(
        self, cb_id: str, chat_id: int, msg_id: int, direction: str, limit_bytes: int, short_hash: str, flt: str, page: int
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        full_hash = str(torrent["hash"])
        if direction == "d":
            self._qbt.set_torrent_download_limit(full_hash, limit_bytes)
        else:
            self._qbt.set_torrent_upload_limit(full_hash, limit_bytes)
        self._show_torrent_limits(cb_id, chat_id, msg_id, short_hash, flt, page, toast=self._tr.t("tlimit_updated"))

    def _run_torrent_action(
        self, cb_id: str, chat_id: int, msg_id: int, action: str, short_hash: str, flt: str, page: int
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        full_hash = str(torrent["hash"])

        if action == "dl":
            text = self._tr.t("delete_confirm_msg", name=escape_html(str(torrent.get("name", "Unknown"))))
            markup = {
                "inline_keyboard": [
                    [{"text": f"📄 {self._tr.t('btn_del_keep')}", "callback_data": f"dc:k:{short_hash}:{flt}:{page}"}],
                    [{"text": f"🔥 {self._tr.t('btn_del_files')}", "callback_data": f"dc:f:{short_hash}:{flt}:{page}"}],
                    [{"text": f"↩️ {self._tr.t('btn_cancel')}", "callback_data": f"dt:{short_hash}:{flt}:{page}"}],
                ]
            }
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return

        toast, updated = "", None
        if action == "ps":
            self._qbt.pause_torrents(full_hash)
            toast = self._tr.t("action_paused")
            updated = self._wait_torrent_state(short_hash, lambda t: is_paused_state(str(t.get("state", ""))))
        elif action == "rs":
            self._qbt.resume_torrents(full_hash)
            toast = self._tr.t("action_resumed")
            updated = self._wait_torrent_state(short_hash, lambda t: not is_paused_state(str(t.get("state", ""))))
        elif action == "fs":
            self._qbt.force_start_torrents(full_hash, value=True)
            toast = self._tr.t("action_force_started")
            updated = self._wait_torrent_state(short_hash, _is_forced_state)
        elif action == "nf":
            self._qbt.force_start_torrents(full_hash, value=False)
            toast = self._tr.t("action_normal_mode")
            updated = self._wait_torrent_state(short_hash, lambda t: not _is_forced_state(t))
        elif action == "rc":
            self._qbt.recheck_torrents(full_hash)
            toast = self._tr.t("action_rechecked")
            time.sleep(0.3)
        elif action == "ra":
            self._qbt.reannounce_torrents(full_hash)
            toast = self._tr.t("action_reannounced")

        self._show_detail(cb_id, chat_id, msg_id, short_hash, flt, page, is_admin=True, toast=toast, torrent=updated)

    def _run_delete_confirmed(
        self, cb_id: str, chat_id: int, msg_id: int, mode: str, short_hash: str, flt: str, page: int
    ) -> None:
        torrent = self._find_by_short_hash(short_hash)
        if not torrent:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("torrent_not_found"), show_alert=True)
            return
        delete_files = mode == "f"
        self._qbt.delete_torrents(str(torrent["hash"]), delete_files=delete_files)
        with self._lock:
            self._hash_cache.pop(short_hash, None)
        time.sleep(0.3)
        text, markup = self._render_list(flt, page, is_admin=True, sort_code=self._get_sort(chat_id))
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=self._tr.t("deleted_files" if delete_files else "deleted_keep"))

    # =========================================================================
    # SISTEM / DEPOLAMA / S.M.A.R.T., RSS VE ZAMANLAYICI
    # =========================================================================

    def _render_sysinfo(self, tab: str = "sum") -> Tuple[str, Dict[str, Any]]:
        snap = collect_system_snapshot(
            disk_paths=self._disk_paths, smart_devices=self._smart_devices,
            preferred_save_path=self._default_save_path, skip_standby=False,
        )
        lines: List[str] = []

        if tab == "dsk":
            lines.append(self._tr.t("sysinfo_disks_title"))
            smart_list = snap.get("smart") or []
            if not smart_list:
                lines.extend(["", self._tr.t("sysinfo_no_disks")])
            else:
                for s in smart_list:
                    mtype = s.get("media_type") or ""
                    icon = "💿" if mtype == "HDD" else ("💽" if mtype == "SSD" else "🔌")
                    mtype_lbl = "HDD" if mtype == "HDD" else ("SSD" if mtype == "SSD" else (self._tr.t("sysinfo_media_usb") if mtype == "USB_FLASH" else ""))
                    title_parts = [p for p in (s.get("vendor", "").strip(), s.get("model", "").strip()) if p and (not s.get("model") or p.lower() not in s["model"].lower() or p == s["model"].strip())]
                    model_lbl = " ".join(title_parts) if title_parts else "Disk"
                    media_bits = [b for b in (mtype_lbl, f"{s['rpm']} RPM" if s.get("rpm") else "") if b]
                    media_str = f" ({' • '.join(media_bits)})" if media_bits else ""

                    lines.append(f"\n{icon} <code>{escape_html(s['device'])}</code> — <b>{escape_html(truncate(model_lbl, 28))}</b>{escape_html(media_str)}")
                    fw_part = f" | FW: <code>{escape_html(s['firmware'])}</code>" if s.get("firmware") else ""
                    lines.append(f"   • {self._tr.t('sysinfo_serial')}: <code>{escape_html(s['serial']) if s.get('serial') else '—'}</code>{fw_part}")

                    meta_bits: List[str] = []
                    if s.get("usb_speed"):
                        meta_bits.append(f"{self._tr.t('sysinfo_conn')}: {escape_html(s['usb_speed'])}")
                    if s.get("physical_bytes", 0) > 0:
                        meta_bits.append(f"{self._tr.t('sysinfo_cap')}: <b>{format_size(s['physical_bytes'])}</b>")
                    if meta_bits:
                        lines.append("   • " + " | ".join(meta_bits))

                    if s.get("smart_supported"):
                        health = "🟢 OK" if s.get("passed") is True else ("🔴 FAIL" if s.get("passed") is False else "⚪ —")
                        temp_c = s.get("temp_c")
                        temp_str = f"{temp_c}°C" if temp_c is not None else "—"
                        pwr = s.get("power_state")
                        pwr_str = f" | ⚡ {self._tr.t('sysinfo_power_active')}" if pwr == "active" else (f" | 💤 {self._tr.t('sysinfo_power_standby')}" if pwr == "standby" else "")
                        lines.append(f"   • {self._tr.t('sysinfo_health')}: {health} | {_temp_indicator(temp_c)} <b>{temp_str}</b>{pwr_str}")

                        usage_bits: List[str] = []
                        if s.get("power_on_hours") is not None:
                            hrs = int(s["power_on_hours"])
                            usage_bits.append(self._tr.t("sysinfo_poh", hours=f"{hrs:,}", days=hrs // 24))
                        if s.get("power_cycles") is not None:
                            usage_bits.append(self._tr.t("sysinfo_cycles", cycles=f"{int(s['power_cycles']):,}"))
                        if usage_bits:
                            lines.append("   • " + " | ".join(usage_bits))
                        if any(s.get(k) is not None for k in ("reallocated", "pending", "uncorrectable", "crc_errors")):
                            lines.append("   • " + self._tr.t("sysinfo_sectors", reall=s.get("reallocated", 0), pend=s.get("pending", 0), uncorr=s.get("uncorrectable", 0), crc=s.get("crc_errors", 0)))
                    else:
                        lines.append(f"   • {self._tr.t('sysinfo_smart_unsupported')}")
        else:
            lines.extend([self._tr.t("sysinfo_header", os_name=escape_html(snap["os_name"]), uptime=_format_duration(snap["uptime_sec"]), load=escape_html(snap["load"])), ""])
            thermals = snap.get("thermals") or []
            if thermals:
                lines.append(self._tr.t("sysinfo_soc_temp", temps=" | ".join(f"{escape_html(z['name'])}: <b>{z['temp_c']:.1f}°C</b>" for z in thermals[:3])))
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

            disks = snap.get("disks") or []
            if disks:
                lines.extend(["", self._tr.t("sysinfo_storage_title")])
                for d in disks:
                    raw_label = d.get("label") or (self._tr.t(d["label_key"]) if d.get("label_key") else d["path"])
                    label, disp_path = escape_html(str(raw_label)), escape_html(truncate(str(d.get("display_path") or d["path"]), 32))
                    if not d.get("exists"):
                        lines.append(f"• <b>{label}</b> (<code>{disp_path}</code>): —")
                        continue
                    lines.append(f"\n📁 <b>{label}</b> (<code>{disp_path}</code>)")
                    lines.append(f"   {_storage_usage_bar(float(d['used_pct']), 8)} <b>{d['used_pct']:.1f}%</b>")
                    lines.append(self._tr.t("sysinfo_dev_line", dev=escape_html(str(d.get("device") or "—")), fs=escape_html(str(d.get("fstype") or "—")), total=format_size(d["total"])))
                    lines.append(self._tr.t("sysinfo_usage_line", used=format_size(d["used"]), used_pct=f"{d['used_pct']:.1f}", free=format_size(d["free"]), free_pct=f"{d['free_pct']:.1f}"))

        rows: List[List[Dict[str, str]]] = [
            [
                {"text": f"{'• ' if tab == 'sum' else ''}📊 {self._tr.t('sysinfo_tab_summary')}", "callback_data": "sy:sum"},
                {"text": f"{'• ' if tab == 'dsk' else ''}🩺 {self._tr.t('sysinfo_tab_disks')}", "callback_data": "sy:dsk"},
            ]
        ]
        bottom_row: List[Dict[str, str]] = []
        if self._watcher is not None:
            a_state = self._tr.t("on_label" if self._watcher.enabled else "off_label")
            bottom_row.append({"text": f"{'🔔' if self._watcher.enabled else '🔕'} {self._tr.t('btn_alerts')}: {a_state}", "callback_data": f"sy:tg:{tab}"})
        bottom_row.append({"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": f"sy:{tab}"})
        rows.append(bottom_row)
        rows.append([{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])

        message = "\n".join(lines)
        return (message[:3990] + "\n…" if len(message) > 4000 else message), {"inline_keyboard": rows}

    def _handle_sysinfo_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        action = parts[1]
        toast, tab = self._tr.t("callback_refreshed"), "sum"
        if action == "tg":
            tab = parts[2] if len(parts) >= 3 and parts[2] in ("sum", "dsk") else "sum"
            if self._watcher is not None:
                new_state = not self._watcher.enabled
                self._watcher.set_enabled(new_state)
                if self._state is not None:
                    self._state.set("alerts_enabled", new_state)
                toast = self._tr.t("alerts_toggled_on" if new_state else "alerts_toggled_off")
        elif action in ("sum", "dsk"):
            tab = action
        text, markup = self._render_sysinfo(tab=tab)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    def _handle_rss_command(self, chat_id: int, arg: str) -> None:
        if not arg:
            items = self._qbt.get_rss_items(with_data=False)
            if not items:
                self._send_msg(chat_id, self._tr.t("rss_empty"))
                return
            lines = [self._tr.t("rss_header", count=len(items)), ""]
            for name, info in list(items.items())[:15]:
                if isinstance(info, dict) and "url" in info:
                    lines.append(f"• <b>{escape_html(truncate(str(name), 36))}</b>\n  <code>{escape_html(truncate(str(info['url']), 48))}</code>")
                else:
                    lines.append(f"📁 <b>{escape_html(truncate(str(name), 36))}</b>")
            self._send_msg(chat_id, "\n".join(lines))
            return

        parts = arg.split(maxsplit=1)
        sub, rest = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
        if sub == "add" and rest:
            add_parts = rest.split()
            url, feed_name = add_parts[0], (add_parts[1] if len(add_parts) > 1 else "")
            if not (url.startswith("http://") or url.startswith("https://")):
                self._send_msg(chat_id, self._tr.t("rss_usage"))
                return
            self._qbt.add_rss_feed(url=url, path=feed_name)
            self._send_msg(chat_id, self._tr.t("rss_added", name=escape_html(feed_name or url)))
        elif sub in ("del", "remove") and rest:
            self._qbt.remove_rss_item(rest)
            self._send_msg(chat_id, self._tr.t("rss_removed", name=escape_html(rest)))
        else:
            self._send_msg(chat_id, self._tr.t("rss_usage"))

    def _render_schedule_panel(self) -> Tuple[str, Dict[str, Any]]:
        if self._scheduler is None:
            return self._tr.t("sched_unavailable"), {"inline_keyboard": []}
        info = self._scheduler.get_summary()
        unlim = self._tr.t("unlimited")
        state_lbl = self._tr.t("on_label" if info["enabled"] else "off_label")
        text = self._tr.t(
            "sched_msg",
            state=state_lbl,
            current=self._tr.t("sched_profile_night" if info["current_profile"] == "night" else "sched_profile_day"),
            night_start=info["night_start"], night_end=info["night_end"],
            night_dl=format_limit(info["night_dl_bytes"], unlim), night_ul=format_limit(info["night_ul_bytes"], unlim),
            day_dl=format_limit(info["day_dl_bytes"], unlim), day_ul=format_limit(info["day_ul_bytes"], unlim),
        )
        rows = [
            [{"text": f"{'⏸' if info['enabled'] else '▶️'} {self._tr.t('btn_sched_toggle')}: {state_lbl}", "callback_data": "sc:tg"}],
            [
                {"text": f"⚡ {self._tr.t('btn_sched_apply')}", "callback_data": "sc:ap"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "sc:rf"},
            ],
            [{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}],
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
        self._send_msg(chat_id, text, reply_markup=markup)

    def _handle_schedule_callback(self, cb_id: str, chat_id: int, msg_id: int, action: str) -> None:
        if self._scheduler is None:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("sched_unavailable"), show_alert=True)
            return
        toast = self._tr.t("callback_refreshed")
        if action == "tg":
            new_state = not self._scheduler.enabled
            self._scheduler.set_enabled(new_state)
            if self._state is not None:
                self._state.set("scheduler_enabled", new_state)
            toast = self._tr.t("sched_toggled_on" if new_state else "sched_toggled_off")
        elif action == "ap":
            self._scheduler.apply_now(notify=False)
            toast = self._tr.t("sched_applied")
        text, markup = self._render_schedule_panel()
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)