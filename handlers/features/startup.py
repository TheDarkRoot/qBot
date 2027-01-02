"""Start-up notices: qBittorrent connection problems (with retry and recovery report) and how the previous run ended."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentAuthError, QBittorrentBannedError, QBittorrentError
from core import clock, deps, notices
from handlers.features._shared import FeatureBase
from monitor.entware_ops import install_opkg_packages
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

    @staticmethod
    def _kept(admin_ids: list[int], admin_id: int, text: str, page: str = "") -> str:
        """Pass a message through; the first admin's copy also goes to the WebUI's bell."""
        if admin_id == admin_ids[0]:
            notices.LOG.add(text, bool(page), page)
        return text

    def notify_qbt_problem(self, admin_ids: list[int], problem: str, error: str) -> None:
        """Start-up message to every admin, in each admin's own language."""
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                try:
                    self._send_msg(admin_id, self._kept(admin_ids, admin_id, self._qs_problem_text(problem, error), "secure"), reply_markup=self._qs_markup(problem))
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
                    self._send_msg(admin_id, self._kept(admin_ids, admin_id, self._tr.t("qs_restored", version=escape_html(version)), ""))
                except TelegramError as exc:
                    self._logger.warning("Could not send the qBittorrent restored notice to %s: %s", admin_id, exc)

    def _previous_exit_text(self, info: dict[str, Any], redact: Callable[[str], str] | None = None) -> str:
        """How the previous run ended (core/crash.py), in the current language."""
        t = self._tr.t
        kind = str(info.get("kind") or "unknown")
        lines = [redact(ln) if redact else ln for ln in info.get("lines") or []]
        details = escape_html("\n".join(lines)[-1500:]) if lines else ""
        if kind == "reboot":
            boot = info.get("boot")
            if boot and clock.plausible(float(boot)):
                return t("crash_rebooted", time=datetime.fromtimestamp(float(boot)).strftime("%d.%m.%Y %H:%M"))
            return t("crash_rebooted_now")   # the clock was not set when the router started
        if kind == "hang":
            return t("crash_hung")
        if kind == "crash":
            code = info.get("exit_code")
            text = t("crash_restarted", code=escape_html(str(code)) if code is not None else "—")
            return text + (f"\n\n<pre>{details}</pre>" if details else "")
        return t("crash_unknown")

    def notify_startup(self, admin_ids: list[int], previous_exit: dict[str, Any] | None = None,
                       redact: Callable[[str], str] | None = None, restored_files: list[str] | None = None,
                       clock_unset: bool = False) -> None:
        """One start-up message per admin: how the last run ended, restored files and an unset clock."""
        names = ", ".join(f"<code>{escape_html(f)}</code>" for f in restored_files or [])
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                blocks: list[str] = []
                if previous_exit:
                    blocks.append(self._previous_exit_text(previous_exit, redact))
                if names:
                    blocks.append(self._tr.t("files_restored", files=names))
                if clock_unset:
                    blocks.append(self._tr.t("clock_not_set", now=datetime.now().strftime("%d.%m.%Y %H:%M"),
                                             minutes=int(clock.CLOCK_WAIT_SEC // 60)))
                if not blocks:
                    continue
                try:
                    self._send_msg(admin_id, self._kept(admin_ids, admin_id, "\n\n".join(blocks), "logs"))
                except TelegramError as exc:
                    self._logger.warning("Could not send the start-up notice to %s: %s", admin_id, exc)

    def notify_restarted(self, admin_ids: list[int], version: str) -> None:
        """Confirm a restart the admin asked for from Telegram (Services → S99qbot restart), v2.36."""
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                try:
                    self._send_msg(admin_id, self._kept(admin_ids, admin_id, self._tr.t("restart_done", version=escape_html(version)), ""))
                except TelegramError as exc:
                    self._logger.warning("Could not send the restart notice to %s: %s", admin_id, exc)

    def notify_missing_packages(self, admin_ids: list[int], packages: list[str]) -> None:
        """Some optional stdlib modules are missing (Entware ships them as separate packages)."""
        if not packages:
            return
        names = " ".join(escape_html(p) for p in packages)
        for admin_id in admin_ids:
            with self._tr.for_user(admin_id):
                markup = {"inline_keyboard": [[{"text": f"📦 {self._tr.t('btn_deps_install')}", "callback_data": "qs:pk"}]]}
                try:
                    self._send_msg(admin_id, self._kept(admin_ids, admin_id, self._tr.t("deps_missing", packages=names), ""), reply_markup=markup)
                except TelegramError as exc:
                    self._logger.warning("Could not send the missing package notice to %s: %s", admin_id, exc)

    def _install_missing_bg(self, chat_id: int, msg_id: int, packages: list[str]) -> None:
        res = install_opkg_packages(deps.valid_package_names(packages))
        still = deps.missing_packages()
        if res.get("ok") and not still:
            text = self._tr.t("deps_installed", packages=escape_html(" ".join(packages)))
        else:
            text = self._tr.t("deps_install_failed", error=escape_html(str(res.get("error") or ", ".join(still))[:240]))
        self._update_msg(chat_id, msg_id, text)

    def _cb_qs(self, ctx: CallbackCtx) -> None:
        if ctx.parts[1] == "pk":
            missing = deps.missing_packages()
            if not missing:
                self._ack(ctx.cb_id, self._tr.t("deps_all_present"), alert=True)
                self._update_msg(ctx.chat_id, ctx.msg_id, self._tr.t("deps_all_present"))
                return
            self._ack(ctx.cb_id, self._tr.t("deps_installing"))
            self._audit.record(ctx.user_id, "qs:pk", "opkg install", " ".join(missing))
            self._run_bg(self._install_missing_bg, ctx.chat_id, ctx.msg_id, missing)
            return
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
