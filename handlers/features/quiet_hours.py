"""Quiet hours (silent routine notifications)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from handlers.features._shared import _HHMM_RE, FeatureBase

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class QuietHoursMixin(FeatureBase):
    """Quiet hours (silent routine notifications)."""

    def render_quiet_panel(self) -> tuple[str, dict[str, Any]]:
        auto = self._automation
        cfg = auto.get_quiet_config() if auto is not None else self._cfg_section("quiet_hours")
        is_now = auto.is_quiet_now() if auto is not None else False
        text = self._tr.t(
            "qh_panel_msg",
            state=self._tr.t("on_label" if cfg["enabled"] else "off_label"),
            start=cfg["start"],
            end=cfg["end"],
            now_status=self._tr.t("qh_now_active" if is_now else "qh_now_inactive"),
        )
        rows = [
            [{"text": f"{'🌙' if cfg['enabled'] else '🔔'} {self._tr.t('settings_btn_quiet')}: {self._tr.t('on_label' if cfg['enabled'] else 'off_label')}", "callback_data": "qh:tg"}],
            [
                {"text": f"🕒 {self._tr.t('btn_qh_start')}: {cfg['start']}", "callback_data": "qh:st"},
                {"text": f"🌅 {self._tr.t('btn_qh_end')}: {cfg['end']}", "callback_data": "qh:en"},
            ],
            [self._btn_back("cf:c:ntf"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _cb_qh(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        auto = self._automation
        if sub == "m":
            t, mk = self.render_quiet_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "tg":
            cur = auto.get_quiet_config() if auto is not None else self._cfg_section("quiet_hours")
            nv = not bool(cur["enabled"])
            self._save_cfg({("quiet_hours", "enabled"): nv})
            t, mk = self.render_quiet_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub in ("st", "en"):
            field = "start" if sub == "st" else "end"
            self._set_pending(chat_id, user_id, f"qh:{field}", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("qh:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("qh_prompt_time", field=self._tr.t(f"btn_qh_{field}")), reply_markup=mk)
            self._ack(cb_id)

    def _input_qh(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field.startswith("qh:"):
            subf = field.split(":", 1)[1]
            banner = ""
            if not cancelled:
                m = _HHMM_RE.match(val)
                if not m:
                    raise ValueError(self._tr.t("err_hhmm", example="00:00"))
                hhmm = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
                self._save_cfg({("quiet_hours", subf): hhmm})
                banner = self._tr.t("settings_saved") + "\n\n"
            t, mk = self.render_quiet_panel()
            self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
            return
