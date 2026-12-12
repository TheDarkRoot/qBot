"""The main class that routes Telegram updates. Topic methods live in the mixins under handlers/router_parts/."""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core import adders
from core.auth import AuthManager, Role
from core.automation import AutomationService
from core.computer import ComputerManager
from core.formatters import set_translator
from core.i18n import Translator, is_supported_language
from core.notifier import CompletionNotifier
from core.scheduler import SpeedScheduler
from core.security import AuditLog, PinGuard, is_critical_callback
from core.state import StateStore
from core.terminal import TerminalManager
from handlers.features import (
    AutoBackupMixin,
    AutoTasksMixin,
    BackupMixin,
    CategoriesMixin,
    CategoryRulesMixin,
    DigestMixin,
    HealthMonitorMixin,
    HeartbeatMixin,
    IndexerMixin,
    MediaServerMixin,
    OomMixin,
    OpkgMixin,
    PeersMixin,
    PinsMixin,
    ProfilesMixin,
    QbtProfileMixin,
    QuietHoursMixin,
    RequestsMixin,
    RssMixin,
    SearchMixin,
    SendFilesMixin,
    ServicesMixin,
    SmartMixin,
    SmartRulesMixin,
    SpeedScheduleMixin,
    StartupNoticesMixin,
    TimezoneMixin,
    TorrentManageMixin,
    UsersMixin,
    WatchlistMixin,
)
from handlers.router_parts.command_handlers import CommandHandlersMixin
from handlers.router_parts.common import (
    _BASE_DIR,
    _SORT_MODES,
)
from handlers.router_parts.computer import ComputerMixin
from handlers.router_parts.core_callbacks import CoreCallbacksMixin
from handlers.router_parts.exports import ExportMixin
from handlers.router_parts.live_settings import LiveSettingsMixin
from handlers.router_parts.menus import MenuMixin
from handlers.router_parts.monitoring import MonitoringMixin
from handlers.router_parts.preadd import PreaddMixin
from handlers.router_parts.security_ui import SecurityUIMixin
from handlers.router_parts.settings import SettingsMixin
from handlers.router_parts.system import SystemMixin
from handlers.router_parts.terminal import TerminalMixin
from handlers.router_parts.torrents import TorrentViewMixin
from handlers.router_parts.updates import UpdateMixin
from handlers.routing import ROUTES, CallbackCtx, handler_name
from monitor.health_watcher import HealthWatcher
from telegram.client import TelegramClient, TelegramError, escape_html

_MAGNET_RE = re.compile(r"magnet:\?xt=urn:[^\s]+", re.IGNORECASE)

_TORRENT_URL_RE = re.compile(r"https?://[^\s]+\.torrent(?:\?[^\s]*)?", re.IGNORECASE)

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _report_target(args: tuple[Any, ...]) -> tuple[int, int | None] | None:
    """(chat_id, msg_id) from a background task's arguments: the first int is the chat, an int right
    after it the message (bools are flags, not ids)."""
    for i, arg in enumerate(args):
        if isinstance(arg, int) and not isinstance(arg, bool):
            nxt = args[i + 1] if i + 1 < len(args) else None
            msg_id = nxt if isinstance(nxt, int) and not isinstance(nxt, bool) else None
            return arg, msg_id
    return None


class BotRouter(
    IndexerMixin,
    RequestsMixin,
    LiveSettingsMixin,
    CommandHandlersMixin,
    CoreCallbacksMixin,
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
    TorrentManageMixin,
    RssMixin,
    ServicesMixin,
    OpkgMixin,
    SmartMixin,
    OomMixin,
    DigestMixin,
    SpeedScheduleMixin,
    HealthMonitorMixin,
    UsersMixin,
    SearchMixin,
    CategoriesMixin,
    PeersMixin,
    BackupMixin,
    QuietHoursMixin,
    SmartRulesMixin,
    AutoTasksMixin,
    ProfilesMixin,
    PinsMixin,
    HeartbeatMixin,
    AutoBackupMixin,
    CategoryRulesMixin,
    StartupNoticesMixin,
    TimezoneMixin,
    WatchlistMixin,
    MediaServerMixin,
    QbtProfileMixin,
    SendFilesMixin,
):
    """Routes Telegram messages and inline callback queries to qBittorrent & Entware actions."""

    _viewer = threading.local()   # replaced per instance in __init__; kept for routers built without it

    def __init__(
        self,
        tg: TelegramClient,
        qbt: QBittorrentClient,
        auth: AuthManager,
        translator: Translator,
        default_save_path: str = "",
        items_per_page: int = 5,
        scheduler: SpeedScheduler | None = None,
        disk_paths: list[str] | None = None,
        smart_devices: list[str] | None = None,
        watcher: HealthWatcher | None = None,
        state: StateStore | None = None,
        log_file: Path | None = None,
        secrets: list[str] | None = None,
        seed_target_hours: float = 150,
        watchdog_restart_cmd: str = "",
        app_version: str = "2.6.0",
        github_repo: str = "TheDarkRoot/qBot",
        on_language_change: Callable[[], None] | None = None,
        config_path: Path | None = None,
        notifier: CompletionNotifier | None = None,
        cfg: dict[str, Any] | None = None,
        automation: AutomationService | None = None,
        heartbeat: Any | None = None,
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
        # Share the same list object: passwords added later are masked in the logs too.
        self._secrets = secrets if isinstance(secrets, list) else list(secrets or [])
        self._seed_target_hours = max(0.0, float(seed_target_hours or 0.0))
        self._watchdog_restart_cmd = str(watchdog_restart_cmd or "").strip()
        self._app_version = str(app_version or "2.6.0").lstrip("vV")
        self._github_repo = github_repo if _REPO_RE.match(github_repo or "") else "TheDarkRoot/qBot"
        self._latest_tag: str | None = None
        self._whats_new_cache: dict[str, list[str]] = {}
        self._on_language_change = on_language_change
        self._config_path = config_path
        self._notifier = notifier
        self._cfg = cfg if isinstance(cfg, dict) else {}
        self._automation = automation
        self._heartbeat = heartbeat
        self._viewer = threading.local()   # who the current update is from (lists filter by it)
        self._init_settings()
        self._logger = logging.getLogger("qbot.router")
        # Number/unit formats and state labels use the translator (language per thread).
        set_translator(translator)
        if state is not None:
            translator.load_user_languages(state.get("user_languages"))

        # ---- Security (v2.8.0): PIN, audit log, private chats only ----
        _sec_cfg_raw = self._cfg.get("security")
        sec_cfg: dict[str, Any] = _sec_cfg_raw if isinstance(_sec_cfg_raw, dict) else {}
        self._pin = PinGuard(
            pin_hash=str(sec_cfg.get("pin_hash") or ""),
            grace_min=float(sec_cfg.get("pin_grace_min", 5) or 5),
            max_attempts=int(sec_cfg.get("pin_max_attempts", 5) or 5),
            lock_min=float(sec_cfg.get("pin_lock_min", 15) or 15),
            state=state,
        )
        self._audit = AuditLog(_BASE_DIR / "logs" / "audit.log")
        _tg_cfg_raw = self._cfg.get("telegram")
        tg_cfg: dict[str, Any] = _tg_cfg_raw if isinstance(_tg_cfg_raw, dict) else {}
        self._allow_groups = bool(tg_cfg.get("allow_groups", False))
        self._computer = ComputerManager(self._cfg.get("computer"), _BASE_DIR)
        self._terminal = TerminalManager(self._cfg.get("terminal"))

        self._lock = threading.RLock()
        self._shutdown_event = threading.Event()
        self._pending_adds: dict[str, dict[str, Any]] = {}
        self._pending_inputs: dict[int, dict[str, Any]] = {}
        self._orphan_scans: dict[str, dict[str, Any]] = {}
        self._find_cache: dict[str, dict[str, Any]] = {}
        self._batch_cats: dict[int, list[str]] = {}
        self._sort_prefs: dict[int, str] = {}
        self._last_msg_id: dict[int, int] = {}
        raw_panels = self._state.get("active_panel_ids", {}) if self._state is not None else {}
        self._active_panels: dict[str, int] = (
            {str(k): int(v) for k, v in raw_panels.items() if str(k) and isinstance(v, int)}
            if isinstance(raw_panels, dict)
            else {}
        )
        self._hash_cache: dict[str, str] = {}
        self._live_tracks: dict[int, dict[str, Any]] = {}
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="qbot-worker")
        self._init_feature_state()
        add_hook = getattr(self._tg, "add_sent_hook", None)
        if callable(add_hook):  # remember the newest bot message per chat (panel clean-up)
            add_hook(self._track_msg)

    def shutdown(self, timeout: float = 0.0) -> None:
        """Stop live views and terminals; queued background jobs are dropped, running ones get `timeout`."""
        self._shutdown_event.set()
        self._terminal.close_all()
        with self._lock:
            for entry in list(self._live_tracks.values()):
                entry["stop"].set()
            self._live_tracks.clear()
        self._executor.shutdown(wait=False, cancel_futures=True)
        if timeout > 0:
            for worker in list(getattr(self._executor, "_threads", ())):
                worker.join(timeout=timeout)

    def _lang_bound(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Make fn runnable on another thread in the caller's (the current user's) language."""
        lang = self._tr.language
        viewer = self._viewer_uid()

        def _run(*args: Any, **kwargs: Any) -> Any:
            prev = getattr(self._viewer, "uid", 0)
            self._viewer.uid = viewer
            try:
                with self._tr.using(lang):
                    return fn(*args, **kwargs)
            finally:
                self._viewer.uid = prev

        _run.__name__ = getattr(fn, "__name__", "task")
        return _run

    def _run_bg(self, fn: Callable[..., Any], *args: Any, quiet: bool = False) -> None:
        """Run fn(*args) on the worker pool. If it fails, the user is told (unless quiet): the message
        it was working on (the first int argument is the chat, a following int the message) is replaced
        by an error, so a "please wait…" message never stays forever."""
        bound = self._lang_bound(fn)
        target = None if quiet else _report_target(args)

        def _wrapped() -> None:
            try:
                bound(*args)
            except (TelegramError, QBittorrentError) as exc:
                self._logger.error("Background task %s failed: %s", fn.__name__, exc)
                self._report_bg_failure(target, exc)
            except Exception as exc:
                self._logger.exception("Unexpected error in %s: %s", fn.__name__, exc)
                self._report_bg_failure(target, exc)
                self._report_bg_failure(target, exc)

        self._executor.submit(self._lang_bound(_wrapped))

    def _report_bg_failure(self, target: tuple[int, int | None] | None, exc: Exception) -> None:
        if target is None:
            return
        chat_id, msg_id = target
        text = self._tr.t("bg_failed", error=escape_html(str(exc)[:200] or type(exc).__name__))
        markup = {"inline_keyboard": [[self._btn_home()]]}
        try:
            if msg_id is not None:
                self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            else:
                self._send_msg(chat_id, text, reply_markup=markup)
        except TelegramError as send_exc:
            self._logger.warning("Could not report the failed task to %s: %s", chat_id, send_exc)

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
        self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None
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

    def _set_active_panel(self, chat_id: int, new_msg_id: int) -> int | None:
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
        self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None
    ) -> int:
        new_id = self._send_msg(chat_id, text, reply_markup=reply_markup)
        if new_id:
            old_id = self._set_active_panel(chat_id, new_id)
            if old_id:
                self._delete_or_clear(chat_id, old_id)
        return new_id

    def _update_msg(
        self, chat_id: int, msg_id: int, text: str, reply_markup: dict[str, Any] | None = None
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

    def _find_by_short_hash(self, short_hash: str) -> dict[str, Any] | None:
        with self._lock:
            cached_full = self._hash_cache.get(short_hash)
        if cached_full:
            found = self._qbt.get_torrent(cached_full)
            if found is not None:
                return found if self._may_see(cached_full) else None
            with self._lock:
                self._hash_cache.pop(short_hash, None)
        for t in self._qbt.get_torrents():
            h = str(t.get("hash", ""))
            if h.startswith(short_hash):
                self._remember_hash(h)
                return t if self._may_see(h) else None
        return None

    def _language_for(self, from_user: Any) -> str:
        """The person's chosen language; a user (not an admin) who has not chosen gets their Telegram language."""
        if not isinstance(from_user, dict) or not isinstance(from_user.get("id"), int):
            return self._tr.default_language
        uid = int(from_user["id"])
        fallback = ""
        if self._auth.get_role(uid) is not Role.ADMIN:
            fallback = str(from_user.get("language_code") or "").split("-")[0].lower()
        return self._tr.user_language(uid, fallback)

    def handle_update(self, update: dict[str, Any]) -> None:
        src = update.get("message") or update.get("callback_query") or {}
        from_user = src.get("from") if isinstance(src, dict) else None
        self._adopt_telegram_language(from_user)
        self._viewer.uid = int(from_user["id"]) if isinstance(from_user, dict) and isinstance(from_user.get("id"), int) else 0
        try:
            with self._tr.using(self._language_for(from_user)):
                self._handle_update(update)
        finally:
            self._viewer.uid = 0

    def _adopt_telegram_language(self, from_user: Any) -> None:
        """First contact of an operator or user: keep their Telegram app language as their choice, so
        finish notices and other messages sent later use it too. /lang changes it at any time.
        Admins are left alone: their language is the bot's language chosen at set-up."""
        if not isinstance(from_user, dict) or not isinstance(from_user.get("id"), int):
            return
        uid = int(from_user["id"])
        if self._auth.get_role(uid) not in (Role.USER, Role.OPERATOR) or self._tr.has_user_language(uid):
            return
        code = str(from_user.get("language_code") or "").split("-")[0].lower()
        if not is_supported_language(code):
            return
        self._tr.set_user_language(uid, code)
        if self._state is not None:
            self._state.set("user_languages", self._tr.export_user_languages())
        if self._on_language_change is not None:
            self._run_bg(self._on_language_change, quiet=True)

    # ---- who is looking: "My torrents" and users who see only their own torrents ----

    def _viewer_uid(self) -> int:
        return int(getattr(self._viewer, "uid", 0) or 0)

    def _own_only(self) -> bool:
        """A read-only user who may see only the torrents they added (Settings → Users)."""
        uid = self._viewer_uid()
        return (bool(uid) and self._auth.get_role(uid) is Role.USER
                and bool(self._cfg_section("telegram").get("users_see_own_only", False)))

    def _visible(self, torrents: list[dict[str, Any]], mine: bool = False) -> list[dict[str, Any]]:
        if not (mine or self._own_only()):
            return torrents
        owned = adders.owned_by(self._state, self._viewer_uid())
        return [t for t in torrents if str(t.get("hash", "")).lower() in owned]

    def _may_see(self, info_hash: str) -> bool:
        return not self._own_only() or adders.owner(self._state, info_hash) == self._viewer_uid()

    def _handle_update(self, update: dict[str, Any]) -> None:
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
    # MESSAGE HANDLING
    # =========================================================================

    def _handle_message(self, msg: dict[str, Any]) -> None:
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
        if text and role.can_control and self._consume_pending_input(chat_id, int(user_id), msg_id, text):
            return
        if text and role is Role.ADMIN and self._terminal_take_message(msg, chat_id, int(user_id), msg_id, text):
            return

        self._track_msg(chat_id, msg_id)

        document = msg.get("document")
        if isinstance(document, dict):
            name = str(document.get("file_name") or "")
            if name.lower().endswith(".torrent") and not self._gate_add(chat_id, int(user_id), role, name, document=document):
                return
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
            if not self._gate_add(chat_id, int(user_id), role, self._extract_magnet_name(links[0]), links=links):
                return
            self._open_preadd_for_links(chat_id, int(user_id), links)

    def _may_add(self, role: Role) -> bool:
        """Admins and operators always; read-only users unless Settings → Users turned it off."""
        if role.can_control:
            return True
        return role is Role.USER and bool(self._cfg_section("telegram").get("users_can_add", True))

    def _gate_add(self, chat_id: int, user_id: int, role: Role, label: str,
                  links: list[str] | None = None, document: dict[str, Any] | None = None) -> bool:
        """May this person add a torrent now? If not, say why, or pass a request on to the admins."""
        tg_cfg = self._cfg_section("telegram")
        if not self._may_add(role):
            if role is Role.USER and bool(tg_cfg.get("user_requests", True)):
                self.submit_add_request(chat_id, user_id, label, links=links, document=document)
            else:
                self._send_msg(chat_id, self._tr.t("users_cannot_add"))
            return False
        limit = int(tg_cfg.get("user_daily_limit", 0) or 0)
        if limit > 0 and role is not Role.ADMIN and adders.added_today(self._state, user_id) >= limit:
            self._send_msg(chat_id, self._tr.t("quota_reached", limit=limit))
            return False
        return True

    # =========================================================================
    # CALLBACK ROUTING
    # =========================================================================

    def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = str(cb["id"])
        raw_uid = (cb.get("from") or {}).get("id")
        if not isinstance(raw_uid, int):  # callback without a sender id: get_role(None) used to raise
            self._ack(cb_id, self._tr.t("unauthorized_toast"), alert=True)
            return
        user_id: int = raw_uid
        role = self._auth.get_role(user_id)
        if role is Role.UNAUTHORIZED:
            self._ack(cb_id, self._tr.t("unauthorized_toast"), alert=True)
            return
        self._remember_profile(cb.get("from"))

        data = str(cb.get("data") or "")
        cb_msg = cb.get("message") or {}
        chat_id = (cb_msg.get("chat") or {}).get("id")
        msg_id = cb_msg.get("message_id")
        if not chat_id or not msg_id:
            self._ack(cb_id)
            return

        parts = data.split(":")
        kind = parts[0] if parts else ""

        # Notification buttons: open the panel in a NEW message without touching the notification.
        if kind == "nw" and len(parts) >= 2:
            new_mid = self._send_msg(chat_id, "⏳")
            if not new_mid:
                self._ack(cb_id)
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

        if role.can_control and is_critical_callback(parts):
            if not self._pin.is_unlocked(int(user_id)):
                self._ask_pin(cb, cb_id, int(chat_id), int(msg_id), int(user_id))
                return
            self._audit.record(user_id, ":".join(parts[:3]))

        try:
            route = ROUTES.get(kind)
            if route is None or len(parts) < route.min_parts:
                self._ack(cb_id)
                return
            if not route.allows(role):
                self._deny(cb_id)
                return
            ctx = CallbackCtx(cb=cb, cb_id=cb_id, chat_id=int(chat_id), msg_id=int(msg_id), user_id=int(user_id), parts=parts, role=role)
            getattr(self, handler_name(kind))(ctx)
        except QBittorrentError as exc:
            self._ack(cb_id, str(exc)[:180], alert=True)
