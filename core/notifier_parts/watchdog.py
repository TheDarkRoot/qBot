"""qBittorrent watchdog: tell the admins when qBittorrent stops answering, and when it is back.

Optionally (watchdog.auto_restart_min, v2.32.0) qBittorrent is restarted with the configured restart
command when it has not answered for that many minutes, at most once an hour.
"""

from __future__ import annotations

import subprocess
import threading
import time
from typing import Any

from core import notify_buttons as nb
from core.localize import per_recipient_language
from core.notifier_parts.context import NotifierContext
from core.pausing import HOLD
from core.security import safe_command_argv
from telegram.client import escape_html

AUTO_RESTART_CHOICES = (0, 5, 10, 30)
AUTO_RESTART_EVERY_SEC = 3600.0      # at most one automatic restart per hour
AUTO_RESTART_START_GRACE_SEC = 900.0  # qBittorrent that never answered since qBot started: wait this long


class WatchdogMixin(NotifierContext):
    _wd_held = False                        # a start-up notice already says that qBittorrent is down
    _wd_down_since: float | None = None     # monotonic time of the first failure in a row
    _wd_seen_ok = False                     # qBittorrent answered at least once since qBot started
    _wd_auto_min = 0
    _wd_last_auto = float("-inf")
    _wd_born = 0.0

    def hold_watchdog(self) -> None:
        """No "qBittorrent down" alert until it answers (the start-up message already said so)."""
        self._wd_held = True

    def set_watchdog_auto_restart(self, minutes: Any) -> int:
        try:
            value = int(minutes or 0)
        except (TypeError, ValueError):
            value = 0
        self._wd_auto_min = value if value in AUTO_RESTART_CHOICES else 0
        return self._wd_auto_min

    def qbt_down_sec(self) -> float:
        """For how long qBittorrent has not answered; 0 while it does."""
        return 0.0 if self._wd_down_since is None else time.monotonic() - self._wd_down_since

    def _maybe_auto_restart(self) -> None:
        """Restart qBittorrent by itself when it has been down long enough (opt-in)."""
        with self._lock:
            cmd = self._wd_restart_cmd
        if not self._wd_enabled or not self._wd_auto_min or not cmd or self._wd_down_since is None or HOLD.on:
            return
        now = time.monotonic()
        down = now - self._wd_down_since
        if down < self._wd_auto_min * 60 or now - self._wd_last_auto < AUTO_RESTART_EVERY_SEC:
            return
        if not self._wd_seen_ok and now - (self._wd_born or now) < AUTO_RESTART_START_GRACE_SEC:
            return   # never answered since start-up: it may still be loading its torrents
        self._wd_last_auto = now
        threading.Thread(target=self._auto_restart, args=(cmd, int(down // 60)), name="qbot-qbt-restart", daemon=True).start()

    def _auto_restart(self, cmd: str, minutes: int) -> None:
        try:
            argv = safe_command_argv(cmd)
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
            error = "" if proc.returncode == 0 else (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            error = str(exc)
        if error:
            self._logger.warning("Automatic qBittorrent restart failed: %s", error)
        else:
            self._logger.warning("qBittorrent was restarted automatically after %d min without an answer.", minutes)
        self._send_auto_restart(minutes, error)

    @per_recipient_language
    def _send_auto_restart(self, minutes: int, error: str) -> None:
        if error:
            text = self._tr.t("watchdog_auto_restart_failed", error=escape_html(error[:200]))
        else:
            text = self._tr.t("watchdog_auto_restarted", minutes=minutes)
        self._broadcast(text, reply_markup=nb.with_nav(self._tr, [nb.LOGS_QBT, nb.SERVICES]), critical=True)

    def _handle_poll_error(self, exc: Exception) -> None:
        if self._wd_down_since is None:
            self._wd_down_since = time.monotonic()
        self._maybe_auto_restart()
        self._wd_fail_count += 1
        self._logger.debug(
            "Notifier poll failed (%s/%s): %s",
            self._wd_fail_count,
            self._wd_threshold,
            exc,
        )
        if not self._wd_enabled or self._wd_fail_count < self._wd_threshold or self._wd_held:
            return

        now = time.monotonic()
        if self._wd_is_down and (now - self._wd_last_alert_at) < self._wd_cooldown_sec:
            return

        self._wd_is_down = True
        self._wd_last_alert_at = now
        with self._lock:
            has_cmd = bool(self._wd_restart_cmd)
        self._send_watchdog_down(self._wd_fail_count, str(exc), has_cmd)

    @per_recipient_language
    def _send_watchdog_down(self, fails: int, error: str, has_cmd: bool) -> None:
        text = self._tr.t(
            "watchdog_down",
            fails=fails,
            error=escape_html(error[:180]),
        )
        markup: dict[str, Any] | None = None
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
        markup = nb.with_nav(self._tr, [nb.LOGS_QBT, nb.SERVICES], markup)
        self._broadcast(text, reply_markup=markup, critical=True)

    def _handle_poll_success(self) -> None:
        was_down = self._wd_is_down
        if was_down:
            # qBittorrent just came back: its first readings may be unreliable, so warm up again (bug L).
            self.arm_warmup()
        self._wd_fail_count = 0
        self._wd_is_down = False
        self._wd_down_since = None
        self._wd_seen_ok = True
        self._wd_held = False
        if was_down and self._wd_enabled:
            self._send_watchdog_recovered()

    @per_recipient_language
    def _send_watchdog_recovered(self) -> None:
        self._broadcast(
            self._tr.t("watchdog_recovered"),
            reply_markup=nb.with_nav(self._tr, [nb.STATUS, nb.LIST_ALL]),
            critical=True,
        )
