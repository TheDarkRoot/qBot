"""Health monitor thresholds (disk, temperature, alert cooldown)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.formatters import fmt_pct_sign
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class HealthMonitorMixin(FeatureBase):
    """Health monitor thresholds (disk, temperature, alert cooldown)."""

    def render_monitor_settings(self) -> tuple[str, dict[str, Any]]:
        mc = self._cfg_section("monitor")
        en = self._watcher.enabled if self._watcher is not None else bool(mc["enabled"])
        text = self._tr.t(
            "ms_panel_msg",
            state=self._tr.t("on_label" if en else "off_label"),
            temp=f"{mc['temp_warn_celsius']}°C",
            disk=fmt_pct_sign(mc["disk_warn_percent"], 0),
            cooldown=f"{mc['alert_cooldown_min']} min",
        )
        rows = [
            [{"text": f"{'🔔' if en else '🔕'} {self._tr.t('btn_alerts')}: {self._tr.t('on_label' if en else 'off_label')}", "callback_data": "ms:tg"}],
            [
                {"text": f"🌡 {self._tr.t('btn_ms_temp')}: {mc['temp_warn_celsius']}°C", "callback_data": "ms:in:temp_warn_celsius"},
                {"text": f"💾 {self._tr.t('btn_ms_disk')}: {fmt_pct_sign(mc['disk_warn_percent'], 0)}", "callback_data": "ms:in:disk_warn_percent"},
            ],
            [{"text": f"⏱ {self._tr.t('btn_ms_cooldown')}: {mc['alert_cooldown_min']}m", "callback_data": "ms:in:alert_cooldown_min"}],
            [self._btn_back("cf:c:aut"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _cb_ms(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            text, markup = self.render_monitor_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub == "tg":
            nv = not (self._watcher.enabled if self._watcher else bool(self._cfg_section("monitor")["enabled"]))
            self._save_cfg({("monitor", "enabled"): nv})
            text, markup = self.render_monitor_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "in" and len(parts) >= 3:
            field = parts[2]
            self._set_pending(chat_id, user_id, f"ms:{field}", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("ms:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("ms_prompt_val", field=escape_html(field)), reply_markup=mk)
            self._ack(cb_id)

    def _input_ms(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field.startswith("ms:"):
            subf = field.split(":", 1)[1]
            banner = ""
            if not cancelled:
                num = int(val)
                if subf == "disk_warn_percent" and not (50 <= num <= 99):
                    raise ValueError(self._tr.t("err_range", min=50, max=99))
                if subf == "temp_warn_celsius" and not (30 <= num <= 85):
                    raise ValueError(self._tr.t("err_range", min=30, max=85))
                if subf == "alert_cooldown_min" and num < 5:
                    raise ValueError(self._tr.t("err_min", min=5))
                self._save_cfg({("monitor", subf): num})
                banner = self._tr.t("settings_saved") + "\n\n"
            text, mk = self.render_monitor_settings()
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return
