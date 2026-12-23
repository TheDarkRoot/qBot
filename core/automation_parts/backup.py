"""Weekly encrypted backup sent to the admins' chats."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from core.automation_parts.context import AutomationContext
from core.formatters import format_size
from core.localize import per_recipient_language, recipients
from monitor.backup_ops import build_encrypted_backup
from telegram.client import TelegramError, escape_html


class AutoBackupMixin(AutomationContext):
    """Weekly encrypted backup."""

    # ---- Weekly encrypted backup ----

    def get_auto_backup_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._auto_backup)

    def update_auto_backup_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._auto_backup["enabled"] = bool(kwargs["enabled"])
            if "weekday" in kwargs:
                self._auto_backup["weekday"] = max(0, min(6, int(kwargs["weekday"])))
            if "time" in kwargs:
                self._auto_backup["time"] = self._normalize_hhmm(str(kwargs["time"]), self._auto_backup["time"])
            if "key" in kwargs:
                self._auto_backup["key"] = str(kwargs["key"] or "")
            return dict(self._auto_backup)

    def _check_auto_backup_once(self, now_dt: datetime | None = None) -> None:
        cfg = self.get_auto_backup_config()
        if not (cfg["enabled"] and cfg["key"]) or self._config_path is None:
            return
        if self._state is None:
            return
        now_dt = now_dt or datetime.now()
        hh, mm = map(int, cfg["time"].split(":"))
        # The most recent scheduled moment. A backup missed because the router was off that day is
        # sent at the next check instead of waiting a whole week.
        due = (now_dt - timedelta(days=(now_dt.weekday() - cfg["weekday"]) % 7)).replace(
            hour=hh, minute=mm, second=0, microsecond=0)
        if due > now_dt:
            due -= timedelta(days=7)
        due_day = due.strftime("%Y-%m-%d")
        last = str(self._state.get("auto_backup_last") or "")
        if last >= due_day:
            return
        self._state.set("auto_backup_last", due_day, durable=True)
        if not last and due.date() != now_dt.date():
            return   # just switched on: the first backup comes on the next scheduled day
        self.send_auto_backup_now()

    def send_auto_backup_now(self, chat_id: int | None = None) -> bool:
        """Build the weekly encrypted backup with the stored key and send it to the admins (or one chat)."""
        cfg = self.get_auto_backup_config()
        if not cfg["key"] or self._config_path is None:
            return False
        try:
            filename, content = build_encrypted_backup(
                self._config_path, self._config_path.parent / "state.json",
                app_version=self._app_version, key_record=cfg["key"], prefix="qbot_weekly_backup",
            )
        except (OSError, ValueError) as exc:
            self._logger.error("Weekly backup failed: %s", exc)
            self._send_key_alert("ab_failed", [], True, error=escape_html(str(exc)[:200]))
            return False
        if self._state is not None:
            self._state.set("auto_backup_last_sent", datetime.now().strftime("%Y-%m-%d %H:%M"), durable=True)
        if chat_id is not None:
            with self._tr.using(self._tr.user_language(int(chat_id))):
                return self._send_backup_file(int(chat_id), filename, content)
        self._send_auto_backup(filename, content)
        return True

    def _send_backup_file(self, chat_id: int, filename: str, content: bytes) -> bool:
        caption = self._tr.t("ab_caption", size=format_size(len(content)))
        try:
            self._tg.send_document(chat_id=chat_id, filename=filename, content=content, caption=caption)
            return True
        except TelegramError as exc:
            self._logger.warning("Weekly backup could not be sent to %s: %s", chat_id, exc)
            return False

    @per_recipient_language
    def _send_auto_backup(self, filename: str, content: bytes) -> None:
        for cid in recipients(self):
            self._send_backup_file(cid, filename, content)

