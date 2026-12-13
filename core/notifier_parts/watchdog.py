"""qBittorrent watchdog: tell the admins when qBittorrent stops answering, and when it is back."""

from __future__ import annotations

import time
from typing import Any

from core import notify_buttons as nb
from core.localize import per_recipient_language
from core.notifier_parts.context import NotifierContext
from telegram.client import escape_html


class WatchdogMixin(NotifierContext):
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
        self._wd_fail_count = 0
        self._wd_is_down = False
        if was_down and self._wd_enabled:
            self._send_watchdog_recovered()

    @per_recipient_language
    def _send_watchdog_recovered(self) -> None:
        self._broadcast(
            self._tr.t("watchdog_recovered"),
            reply_markup=nb.with_nav(self._tr, [nb.STATUS, nb.LIST_ERR]),
            critical=True,
        )
