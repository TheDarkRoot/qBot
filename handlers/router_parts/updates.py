"""Guncelleme: GitHub surum kontrolu, guvenli /update, geri donus ve raporlar."""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core import notify_buttons as nb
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

_TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+$")

def _git_update_supported() -> bool:
    """Git ile kurulmus Entware kurulumu ve guvenli guncelleyici mevcut mu?"""
    search_path = os.pathsep.join(["/opt/bin", "/opt/sbin", os.environ.get("PATH", ""), "/usr/bin", "/bin"])
    return (
        _ENTWARE_INIT_SCRIPT.exists()
        and (_BASE_DIR / ".git").is_dir()
        and _UPDATER_SCRIPT.is_file()
        and shutil.which("git", path=search_path) is not None
    )


def _read_update_result(remove: bool = False) -> Optional[Dict[str, Any]]:
    """qbot_update.sh tarafindan yazilan sonuc dosyasini oku (istege bagli sil)."""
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


def _parse_semver(ver: str) -> Tuple[int, ...]:
    nums: List[int] = []
    for part in str(ver or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            nums.append(int(digits))
        else:
            break
    return tuple(nums) if nums else (0, 0, 0)




class UpdateMixin(RouterContext):
    """Guncelleme: GitHub surum kontrolu, guvenli /update, geri donus ve raporlar."""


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
        elapsed_sec = max(1, int(round(time.time() - started_ts)))
        mins, secs = divmod(elapsed_sec, 60)
        elapsed_str = f"{mins}m {secs}s" if mins > 0 else f"{secs}s"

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

    def _fetch_latest_github_version(self) -> Tuple[Optional[str], str]:
        """Release ve tag listesinin IKISINI de sorgula, en yuksek gecerli surumu don.

        Eski bir "Latest Release" (orn. v2.6.0) daha yeni bir tag'i (v2.7.x)
        gizleyemez; sadece vX.Y.Z bicimindeki tag'ler dikkate alinir.
        """
        ctx = ssl.create_default_context()
        headers = {"User-Agent": f"qbot/{self._app_version}", "Accept": "application/vnd.github+json"}
        candidates: List[str] = []
        last_err = ""
        for url in (
            f"https://api.github.com/repos/{self._github_repo}/releases/latest",
            f"https://api.github.com/repos/{self._github_repo}/tags?per_page=100",
        ):
            req = urllib.request.Request(url=url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    last_err = f"HTTP {exc.code}"
                continue
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_err = str(exc)[:140]
                continue
            if isinstance(data, dict) and data.get("tag_name"):
                candidates.append(str(data["tag_name"]).strip())
            elif isinstance(data, list):
                candidates.extend(str(x.get("name", "")).strip() for x in data if isinstance(x, dict) and x.get("name"))
        valid = [c for c in candidates if _TAG_RE.match(c)]
        if valid:
            return max(valid, key=_parse_semver), ""
        return None, last_err or "No tags/releases found"

    def _render_update_panel(self) -> Tuple[str, Dict[str, Any]]:
        latest_tag, err = self._fetch_latest_github_version()
        self._record_update_check(latest_tag, err)  # elle kontrol de ana paneli gunceller
        if latest_tag and _TAG_RE.match(latest_tag):
            self._latest_tag = latest_tag
        cur_display = f"v{self._app_version}"
        has_entware = _ENTWARE_INIT_SCRIPT.exists()
        rows: List[List[Dict[str, str]]] = []
        if latest_tag is None:
            text = self._tr.t("update_check_fail", current=cur_display, error=escape_html(err))
        elif _parse_semver(latest_tag) > _parse_semver(self._app_version):
            text = self._tr.t("update_available", current=cur_display, latest=escape_html(latest_tag))
            if has_entware:
                rows.append([{"text": f"⬆️ {self._tr.t('btn_update_now')}", "callback_data": "up:go"}])
        else:
            text = self._tr.t("update_up_to_date", current=cur_display, latest=escape_html(latest_tag))
            if has_entware:
                rows.append([{"text": f"♻️ {self._tr.t('btn_update_reinstall')}", "callback_data": "up:go"}])
        if _git_update_supported():
            text += "\n\n" + self._signing_status_line()
        if _git_update_supported() and _UPDATE_PREV_FILE.is_file():
            rows.append([{"text": f"↩️ {self._tr.t('btn_update_rollback')}", "callback_data": "up:rb"}])
        rows.append([{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "hb:sy"}, {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "up:ck"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}])
        return text, {"inline_keyboard": rows}

    def _signing_status_line(self) -> str:
        """Guncelleme panelinde: surum imzasi dogrulaniyor mu, hangi anahtarla?"""
        keys = load_allowed_signers(_BASE_DIR / "deploy" / "allowed_signers")
        if not keys:
            return self._tr.t("upd_sig_off")
        fps = ", ".join(fingerprint(k)[:19] + "…" for k in keys[:3])
        return self._tr.t("upd_sig_on", fp=escape_html(fps))

    def _send_update_check(self, chat_id: int, msg_id: Optional[int], cb_id: Optional[str] = None) -> None:
        text, markup = self._render_update_panel()
        if msg_id is not None:
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        else:
            self._send_panel(chat_id, text, reply_markup=markup)
        if cb_id is not None:
            self._tg.answer_callback_query(cb_id, text=self._tr.t("callback_refreshed"))

    def _render_rollback_confirm(self) -> Tuple[str, Dict[str, Any]]:
        target = "—"
        try:
            target = _UPDATE_PREV_FILE.read_text(encoding="utf-8").strip()[:10] or "—"
        except OSError:
            pass
        text = self._tr.t("update_rollback_confirm", current=f"v{escape_html(self._app_version)}", target=escape_html(target))
        markup = {
            "inline_keyboard": [
                [{"text": f"↩️ {self._tr.t('btn_update_rollback_confirm')}", "callback_data": "up:rbok"}],
                [{"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "up:ck"}, {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}],
            ]
        }
        return text, markup

    def _watch_update_result(self, chat_id: int) -> None:
        """Bot yeniden baslamadan once biten (basarisiz) guncellemeyi bildir."""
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
        git_mode = _git_update_supported()
        if rollback and not git_mode:
            self._update_msg(chat_id, msg_id, self._tr.t("update_unsupported"))
            return

        tag = self._latest_tag
        if git_mode and not rollback and not (tag and _TAG_RE.match(tag)):
            tag, err = self._fetch_latest_github_version()
            if not (tag and _TAG_RE.match(tag)):
                self._update_msg(
                    chat_id,
                    msg_id,
                    self._tr.t("update_failed", current=f"v{escape_html(self._app_version)}", error=escape_html(err or f"Invalid tag: {tag}")),
                )
                return
            self._latest_tag = tag

        # Surum dusurme korumasi: "Yeniden Kur" asla daha eski bir surume gecmez.
        if git_mode and not rollback and _parse_semver(str(tag)) < _parse_semver(self._app_version):
            self._update_msg(
                chat_id,
                msg_id,
                self._tr.t(
                    "update_failed",
                    current=f"v{escape_html(self._app_version)}",
                    error=escape_html(f"Downgrade blocked: {tag} is older than v{self._app_version}"),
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
            )
        self._update_msg(chat_id, msg_id, self._tr.t("update_rollback_running" if rollback else "update_running"))

        if git_mode:
            try:
                _UPDATE_RESULT_FILE.unlink()
            except OSError:
                pass
            cmd = ["sh", str(_UPDATER_SCRIPT), "rollback" if rollback else "update", "-" if rollback else str(tag), str(_BASE_DIR)]
        else:
            # Eski yontem (git olmayan kurulumlar): install.sh ile main dalini kur.
            script = (
                "sleep 2; export SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt; "
                f"curl -fsSL \"https://raw.githubusercontent.com/{self._github_repo}/main/install.sh?t=$(date +%s)\" | sh; "
                "find /opt/share/qbot -name '__pycache__' -type d -exec rm -rf {} +; /opt/etc/init.d/S99qbot restart"
            )
            cmd = ["sh", "-c", script]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            if self._state is not None:
                self._state.set("pending_update_report", None)
            self._send_msg(chat_id, self._tr.t("api_error", error=escape_html(str(exc))))
            return
        if git_mode:
            threading.Thread(target=self._watch_update_result, args=(int(chat_id),), name="qbot-update-watch", daemon=True).start()
