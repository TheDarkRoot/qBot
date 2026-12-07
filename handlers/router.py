"""Telegram guncellemelerini yonlendiren ana sinif. Konu bazli metotlar handlers/router_parts/ altindaki mixin'lerde."""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from api.qbittorrent import QBittorrentClient, QBittorrentError
from core.auth import AuthManager, Role
from core.automation import AutomationService
from core.i18n import Translator
from core.security import AuditLog, PinGuard, is_critical_callback
from core.notifier import CompletionNotifier
from core.scheduler import SpeedScheduler
from core.state import StateStore
from monitor.health_watcher import HealthWatcher
from telegram.client import TelegramClient, TelegramError, escape_html
from handlers.router_parts.common import (
    _BASE_DIR,
    _FILTERS,
    _SORT_MODES,
)
from handlers.router_parts.computer import ComputerMixin
from handlers.router_parts.terminal import TerminalMixin
from handlers.router_parts.menus import MenuMixin
from core.computer import ComputerManager
from core.terminal import TerminalManager
from handlers.router_parts.updates import UpdateMixin
from handlers.router_parts.security_ui import SecurityUIMixin
from handlers.router_parts.monitoring import MonitoringMixin
from handlers.router_parts.exports import ExportMixin
from handlers.router_parts.settings import SettingsMixin
from handlers.router_parts.preadd import PreaddMixin
from handlers.router_parts.torrents import TorrentViewMixin
from handlers.router_parts.system import SystemMixin
from handlers.router_parts.ops_panels import OpsPanelsMixin
from handlers.router_parts.tools_panels import ToolsPanelsMixin

_MAGNET_RE = re.compile(r"magnet:\?xt=urn:[^\s]+", re.IGNORECASE)

_TORRENT_URL_RE = re.compile(r"https?://[^\s]+\.torrent(?:\?[^\s]*)?", re.IGNORECASE)

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class BotRouter(
    MenuMixin,
    ComputerMixin,
    TerminalMixin,
    UpdateMixin,
    SecurityUIMixin,
    MonitoringMixin,
    ExportMixin,
    SettingsMixin,
    PreaddMixin,
    TorrentViewMixin,
    SystemMixin,
    OpsPanelsMixin,
    ToolsPanelsMixin,
):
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
        # Ayni liste nesnesini paylas: sonradan eklenen sifreler loglarda da maskelenir.
        self._secrets = secrets if isinstance(secrets, list) else list(secrets or [])
        self._seed_target_hours = max(0.0, float(seed_target_hours or 0.0))
        self._watchdog_restart_cmd = str(watchdog_restart_cmd or "").strip()
        self._app_version = str(app_version or "2.6.0").lstrip("vV")
        self._github_repo = github_repo if _REPO_RE.match(github_repo or "") else "TheDarkRoot/qBot"
        self._latest_tag: Optional[str] = None
        self._on_language_change = on_language_change
        self._config_path = config_path
        self._notifier = notifier
        self._cfg = cfg if isinstance(cfg, dict) else {}
        self._automation = automation
        self._logger = logging.getLogger("qbot.router")

        # ---- Guvenlik (v2.8.0): PIN, denetim kaydi, sadece ozel sohbet ----
        _sec_cfg_raw = self._cfg.get("security")
        sec_cfg: Dict[str, Any] = _sec_cfg_raw if isinstance(_sec_cfg_raw, dict) else {}
        self._pin = PinGuard(
            pin_hash=str(sec_cfg.get("pin_hash") or ""),
            grace_min=float(sec_cfg.get("pin_grace_min", 5) or 5),
            max_attempts=int(sec_cfg.get("pin_max_attempts", 5) or 5),
            lock_min=float(sec_cfg.get("pin_lock_min", 15) or 15),
        )
        self._audit = AuditLog(_BASE_DIR / "logs" / "audit.log")
        _tg_cfg_raw = self._cfg.get("telegram")
        tg_cfg: Dict[str, Any] = _tg_cfg_raw if isinstance(_tg_cfg_raw, dict) else {}
        self._allow_groups = bool(tg_cfg.get("allow_groups", False))
        self._computer = ComputerManager(self._cfg.get("computer"), _BASE_DIR)
        self._terminal = TerminalManager(self._cfg.get("terminal"))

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
        self._init_ops_state()
        self._init_tools_state()
        if not vars(self._tg).get("_qbot_tracked"):  # ayni istemci iki kez sarilmasin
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
            vars(self._tg)["_qbot_tracked"] = True

    def shutdown(self) -> None:
        self._shutdown_event.set()
        self._terminal.close_all()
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

    def handle_update(self, update: Dict[str, Any]) -> None:
        if "message" in update:
            msg = update["message"] or {}
            if not self._chat_allowed(msg.get("chat")):
                self._logger.debug("Ignored message from non-private chat %s", (msg.get("chat") or {}).get("id"))
                return
            self._handle_message(msg)
        elif "callback_query" in update:
            cb = update["callback_query"] or {}
            if not self._chat_allowed((cb.get("message") or {}).get("chat")):
                if cb.get("id"):
                    self._tg.answer_callback_query(str(cb["id"]))
                return
            self._handle_callback(cb)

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
        if role is not Role.UNAUTHORIZED:
            self._remember_profile(from_user)
        if role is Role.UNAUTHORIZED:
            if self._auth.should_notify_unauthorized(user_id):
                self._logger.warning("Unauthorized message blocked from user_id=%s", user_id)
                self._audit.record(user_id, "unauthorized", "blocked")
                self._send_msg(chat_id, self._tr.t("unauthorized", user_id=user_id))
            return

        msg_id = msg.get("message_id")
        self._stop_live_track(chat_id)

        text = (msg.get("text") or "").strip()
        if text and role is Role.ADMIN:
            if self._consume_pending_input(chat_id, int(user_id), msg_id, text):
                return
            if self._terminal_take_message(msg, chat_id, int(user_id), msg_id, text):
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
                text, markup = self._render_menu(is_admin=is_admin)
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/find":
                self._run_find_command(chat_id, arg)
            elif cmd == "/search":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                if arg:
                    self._run_bg(self.run_search_bg, chat_id, None, arg)
                else:
                    text, markup = self.render_search_home()
                    self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/categories", "/cats"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_categories_panel(chat_id)
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/profiles", "/servers"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_profiles_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/backup", "/import"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_backup_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/quiet":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_quiet_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/rules":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_smart_rules_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/autotasks":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_auto_tasks_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd == "/pins":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_menu_pins_panel()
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
                text, markup = self._render_settings_home(user_id)
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/services", "/servisler"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self.send_services_bg, chat_id, None, None)
            elif cmd == "/opkg":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                self._run_bg(self.send_opkg_check_bg, chat_id, None, None)
            elif cmd == "/oom":
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_oom_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/digest", "/ozet"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self.render_digest_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/lang", "/language"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._render_lang_picker()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/outages", "/outage", "/kesinti", "/kesintiler"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._render_wan_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/traffic", "/trafik"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._render_traffic_panel()
                self._send_panel(chat_id, text, reply_markup=markup)
            elif cmd in ("/audit", "/denetim"):
                if not is_admin:
                    self._send_msg(chat_id, self._tr.t("admin_only"))
                    return
                text, markup = self._render_audit_panel()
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

    # =========================================================================
    # CALLBACK YONLENDIRME
    # =========================================================================

    def _handle_callback(self, cb: Dict[str, Any]) -> None:
        cb_id = str(cb["id"])
        raw_uid = (cb.get("from") or {}).get("id")
        if not isinstance(raw_uid, int):  # kimliksiz geri cagri: get_role(None) hata firlatirdi
            self._tg.answer_callback_query(cb_id, text="Unauthorized", show_alert=True)
            return
        user_id: int = raw_uid
        role = self._auth.get_role(user_id)
        if role is Role.UNAUTHORIZED:
            self._tg.answer_callback_query(cb_id, text="Unauthorized", show_alert=True)
            return
        self._remember_profile(cb.get("from"))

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

        # Bildirim dugmeleri: paneli bildirimi degistirmeden YENI mesajda ac.
        if kind == "nw" and len(parts) >= 2:
            new_mid = self._send_msg(chat_id, "⏳")
            if not new_mid:
                self._tg.answer_callback_query(cb_id)
                return
            inner = dict(cb)
            inner["data"] = ":".join(parts[1:])
            inner["message"] = dict(cb_msg, message_id=new_mid)
            self._handle_callback(inner)
            return

        if kind != "lv":
            self._stop_live_track(chat_id)
        with self._lock:
            self._pending_inputs.pop(chat_id, None)

        if is_admin and is_critical_callback(parts):
            if not self._pin.is_unlocked(int(user_id)):
                self._ask_pin(cb, cb_id, int(chat_id), int(msg_id), int(user_id))
                return
            self._audit.record(user_id, ":".join(parts[:3]))

        try:
            if self._ops_handle_callback(kind, cb_id, chat_id, msg_id, int(user_id), parts, is_admin):
                return
            if self._tools_handle_callback(kind, cb_id, chat_id, msg_id, int(user_id), parts, is_admin):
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
                elif parts[1] == "rb":
                    text, markup = self._render_rollback_confirm()
                    self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                    self._tg.answer_callback_query(cb_id)
                elif parts[1] == "rbok":
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("update_starting"))
                    self._run_bg(self._trigger_self_update, chat_id, msg_id, True)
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
                elif parts[1] == "rf":
                    # Yenile: guncellemeleri hemen kontrol et, sonucu ayni mesaja yaz
                    if is_admin:
                        self._dash_checking = True
                        self._tg.answer_callback_query(cb_id, text=self._tr.t("dash_checking_toast"))
                    else:
                        self._tg.answer_callback_query(cb_id)
                    text, markup = self._render_menu(is_admin=is_admin)
                    self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                    if is_admin:
                        self._run_bg(self._dashboard_force_refresh, chat_id, msg_id, is_admin)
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
                # Eski "Durum" dugmeleri: durum artik ana menude
                text, markup = self._render_menu(is_admin=is_admin)
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
                self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))
            elif kind == "pc" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_computer_callback(cb_id, chat_id, msg_id, int(user_id), parts)
            elif kind == "sh" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_terminal_callback(cb, cb_id, chat_id, msg_id, int(user_id), parts)
            elif kind == "hb" and len(parts) >= 2:
                self._handle_hub_callback(cb_id, chat_id, msg_id, parts, is_admin)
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
                text, markup = self._render_torrents_hub(True, notice=notice, chat_id=chat_id)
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
            elif kind in ("mx", "tx") and len(parts) >= 2:
                self._handle_torrent_export_callback(cb_id, chat_id, kind, parts[1])
            elif kind == "rc" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_recover_callback(cb_id, chat_id, msg_id, parts)
            elif kind == "wn" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_wan_callback(cb_id, chat_id, msg_id, parts)
            elif kind == "tf" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_traffic_callback(cb_id, chat_id, msg_id, parts)
            elif kind == "dk" and len(parts) >= 2:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._handle_disk_guard_callback(cb_id, chat_id, msg_id, int(user_id), parts)
            elif kind == "dc" and len(parts) >= 5:
                if not is_admin:
                    self._tg.answer_callback_query(cb_id, text=self._tr.t("admin_only"), show_alert=True)
                    return
                self._run_delete_confirmed(cb_id, chat_id, msg_id, parts[1], parts[2], parts[3], int(parts[4]) if parts[4].isdigit() else 0)
            else:
                self._tg.answer_callback_query(cb_id)
        except QBittorrentError as exc:
            self._tg.answer_callback_query(cb_id, text=str(exc)[:180], show_alert=True)
