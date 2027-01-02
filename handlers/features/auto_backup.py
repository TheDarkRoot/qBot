"""Weekly encrypted backup panel: day, time and the backup password (only a derived key is stored)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.backup_crypto import MIN_PASSWORD_LEN, BackupCryptoError, describe_kdf, make_key_record, parse_key_record
from handlers.features._shared import _HHMM_RE, _WEEKDAY_KEYS, FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class AutoBackupMixin(FeatureBase):
    """Weekly encrypted backup panel: day, time and the backup password (only a derived key is stored)."""

    def _ab_cfg(self) -> dict[str, Any]:
        auto = self._automation
        return auto.get_auto_backup_config() if auto is not None else self._cfg_section("auto_backup")

    def render_auto_backup_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        cfg = self._ab_cfg()
        try:
            key_lbl = t("ab_key_set_lbl", kdf=escape_html(describe_kdf(parse_key_record(cfg["key"])[0]))) if cfg["key"] else t("ab_key_none")
        except BackupCryptoError:
            key_lbl = t("ab_key_none")
        last = str(self._state.get("auto_backup_last_sent") or "") if self._state is not None else ""
        text = t(
            "ab_panel_msg",
            status=t("on_label" if cfg["enabled"] and cfg["key"] else "off_label"),
            day=t(_WEEKDAY_KEYS[int(cfg["weekday"]) % 7]),
            time=cfg["time"],
            keyinfo=key_lbl,
            last=escape_html(last) or "—",
        )
        if banner:
            text = f"{banner}\n\n{text}"
        on = bool(cfg["enabled"] and cfg["key"])
        rows: list[list[dict[str, str]]] = [
            [{"text": f"{'🗓' if on else '⏸'} {t('btn_ab_toggle')}: {t('on_label' if on else 'off_label')}", "callback_data": "ab:tg"}],
            [
                {"text": f"📅 {t(_WEEKDAY_KEYS[int(cfg['weekday']) % 7])}", "callback_data": "ab:dy"},
                {"text": f"🕒 {cfg['time']}", "callback_data": "ab:tm"},
            ],
            [{"text": f"🔑 {t('btn_ab_password')}", "callback_data": "ab:pw"}],
        ]
        if cfg["key"]:
            rows.append([{"text": f"📤 {t('btn_ab_now')}", "callback_data": "ab:now"}])
        rows.append([self._btn_back("bk:m"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _ab_redraw(self, cb_id: str, chat_id: int, msg_id: int, banner: str = "", toast: str | None = None) -> None:
        text, markup = self.render_auto_backup_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _cb_ab(self, ctx: CallbackCtx) -> None:
        t = self._tr.t
        cfg = self._ab_cfg()
        sub = ctx.sub
        if sub == "tg":
            if not cfg["key"]:
                self._ack(ctx.cb_id, t("ab_need_key"), alert=True)
                return
            self._save_cfg({("auto_backup", "enabled"): not cfg["enabled"]})
            self._ab_redraw(ctx.cb_id, ctx.chat_id, ctx.msg_id, toast=t("settings_saved"))
        elif sub == "dy":
            self._save_cfg({("auto_backup", "weekday"): (int(cfg["weekday"]) + 1) % 7})
            self._ab_redraw(ctx.cb_id, ctx.chat_id, ctx.msg_id)
        elif sub in ("tm", "pw"):
            field, prompt = ("ab:tm", t("ab_prompt_time")) if sub == "tm" else ("ab:pw", t("ab_prompt_pw", min_len=MIN_PASSWORD_LEN))
            self._set_pending(ctx.chat_id, ctx.user_id, field, ctx.msg_id)
            self._update_msg(ctx.chat_id, ctx.msg_id, prompt, reply_markup={"inline_keyboard": [[self._btn_cancel("ab:m")]]})
            self._ack(ctx.cb_id)
        elif sub == "now":
            if self._automation is None or not cfg["key"]:
                self._ack(ctx.cb_id, t("ab_need_key"), alert=True)
                return
            self._ack(ctx.cb_id, t("export_preparing"))
            self._run_bg(self._ab_send_now_bg, ctx.chat_id, ctx.msg_id)
        else:
            self._ab_redraw(ctx.cb_id, ctx.chat_id, ctx.msg_id)

    def _ab_send_now_bg(self, chat_id: int, msg_id: int) -> None:
        ok = bool(self._automation and self._automation.send_auto_backup_now(chat_id=chat_id))
        text, markup = self.render_auto_backup_panel(self._tr.t("ab_sent" if ok else "ab_send_failed"))
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _ab_set_key_bg(self, chat_id: int, msg_id: int, password: str) -> None:
        try:
            record = make_key_record(password)
        except BackupCryptoError as exc:
            text, markup = self.render_auto_backup_panel(self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180])))
        else:
            self._save_cfg({("auto_backup", "key"): record, ("auto_backup", "enabled"): True})
            text, markup = self.render_auto_backup_panel(self._tr.t("ab_key_saved"))
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _input_ab(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if cancelled:
            text, markup = self.render_auto_backup_panel()
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return
        if field == "ab:tm":
            m = _HHMM_RE.match(val)
            if not m:
                raise ValueError(self._tr.t("err_hhmm", example="04:30"))
            self._save_cfg({("auto_backup", "time"): f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"})
            text, markup = self.render_auto_backup_panel(self._tr.t("settings_saved"))
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        elif field == "ab:pw":
            if len(val) < MIN_PASSWORD_LEN:
                raise ValueError(self._tr.t("bk_pw_short", min_len=MIN_PASSWORD_LEN))
            self._update_msg(chat_id, panel_msg_id, self._tr.t("ab_deriving"))
            self._run_bg(self._ab_set_key_bg, chat_id, panel_msg_id, val)
