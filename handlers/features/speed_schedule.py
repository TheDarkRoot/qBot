"""Day / night speed profile settings."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.scheduler import DAY_MODES, normalize_day_modes
from handlers.features._shared import _HHMM_RE, _WEEKDAY_KEYS, FeatureBase, _fmt_limit_kb, _parse_speed_to_kb, short_days
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


_MODE_ICONS = {"window": "🔁", "day": "☀️", "night": "🌙"}


class SpeedScheduleMixin(FeatureBase):
    """Day / night speed profile settings."""

    def _ss_day_modes(self) -> list[str]:
        return normalize_day_modes(self._cfg_section("scheduler").get("day_modes"))

    def render_day_modes(self) -> tuple[str, dict[str, Any]]:
        """One button per weekday, cycling: night window → day limits all day → night limits all day."""
        t = self._tr.t
        modes = self._ss_day_modes()
        rows = [[{"text": f"{t(_WEEKDAY_KEYS[i])}: {_MODE_ICONS[m]} {t('ss_mode_' + m)}", "callback_data": f"ss:dw:{i}"}]
                for i, m in enumerate(modes)]
        rows.append([self._btn_back("ss:m"), self._btn_home()])
        return t("ss_days_msg"), {"inline_keyboard": rows}

    def render_scheduler_settings(self) -> tuple[str, dict[str, Any]]:
        sc = self._cfg_section("scheduler")
        unlim = self._tr.t("unlimited")
        en = self._scheduler.enabled if self._scheduler is not None else bool(sc["enabled"])
        nf = bool(sc.get("notify_on_switch", False))
        text = self._tr.t(
            "ss_panel_msg",
            state=self._tr.t("on_label" if en else "off_label"),
            notify=self._tr.t("on_label" if nf else "off_label"),
            night_start=sc["night_start"],
            night_end=sc["night_end"],
            night_dl=_fmt_limit_kb(sc["night_dl_limit_kb"], unlim),
            night_ul=_fmt_limit_kb(sc["night_ul_limit_kb"], unlim),
            day_dl=_fmt_limit_kb(sc["day_dl_limit_kb"], unlim),
            day_ul=_fmt_limit_kb(sc["day_ul_limit_kb"], unlim),
        )
        text += "\n📅 " + "  ".join(f"{d} {_MODE_ICONS[m]}" for d, m in zip(short_days(self._tr), self._ss_day_modes(), strict=True))
        text += "\n<i>" + " · ".join(f"{i} {self._tr.t('ss_mode_' + m)}" for m, i in _MODE_ICONS.items()) + "</i>"
        rows = [
            [
                {"text": f"{'✅' if en else '⬜'} {self._tr.t('btn_sched_toggle')}", "callback_data": "ss:tg"},
                {"text": f"{'🔔' if nf else '🔕'} {self._tr.t('btn_ss_notify')}", "callback_data": "ss:nf"},
            ],
            [
                {"text": f"🌙 {self._tr.t('btn_ss_nstart')}: {sc['night_start']}", "callback_data": "ss:in:night_start"},
                {"text": f"🌅 {self._tr.t('btn_ss_nend')}: {sc['night_end']}", "callback_data": "ss:in:night_end"},
            ],
            [
                {"text": f"🌙⬇️ {_fmt_limit_kb(sc['night_dl_limit_kb'], unlim)}", "callback_data": "ss:in:night_dl_limit_kb"},
                {"text": f"🌙⬆️ {_fmt_limit_kb(sc['night_ul_limit_kb'], unlim)}", "callback_data": "ss:in:night_ul_limit_kb"},
            ],
            [
                {"text": f"☀️⬇️ {_fmt_limit_kb(sc['day_dl_limit_kb'], unlim)}", "callback_data": "ss:in:day_dl_limit_kb"},
                {"text": f"☀️⬆️ {_fmt_limit_kb(sc['day_ul_limit_kb'], unlim)}", "callback_data": "ss:in:day_ul_limit_kb"},
            ],
            [{"text": f"📅 {self._tr.t('btn_ss_days')}",
              "callback_data": "ss:dw"}],
            [self._btn_back("sc:rf"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _cb_ss(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            text, markup = self.render_scheduler_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub == "tg":
            sc = self._cfg_section("scheduler")
            nv = not (self._scheduler.enabled if self._scheduler else bool(sc["enabled"]))
            self._save_cfg({("scheduler", "enabled"): nv})
            text, markup = self.render_scheduler_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "nf":
            nv = not bool(self._cfg_section("scheduler").get("notify_on_switch", False))
            self._save_cfg({("scheduler", "notify_on_switch"): nv})
            text, markup = self.render_scheduler_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "dw":
            toast = None
            if len(parts) >= 3 and parts[2].isdigit() and int(parts[2]) < 7:
                modes = self._ss_day_modes()
                day = int(parts[2])
                modes[day] = DAY_MODES[(DAY_MODES.index(modes[day]) + 1) % len(DAY_MODES)]
                self._save_cfg({("scheduler", "day_modes"): modes})
                toast = self._tr.t("settings_saved")
            text, markup = self.render_day_modes()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, toast)
        elif sub == "in" and len(parts) >= 3:
            field = parts[2]
            self._set_pending(chat_id, user_id, f"ss:{field}", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("ss:m")]]}
            pk = "ss_prompt_time" if field in ("night_start", "night_end") else "ss_prompt_speed"
            self._update_msg(chat_id, msg_id, self._tr.t(pk, field=escape_html(field)), reply_markup=mk)
            self._ack(cb_id)

    def _input_ss(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field.startswith("ss:"):
            subf = field.split(":", 1)[1]
            banner = ""
            if not cancelled:
                if subf in ("night_start", "night_end"):
                    m = _HHMM_RE.match(val)
                    if not m:
                        raise ValueError(self._tr.t("err_hhmm", example="01:00"))
                    parsed: Any = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
                else:
                    parsed = _parse_speed_to_kb(val)
                self._save_cfg({("scheduler", subf): parsed})
                banner = self._tr.t("settings_saved") + "\n\n"
            text, mk = self.render_scheduler_settings()
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return
