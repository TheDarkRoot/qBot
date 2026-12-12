"""Start-up notices: qBittorrent connection problems (with retry and recovery report) and how the previous run ended."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentAuthError, QBittorrentBannedError, QBittorrentError
from handlers.features._shared import FeatureBase
from telegram.client import TelegramError, escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

# How often the background check looks for qBittorrent again while it is down or banned.
RECONNECT_CHECK_SEC = 30.0


class StartupNoticesMixin(FeatureBase):
    """The bot starts even when qBittorrent cannot be used, so the password can be fixed from Telegram."""

    def _qs_problem_text(self, problem: str, error: str) -> str:
        key = {"wrong_password": "qs_start_wrong_password", "banned": "qs_start_banned"}.get(problem, "qs_start_down")
        return self._tr.t(key, error=escape_html(error[:300]))

    def _qs_markup(self, problem: str) -> dict[str, object]:
        t = self._tr.t
        rows = [[{"text": f"🔄 {t('btn_qs_retry')}", "callback_data": "qs:rt"}]]
        if problem in ("wrong_password", "banned"):
            rows.append([{"text": f"🔑 {t('settings_btn_security')}", "callback_data": "cf:sec"}])
        return {"inline_keyboard": rows}

    def notify_qbt_problem(self, admin_ids: list[int], problem: str, error: str) -> None:
        """Start-up message to every admin, in each admin's own language."""
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                try:
                    self._send_msg(admin_id, self._qs_problem_text(problem, error), reply_markup=self._qs_markup(problem))
                except TelegramError as exc:
                    self._logger.warning("Could not send the qBittorrent problem notice to %s: %s", admin_id, exc)

    def watch_qbt_connection(self, stop_event: threading.Event, admin_ids: list[int]) -> None:
        """Background check after a degraded start: report once when qBittorrent answers again.

        It only asks for the app version; the client logs in by itself and respects its login pause,
        so a wrong password is never retried here (that would keep qBittorrent's IP ban going).
        """
        while not stop_event.wait(RECONNECT_CHECK_SEC):
            if self._qs_connected():
                return
            reason, _left = self._qbt.login_pause()
            if reason == "wrong_password":
                continue
            try:
                version = self._qbt.get_app_version()
            except QBittorrentError:
                continue
            self._qs_report_restored(admin_ids, version)
            return

    def _qs_connected(self) -> bool:
        return bool(getattr(self, "_qs_restored", False))

    def _qs_report_restored(self, admin_ids: list[int], version: str) -> None:
        with self._lock:
            if getattr(self, "_qs_restored", False):
                return
            self._qs_restored = True
        self._logger.info("qBittorrent connection restored (%s).", version)
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                try:
                    self._send_msg(admin_id, self._tr.t("qs_restored", version=escape_html(version)))
                except TelegramError as exc:
                    self._logger.warning("Could not send the qBittorrent restored notice to %s: %s", admin_id, exc)

    def notify_previous_exit(self, admin_ids: list[int], info: dict[str, Any],
                             redact: Callable[[str], str] | None = None) -> None:
        """Tell the admins how the previous run ended when it did not stop cleanly (core/crash.py)."""
        kind = str(info.get("kind") or "unknown")
        lines = [redact(ln) if redact else ln for ln in info.get("lines") or []]
        details = escape_html("\n".join(lines)[-1500:]) if lines else ""
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                t = self._tr.t
                if kind == "reboot" and info.get("boot"):
                    text = t("crash_rebooted", time=datetime.fromtimestamp(float(info["boot"])).strftime("%d.%m.%Y %H:%M"))
                elif kind == "crash":
                    code = info.get("exit_code")
                    text = t("crash_restarted", code=escape_html(str(code)) if code is not None else "—")
                    if details:
                        text += f"\n\n<pre>{details}</pre>"
                else:
                    text = t("crash_unknown")
                try:
                    self._send_msg(admin_id, text)
                except TelegramError as exc:
                    self._logger.warning("Could not send the restart notice to %s: %s", admin_id, exc)

    def notify_restored_files(self, admin_ids: list[int], files: list[str]) -> None:
        """config.json / state.json were damaged (power cut) and the last good backup was used."""
        names = ", ".join(f"<code>{escape_html(f)}</code>" for f in files)
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                try:
                    self._send_msg(admin_id, self._tr.t("files_restored", files=names))
                except TelegramError as exc:
                    self._logger.warning("Could not send the restore notice to %s: %s", admin_id, exc)

    def notify_missing_packages(self, admin_ids: list[int], packages: list[str]) -> None:
        """Some optional stdlib modules are missing (Entware ships them as separate packages)."""
        if not packages:
            return
        names = " ".join(escape_html(p) for p in packages)
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                try:
                    self._send_msg(admin_id, self._tr.t("deps_missing", packages=names))
                except TelegramError as exc:
                    self._logger.warning("Could not send the missing package notice to %s: %s", admin_id, exc)

    def _cb_qs(self, ctx: CallbackCtx) -> None:
        if ctx.parts[1] != "rt":
            self._ack(ctx.cb_id)
            return
        self._ack(ctx.cb_id, self._tr.t("qs_retrying"))
        try:
            version = str(self._qbt.retry_login() or "")
        except QBittorrentBannedError as exc:
            text, problem = self._qs_problem_text("banned", str(exc)), "banned"
        except QBittorrentAuthError as exc:
            text, problem = self._qs_problem_text("wrong_password", str(exc)), "wrong_password"
        except QBittorrentError as exc:
            text, problem = self._qs_problem_text("down", str(exc)), "down"
        else:
            with self._lock:
                self._qs_restored = True
            self._update_msg(ctx.chat_id, ctx.msg_id, self._tr.t("qs_restored", version=escape_html(version)))
            return
        self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=self._qs_markup(problem))
