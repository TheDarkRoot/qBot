from __future__ import annotations

import contextlib
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from api.qbittorrent import (
    QBittorrentAuthError,
    QBittorrentBannedError,
    QBittorrentClient,
    QBittorrentError,
)
from core import clock, crash, deps, notices, push
from core.auth import AuthManager
from core.automation import AutomationService
from core.config import CONFIG_RESTORED_WARNING, ConfigError, load_config, update_config_values
from core.dispatcher import ChatDispatcher, update_chat_key
from core.first_run import FirstRun
from core.formatters import set_translator
from core.heartbeat import Heartbeat
from core.i18n import SUPPORTED_LANGUAGES, Translator, is_supported_language
from core.logger import RedactingFormatter, setup_logger
from core.notifier import CompletionNotifier
from core.notify_buttons import set_web_people
from core.pausing import HOLD
from core.scheduler import SpeedScheduler
from core.security import configure_command_policy, safe_command_argv
from core.state import StateStore
from core.webui_store import FILE_NAME as WEBUI_FILE
from core.webui_store import WebUiStore
from handlers import commands as C
from handlers.router import BotRouter
from monitor import memory
from monitor.health_watcher import HealthWatcher
from telegram.client import (
    TelegramAPIError,
    TelegramClient,
    TelegramError,
    TelegramNetworkError,
)

BASE_DIR = Path(__file__).resolve().parent
APP_VERSION = "2.49.0"
GITHUB_REPO = "TheDarkRoot/qBot"


def register_command_menus(
    tg: TelegramClient,
    tr: Translator,
    admin_ids: list[int],
    state: StateStore | None,
    force: bool = False,
    operator_ids: list[int] | None = None,
) -> None:
    """Write Telegram's "/" menu for every language, every admin and every user with a chosen language.

    Nothing is sent to Telegram when the plan has not changed (same signature).
    """
    if not tg.set_up:
        tr.release_unused()
        return
    user_langs = {int(k): v for k, v in tr.export_user_languages().items()}
    plan = C.plan_menu_registration(tr, [code for code, _, _ in SUPPORTED_LANGUAGES], admin_ids, user_langs, operator_ids or [])
    sig = C.plan_signature(plan)
    if not force and state is not None and state.get("command_menu_sig") == sig:
        tr.release_unused()
        return
    done = C.apply_menu_plan(tg, plan)
    if state is not None and done == len(plan):
        state.set("command_menu_sig", sig)
    tr.release_unused()   # building the menus loaded every language; keep only the ones in use


# How long start-up waits for an unreachable qBittorrent before the bot goes online without it.
QBT_START_WAIT_SEC = 90.0


def _connect_qbt_with_retry(
    qbt: QBittorrentClient,
    stop_event: threading.Event,
    logger: logging.Logger,
    max_wait: float = QBT_START_WAIT_SEC,
) -> tuple[str, str, str]:
    """Log in to qBittorrent: (version, problem, error).

    problem is "" when connected, "wrong_password", "banned" or "down" when the bot has to start without
    qBittorrent (the admins are told and can fix it from Telegram), or "stopped" when a stop was requested.
    """
    delay = 5
    deadline = time.monotonic() + max_wait
    while not stop_event.is_set():
        try:
            qbt.login()
            return qbt.get_app_version(), "", ""
        except QBittorrentBannedError as exc:
            logger.error("qBittorrent refused the login (IP banned): %s", exc)
            return "", "banned", str(exc)
        except QBittorrentAuthError as exc:
            logger.error("qBittorrent authentication failed: %s", exc)
            return "", "wrong_password", str(exc)
        except QBittorrentError as exc:
            if time.monotonic() >= deadline:
                logger.error("qBittorrent is still not reachable (%s); starting without it.", exc)
                return "", "down", str(exc)
            logger.warning("qBittorrent not ready yet (%s); retrying in %ss...", exc, delay)
            stop_event.wait(delay)
            delay = min(30, delay + 5)
    return "", "stopped", ""


# How long the start waits for Telegram. After that everything else runs without it (torrents, automations,
# the WebUI, ntfy / Gotify) and the poll loop goes on trying.
TELEGRAM_WAIT_SEC = 60.0
TELEGRAM_WAIT_WEBUI_SEC = 15.0   # with a WebUI account somebody can already use the bot


def _connect_tg_with_retry(
    tg: TelegramClient,
    stop_event: threading.Event,
    logger: logging.Logger,
    keep_going: bool = False,
) -> dict[str, Any] | None:
    """The bot's own profile; {} when Telegram stays out of reach; None when there is no use in starting.
    A refused token stops the bot, unless there is a WebUI (`keep_going`) where it can be put right."""
    if not tg.set_up:
        logger.info("No Telegram bot is set up; the WebUI is the only way in.")
        return {}
    delay, deadline = 5, time.monotonic() + (TELEGRAM_WAIT_WEBUI_SEC if keep_going else TELEGRAM_WAIT_SEC)
    while not stop_event.is_set():
        if time.monotonic() > deadline:
            logger.error("Telegram cannot be reached; starting without it.")
            return {}
        try:
            return tg.get_me()
        except TelegramAPIError as exc:
            if exc.error_code in (401, 404):
                logger.error("Telegram token rejected (%s): %s", exc.error_code, exc)
                return {} if keep_going else None
            wait_s = exc.retry_after or delay
            logger.warning("Telegram API error on startup (%s); retrying in %ss...", exc, wait_s)
            stop_event.wait(wait_s)
            delay = min(30, delay + 5)
        except TelegramError as exc:
            logger.warning("Telegram not reachable yet (%s); retrying in %ss...", exc, delay)
            stop_event.wait(delay)
            delay = min(30, delay + 5)
    return None


class Liveness:
    """When the Telegram poll loop last completed a round (the heartbeat only pings while it is fresh)."""

    def __init__(self) -> None:
        self._at = time.monotonic()

    def beat(self) -> None:
        self._at = time.monotonic()

    def fresh(self, max_age: float) -> bool:
        return time.monotonic() - self._at <= max_age

    def age(self) -> float:
        return time.monotonic() - self._at


@dataclass
class Services:
    """Everything main() builds, so start-up, polling and shutdown can be separate functions."""

    cfg: dict[str, Any]
    config_path: Path
    logger: logging.Logger
    stop_event: threading.Event
    state: StateStore
    tr: Translator
    qbt: QBittorrentClient
    qbt_ver: str
    tg: TelegramClient
    scheduler: SpeedScheduler
    watcher: HealthWatcher
    automation: AutomationService
    notifier: CompletionNotifier
    router: BotRouter
    heartbeat: Heartbeat | None = None
    webserver: Any = None   # WebFileServer | None (optional web File Manager, v2.35)
    liveness: Liveness = field(default_factory=Liveness)
    qbt_problem: str = ""   # "" | "wrong_password" | "banned" | "down" — started without qBittorrent
    qbt_error: str = ""
    previous_exit: dict[str, Any] | None = None   # how the last run ended when it was not clean (core/crash.py)
    missing_packages: list[str] = field(default_factory=list)   # Entware packages whose modules are missing
    restored_files: list[str] = field(default_factory=list)   # damaged files restored from their .bak
    redact: Any = None                            # masks secrets in text sent to Telegram

    @property
    def admin_ids(self) -> list[int]:
        return list(self.cfg["telegram"]["admin_ids"])



def collect_secrets(cfg: dict[str, Any]) -> list[str]:
    """Values that must never appear in logs (bot token and every qBittorrent password)."""
    secrets = [cfg["telegram"]["bot_token"], cfg["qbittorrent"]["password"]]
    for token in (str((cfg.get("media_server") or {}).get("token") or ""),
                  str((cfg.get("search") or {}).get("indexer_key") or ""),
                  str((cfg.get("push") or {}).get("url") or ""),
                  str((cfg.get("push") or {}).get("token") or "")):
        if token:
            secrets.append(token)
    for prof in (cfg.get("servers") or {}).get("profiles") or []:
        if isinstance(prof, dict) and prof.get("password"):
            secrets.append(str(prof["password"]))
    return secrets


# Called when a stop is requested, after the stop event is set: they end blocking waits at once (the
# Telegram long poll). Each must be safe to run inside a signal handler (no locks).
_STOP_HOOKS: list[Any] = []


def add_stop_hook(hook: Any) -> None:
    if hook not in _STOP_HOOKS:
        _STOP_HOOKS.append(hook)


def request_stop(stop_event: threading.Event) -> None:
    stop_event.set()
    for hook in list(_STOP_HOOKS):
        with contextlib.suppress(Exception):   # a stop must never fail half-way (no logging: signal context)
            hook()


def _install_signal_handlers(stop_event: threading.Event, logger: logging.Logger) -> None:
    def _handle_stop(signum: int, _frame: Any) -> None:
        logger.info("Shutdown signal received (%s); stopping qbot...", signum)
        request_stop(stop_event)

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)


def build_translator(cfg: dict[str, Any], state: StateStore) -> Translator:
    """Default language (state.json wins over config.json) plus every user's personal language."""
    saved_lang = str(state.get("language") or "").strip().lower()
    active_lang = saved_lang if is_supported_language(saved_lang) else cfg["bot"]["language"]
    tr = Translator(BASE_DIR / "locales", active_lang)
    tr.load_user_languages(state.get("user_languages"))
    set_translator(tr)
    return tr


# Versions before 2.30 also kept these "enabled" flags in state.json, and that copy won at start-up.
LEGACY_STATE_FLAGS = {"scheduler": "scheduler_enabled", "monitor": "alerts_enabled"}
# Left in state.json by features that no longer exist: the second torrent client (v2.44), compact mode (v2.45).
REMOVED_STATE_KEYS = ("secondary_down", "compact_mode")


def migrate_legacy_state_flags(cfg: dict[str, Any], config_path: Path, state: StateStore, logger: logging.Logger) -> None:
    """Move the old state.json copies of the scheduler / alert switches into config.json, once.

    config.json is then the only place for them, so editing it by hand works again.
    """
    updates: dict[tuple[str, str], Any] = {}
    for section, key in LEGACY_STATE_FLAGS.items():
        value = state.get(key)
        if not isinstance(value, bool):
            continue
        if bool(cfg.get(section, {}).get("enabled", False)) != value:
            cfg.setdefault(section, {})["enabled"] = value
            updates[(section, "enabled")] = value
    if updates:
        try:
            update_config_values(config_path, updates)
        except ConfigError as exc:
            logger.warning("Could not move the old switches to config.json: %s", exc)
            return
    for key in (*LEGACY_STATE_FLAGS.values(), *REMOVED_STATE_KEYS):
        state.delete(key)


def watchdog_restart_command(cfg: dict[str, Any], logger: logging.Logger) -> str:
    """Apply the command policy and warn (once, at start-up) about a restart command it rejects."""
    wd_cfg = cfg.get("watchdog", {})
    cmd = str(wd_cfg.get("restart_command") or "").strip()
    configure_command_policy(bool(wd_cfg.get("allow_custom_command", False)))
    if cmd:
        try:
            safe_command_argv(cmd)
        except ValueError as exc:
            logger.warning("Watchdog restart_command is not allowed and will not run (%s): %s", exc, cmd)
    return cmd


def first_setup(config_path: Path, state: StateStore) -> bool:
    """Whether the setup in the browser (handlers/webui/first.py) waits for somebody or is not finished."""
    begun = state.get("first_run")
    return FirstRun(config_path).open or bool(isinstance(begun, dict) and begun.get("on"))


def build_services(
    cfg: dict[str, Any],
    config_path: Path,
    logger: logging.Logger,
    stop_event: threading.Event,
    secrets: list[str],
    log_file: Path,
) -> Services | None:
    """Connect to qBittorrent and Telegram, then build and start every background service.

    Returns None when a connection cannot be made (bad credentials) or a stop was requested.
    """
    state = StateStore(config_path.parent / "state.json")
    migrate_legacy_state_flags(cfg, config_path, state, logger)
    tr = build_translator(cfg, state)
    admin_ids = list(cfg["telegram"]["admin_ids"])
    qbt_cfg = cfg["qbittorrent"]
    bot_cfg = cfg["bot"]

    qbt = QBittorrentClient(base_url=qbt_cfg["url"], username=qbt_cfg["username"], password=qbt_cfg["password"],
                            verify_ssl=qbt_cfg["verify_ssl"], timeout=qbt_cfg["timeout"])
    setting_up = first_setup(config_path, state)   # there may be no qBittorrent yet, and somebody waits for the page
    qbt_ver, qbt_problem, qbt_error = _connect_qbt_with_retry(qbt, stop_event, logger, 0.0 if setting_up else QBT_START_WAIT_SEC)
    if qbt_problem == "stopped":
        return None
    if not qbt_problem:
        logger.info("Connected to qBittorrent %s (v5 mode: %s)", qbt_ver, qbt.is_v5)

    tg = TelegramClient(bot_token=cfg["telegram"]["bot_token"], user_agent=f"qBot/{APP_VERSION}")
    add_stop_hook(tg.stop_polling)   # a stop request ends the long poll at once
    accounts = WebUiStore(config_path.with_name(WEBUI_FILE))
    first = FirstRun(config_path)
    me = _connect_tg_with_retry(tg, stop_event, logger, accounts.active or first.open)
    if me is None or stop_event.is_set():
        return None
    if me:
        logger.info("Connected to Telegram as @%s (id=%s)", me.get("username", "qbot"), me.get("id"))
    notices.LOG.attach(state)
    HOLD.attach(state)
    if cfg.get("memory", {}).get("swappiness"):   # chosen on the Memory page; the device forgets it when it restarts
        memory.set_swappiness(int(cfg["memory"]["swappiness"]))

    scheduler = SpeedScheduler(
        qbt=qbt, tg=tg, translator=tr, notify_chat_ids=admin_ids, stop_event=stop_event,
        cfg=dict(cfg.get("scheduler", {})),
    )
    mon_cfg = dict(cfg.get("monitor", {}))
    watcher = HealthWatcher(
        tg=tg, translator=tr, notify_chat_ids=admin_ids, stop_event=stop_event, cfg=mon_cfg,
        preferred_save_path=qbt_cfg.get("default_save_path", ""),
    )
    wd_restart_cmd = watchdog_restart_command(cfg, logger)
    automation = AutomationService(
        qbt=qbt,
        tg=tg,
        translator=tr,
        notify_chat_ids=admin_ids,
        stop_event=stop_event,
        state=state,
        oom_cfg=cfg.get("oom_guardian", {}),
        digest_cfg=cfg.get("digest", {}),
        quiet_cfg=cfg.get("quiet_hours", {}),
        auto_tasks_cfg=cfg.get("auto_tasks", {}),
        disk_guard_cfg=cfg.get("disk_guard", {}),
        traffic_cfg=cfg.get("traffic", {}),
        wan_monitor_cfg=cfg.get("wan_monitor", {}),
        watchdog_restart_cmd=wd_restart_cmd,
        disk_paths=mon_cfg.get("disk_paths", []),
        smart_devices=mon_cfg.get("smart_devices", ["auto"]),
        default_save_path=qbt_cfg.get("default_save_path", ""),
        app_version=APP_VERSION,
        github_repo=GITHUB_REPO,
        auto_backup_cfg=cfg.get("auto_backup", {}),
        disk_forecast_cfg=cfg.get("disk_forecast", {}),
        config_path=config_path,
        watchlist_cfg=cfg.get("watchlist", {}),
        search_cfg=cfg.get("search", {}),
    )

    seed_target_hours = float(bot_cfg.get("seed_target_hours", 150))
    notifier = CompletionNotifier(
        qbt=qbt,
        tg=tg,
        translator=tr,
        notify_chat_ids=admin_ids,
        stop_event=stop_event,
        interval_sec=bot_cfg.get("notify_interval", 30),
        notify_on_complete=bool(bot_cfg.get("notify_on_complete", True)),
        notify_on_seed_target=bool(bot_cfg.get("notify_on_seed_target", True)) and seed_target_hours > 0,
        seed_target_hours=seed_target_hours,
        auto_pause_on_seed_target=bool(bot_cfg.get("auto_pause_on_seed_target", False)),
        state=state,
        watchdog_cfg=dict(cfg.get("watchdog", {})),
        smart_rules_cfg=cfg.get("smart_rules", {}),
        quiet_check=automation.is_quiet_now,
        on_seed_target_reached=lambda _item: automation.record_seed_target_hit(),
        auto_recover_cfg=cfg.get("auto_recover", {}),
        category_rules_cfg=cfg.get("category_rules", {}),
        notify_adders=bool(cfg["telegram"].get("notify_adders", True)),
        media_server_cfg=cfg.get("media_server", {}),
    )

    liveness = Liveness()
    poll_window = 2 * int(cfg["telegram"]["poll_timeout"]) + 90

    def _healthy() -> bool:
        if not liveness.fresh(poll_window):
            return False
        qbt.get_app_version()  # raises when qBittorrent does not answer
        return True

    heartbeat = Heartbeat(cfg.get("heartbeat", {}), stop_event, _healthy, user_agent=f"qBot/{APP_VERSION}")
    push.CHANNEL.configure(cfg.get("push") or {})

    auth = AuthManager(admin_ids=admin_ids, user_ids=cfg["telegram"]["user_ids"], operator_ids=cfg["telegram"].get("operator_ids", []))
    router = BotRouter(
        tg=tg,
        qbt=qbt,
        auth=auth,
        translator=tr,
        default_save_path=qbt_cfg.get("default_save_path", ""),
        items_per_page=bot_cfg.get("items_per_page", 5),
        scheduler=scheduler,
        disk_paths=mon_cfg.get("disk_paths", []),
        smart_devices=mon_cfg.get("smart_devices", ["auto"]),
        watcher=watcher,
        state=state,
        log_file=log_file,
        secrets=secrets,
        seed_target_hours=seed_target_hours,
        watchdog_restart_cmd=wd_restart_cmd,
        app_version=APP_VERSION,
        github_repo=GITHUB_REPO,
        on_language_change=lambda: register_command_menus(tg, tr, admin_ids, state, operator_ids=auth.list_operators()),
        config_path=config_path,
        notifier=notifier,
        cfg=cfg,
        automation=automation,
        heartbeat=heartbeat,
    )

    scheduler.start()
    watcher.start()
    automation.set_update_channel(str(cfg["bot"].get("update_channel") or "stable"))
    automation.start()
    router.start_flows(stop_event)
    notifier.start()
    heartbeat.start()
    threading.Thread(target=router.run_power_schedules, args=(stop_event,), name="qbot-power", daemon=True).start()
    router._tg_health = (bool(me), str(me.get("username") or ""))
    webserver = _start_webserver(cfg, router, logger, accounts, first)
    return Services(cfg, config_path, logger, stop_event, state, tr, qbt, qbt_ver, tg,
                    scheduler, watcher, automation, notifier, router, heartbeat, webserver, liveness,
                    qbt_problem=qbt_problem, qbt_error=qbt_error)


def _start_webserver(cfg: dict[str, Any], router: BotRouter, logger: logging.Logger, store: Any = None, first: Any = None) -> Any:
    """The web server's controller, started now when the settings or an account of the WebUI ask for it."""
    from core.webserver import WebController

    def save_secret(secret: str) -> None:
        try:
            router._settings.save({("web", "link_secret"): secret})
        except ConfigError as exc:
            logger.warning("Could not persist web.link_secret: %s", exc)

    controller = WebController(lambda: router._settings.section("web"), router._filemanager, logger, save_secret)
    controller.links = bool((cfg.get("filemanager") or {}).get("enabled", True))
    router._web_control = controller
    from handlers.miniapp import MiniApp, sync_menu_button
    controller.mini = MiniApp(router, str(cfg["telegram"]["bot_token"]))
    controller.mini._divoom_apply()
    if store is not None:
        from handlers.webui import WebUi
        controller.ui = WebUi(router, store, first)
    set_web_people(router._auth.list_admins)
    controller.apply()
    web = router._settings.section("web")
    threading.Thread(target=sync_menu_button, name="qbot-app-menu", daemon=True,
                     args=(router, controller.running and bool(web.get("enabled")) and bool(web.get("mini_app")), str(web.get("public_url") or ""))).start()
    return controller


def _write_ready(svc: Services) -> None:
    """The "bot is ready" marker for the safe updater (deploy/qbot_update.sh)."""
    try:
        (BASE_DIR / ".qbot_ready").write_text(APP_VERSION + "\n", encoding="utf-8")
    except OSError as exc:
        svc.logger.warning("Could not write ready marker: %s", exc)


def announce_startup(svc: Services) -> None:
    """Command menus, the pending update report, the ready marker and the first admin messages."""
    if not svc.router._tg_health[0]:   # every message would wait for Telegram in vain: the updater must not
        _write_ready(svc)
    try:
        register_command_menus(svc.tg, svc.tr, svc.admin_ids, svc.state, operator_ids=svc.router._auth.list_operators())
    except TelegramError as exc:
        svc.logger.warning("Failed to register Telegram command menus: %s", exc)

    svc.router.send_pending_update_report(qbt_ver=svc.qbt_ver)

    _write_ready(svc)

    if svc.state.get_bool("restart_notice", False):
        svc.state.set("restart_notice", False, durable=True)
        svc.router.notify_restarted(svc.admin_ids, APP_VERSION)

    if not svc.state.get_bool("language_selected", False):
        svc.router.send_initial_language_prompt(svc.admin_ids)
    else:
        svc.router.send_setup_report(svc.admin_ids)

    if svc.missing_packages:
        svc.router.notify_missing_packages(svc.admin_ids, svc.missing_packages)
    if svc.state.restored_from_backup:
        svc.restored_files.append("state.json")
    clock_unset = not clock.plausible()
    if clock_unset:
        svc.logger.warning("The system clock is not set yet (%s); timed tasks wait for it.", time.strftime("%Y-%m-%d %H:%M"))
    # One message for how the last run ended, restored files and an unset clock (v2.32.0).
    if svc.previous_exit or svc.restored_files or clock_unset:
        svc.router.notify_startup(svc.admin_ids or [0], previous_exit=svc.previous_exit, redact=svc.redact,
                                  restored_files=svc.restored_files, clock_unset=clock_unset)

    if svc.qbt_problem:
        svc.notifier.hold_watchdog()   # the start-up notice already says it; no second "qBittorrent down"
        if not first_setup(svc.config_path, svc.state):   # there, a missing qBittorrent is no news
            svc.router.notify_qbt_problem(svc.admin_ids or [0], svc.qbt_problem, svc.qbt_error)
        threading.Thread(target=svc.router.watch_qbt_connection, args=(svc.stop_event, svc.admin_ids or [0]),
                         name="qbot-qbt-watch", daemon=True).start()

    svc.logger.info(
        svc.tr.t(
            "bot_started",
            version=APP_VERSION,
            lang=svc.tr.language,
            admins=len(svc.admin_ids),
            operators=len(svc.cfg["telegram"].get("operator_ids") or []),
            users=len(svc.cfg["telegram"]["user_ids"]),
        )
    )


def handle_update_safely(svc: Services, update: dict[str, Any]) -> None:
    """Run one update through the router; errors are logged, never raised to the dispatcher."""
    try:
        svc.router.handle_update(update)
    except (TelegramError, QBittorrentError) as exc:
        svc.logger.error("Update %s failed: %s", update.get("update_id"), exc)
    except Exception as exc:
        svc.logger.exception("Unexpected error handling update %s: %s", update.get("update_id"), exc)


# Commands older than this (relative to start-up) were sent while qBot was offline and are not run.
STALE_COMMAND_SEC = 60


def is_stale_update(update: dict[str, Any], started_at: float, backlog: bool) -> bool:
    """Updates that piled up while qBot was offline (Telegram keeps them for up to 24 hours).

    Button presses from that backlog are never run (they could repeat an old delete or pause), and
    neither are commands in it that were sent more than a minute before start-up. Links, files and
    plain text still are: they only open a dialog that asks before doing anything. Everything that
    arrives after the backlog is live, whatever the router's clock says.
    """
    if not backlog:
        return False
    if "callback_query" in update:
        return True
    msg = update.get("message")
    if not isinstance(msg, dict):
        return False
    text = str(msg.get("text") or "")
    if not text.startswith("/"):
        return False
    if not clock.plausible(started_at):
        return True   # the router's clock is not set yet: the age of a backlog command is unknown
    return float(msg.get("date") or 0) < started_at - STALE_COMMAND_SEC


def answer_stale_update(svc: Services, update: dict[str, Any], notified: set[int]) -> None:
    """Tell the sender that the old button press / command was not run (once per chat for commands)."""
    tr = svc.tr
    try:
        cb = update.get("callback_query")
        if isinstance(cb, dict):
            uid = int((cb.get("from") or {}).get("id") or 0)
            with tr.for_user(uid):
                svc.tg.answer_callback_query(str(cb.get("id") or ""), tr.t("stale_callback"), show_alert=False)
            return
        msg = update.get("message") or {}
        uid = int((msg.get("from") or {}).get("id") or 0)
        chat_id = int((msg.get("chat") or {}).get("id") or 0)
        if not chat_id or chat_id in notified or svc.router._auth.get_role(uid).value == "unauthorized":
            return
        notified.add(chat_id)
        sent = time.strftime("%H:%M", time.localtime(float(msg.get("date") or 0)))
        with tr.for_user(uid):
            svc.tg.send_message(chat_id, tr.t("stale_command", time=sent))
    except (TelegramError, ValueError, TypeError) as exc:
        svc.logger.debug("Could not answer an update from before start-up: %s", exc)


# The main loop or one chat's update handler has not moved for this long: qBot is stuck and restarts.
HANG_MAIN_LOOP_SEC = 300.0
HANG_HANDLER_SEC = 900.0
HANG_SERVICE_SEC = 1800.0
HANG_CHECK_SEC = 30.0


def find_hang(svc: Services, disp: ChatDispatcher | None, poll_limit: float) -> str:
    """What is stuck, or "" (see watch_for_hangs)."""
    if svc.liveness.age() > poll_limit:
        return f"Telegram loop idle for {int(svc.liveness.age())}s"
    if disp is not None and disp.longest_running() > HANG_HANDLER_SEC:
        return f"an update handler has run for {int(disp.longest_running())}s"
    for name in ("notifier", "automation"):
        service = getattr(svc, name, None)
        stuck = getattr(service, "stuck_for", None)
        if callable(stuck) and stuck() > HANG_SERVICE_SEC:
            return f"the {name} loop has not moved for {int(stuck())}s"
    return ""


def watch_for_hangs(svc: Services, disp: ChatDispatcher | None, poll_limit: float,
                    exit_fn: Any = os._exit) -> None:
    """Self-watchdog (v2.32.0): when the bot is stuck (a deadlock, a call that never returns), write
    every thread's stack to logs/crash.log and exit with crash.HANG_EXIT_CODE. The supervisor
    (deploy/S99qbot or systemd) starts qBot again, and the admins are told why."""
    while not svc.stop_event.wait(HANG_CHECK_SEC):
        what = find_hang(svc, disp, poll_limit)
        if not what or svc.stop_event.is_set():
            continue
        svc.logger.critical("qBot is stuck (%s); restarting it.", what)
        crash.dump_threads(BASE_DIR, f"qBot stopped responding: {what}")
        with contextlib.suppress(Exception):   # the exit below matters more
            svc.state.flush()
        exit_fn(crash.HANG_EXIT_CODE)
        return


def _wait_alive(svc: Services, seconds: float) -> None:
    """Wait (for a retry) while still telling the self-watchdog that the loop is alive."""
    deadline = time.monotonic() + max(0.0, float(seconds))
    while not svc.stop_event.is_set():
        svc.liveness.beat()
        left = deadline - time.monotonic()
        if left <= 0 or svc.stop_event.wait(min(10.0, left)):
            return


def poll_updates(svc: Services, dispatcher: ChatDispatcher | None = None, watch_hangs: bool = False) -> None:
    """Long-poll Telegram until a stop is requested and hand every update to the per-chat dispatcher.

    The poll loop itself never runs a handler: updates of one chat are handled in order on a worker,
    different chats in parallel (core/dispatcher.py). The backlog that piled up while qBot was offline
    is fetched first without waiting and filtered (is_stale_update).
    """
    logger, tg, stop_event = svc.logger, svc.tg, svc.stop_event
    own = dispatcher is None
    disp = dispatcher or ChatDispatcher(lambda upd: handle_update_safely(svc, upd))
    offset: int | None = None
    poll_timeout = int(svc.cfg["telegram"]["poll_timeout"])
    started_at = time.time()
    backlog = True
    notified: set[int] = set()
    if watch_hangs:
        limit = max(HANG_MAIN_LOOP_SEC, 2.0 * poll_timeout + 90)
        threading.Thread(target=watch_for_hangs, args=(svc, disp, limit), name="qbot-hang-watch", daemon=True).start()

    while not stop_event.is_set():
        svc.liveness.beat()
        if not tg.set_up:
            _wait_alive(svc, 60)
            continue
        try:
            updates = tg.get_updates(offset=offset, timeout=0 if backlog else poll_timeout)
            svc.router._tg_health = (True, svc.router._tg_health[1])
        except TelegramAPIError as exc:
            if exc.error_code in (401, 404):   # refused at start or withdrawn since: only a new token helps
                logger.error("Telegram does not accept the bot token: %s", exc)
                svc.router._tg_health = (False, "")
                _wait_alive(svc, 60)
            elif exc.error_code == 409:
                logger.error("Conflict (409): Another qbot instance is already running.")
                _wait_alive(svc, 10)
            elif exc.retry_after:
                logger.warning("Rate limited by Telegram; waiting %ss...", exc.retry_after)
                _wait_alive(svc, exc.retry_after)
            else:
                logger.error("Telegram API error during polling: %s", exc)
                _wait_alive(svc, 5)
            continue
        except TelegramNetworkError as exc:
            if stop_event.is_set():
                break   # the stop request closed the long poll
            svc.router._tg_health = (False, svc.router._tg_health[1])
            logger.warning("%s — retrying in 5s...", exc)
            _wait_alive(svc, 5)
            continue
        except KeyboardInterrupt:
            stop_event.set()
            break

        if stop_event.is_set():
            break
        if backlog and not updates:
            backlog = False
        for update in updates:
            offset = int(update["update_id"]) + 1
            if is_stale_update(update, started_at, backlog):
                answer_stale_update(svc, update, notified)
                continue
            disp.submit(update_chat_key(update), update)
    if own:
        disp.shutdown(timeout=5.0)


# S99qbot and the systemd unit wait 40 s before they kill the process; stopping must finish well within
# that. The Telegram long poll no longer counts: a stop request closes it at once (request_stop).
SHUTDOWN_BUDGET_SEC = 15.0


def shutdown(svc: Services, budget: float = SHUTDOWN_BUDGET_SEC) -> None:
    """Stop everything within `budget` seconds; state.json is written first and again at the end."""
    deadline = time.monotonic() + budget
    svc.state.flush()

    def left(cap: float) -> float:
        return max(0.0, min(cap, deadline - time.monotonic()))

    svc.router.shutdown(timeout=left(5.0))
    for service in (svc.notifier, svc.automation, svc.watcher, svc.scheduler, svc.heartbeat, svc.webserver):
        if service is not None:
            service.join(timeout=left(5.0))
    svc.state.flush()
    svc.logger.info("qbot stopped cleanly.")


def main() -> int:
    config_path = Path(os.getenv("QBOT_CONFIG_PATH", str(BASE_DIR / "config.json")))
    try:
        cfg, warnings = load_config(config_path)
    except ConfigError as exc:
        print(f"[CONFIG ERROR] {exc}", file=sys.stderr)
        return 1

    secrets = collect_secrets(cfg)
    log_file = BASE_DIR / cfg["bot"]["log_file"]
    logger = setup_logger(
        level_name=cfg["bot"]["log_level"],
        secrets=secrets,
        log_to_file=cfg["bot"]["log_to_file"],
        log_file=log_file,
    )
    for warning in warnings:
        logger.warning(warning)
    missing = deps.missing_packages()
    if missing:
        logger.error("Missing Python packages: %s. Some features will not work. Install them with: opkg install %s",
                     ", ".join(missing), " ".join(missing))
    tz_setting = str(cfg["bot"].get("timezone") or "")
    if tz_setting and not clock.apply(tz_setting):
        logger.warning("Time zone %r cannot be used here; using the system time zone.", tz_setting)

    stop_event = threading.Event()
    _install_signal_handlers(stop_event, logger)
    redact = _redactor(secrets)
    crash.install_excepthooks(BASE_DIR, logger, redact=redact)
    previous = crash.previous_exit(BASE_DIR)
    crash.mark_running(BASE_DIR)

    svc = build_services(cfg, config_path, logger, stop_event, secrets, log_file)
    if svc is None:
        if stop_event.is_set():
            crash.mark_stopped(BASE_DIR)
            return 0
        return 1
    svc.previous_exit = previous
    svc.missing_packages = missing
    if any(w.startswith(CONFIG_RESTORED_WARNING) for w in warnings):
        svc.restored_files.append(config_path.name)
    svc.redact = redact
    if svc.router._tg_health[0]:
        announce_startup(svc)
    else:   # the messages would hold up the loop for minutes; they are kept for the WebUI all the same
        threading.Thread(target=announce_startup, args=(svc,), name="qbot-announce", daemon=True).start()
    poll_updates(svc, watch_hangs=True)
    shutdown(svc)
    crash.mark_stopped(BASE_DIR)
    return 0


def _redactor(secrets: list[str]) -> Any:
    """The log formatter's masking (bot token and passwords), for text sent to Telegram."""
    return RedactingFormatter("%(message)s", "%H:%M", secrets).redact


if __name__ == "__main__":
    raise SystemExit(main())
