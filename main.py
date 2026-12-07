from __future__ import annotations

import logging
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from api.qbittorrent import (
    QBittorrentAuthError,
    QBittorrentClient,
    QBittorrentError,
)
from core.auth import AuthManager
from core.automation import AutomationService
from core.config import ConfigError, load_config
from core.i18n import Translator, is_supported_language
from core.logger import setup_logger
from core.notifier import CompletionNotifier
from core.scheduler import SpeedScheduler
from core.security import configure_command_policy, safe_command_argv
from core.state import StateStore
from handlers.router import BotRouter
from monitor.health_watcher import HealthWatcher
from telegram.client import (
    TelegramAPIError,
    TelegramClient,
    TelegramError,
    TelegramNetworkError,
)

BASE_DIR = Path(__file__).resolve().parent
APP_VERSION = "2.25.0"
GITHUB_REPO = "TheDarkRoot/qBot"


def _register_commands(tg: TelegramClient, tr: Translator) -> None:
    tg.set_my_commands(
        [
            {"command": "menu", "description": tr.t("cmd_menu")},
            {"command": "status", "description": tr.t("cmd_status")},
            {"command": "list", "description": tr.t("cmd_list")},
            {"command": "search", "description": tr.t("cmd_search")},
            {"command": "find", "description": tr.t("cmd_find")},
            {"command": "downloading", "description": tr.t("cmd_downloading")},
            {"command": "seeding", "description": tr.t("cmd_seeding")},
            {"command": "completed", "description": tr.t("cmd_completed")},
            {"command": "paused", "description": tr.t("cmd_paused")},
            {"command": "errored", "description": tr.t("cmd_errored")},
            {"command": "categories", "description": tr.t("cmd_categories")},
            {"command": "speed", "description": tr.t("cmd_speed")},
            {"command": "turtle", "description": tr.t("cmd_turtle")},
            {"command": "schedule", "description": tr.t("cmd_schedule")},
            {"command": "rules", "description": tr.t("cmd_rules")},
            {"command": "sysinfo", "description": tr.t("cmd_sysinfo")},
            {"command": "traffic", "description": tr.t("cmd_traffic")},
            {"command": "outages", "description": tr.t("cmd_outages")},
            {"command": "services", "description": tr.t("cmd_services")},
            {"command": "opkg", "description": tr.t("cmd_opkg")},
            {"command": "oom", "description": tr.t("cmd_oom")},
            {"command": "autotasks", "description": tr.t("cmd_autotasks")},
            {"command": "digest", "description": tr.t("cmd_digest")},
            {"command": "quiet", "description": tr.t("cmd_quiet")},
            {"command": "rss", "description": tr.t("cmd_rss")},
            {"command": "backup", "description": tr.t("cmd_backup")},
            {"command": "export", "description": tr.t("cmd_export")},
            {"command": "logs", "description": tr.t("cmd_logs")},
            {"command": "cleanup", "description": tr.t("cmd_cleanup")},
            {"command": "profiles", "description": tr.t("cmd_profiles")},
            {"command": "settings", "description": tr.t("cmd_settings")},
            {"command": "lang", "description": tr.t("cmd_lang")},
            {"command": "audit", "description": tr.t("cmd_audit")},
            {"command": "update", "description": tr.t("cmd_update")},
            {"command": "help", "description": tr.t("cmd_help")},
            {"command": "start", "description": tr.t("cmd_start")},
        ]
    )


def _connect_qbt_with_retry(
    qbt: QBittorrentClient,
    stop_event: threading.Event,
    logger: logging.Logger,
) -> Optional[str]:
    delay = 5
    while not stop_event.is_set():
        try:
            qbt.login()
            return qbt.get_app_version()
        except QBittorrentAuthError as exc:
            logger.error("qBittorrent authentication failed: %s", exc)
            return None
        except QBittorrentError as exc:
            logger.warning("qBittorrent not ready yet (%s); retrying in %ss...", exc, delay)
            stop_event.wait(delay)
            delay = min(30, delay + 5)
    return None


def _connect_tg_with_retry(
    tg: TelegramClient,
    tr: Translator,
    stop_event: threading.Event,
    logger: logging.Logger,
) -> Optional[Dict[str, Any]]:
    delay = 5
    while not stop_event.is_set():
        try:
            me = tg.get_me()
            _register_commands(tg, tr)
            return me
        except TelegramAPIError as exc:
            if exc.error_code in (401, 404):
                logger.error("Telegram token rejected (%s): %s", exc.error_code, exc)
                return None
            wait_s = exc.retry_after or delay
            logger.warning("Telegram API error on startup (%s); retrying in %ss...", exc, wait_s)
            stop_event.wait(wait_s)
            delay = min(30, delay + 5)
        except TelegramError as exc:
            logger.warning("Telegram not reachable yet (%s); retrying in %ss...", exc, delay)
            stop_event.wait(delay)
            delay = min(30, delay + 5)
    return None


def main() -> int:
    config_path = Path(os.getenv("QBOT_CONFIG_PATH", str(BASE_DIR / "config.json")))

    try:
        cfg, warnings = load_config(config_path)
    except ConfigError as exc:
        print(f"[CONFIG ERROR] {exc}", file=sys.stderr)
        return 1

    secrets = [
        cfg["telegram"]["bot_token"],
        cfg["qbittorrent"]["password"],
    ]
    for prof in (cfg.get("servers") or {}).get("profiles") or []:
        if isinstance(prof, dict) and prof.get("password"):
            secrets.append(str(prof["password"]))

    log_file = BASE_DIR / cfg["bot"]["log_file"]
    logger = setup_logger(
        level_name=cfg["bot"]["log_level"],
        secrets=secrets,
        log_to_file=cfg["bot"]["log_to_file"],
        log_file=log_file,
    )

    for warning in warnings:
        logger.warning(warning)

    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: Any) -> None:
        logger.info("Shutdown signal received (%s); stopping qbot...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)

    state = StateStore(config_path.parent / "state.json")
    saved_lang = str(state.get("language") or "").strip().lower()
    active_lang = (
        saved_lang if is_supported_language(saved_lang) else cfg["bot"]["language"]
    )
    tr = Translator(BASE_DIR / "locales", active_lang)

    auth = AuthManager(
        admin_ids=cfg["telegram"]["admin_ids"],
        user_ids=cfg["telegram"]["user_ids"],
    )

    qbt_cfg = cfg["qbittorrent"]
    qbt = QBittorrentClient(
        base_url=qbt_cfg["url"],
        username=qbt_cfg["username"],
        password=qbt_cfg["password"],
        verify_ssl=qbt_cfg["verify_ssl"],
        timeout=qbt_cfg["timeout"],
    )

    qbt_ver = _connect_qbt_with_retry(qbt, stop_event, logger)
    if qbt_ver is None:
        return 0 if stop_event.is_set() else 1
    logger.info("Connected to qBittorrent %s (v5 mode: %s)", qbt_ver, qbt.is_v5)

    tg = TelegramClient(bot_token=cfg["telegram"]["bot_token"])
    me = _connect_tg_with_retry(tg, tr, stop_event, logger)
    if me is None:
        return 0 if stop_event.is_set() else 1
    bot_username = str(me.get("username", "qbot"))
    logger.info("Connected to Telegram as @%s (id=%s)", bot_username, me.get("id"))

    sched_cfg = dict(cfg.get("scheduler", {}))
    sched_cfg["enabled"] = state.get_bool(
        "scheduler_enabled", bool(sched_cfg.get("enabled", False))
    )
    scheduler = SpeedScheduler(
        qbt=qbt,
        tg=tg,
        translator=tr,
        notify_chat_ids=cfg["telegram"]["admin_ids"],
        stop_event=stop_event,
        cfg=sched_cfg,
    )
    scheduler.start()

    mon_cfg = dict(cfg.get("monitor", {}))
    mon_cfg["enabled"] = state.get_bool(
        "alerts_enabled", bool(mon_cfg.get("enabled", False))
    )
    watcher = HealthWatcher(
        tg=tg,
        translator=tr,
        notify_chat_ids=cfg["telegram"]["admin_ids"],
        stop_event=stop_event,
        cfg=mon_cfg,
        preferred_save_path=qbt_cfg.get("default_save_path", ""),
    )
    watcher.start()

    bot_cfg = cfg["bot"]
    wd_cfg = dict(cfg.get("watchdog", {}))
    wd_restart_cmd = str(wd_cfg.get("restart_command") or "").strip()
    configure_command_policy(bool(wd_cfg.get("allow_custom_command", False)))
    if wd_restart_cmd:
        try:
            safe_command_argv(wd_restart_cmd)
        except ValueError as exc:
            logger.warning(
                "Watchdog restart_command is not allowed and will not run (%s): %s",
                exc,
                wd_restart_cmd,
            )

    automation = AutomationService(
        qbt=qbt,
        tg=tg,
        translator=tr,
        notify_chat_ids=cfg["telegram"]["admin_ids"],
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
    )
    automation.start()

    seed_target_hours = float(bot_cfg.get("seed_target_hours", 150))
    auto_pause_seed = bool(bot_cfg.get("auto_pause_on_seed_target", False))
    notify_complete = bool(bot_cfg.get("notify_on_complete", True))
    notify_seed = bool(bot_cfg.get("notify_on_seed_target", True)) and seed_target_hours > 0

    notifier = CompletionNotifier(
        qbt=qbt,
        tg=tg,
        translator=tr,
        notify_chat_ids=cfg["telegram"]["admin_ids"],
        stop_event=stop_event,
        interval_sec=bot_cfg.get("notify_interval", 30),
        notify_on_complete=notify_complete,
        notify_on_seed_target=notify_seed,
        seed_target_hours=seed_target_hours,
        auto_pause_on_seed_target=auto_pause_seed,
        state=state,
        watchdog_cfg=wd_cfg,
        smart_rules_cfg=cfg.get("smart_rules", {}),
        quiet_check=automation.is_quiet_now,
        on_seed_target_reached=lambda _item: automation.record_seed_target_hit(),
        auto_recover_cfg=cfg.get("auto_recover", {}),
    )

    def _on_language_changed() -> None:
        try:
            _register_commands(tg, tr)
        except TelegramError as exc:
            logger.warning("Failed to refresh Telegram commands after language switch: %s", exc)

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
        on_language_change=_on_language_changed,
        config_path=config_path,
        notifier=notifier,
        cfg=cfg,
        automation=automation,
    )

    notifier.start()

    router.send_pending_update_report(qbt_ver=qbt_ver)

    # Guvenli guncelleyici (deploy/qbot_update.sh) icin "bot hazir" isareti
    try:
        (BASE_DIR / ".qbot_ready").write_text(APP_VERSION + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("Could not write ready marker: %s", exc)

    if not state.get_bool("language_selected", False):
        router.send_initial_language_prompt(cfg["telegram"]["admin_ids"])
    else:
        router.send_setup_report(cfg["telegram"]["admin_ids"])

    logger.info(
        tr.t(
            "bot_started",
            lang=tr.language,
            admins=len(cfg["telegram"]["admin_ids"]),
            users=len(cfg["telegram"]["user_ids"]),
        )
    )

    offset: Optional[int] = None
    poll_timeout = int(cfg["telegram"]["poll_timeout"])

    while not stop_event.is_set():
        try:
            updates = tg.get_updates(offset=offset, timeout=poll_timeout)
        except TelegramAPIError as exc:
            if exc.error_code == 409:
                logger.error("Conflict (409): Another qbot instance is already running.")
                stop_event.wait(10)
            elif exc.retry_after:
                logger.warning("Rate limited by Telegram; waiting %ss...", exc.retry_after)
                stop_event.wait(exc.retry_after)
            else:
                logger.error("Telegram API error during polling: %s", exc)
                stop_event.wait(5)
            continue
        except TelegramNetworkError as exc:
            logger.warning("%s — retrying in 5s...", exc)
            stop_event.wait(5)
            continue
        except KeyboardInterrupt:
            stop_event.set()
            break

        for update in updates:
            offset = int(update["update_id"]) + 1
            try:
                router.handle_update(update)
            except (TelegramError, QBittorrentError) as exc:
                logger.error("Update %s failed: %s", update.get("update_id"), exc)
            except Exception as exc:
                logger.exception(
                    "Unexpected error handling update %s: %s",
                    update.get("update_id"),
                    exc,
                )

    router.shutdown()
    notifier.join(timeout=5.0)
    automation.join(timeout=5.0)
    watcher.join(timeout=5.0)
    scheduler.join(timeout=5.0)
    logger.info("qbot stopped cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())