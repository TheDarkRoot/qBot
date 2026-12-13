"""Updates: GitHub version check, safe /update, rollback and reports."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from core import notify_buttons as nb
from core.formatters import format_duration
from core.release_check import CHANNELS, fetch_latest_version, fetch_whats_new, is_release_tag, version_key
from core.release_verify import fingerprint, load_allowed_signers
from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import (
    _BASE_DIR,
)
from telegram.client import TelegramError, escape_html

_ENTWARE_INIT_SCRIPT = Path("/opt/etc/init.d/S99qbot")

_UPDATER_SCRIPT = _BASE_DIR / "deploy" / "qbot_update.sh"

_UPDATE_RESULT_FILE = _BASE_DIR / ".update_result.json"

_UPDATE_PREV_FILE = _BASE_DIR / ".update_prev"


def _git_update_supported() -> bool:
    """Is this a git-based Entware install with the safe updater available?"""
    search_path = os.pathsep.join(["/opt/bin", "/opt/sbin", os.environ.get("PATH", ""), "/usr/bin", "/bin"])
    return (
        _ENTWARE_INIT_SCRIPT.exists()
        and (_BASE_DIR / ".git").is_dir()
        and _UPDATER_SCRIPT.is_file()
        and shutil.which("git", path=search_path) is not None
    )


def _read_update_result(remove: bool = False) -> dict[str, Any] | None:
    """Read the result file written by qbot_update.sh (optionally delete it)."""
    try:
        data = json.loads(_UPDATE_RESULT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if remove:
        try:
            _UPDATE_RESULT_FILE.unlink()
        except OSError:
            pass
    return data if isinstance(data, dict) else None


WHATS_NEW_RETRY_SEC = 3600.0   # GitHub unreachable: ask again after an hour


class UpdateMixin(RouterContext):
    """Updates: GitHub version check, safe /update, rollback and reports."""

    def send_pending_update_report(self, qbt_ver: str = "") -> None:
        """Send a post-restart update completion report if /update triggered this restart."""
        if self._state is None:
            return
        result = _read_update_result(remove=True)
        pending = self._state.get("pending_update_report")
        if not isinstance(pending, dict):
            return
        self._state.set("pending_update_report", None)

        chat_id = pending.get("chat_id")
        if not isinstance(chat_id, int):
            return
        with self._tr.for_user(chat_id):
            self._send_update_report(chat_id, pending, result, qbt_ver)

    def _send_update_report(self, chat_id: int, pending: dict[str, Any], result: Any, qbt_ver: str) -> None:
        if isinstance(result, dict) and result.get("status") == "rolled_back":
            try:
                self._send_msg(
                    chat_id,
                    self._tr.t(
                        "update_rolled_back",
                        current=f"v{escape_html(self._app_version)}",
                        error=escape_html(str(result.get("error") or "—")[:200]),
                    ),
                    reply_markup=nb.with_nav(self._tr, [nb.UPDATE], {"inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:new"}]]}),
                )
            except TelegramError as exc:
                self._logger.warning("Failed to send rollback report to %s: %s", chat_id, exc)
            return

        from_ver = str(pending.get("from_version") or "?").lstrip("vV")
        to_ver = self._app_version
        started_ts = float(pending.get("started_at") or time.time())
        started_str = str(pending.get("started_str") or "—")
        finished_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        elapsed_str = format_duration(max(1, int(round(time.time() - started_ts))), 2)

        text = self._tr.t(
            "update_report_msg",
            old_ver=f"v{escape_html(from_ver)}",
            new_ver=f"v{escape_html(to_ver)}",
            started=escape_html(started_str),
            finished=escape_html(finished_str),
            elapsed=elapsed_str,
            qbt_ver=escape_html(qbt_ver or "—"),
        )
        mk = nb.with_nav(self._tr, [nb.UPDATE], {"inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:new"}]]})
        try:
            self._send_msg(chat_id, text, reply_markup=mk)
        except TelegramError as exc:
            self._logger.warning("Failed to send post-update report to %s: %s", chat_id, exc)

    def _fetch_latest_github_version(self) -> tuple[str | None, str]:
        """Query BOTH the release and the tag lists and return the highest valid version.

        An old "Latest Release" (e.g. v2.6.0) cannot hide a newer tag (v2.7.x);
        only vX.Y.Z tags are considered.
        """
        return fetch_latest_version(self._github_repo, self._app_version, channel=self._update_channel())

    def _update_channel(self) -> str:
        """"stable" or "beta" (Settings: the channel button on the update panel)."""
        settings = getattr(self, "_settings", None)
        channel = str(settings.section("bot").get("update_channel") or "stable") if settings is not None else "stable"
        return channel if channel in CHANNELS else "stable"

    def _render_update_panel(self) -> tuple[str, dict[str, Any]]:
        latest_tag, err = self._fetch_latest_github_version()
        self._record_update_check(latest_tag, err)  # a manual check updates the main panel too
        beta = self._update_channel() == "beta"
        if latest_tag and is_release_tag(latest_tag, allow_pre=True):
            self._latest_tag = latest_tag
        cur_display = f"v{self._app_version}"
        has_entware = _ENTWARE_INIT_SCRIPT.exists()
        rows: list[list[dict[str, str]]] = []
        if latest_tag is None:
            text = self._tr.t("update_check_fail", current=cur_display, error=escape_html(err))
        elif version_key(latest_tag) > version_key(self._app_version):
            text = self._tr.t("update_available", current=cur_display, latest=escape_html(latest_tag))
            text += self._whats_new_block(latest_tag)
            if has_entware:
                rows.append([{"text": f"⬆️ {self._tr.t('btn_update_now')}", "callback_data": "up:go"}])
        else:
            text = self._tr.t("update_up_to_date", current=cur_display, latest=escape_html(latest_tag))
            if has_entware:
                rows.append([{"text": f"♻️ {self._tr.t('btn_update_reinstall')}", "callback_data": "up:go"}])
        if _git_update_supported():
            text += "\n\n" + self._signing_status_line()
        text += "\n" + self._tr.t("upd_channel_line", channel=self._tr.t("upd_channel_beta" if beta else "upd_channel_stable"))
        if _git_update_supported() and _UPDATE_PREV_FILE.is_file():
            rows.append([{"text": f"↩️ {self._tr.t('btn_update_rollback')}", "callback_data": "up:rb"}])
        rows.append([{"text": f"{'🧪' if beta else '🛡'} {self._tr.t('btn_upd_channel', channel=self._tr.t('upd_channel_beta' if beta else 'upd_channel_stable'))}",
                      "callback_data": "up:ch"}])
        rows.append([self._btn_back("hb:sy"), self._btn_refresh("up:ck"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _whats_new_block(self, tag: str) -> str:
        """Highlights of every release between the running version and `tag` (from the CHANGELOG.md of
        that tag), with a link to the release. Read once per version; when GitHub cannot be reached it
        is not asked again for WHATS_NEW_RETRY_SEC, so the panel never waits for it twice."""
        cache: dict[str, Any] | None = getattr(self, "_whats_new_cache", None)
        if cache is None:
            cache = {}
            self._whats_new_cache = cache
        entry = cache.get(tag)
        if entry is None or (not entry["items"] and time.monotonic() - entry["at"] > WHATS_NEW_RETRY_SEC):
            items = fetch_whats_new(self._github_repo, tag, self._app_version)
            cache.clear()   # only the newest release is ever needed
            entry = cache[tag] = {"items": items, "at": time.monotonic()}
        groups: list[tuple[str, list[str]]] = entry["items"]
        if not groups:
            return ""
        parts: list[str] = []
        for version, bullets in groups:
            if len(groups) > 1:
                parts.append(f"<b>v{escape_html(version)}</b>")
            parts.extend(f"• {escape_html(item)}" for item in bullets)
        url = f"https://github.com/{self._github_repo}/releases/tag/{tag}"
        return "\n\n" + self._tr.t("update_whats_new", items="\n".join(parts), url=escape_html(url))

    def _signing_status_line(self) -> str:
        """For the update panel: are release signatures verified, and with which key?"""
        keys = load_allowed_signers(_BASE_DIR / "deploy" / "allowed_signers")
        if not keys:
            return self._tr.t("upd_sig_off")
        fps = ", ".join(fingerprint(k)[:19] + "…" for k in keys[:3])
        return self._tr.t("upd_sig_on", fp=escape_html(fps))

    def _send_update_check(self, chat_id: int, msg_id: int | None, cb_id: str | None = None) -> None:
        text, markup = self._render_update_panel()
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_panel(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._ack(cb_id, self._tr.t("callback_refreshed"))

    def _render_rollback_confirm(self) -> tuple[str, dict[str, Any]]:
        target = "—"
        try:
            target = _UPDATE_PREV_FILE.read_text(encoding="utf-8").strip()[:10] or "—"
        except OSError:
            pass
        text = self._tr.t("update_rollback_confirm", current=f"v{escape_html(self._app_version)}", target=escape_html(target))
        markup = {
            "inline_keyboard": [
                [{"text": f"↩️ {self._tr.t('btn_update_rollback_confirm')}", "callback_data": "up:rbok"}],
                [self._btn_back("up:ck"), self._btn_home()],
            ]
        }
        return text, markup

    def _watch_update_result(self, chat_id: int) -> None:
        """Report an update that ended (failed) before the bot restarted."""
        for _ in range(180):
            time.sleep(2)
            res = _read_update_result(remove=False)
            if not res or res.get("status") != "failed":
                continue
            _read_update_result(remove=True)
            if self._state is not None:
                self._state.set("pending_update_report", None)
            try:
                self._send_msg(
                    chat_id,
                    self._tr.t(
                        "update_failed",
                        current=f"v{escape_html(self._app_version)}",
                        error=escape_html(str(res.get("error") or "—")[:200]),
                    ),
                    reply_markup=nb.with_nav(self._tr, [nb.UPDATE]),
                )
            except TelegramError as exc:
                self._logger.warning("Failed to send update failure notice: %s", exc)
            return

    def _trigger_self_update(self, chat_id: int, msg_id: int, rollback: bool = False) -> None:
        if not _ENTWARE_INIT_SCRIPT.exists():
            self._update_msg(chat_id, msg_id, self._tr.t("update_unsupported"))
            return
        if not _git_update_supported():
            # Installs without git cannot verify the release signature: no unverified update is ever run.
            self._update_msg(chat_id, msg_id, self._tr.t("update_needs_git"))
            return

        tag = self._latest_tag
        if not rollback and not is_release_tag(tag, allow_pre=True):
            tag, err = self._fetch_latest_github_version()
            if not is_release_tag(tag, allow_pre=True):
                self._update_msg(
                    chat_id,
                    msg_id,
                    self._tr.t("update_failed", current=f"v{escape_html(self._app_version)}", error=escape_html(err or self._tr.t("upd_err_invalid_tag", tag=str(tag)))),
                )
                return
            self._latest_tag = tag

        # Downgrade protection: "Reinstall" never switches to an older version.
        if not rollback and version_key(str(tag)) < version_key(self._app_version):
            self._update_msg(
                chat_id,
                msg_id,
                self._tr.t(
                    "update_failed",
                    current=f"v{escape_html(self._app_version)}",
                    error=escape_html(self._tr.t("upd_err_downgrade", tag=str(tag), current=f"v{self._app_version}")),
                ),
            )
            return

        if self._state is not None:
            self._state.set(
                "pending_update_report",
                {
                    "chat_id": int(chat_id),
                    "from_version": self._app_version,
                    "started_at": time.time(),
                    "started_str": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
                },
                durable=True,
            )
        self._update_msg(chat_id, msg_id, self._tr.t("update_rollback_running" if rollback else "update_running"))

        try:
            _UPDATE_RESULT_FILE.unlink()
        except OSError:
            pass
        cmd = ["sh", str(_UPDATER_SCRIPT), "rollback" if rollback else "update", "-" if rollback else str(tag), str(_BASE_DIR)]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            if self._state is not None:
                self._state.set("pending_update_report", None)
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))
            return
        threading.Thread(target=self._lang_bound(self._watch_update_result), args=(int(chat_id),), name="qbot-update-watch", daemon=True).start()
