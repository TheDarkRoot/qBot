"""Weekly encrypted backup: kept on the device and sent to the admins' chats."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.automation_parts.context import AutomationContext
from core.fileio import atomic_write_text
from core.formatters import format_size
from core.localize import per_recipient_language, recipients
from monitor.backup_ops import build_encrypted_backup
from telegram.client import TelegramError, escape_html

KEEP = 4   # weekly backups kept on the device; the oldest makes room
PREFIX = "qbot_weekly_backup"


def backup_dir(config_path: Path) -> Path:
    return config_path.parent / "backups"


def kept_backups(config_path: Path) -> list[Path]:
    """The backups kept on the device, newest first."""
    try:
        found = [(p.stat().st_mtime, p.name, p) for p in backup_dir(config_path).glob(PREFIX + "*.json") if p.is_file() and not p.is_symlink()]
    except OSError:
        return []
    return [p for _at, _name, p in sorted(found, reverse=True)]


class AutoBackupMixin(AutomationContext):
    """Weekly encrypted backup."""

    # ---- Weekly encrypted backup ----

    _backup_sent = 0   # chats the last one reached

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
        """Build the weekly encrypted backup with the stored key, keep it on the device and send it to the admins
        (or one chat). True when it is safe in at least one of the two places."""
        cfg = self.get_auto_backup_config()
        if not cfg["key"] or self._config_path is None:
            return False
        try:
            filename, content = build_encrypted_backup(
                self._config_path, self._config_path.parent / "state.json",
                app_version=self._app_version, key_record=cfg["key"], prefix=PREFIX,
            )
        except (OSError, ValueError) as exc:
            self._logger.error("Weekly backup failed: %s", exc)
            self._send_key_alert("ab_failed", [], True, error=escape_html(str(exc)[:200]))
            return False
        kept = self._keep_backup(self._config_path, filename, content)
        self._backup_sent = 0
        if chat_id:
            with self._tr.using(self._tr.user_language(int(chat_id))):
                self._backup_sent += self._send_backup_file(int(chat_id), filename, content)
        elif chat_id is None:
            self._send_auto_backup(filename, content)
        if not kept and not self._backup_sent:
            self._send_key_alert("ab_failed", [], True, error=escape_html("disk, Telegram"))
            return False
        if self._state is not None:
            self._state.set("auto_backup_last_sent", datetime.now().strftime("%Y-%m-%d %H:%M"), durable=True)
        return True

    def _keep_backup(self, config_path: Path, filename: str, content: bytes) -> bool:
        folder = backup_dir(config_path)
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            atomic_write_text(folder / filename, content.decode("utf-8"))
            for old in kept_backups(config_path)[KEEP:]:
                old.unlink(missing_ok=True)
            return True
        except (OSError, ValueError) as exc:
            self._logger.warning("Weekly backup could not be kept on the device: %s", exc)
            return False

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
            self._backup_sent += self._send_backup_file(cid, filename, content)

