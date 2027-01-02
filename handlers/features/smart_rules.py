"""Smart seed ratio and stalled torrent rules."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.formatters import fmt_num
from handlers.features._shared import FeatureBase

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class SmartRulesMixin(FeatureBase):
    """Smart seed ratio and stalled torrent rules."""

    def render_smart_rules_panel(self) -> tuple[str, dict[str, Any]]:
        nf = self._notifier
        cfg = nf.get_smart_rules_config() if nf is not None else self._cfg_section("smart_rules")
        off_lbl = self._tr.t("off_label")
        ratio_disp = fmt_num(cfg['ratio_limit'], 2) if float(cfg["ratio_limit"] or 0.0) > 0 else off_lbl
        stall_disp = f"{cfg['stalled_days']}d" if int(cfg["stalled_days"] or 0) > 0 else off_lbl
        act_disp = self._tr.t("rl_act_pause" if cfg["action"] == "pause" else "rl_act_notify")

        text = self._tr.t(
            "rl_panel_msg",
            state=self._tr.t("on_label" if cfg["enabled"] else "off_label"),
            ratio=ratio_disp,
            stalled=stall_disp,
            action=act_disp,
        )
        rows = [
            [
                {"text": f"{'✅' if cfg['enabled'] else '⬜'} {self._tr.t('settings_btn_rules')}", "callback_data": "rl:tg"},
                {"text": f"⚙️ {self._tr.t('btn_rl_action')}: {act_disp}", "callback_data": "rl:ac"},
            ],
            [
                {"text": f"📊 {self._tr.t('btn_rl_ratio')}: {ratio_disp}", "callback_data": "rl:rt"},
                {"text": f"⏳ {self._tr.t('btn_rl_stalled')}: {stall_disp}", "callback_data": "rl:sd"},
            ],
            [self._btn_back("cf:c:aut"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _cb_rl(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        nf = self._notifier
        cur = nf.get_smart_rules_config() if nf is not None else self._cfg_section("smart_rules")
        if sub == "m":
            t, mk = self.render_smart_rules_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "tg":
            nv = not bool(cur["enabled"])
            self._save_cfg({("smart_rules", "enabled"): nv})
            t, mk = self.render_smart_rules_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "ac":
            na = "pause" if cur["action"] == "notify" else "notify"
            self._save_cfg({("smart_rules", "action"): na})
            t, mk = self.render_smart_rules_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub in ("rt", "sd"):
            f = "ratio_limit" if sub == "rt" else "stalled_days"
            pk = "rl_prompt_ratio" if sub == "rt" else "rl_prompt_stalled"
            self._set_pending(chat_id, user_id, f"rl:{f}", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("rl:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t(pk), reply_markup=mk)
            self._ack(cb_id)

    def _input_rl(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field.startswith("rl:"):
            subf = field.split(":", 1)[1]
            banner = ""
            if not cancelled:
                if subf == "ratio_limit":
                    num: Any = max(0.0, round(float(val.replace(",", ".")), 2))
                else:
                    num = max(0, int(val))
                self._save_cfg({("smart_rules", subf): num})
                banner = self._tr.t("settings_saved") + "\n\n"
            t, mk = self.render_smart_rules_panel()
            self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
            return
