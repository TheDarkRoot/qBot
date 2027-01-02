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

from core import notices
from core import notify_buttons as nb
from core.formatters import format_duration
from core.release_check import CHANNELS, fetch_latest_version, fetch_whats_new, is_release_tag, version_key
from core.release_verify import fingerprint, load_allowed_signers
from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import (
    _BASE_DIR,
)
from telegram.client import TelegramAPIError, TelegramError, TelegramNetworkError, escape_html

_ENTWARE_INIT_SCRIPT = Path("/opt/etc/init.d/S99qbot")

_UPDATER_SCRIPT = _BASE_DIR / "deploy" / "qbot_update.sh"

_UPDATE_RESULT_FILE = _BASE_DIR / ".update_result.json"

_UPDATE_PREV_FILE = _BASE_DIR / ".update_prev"

# The lock directory of deploy/qbot_update.sh (holds the updater's PID while it runs).
_UPDATER_LOCK_DIR = Path("/tmp/qbot_update.lock")

# A started update is not started again for this long (the bot restarts long before).
UPDATE_CLAIM_SEC = 900.0
# An update report that could not be sent at start-up (Telegram not reachable yet) is tried again.
REPORT_RETRY_SEC = 30.0
REPORT_RETRIES = 40


def _updater_running(lock_dir: Path | None = None) -> bool:
    """Is deploy/qbot_update.sh running right now? (its lock directory holds a live PID)"""
    lock_dir = _UPDATER_LOCK_DIR if lock_dir is None else lock_dir
    try:
        pid = int((lock_dir / "pid").read_text(encoding="ascii").strip() or "0")
    except (OSError, ValueError):
        return lock_dir.is_dir()   # older updaters write no PID: the directory alone counts
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True   # exists, owned by someone else
    return True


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

    # One update at a time, also when two admins (or two taps) start one (v2.32.0).
    _UPDATE_GUARD = threading.Lock()
    _update_error = ""   # why the last update of this run failed (shown by the Mini App)

    def _claim_update(self) -> bool:
        """Reserve the right to start an update; False when one is already starting or running."""
        with self._UPDATE_GUARD:
            claimed_at = float(getattr(self, "_update_claimed_at", float("-inf")))
            if time.monotonic() - claimed_at < UPDATE_CLAIM_SEC or _updater_running():
                return False
            self._update_claimed_at = time.monotonic()
            return True

    def _release_update_claim(self) -> None:
        with self._UPDATE_GUARD:
            self._update_claimed_at = float("-inf")

    def _pause(self, seconds: float) -> bool:
        """Wait; True when the bot is shutting down meanwhile."""
        event = getattr(self, "_shutdown_event", None)
        if event is None:
            time.sleep(seconds)
            return False
        return bool(event.wait(seconds))

    def send_pending_update_report(self, qbt_ver: str = "") -> None:
        """Send a post-restart update completion report if /update triggered this restart.

        The request stays in state.json until the report was sent: when Telegram cannot be reached at
        start-up it is tried again in the background.
        """
        if self._state is None:
            return
        result = _read_update_result(remove=True)
        pending = self._state.get("pending_update_report")
        if not isinstance(pending, dict):
            return
        chat_id = pending.get("chat_id")
        if not isinstance(chat_id, int):
            self._state.set("pending_update_report", None, durable=True)
            return
        if isinstance(result, dict):
            if result.get("status") == "rolled_back":
                self._update_error = str(result.get("error") or "rolled back")[:200]
            pending["result"] = result
            self._state.set("pending_update_report", pending, durable=True)
        if self._deliver_update_report(chat_id, pending, qbt_ver):
            return
        threading.Thread(target=self._retry_update_report, args=(chat_id, pending, qbt_ver),
                         name="qbot-update-report", daemon=True).start()

    def _deliver_update_report(self, chat_id: int, pending: dict[str, Any], qbt_ver: str) -> bool:
        with self._tr.for_user(chat_id):
            sent = self._send_update_report(chat_id, pending, pending.get("result"), qbt_ver)
        if sent and self._state is not None:
            self._state.set("pending_update_report", None, durable=True)
        return sent

    def _retry_update_report(self, chat_id: int, pending: dict[str, Any], qbt_ver: str) -> None:
        for _ in range(REPORT_RETRIES):
            if self._pause(REPORT_RETRY_SEC):
                return
            if self._deliver_update_report(chat_id, pending, qbt_ver):
                return

    def _send_update_report(self, chat_id: int, pending: dict[str, Any], result: Any, qbt_ver: str) -> bool:
        """Send the report of the update (or rollback) that ended with this start. False when Telegram
        could not be reached (try again later); True when sent, or when Telegram refused it for good
        (for example the admin blocked the bot)."""
        status = str(result.get("status") or "") if isinstance(result, dict) else ""
        # v2.41.6 (A4): Update + Home side by side on one row instead of stacked.
        mk = {"inline_keyboard": [[
            {"text": f"⬆️ {self._tr.t('menu_btn_update')}", "callback_data": "up:ck"},
            {"text": "🏠", "callback_data": "mn:new"},
        ]]}
        from_ver = str(pending.get("from_version") or "?").lstrip("vV")
        if status == "rolled_back" and isinstance(result, dict):
            text = self._tr.t(
                "update_rolled_back",
                current=f"v{escape_html(self._app_version)}",
                error=escape_html(str(result.get("error") or "—")[:200]),
            )
        elif status == "manual_rollback":
            text = self._tr.t("update_rollback_report", old_ver=f"v{escape_html(from_ver)}",
                              new_ver=f"v{escape_html(self._app_version)}", qbt_ver=escape_html(qbt_ver or "—"))
        else:
            started_ts = float(pending.get("started_at") or time.time())
            text = self._tr.t(
                "update_report_msg",
                old_ver=f"v{escape_html(from_ver)}",
                new_ver=f"v{escape_html(self._app_version)}",
                started=escape_html(str(pending.get("started_str") or "—")),
                finished=escape_html(datetime.now().strftime("%d.%m.%Y %H:%M:%S")),
                elapsed=format_duration(max(1, int(round(time.time() - started_ts))), 2),
                qbt_ver=escape_html(qbt_ver or "—"),
            )
        if not pending.get("kept"):   # once, however often Telegram has to be asked
            pending["kept"] = True
            notices.LOG.add(text, False, "upd")
        try:
            self._send_msg(chat_id, text, reply_markup=mk)
        except TelegramNetworkError as exc:
            self._logger.warning("Could not send the update report to %s yet: %s", chat_id, exc)
            return False   # tried again later
        except TelegramAPIError as exc:
            if exc.error_code == 429 or exc.error_code >= 500:
                self._logger.warning("Could not send the update report to %s yet: %s", chat_id, exc)
                return False
            self._logger.warning("Gave up sending the update report to %s: %s", chat_id, exc)
        except TelegramError as exc:
            self._logger.warning("Gave up sending the update report to %s: %s", chat_id, exc)
        return True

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
        # Entware packages merged into the Update panel (v2.41.6, C1): status line + entry to the opkg
        # check/upgrade (which is PIN-gated, C3). Everything is controlled from this one place.
        opk = self._cache_get("opkg_cache")
        if opk is None or opk.get("supported", True):
            if opk is None or not opk.get("ok", True):
                text += "\n\n" + self._tr.t("upd_entware_unknown")
            elif int(opk.get("count", 0)) > 0:
                text += "\n\n" + self._tr.t("upd_entware_some", count=int(opk["count"]))
            else:
                text += "\n\n" + self._tr.t("upd_entware_none")
            rows.append([{"text": f"📦 {self._tr.t('menu_btn_opkg')}", "callback_data": "op:ck"}])
        rows.append([self._btn_back("hb:sy"), self._btn_refresh("up:ck"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _whats_new_items(self, tag: str) -> list[tuple[str, list[str]]]:
        """Highlights of every release between the running version and `tag` (from the CHANGELOG.md of
        that tag). Read once per version; when GitHub cannot be reached it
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
        return groups

    def _whats_new_block(self, tag: str) -> str:
        """The highlights as chat text, with a link to the release."""
        groups = self._whats_new_items(tag)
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
        # Full fingerprint (the template wraps it in <code>, so it is tap-to-copy) — v2.36 no longer truncates.
        fps = ", ".join(fingerprint(k) for k in keys[:3])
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

    def _watch_update_result(self, chat_id: int, started: float | None = None) -> None:
        """Report an update that ended (failed) before the bot restarted.

        "busy" (another update was already running, v2.32.0) is not a failure: that update goes on and
        its report comes after the restart, so the pending report is kept. Results older than this
        update are ignored.
        """
        since = (time.time() if started is None else started) - 5
        for _ in range(180):
            if self._pause(2):
                return
            res = _read_update_result(remove=False)
            if not res or res.get("status") not in ("failed", "busy"):
                continue
            try:
                written = float(res.get("time") or 0)
            except (TypeError, ValueError):
                written = 0.0
            if written and written < since:
                continue   # left over from an earlier run
            _read_update_result(remove=True)
            busy = res.get("status") == "busy" or "already running" in str(res.get("error") or "")
            if busy:
                text = self._tr.t("update_busy")
            else:
                self._update_error = str(res.get("error") or "failed")[:200]
                self._release_update_claim()
                if self._state is not None:
                    self._state.set("pending_update_report", None, durable=True)
                text = self._tr.t(
                    "update_failed",
                    current=f"v{escape_html(self._app_version)}",
                    error=escape_html(str(res.get("error") or "—")[:200]),
                )
            try:
                self._send_msg(chat_id, text, reply_markup=nb.with_nav(self._tr, [nb.UPDATE]))
            except TelegramError as exc:
                self._logger.warning("Failed to send update failure notice: %s", exc)
            return

    def _trigger_self_update(self, chat_id: int, msg_id: int, rollback: bool = False, claimed: bool = False) -> None:
        """Start deploy/qbot_update.sh. `claimed`: the caller already reserved the update (_claim_update)."""
        if not claimed and not self._claim_update():
            self._update_msg(chat_id, msg_id, self._tr.t("update_busy"), reply_markup=nb.with_nav(self._tr, [nb.UPDATE]))
            return
        try:
            started = self._start_updater(chat_id, msg_id, rollback)
        except BaseException:
            self._release_update_claim()
            raise
        if not started:
            self._release_update_claim()

    def _update_blocker(self, rollback: bool) -> str:
        """Why an update cannot start now (text for the admin), "" when it can. Finds the release first."""
        if not _ENTWARE_INIT_SCRIPT.exists():
            return self._tr.t("update_unsupported")
        if not _git_update_supported():
            # Installs without git cannot verify the release signature: no unverified update is ever run.
            return self._tr.t("update_needs_git")
        if rollback:
            return ""

        def failed(error: str) -> str:
            return self._tr.t("update_failed", current=f"v{escape_html(self._app_version)}", error=escape_html(error))
        tag = self._latest_tag
        if not is_release_tag(tag, allow_pre=True):
            tag, err = self._fetch_latest_github_version()
            if not is_release_tag(tag, allow_pre=True):
                return failed(err or self._tr.t("upd_err_invalid_tag", tag=str(tag)))
            self._latest_tag = tag
        # Downgrade protection: "Reinstall" never switches to an older version.
        if version_key(str(tag)) < version_key(self._app_version):
            return failed(self._tr.t("upd_err_downgrade", tag=str(tag), current=f"v{self._app_version}"))
        return ""

    def _spawn_updater(self, chat_id: int, rollback: bool) -> str:
        """Run deploy/qbot_update.sh; its report goes to `chat_id` after the restart. "" or the error."""
        started_at = time.time()
        if self._state is not None:
            self._state.set(
                "pending_update_report",
                {
                    "chat_id": int(chat_id),
                    "from_version": self._app_version,
                    "started_at": started_at,
                    "started_str": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
                },
                durable=True,
            )
        try:
            _UPDATE_RESULT_FILE.unlink()
        except OSError:
            pass
        cmd = ["sh", str(_UPDATER_SCRIPT), "rollback" if rollback else "update", "-" if rollback else str(self._latest_tag), str(_BASE_DIR)]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            if self._state is not None:
                self._state.set("pending_update_report", None, durable=True)
            return str(exc)
        self._update_error = ""
        threading.Thread(target=self._lang_bound(self._watch_update_result), args=(int(chat_id), started_at),
                         name="qbot-update-watch", daemon=True).start()
        return ""

    def _start_updater(self, chat_id: int, msg_id: int, rollback: bool) -> bool:
        problem = self._update_blocker(rollback)
        if problem:
            self._update_msg(chat_id, msg_id, problem)
            return False
        self._update_msg(chat_id, msg_id, self._tr.t("update_rollback_running" if rollback else "update_running"))
        error = self._spawn_updater(chat_id, rollback)
        if error:
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(error)))
        return not error
