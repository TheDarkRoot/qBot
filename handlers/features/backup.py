"""Backup and restore: torrent export, safe and encrypted full backups."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.backup_crypto import InsufficientMemoryError, describe_kdf
from core.config import ConfigError
from core.formatters import format_size
from handlers.features._shared import FeatureBase
from monitor.backup_ops import (
    MIN_BACKUP_PASSWORD_LEN,
    build_encrypted_backup,
    build_full_bot_backup,
    decrypt_backup_document,
    parse_backup_document,
    restore_full_bot_backup,
    restore_torrents_from_backup,
)
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class BackupMixin(FeatureBase):
    """Backup and restore: torrent export, safe and encrypted full backups."""

    _accounts: Any = None   # core.webui_store.WebUiStore, attached by the WebUI

    def render_backup_panel(self) -> tuple[str, dict[str, Any]]:
        text = f"{self._tr.t('bk_panel_msg')}\n\n{self._tr.t('bk_modes_info')}"
        rows = [
            [{"text": f"📋 {self._tr.t('btn_bk_torrents')}", "callback_data": "bk:ex"}],
            [{"text": f"🛡️ {self._tr.t('btn_bk_full_masked')}", "callback_data": "bk:fb"}],
            [{"text": f"🔒 {self._tr.t('btn_bk_full_enc')}", "callback_data": "bk:fe"}],
            [{"text": f"🗓 {self._tr.t('btn_bk_weekly')}", "callback_data": "ab:m"}],
        ]
        if self._accounts is not None and not self._accounts.empty:
            on = self._tr.t("on_label" if self._backs_up_accounts() else "off_label")
            rows.append([{"text": f"👥 {self._tr.t('btn_bk_accounts', status=on)}", "callback_data": "bk:wu"}])
        rows += [
            [self._btn_back("cf:c:mnt"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _backs_up_accounts(self) -> bool:
        return self._cfg_section("auto_backup").get("accounts") is True

    def _restore_accounts(self, parsed: dict[str, Any], keep: str = "") -> None:
        """The WebUI's accounts out of the backup, in place of those here (`keep`: the session that asks)."""
        if self._accounts is not None and parsed.get("accounts"):
            self._accounts.replace(parsed["accounts"], keep)
            ui = getattr(self._web_control, "ui", None)
            if ui is not None:
                ui.sync()

    def _send_full_backup_bg(self, chat_id: int) -> None:
        cfg_path = self._config_path or Path("config.json")
        st_path = cfg_path.parent / "state.json"
        fn, content = build_full_bot_backup(cfg_path, st_path, app_version=self._app_version, masked=True)
        res = self._tg.send_document(
            chat_id=chat_id,
            filename=fn,
            content=content,
            caption=self._tr.t("bk_masked_caption", size=format_size(len(content))),
        )
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, res["message_id"])

    def _send_encrypted_backup_bg(self, chat_id: int, panel_msg_id: int, password: str) -> None:
        cfg_path = self._config_path or Path("config.json")
        st_path = cfg_path.parent / "state.json"
        fn, content = build_encrypted_backup(cfg_path, st_path, password, app_version=self._app_version)
        res = self._tg.send_document(
            chat_id=chat_id,
            filename=fn,
            content=content,
            caption=self._encrypted_caption(content),
        )
        if isinstance(res, dict) and res.get("message_id"):
            self._track_msg(chat_id, res["message_id"])
        t, mk = self.render_backup_panel()
        self._update_msg(chat_id, panel_msg_id, t, reply_markup=mk)

    def _encrypted_caption(self, content: bytes) -> str:
        caption = self._tr.t("bk_enc_caption", size=format_size(len(content)))
        try:
            kdf = dict(json.loads(content.decode("utf-8")).get("kdf") or {})
            caption += "\n" + self._tr.t("bk_kdf_line", kdf=describe_kdf(kdf))
        except (ValueError, KeyError, TypeError):
            pass
        return caption

    def _send_full_preview(self, chat_id: int, bid: str, filename: str, parsed: dict[str, Any], msg_id: int | None = None) -> None:
        text = self._tr.t(
            "bk_full_preview",
            filename=escape_html(filename),
            version=escape_html(parsed["app_version"]),
            date=escape_html(parsed["exported_at"]),
        )
        if parsed.get("masked"):
            text += "\n\n" + self._tr.t("bk_masked_note")
        rows = [[{"text": f"⚠️ {self._tr.t('btn_bk_restore_full')}", "callback_data": f"bk:ib:{bid}"}]]
        if parsed.get("accounts") and self._accounts is not None:
            text += "\n\n" + self._tr.t("bk_accounts_note", names=escape_html(", ".join(u["name"] for u in parsed["accounts"])))
            rows.append([{"text": f"⚠️ {self._tr.t('btn_bk_restore_accounts')}", "callback_data": f"bk:ib:{bid}:a"}])
        mk = {"inline_keyboard": [*rows, [{"text": "❌", "callback_data": f"bk:cx:{bid}"}]]}
        if msg_id:
            self._update_msg(chat_id, msg_id, text, reply_markup=mk)
        else:
            self._send_msg(chat_id, text, reply_markup=mk)

    def handle_json_backup_document(
        self, chat_id: int, user_id: int, filename: str, content: bytes
    ) -> None:
        parsed = parse_backup_document(content)
        if parsed["kind"] == "invalid":
            self._send_msg(chat_id, self._tr.t("bk_invalid", error=escape_html(parsed["error"])))
            return

        bid = uuid.uuid4().hex[:6]
        with self._lock:
            if len(self._pending_backups) >= 5:
                oldest = min(self._pending_backups, key=lambda k: self._pending_backups[k]["created_at"])
                del self._pending_backups[oldest]
            self._pending_backups[bid] = {
                "user_id": user_id,
                "filename": filename,
                "parsed": parsed,
                "created_at": time.monotonic(),
            }

        if parsed["kind"] == "torrents_export":
            text = self._tr.t(
                "bk_torrents_preview",
                filename=escape_html(filename),
                count=parsed["count"],
                date=escape_html(parsed["exported_at"]),
            )
            mk = {
                "inline_keyboard": [
                    [{"text": f"🚀 {self._tr.t('btn_bk_imp_start')}", "callback_data": f"bk:it:{bid}:0"}],
                    [{"text": f"⏸ {self._tr.t('btn_bk_imp_paused')}", "callback_data": f"bk:it:{bid}:1"}],
                    [{"text": "❌", "callback_data": f"bk:cx:{bid}"}],
                ]
            }
            self._send_msg(chat_id, text, reply_markup=mk)
        elif parsed["kind"] == "bot_encrypted":
            mk = {"inline_keyboard": [[{"text": "❌", "callback_data": f"bk:cx:{bid}"}]]}
            mid = self._send_msg(
                chat_id,
                self._tr.t(
                    "bk_enc_detected",
                    filename=escape_html(filename),
                    version=escape_html(parsed["app_version"]),
                    date=escape_html(parsed["exported_at"]),
                ),
                reply_markup=mk,
            )
            if mid:
                self._set_pending(chat_id, user_id, "bk:dec", mid, {"bid": bid, "tries": 0})
        else:
            self._send_full_preview(chat_id, bid, filename, parsed)

    def _run_torrents_import_bg(
        self, chat_id: int, msg_id: int, bid: str, start_paused: bool
    ) -> None:
        with self._lock:
            entry = self._pending_backups.pop(bid, None)
        if not entry:
            return
        self._update_msg(chat_id, msg_id, self._tr.t("bk_imp_running"))
        res = restore_torrents_from_backup(
            self._qbt,
            entry["parsed"],
            default_save_path=self._default_save_path,
            start_paused=start_paused,
        )
        text = self._tr.t(
            "bk_imp_done",
            total=res["total"],
            added=res["added"],
            skipped=res["skipped"],
            failed=res["failed"],
        )
        if res["errors"]:
            text += "\n\n<code>" + escape_html("\n".join(res["errors"])) + "</code>"
        mk = {"inline_keyboard": [[{"text": "🏠", "callback_data": "mn:new"}]]}
        self._update_msg(chat_id, msg_id, text, reply_markup=mk)

    def _cb_bk(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            t, mk = self.render_backup_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "ex":
            self._ack(cb_id, self._tr.t("export_preparing"))
            self._run_bg(self._send_export_backup, chat_id)
        elif sub == "fb":
            self._ack(cb_id, self._tr.t("export_preparing"))
            self._run_bg(self._send_full_backup_bg, chat_id)
        elif sub == "fe":
            self._set_pending(chat_id, user_id, "bk:pw", msg_id, {"uid": user_id})
            mk = {"inline_keyboard": [[self._btn_cancel("bk:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("bk_pw_prompt", min_len=MIN_BACKUP_PASSWORD_LEN), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "wu":
            try:
                self._settings.save({("auto_backup", "accounts"): not self._backs_up_accounts()})
            except ConfigError as exc:
                self._ack(cb_id, str(exc)[:180], alert=True)
                return
            t, mk = self.render_backup_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "cx" and len(parts) >= 3:
            with self._lock:
                self._pending_backups.pop(parts[2], None)
            self._update_msg(chat_id, msg_id, self._tr.t("bk_cancelled"))
            self._ack(cb_id)
        elif sub == "it" and len(parts) >= 4:
            bid, paused = parts[2], (parts[3] == "1")
            with self._lock:
                exists = bid in self._pending_backups
            if not exists:
                self._ack(cb_id, self._tr.t("bk_expired"), alert=True)
                return
            self._ack(cb_id, self._tr.t("bk_imp_running"))
            self._run_bg(self._run_torrents_import_bg, chat_id, msg_id, bid, paused)
        elif sub == "ib" and len(parts) >= 3:
            bid = parts[2]
            with self._lock:
                entry = self._pending_backups.pop(bid, None)
            if not entry:
                self._ack(cb_id, self._tr.t("bk_expired"), alert=True)
                return
            cfg_p = self._config_path or Path("config.json")
            res = restore_full_bot_backup(entry["parsed"], cfg_p, cfg_p.parent / "state.json", requester_id=int(user_id))
            if res["ok"]:
                self._keep_restored_state(entry["parsed"])
                if parts[3:] == ["a"]:
                    self._restore_accounts(entry["parsed"])
                self._update_msg(chat_id, msg_id, self._tr.t("bk_full_done"))
                self._ack(cb_id, self._tr.t("settings_saved"))
            else:
                self._ack(cb_id, res["error"][:180], alert=True)

    def _keep_restored_state(self, parsed: dict[str, Any]) -> None:
        """The restored state.json counts from the next start: this run must not write its own over it."""
        if self._state is not None and isinstance(parsed.get("state"), dict) and parsed["state"]:
            self._state.freeze()

    def _input_bk(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "bk:pw":
            if cancelled:
                t, mk = self.render_backup_panel()
                self._update_msg(chat_id, panel_msg_id, t, reply_markup=mk)
                return
            if len(val) < MIN_BACKUP_PASSWORD_LEN:
                uid = int(meta.get("uid") or 0)
                self._set_pending(chat_id, uid, "bk:pw", panel_msg_id, {"uid": uid})
                mk = {"inline_keyboard": [[self._btn_cancel("bk:m")]]}
                self._update_msg(
                    chat_id,
                    panel_msg_id,
                    f"{self._tr.t('bk_pw_short', min_len=MIN_BACKUP_PASSWORD_LEN)}\n\n{self._tr.t('bk_pw_prompt', min_len=MIN_BACKUP_PASSWORD_LEN)}",
                    reply_markup=mk,
                )
                return
            self._update_msg(chat_id, panel_msg_id, self._tr.t("bk_encrypting"))
            self._run_bg(self._send_encrypted_backup_bg, chat_id, panel_msg_id, val)
            return

        if field == "bk:dec":
            bid = str(meta.get("bid") or "")
            with self._lock:
                entry = self._pending_backups.get(bid)
            if cancelled or not entry:
                with self._lock:
                    self._pending_backups.pop(bid, None)
                self._update_msg(chat_id, panel_msg_id, self._tr.t("bk_cancelled" if cancelled else "bk_expired"))
                return
            self._update_msg(chat_id, panel_msg_id, self._tr.t("bk_decrypting"))
            try:
                inner = decrypt_backup_document(entry["parsed"], val)
            except InsufficientMemoryError as exc:  # not a wrong password: no attempt is used up
                self._set_pending(chat_id, int(entry["user_id"]), "bk:dec", panel_msg_id, dict(meta))
                mk = {"inline_keyboard": [[self._btn_cancel(f"bk:cx:{bid}")]]}
                self._update_msg(chat_id, panel_msg_id, self._tr.t("bk_dec_nomem", error=escape_html(str(exc)[:200])), reply_markup=mk)
                return
            except ValueError:
                tries = int(meta.get("tries") or 0) + 1
                left = 5 - tries
                if left <= 0:
                    with self._lock:
                        self._pending_backups.pop(bid, None)
                    self._update_msg(chat_id, panel_msg_id, self._tr.t("bk_dec_failed"))
                    return
                self._set_pending(chat_id, int(entry["user_id"]), "bk:dec", panel_msg_id, {"bid": bid, "tries": tries})
                mk = {"inline_keyboard": [[{"text": "❌", "callback_data": f"bk:cx:{bid}"}]]}
                self._update_msg(chat_id, panel_msg_id, self._tr.t("bk_dec_wrong", left=left), reply_markup=mk)
                return
            with self._lock:
                entry["parsed"] = inner
                entry["created_at"] = time.monotonic()
            self._send_full_preview(chat_id, bid, str(entry.get("filename") or ""), inner, msg_id=panel_msg_id)
            return
