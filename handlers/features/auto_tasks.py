"""Scheduled tasks: update alert, opkg, S.M.A.R.T., WAN IP."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.formatters import format_duration
from handlers.features._shared import _HHMM_RE, FeatureBase, short_days
from monitor.network_info import get_public_ip
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class AutoTasksMixin(FeatureBase):
    """Scheduled tasks: update alert, opkg, S.M.A.R.T., WAN IP."""

    def render_auto_tasks_panel(self) -> tuple[str, dict[str, Any]]:
        auto = self._automation
        cfg = auto.get_auto_tasks_config() if auto is not None else self._cfg_section("auto_tasks")
        on_l, off_l = self._tr.t("on_label"), self._tr.t("off_label")
        ofreq = self._tr.t("digest_freq_daily" if cfg["opkg_frequency"] == "daily" else "digest_freq_weekly")
        oday = short_days(self._tr)[int(cfg["opkg_weekday"]) % 7]
        last_ip = str(self._state.get("last_wan_ip") or "—") if self._state else "—"

        text = self._tr.t(
            "at_panel_msg",
            opkg_state=on_l if cfg["opkg_enabled"] else off_l,
            opkg_sched=f"{ofreq} ({oday} {cfg['opkg_time']})" if cfg["opkg_frequency"] == "weekly" else f"{ofreq} ({cfg['opkg_time']})",
            smart_state=on_l if cfg["smart_enabled"] else off_l,
            smart_sched=f"#{cfg['smart_day_of_month']} • {cfg['smart_time']}",
            wan_state=on_l if cfg["wan_ip_enabled"] else off_l,
            wan_int=format_duration(int(cfg["wan_ip_interval_min"]) * 60),
            wan_ip=escape_html(last_ip),
        )
        text += "\n" + self._tr.t(
            "at_upd_line", state=on_l if cfg.get("qbot_update_enabled") else off_l, time=cfg.get("qbot_update_time", "12:00")
        )
        rows: list[list[dict[str, str]]] = [
            [
                {"text": f"{'✅' if cfg['opkg_enabled'] else '⬜'} {self._tr.t('btn_at_opkg')}", "callback_data": "at:ot"},
                {"text": f"🔁 {ofreq}", "callback_data": "at:of"},
                {"text": f"🕒 {cfg['opkg_time']}", "callback_data": "at:om"},
            ],
        ]
        if cfg["opkg_frequency"] == "weekly":
            cur_wd, days = int(cfg["opkg_weekday"]) % 7, short_days(self._tr)
            rows.append(
                [{"text": f"{'•' if i == cur_wd else ''}{days[i]}", "callback_data": f"at:ow:{i}"} for i in range(4)]
                + [{"text": f"{'•' if i == cur_wd else ''}{days[i]}", "callback_data": f"at:ow:{i}"} for i in range(4, 7)]
            )
        rows.extend(
            [
                [
                    {"text": f"{'✅' if cfg['smart_enabled'] else '⬜'} {self._tr.t('btn_at_smart')}", "callback_data": "at:st"},
                    {"text": f"📅 #{cfg['smart_day_of_month']}", "callback_data": "at:sd"},
                    {"text": f"🕒 {cfg['smart_time']}", "callback_data": "at:sm"},
                ],
                [
                    {"text": f"{'✅' if cfg['wan_ip_enabled'] else '⬜'} {self._tr.t('btn_at_wan')}", "callback_data": "at:wt"},
                    {"text": f"⏱ {format_duration(int(cfg['wan_ip_interval_min']) * 60)}", "callback_data": "at:wi"},
                    {"text": f"🌐 {self._tr.t('btn_at_wan_now')}", "callback_data": "at:wn"},
                ],
                [
                    {"text": f"{'✅' if cfg.get('qbot_update_enabled') else '⬜'} {self._tr.t('btn_at_upd')}", "callback_data": "at:ut"},
                    {"text": f"🕒 {cfg.get('qbot_update_time', '12:00')}", "callback_data": "at:um"},
                ],
                [self._btn_back("cf:c:aut"), self._btn_home()],
            ]
        )
        return text, {"inline_keyboard": rows}

    def _cb_at(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        auto = self._automation
        cur = auto.get_auto_tasks_config() if auto is not None else self._cfg_section("auto_tasks")
        if sub == "m":
            t, mk = self.render_auto_tasks_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub in ("ot", "st", "wt", "ut"):
            fmap: dict[str, Any] = {"ot": "opkg_enabled", "st": "smart_enabled", "wt": "wan_ip_enabled", "ut": "qbot_update_enabled"}
            f = fmap[sub]
            nv = not bool(cur[f])
            self._save_cfg({("auto_tasks", f): nv})
            t, mk = self.render_auto_tasks_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "of":
            nf = "daily" if cur["opkg_frequency"] == "weekly" else "weekly"
            self._save_cfg({("auto_tasks", "opkg_frequency"): nf})
            t, mk = self.render_auto_tasks_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "ow" and len(parts) >= 3 and parts[2].isdigit():
            wd = int(parts[2]) % 7
            self._save_cfg({("auto_tasks", "opkg_weekday"): wd})
            t, mk = self.render_auto_tasks_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub in ("om", "sm", "sd", "wi", "um"):
            fmap = {"um": ("qbot_update_time", "at_prompt_time"), "om": ("opkg_time", "at_prompt_time"), "sm": ("smart_time", "at_prompt_time"), "sd": ("smart_day_of_month", "at_prompt_day"), "wi": ("wan_ip_interval_min", "at_prompt_int")}
            f, pk = fmap[sub]
            self._set_pending(chat_id, user_id, f"at:{f}", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("at:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t(pk), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "wn":
            ip, prov = get_public_ip(timeout=6)
            if ip:
                if self._state is not None:
                    self._state.set("last_wan_ip", ip)
                toast = self._tr.t("at_wan_now_ok", ip=ip)
            else:
                toast = self._tr.t("at_wan_now_fail", error=prov)
            t, mk = self.render_auto_tasks_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, toast[:180], alert=not bool(ip))

    def _input_at(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field.startswith("at:"):
            subf = field.split(":", 1)[1]
            banner = ""
            if not cancelled:
                if subf in ("opkg_time", "smart_time", "qbot_update_time"):
                    m = _HHMM_RE.match(val)
                    if not m:
                        raise ValueError(self._tr.t("err_hhmm", example="04:00"))
                    parsed: Any = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
                elif subf == "smart_day_of_month":
                    d = int(val)
                    if not (1 <= d <= 28):
                        raise ValueError(self._tr.t("err_range", min=1, max=28))
                    parsed = d
                else:
                    iv = int(val)
                    if not (5 <= iv <= 1440):
                        raise ValueError(self._tr.t("err_range", min=5, max=1440))
                    parsed = iv
                self._save_cfg({("auto_tasks", subf): parsed})
                banner = self._tr.t("settings_saved") + "\n\n"
            t, mk = self.render_auto_tasks_panel()
            self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
            return
