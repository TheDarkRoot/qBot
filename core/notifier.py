from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, Optional, Set

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core.formatters import format_size, is_paused_state, safe_category
from core.i18n import Translator
from core.state import StateStore
from telegram.client import TelegramClient, TelegramError, escape_html


def _format_ts(ts: Any) -> str:
    try:
        val = int(ts or 0)
        if val <= 0:
            return "—"
        return datetime.fromtimestamp(val).strftime("%d.%m.%Y %H:%M")
    except (ValueError, OSError, OverflowError):
        return "—"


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


class CompletionNotifier:
    """Background watcher for torrent completion, seed-time target (with per-torrent Auto-Pause), and watchdog."""

    def __init__(
        self,
        qbt: QBittorrentClient,
        tg: TelegramClient,
        translator: Translator,
        notify_chat_ids: Iterable[int],
        stop_event: threading.Event,
        interval_sec: int = 30,
        notify_on_complete: bool = True,
        notify_on_seed_target: bool = True,
        seed_target_hours: float = 150,
        auto_pause_on_seed_target: bool = False,
        state: Optional[StateStore] = None,
        watchdog_cfg: Optional[Dict[str, Any]] = None,
        on_seed_target_reached: Optional[Callable[[dict], None]] = None,
    ) -> None:
        self._qbt = qbt
        self._tg = tg
        self._tr = translator
        self._chat_ids = list(notify_chat_ids)
        self._stop_event = stop_event
        self._interval = max(10, int(interval_sec))
        self._lock = threading.RLock()
        self._notify_on_complete = bool(notify_on_complete)
        self._seed_target_hours = max(0.0, float(seed_target_hours or 0.0))
        self._seed_target_sec = int(round(self._seed_target_hours * 3600))
        self._notify_on_seed_target = bool(notify_on_seed_target) and self._seed_target_sec > 0
        self._auto_pause_default = bool(auto_pause_on_seed_target)
        self._state = state
        self._on_seed_target_reached = on_seed_target_reached
        self._logger = logging.getLogger("qbot.notifier")

        self._notified: Set[str] = set()
        self._initialized = False

        saved_seed = (
            self._state.get("seed_target_notified", [])
            if self._state is not None
            else []
        )
        self._seed_notified: Set[str] = (
            {str(h) for h in saved_seed if h} if isinstance(saved_seed, list) else set()
        )

        raw_ap = (
            self._state.get("seed_autopause_map", {})
            if self._state is not None
            else {}
        )
        self._auto_pause_map: Dict[str, bool] = (
            {str(k): bool(v) for k, v in raw_ap.items() if k}
            if isinstance(raw_ap, dict)
            else {}
        )

        wd = watchdog_cfg or {}
        self._wd_enabled = bool(wd.get("enabled", True))
        self._wd_threshold = max(1, int(wd.get("fail_threshold", 3)))
        self._wd_cooldown_sec = max(300, int(wd.get("alert_cooldown_min", 30)) * 60)
        self._wd_restart_cmd = str(wd.get("restart_command") or "").strip()
        self._wd_fail_count = 0
        self._wd_is_down = False
        self._wd_last_alert_at = 0.0

        self._thread = threading.Thread(
            target=self._run, name="qbot-notifier", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float = 5.0) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    @property
    def global_auto_pause(self) -> bool:
        with self._lock:
            return self._auto_pause_default

    def set_global_auto_pause(self, enabled: bool) -> None:
        with self._lock:
            self._auto_pause_default = bool(enabled)

    def is_auto_pause_enabled(self, torrent_hash: str) -> bool:
        with self._lock:
            if torrent_hash in self._auto_pause_map:
                return self._auto_pause_map[torrent_hash]
            return self._auto_pause_default

    def set_torrent_auto_pause(self, torrent_hash: str, enabled: bool) -> bool:
        with self._lock:
            self._auto_pause_map[str(torrent_hash)] = bool(enabled)
            snapshot = dict(self._auto_pause_map)
        if self._state is not None:
            self._state.set("seed_autopause_map", snapshot)
        return bool(enabled)

    def toggle_torrent_auto_pause(self, torrent_hash: str) -> bool:
        cur = self.is_auto_pause_enabled(torrent_hash)
        return self.set_torrent_auto_pause(torrent_hash, not cur)

    def set_seed_target_hours(self, hours: float) -> None:
        with self._lock:
            self._seed_target_hours = max(0.0, float(hours or 0.0))
            self._seed_target_sec = int(round(self._seed_target_hours * 3600))
            self._notify_on_seed_target = self._seed_target_sec > 0

    def set_watchdog_restart_cmd(self, cmd: str) -> None:
        with self._lock:
            self._wd_restart_cmd = str(cmd or "").strip()

    @staticmethod
    def _is_completed(torrent: dict) -> bool:
        size = int(torrent.get("size", 0) or 0)
        progress = float(torrent.get("progress", 0.0) or 0.0)
        amount_left = int(torrent.get("amount_left", 1) or 0)
        return size > 0 and (progress >= 0.9999 or amount_left == 0)

    def _broadcast(
        self, text: str, reply_markup: Optional[Dict[str, Any]] = None
    ) -> None:
        for chat_id in self._chat_ids:
            try:
                self._tg.send_message(chat_id, text, reply_markup=reply_markup)
            except TelegramError as exc:
                self._logger.warning("Failed to send alert to %s: %s", chat_id, exc)

    def _poll_once(self) -> None:
        torrents = self._qbt.get_torrents()
        current_hashes: Set[str] = set()
        seed_dirty = False
        sent_seed_count = 0

        with self._lock:
            notify_complete = self._notify_on_complete
            notify_seed = self._notify_on_seed_target
            seed_target_sec = self._seed_target_sec
            seed_target_hours = self._seed_target_hours

        for item in torrents:
            t_hash = str(item.get("hash", ""))
            if not t_hash:
                continue
            current_hashes.add(t_hash)

            if not self._is_completed(item):
                continue

            if notify_complete:
                if not self._initialized:
                    self._notified.add(t_hash)
                elif t_hash not in self._notified:
                    self._notified.add(t_hash)
                    self._send_completion_notification(item)

            if notify_seed and t_hash not in self._seed_notified:
                seeding_time = int(item.get("seeding_time", 0) or 0)
                if seeding_time >= seed_target_sec:
                    auto_paused = False
                    if self.is_auto_pause_enabled(t_hash) and not is_paused_state(str(item.get("state", ""))):
                        try:
                            self._qbt.pause_torrents(t_hash)
                            auto_paused = True
                        except QBittorrentError as exc:
                            self._logger.warning("Auto-pause failed for %s: %s", t_hash[:12], exc)

                    if sent_seed_count > 0:
                        time.sleep(0.35)
                    self._send_seed_target_notification(item, seed_target_hours, auto_paused=auto_paused)
                    self._seed_notified.add(t_hash)
                    seed_dirty = True
                    sent_seed_count += 1
                    if self._on_seed_target_reached is not None:
                        try:
                            self._on_seed_target_reached(item)
                        except Exception:
                            pass

        self._notified.intersection_update(current_hashes)
        before_seed_len = len(self._seed_notified)
        self._seed_notified.intersection_update(current_hashes)

        ap_dirty = False
        with self._lock:
            stale = [h for h in self._auto_pause_map if h not in current_hashes]
            for h in stale:
                del self._auto_pause_map[h]
                ap_dirty = True
            ap_snapshot = dict(self._auto_pause_map)

        if self._state is not None:
            if seed_dirty or len(self._seed_notified) != before_seed_len:
                self._state.set("seed_target_notified", sorted(self._seed_notified))
            if ap_dirty:
                self._state.set("seed_autopause_map", ap_snapshot)

        self._initialized = True

    def _send_completion_notification(self, torrent: dict) -> None:
        text = self._tr.t(
            "notify_completed",
            name=escape_html(torrent.get("name", "Unknown")),
            size=format_size(torrent.get("size", 0)),
            ratio=f"{float(torrent.get('ratio', 0.0)):.2f}",
            save_path=escape_html(torrent.get("save_path", "")),
        )
        self._broadcast(text)

    def _send_seed_target_notification(
        self, torrent: dict, target_hours: float, auto_paused: bool = False
    ) -> None:
        t_hash = str(torrent.get("hash", ""))
        short_hash = t_hash[:12]
        time_active = int(torrent.get("time_active", 0) or 0)
        seeding_time = int(torrent.get("seeding_time", 0) or 0)
        leech_time = max(0, time_active - seeding_time)
        hours_lbl = (
            str(int(target_hours)) if target_hours.is_integer() else f"{target_hours:.1f}"
        )

        text = self._tr.t(
            "notify_seed_target",
            hours=hours_lbl,
            name=escape_html(torrent.get("name", "Unknown")),
            size=format_size(torrent.get("size", 0)),
            uploaded=format_size(torrent.get("uploaded", 0)),
            ratio=f"{float(torrent.get('ratio', 0.0)):.2f}",
            category=safe_category(torrent.get("category")),
            save_path=escape_html(torrent.get("save_path", "")),
            added=_format_ts(torrent.get("added_on")),
            completed=_format_ts(torrent.get("completion_on")),
            leech=_format_hours_duration(leech_time),
            seed=_format_hours_duration(seeding_time),
        )
        if auto_paused:
            text += "\n" + self._tr.t("notify_seed_autopaused")

        first_btn = (
            {"text": f"▶️ {self._tr.t('btn_resume')}", "callback_data": f"ac:rs:{short_hash}:all:0"}
            if auto_paused
            else {"text": f"⏸ {self._tr.t('btn_pause')}", "callback_data": f"ac:ps:{short_hash}:all:0"}
        )
        markup = {
            "inline_keyboard": [
                [
                    first_btn,
                    {"text": f"📋 {self._tr.t('btn_detail')}", "callback_data": f"dt:{short_hash}:all:0"},
                    {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"ac:dl:{short_hash}:all:0"},
                ]
            ]
        }
        self._broadcast(text, reply_markup=markup)

    def _handle_poll_error(self, exc: Exception) -> None:
        self._wd_fail_count += 1
        self._logger.debug(
            "Notifier poll failed (%s/%s): %s",
            self._wd_fail_count,
            self._wd_threshold,
            exc,
        )
        if not self._wd_enabled or self._wd_fail_count < self._wd_threshold:
            return

        now = time.monotonic()
        if self._wd_is_down and (now - self._wd_last_alert_at) < self._wd_cooldown_sec:
            return

        self._wd_is_down = True
        self._wd_last_alert_at = now
        text = self._tr.t(
            "watchdog_down",
            fails=self._wd_fail_count,
            error=escape_html(str(exc)[:180]),
        )
        with self._lock:
            has_cmd = bool(self._wd_restart_cmd)
        markup: Optional[Dict[str, Any]] = None
        if has_cmd:
            markup = {
                "inline_keyboard": [
                    [
                        {
                            "text": f"🔄 {self._tr.t('btn_watchdog_restart')}",
                            "callback_data": "wd:rs",
                        }
                    ]
                ]
            }
        self._broadcast(text, reply_markup=markup)

    def _handle_poll_success(self) -> None:
        was_down = self._wd_is_down
        self._wd_fail_count = 0
        self._wd_is_down = False
        if was_down and self._wd_enabled:
            self._broadcast(self._tr.t("watchdog_recovered"))

    def _run(self) -> None:
        self._logger.info(
            "Notifier started (interval: %ss, complete: %s, seed_target: %sh [%s], auto_pause: %s, watchdog: %s).",
            self._interval,
            self._notify_on_complete,
            self._seed_target_hours,
            self._notify_on_seed_target,
            self._auto_pause_default,
            self._wd_enabled,
        )
        while not self._stop_event.is_set():
            try:
                self._poll_once()
                self._handle_poll_success()
            except QBittorrentError as exc:
                self._handle_poll_error(exc)
            except Exception as exc:
                self._logger.error("Unexpected notifier error: %s", exc)

            self._stop_event.wait(self._interval)
        self._logger.info("Notifier stopped.")