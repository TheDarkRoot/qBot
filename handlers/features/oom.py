"""RAM / swap OOM guardian panel."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.automation import read_live_memory_stats
from core.formatters import fmt_num, fmt_pct_sign, format_duration
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


_FIELDS = ("qbt_rss_limit_mb", "cooldown_min", "ram_warn_percent", "ram_warn_mb", "swap_warn_percent", "swap_warn_mb")


class OomMixin(FeatureBase):
    """RAM / swap OOM guardian panel."""

    def render_oom_panel(self) -> tuple[str, dict[str, Any]]:
        auto = self._automation
        cfg = auto.get_oom_config() if auto is not None else self._cfg_section("oom_guardian")
        live = read_live_memory_stats()
        off_lbl = self._tr.t("off_label")
        on_lbl = self._tr.t("on_label")

        def _v(val: int, unit: str) -> str:
            if int(val or 0) <= 0:
                return off_lbl
            return fmt_pct_sign(val, 0) if unit == "%" else f"{val}{unit}"

        text = self._tr.t(
            "oom_panel_msg",
            state=on_lbl if cfg["enabled"] else off_lbl,
            autorestart=on_lbl if cfg["auto_restart_qbt"] else off_lbl,
            live_qbt=f"{fmt_num(live['qbt_rss_mb'], 1)} MB",
            live_ram=f"{live['ram_used_mb']:.0f}/{live['ram_total_mb']:.0f} MB ({fmt_pct_sign(live['ram_pct'], 1)})",
            live_swap=f"{live['swap_used_mb']:.0f}/{live['swap_total_mb']:.0f} MB ({fmt_pct_sign(live['swap_pct'], 1)})",
            qbt_mb=_v(cfg["qbt_rss_limit_mb"], " MB"),
            ram_pct=_v(cfg["ram_warn_percent"], "%"),
            ram_mb=_v(cfg["ram_warn_mb"], " MB"),
            swap_pct=_v(cfg["swap_warn_percent"], "%"),
            swap_mb=_v(cfg["swap_warn_mb"], " MB"),
            cooldown=format_duration(int(cfg["cooldown_min"]) * 60),
        )
        rows = [
            [
                {"text": f"{'✅' if cfg['enabled'] else '⬜'} {self._tr.t('settings_btn_oom')}", "callback_data": "om:tg"},
                {"text": f"{'✅' if cfg['auto_restart_qbt'] else '⬜'} {self._tr.t('btn_oom_autorestart')}", "callback_data": "om:ar"},
            ],
            [
                {"text": f"🌀 {self._tr.t('oom_f_qbt_rss_limit_mb')}: {_v(cfg['qbt_rss_limit_mb'], ' MB')}", "callback_data": "om:in:qbt_rss_limit_mb"},
                {"text": f"⏱ {self._tr.t('oom_f_cooldown_min')}: {format_duration(int(cfg['cooldown_min']) * 60)}", "callback_data": "om:in:cooldown_min"},
            ],
            [
                {"text": f"🧠 RAM: {_v(cfg['ram_warn_percent'], '%')}", "callback_data": "om:in:ram_warn_percent"},
                {"text": f"🧠 RAM: {_v(cfg['ram_warn_mb'], ' MB')}", "callback_data": "om:in:ram_warn_mb"},
            ],
            [
                {"text": f"🔁 Swap: {_v(cfg['swap_warn_percent'], '%')}", "callback_data": "om:in:swap_warn_percent"},
                {"text": f"🔁 Swap: {_v(cfg['swap_warn_mb'], ' MB')}", "callback_data": "om:in:swap_warn_mb"},
            ],
            [
                self._btn_back("cf:c:aut"),
                self._btn_refresh("om:m"),
                self._btn_home(),
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _cb_om(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        auto = self._automation
        if sub == "m":
            text, markup = self.render_oom_panel()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub in ("tg", "ar"):
            cur = auto.get_oom_config() if auto is not None else self._cfg_section("oom_guardian")
            field = "enabled" if sub == "tg" else "auto_restart_qbt"
            nv = not bool(cur[field])
            self._save_cfg({("oom_guardian", field): nv})
            text, markup = self.render_oom_panel()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "in" and len(parts) >= 3:
            field = parts[2]
            self._set_pending(chat_id, user_id, f"om:{field}", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("om:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("oom_prompt_val", field=self._tr.t(f"oom_f_{field}") if field in _FIELDS else escape_html(field)), reply_markup=mk)
            self._ack(cb_id)

    def _input_om(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field.startswith("om:"):
            subf = field.split(":", 1)[1]
            banner = ""
            if not cancelled:
                num = int(val)
                if num < 0:
                    raise ValueError(self._tr.t("err_not_negative"))
                if subf in ("ram_warn_percent", "swap_warn_percent") and num > 100:
                    raise ValueError(self._tr.t("err_range", min=0, max=100))
                if subf == "cooldown_min" and num < 5:
                    raise ValueError(self._tr.t("err_min", min=5))
                self._save_cfg({("oom_guardian", subf): num})
                banner = self._tr.t("settings_saved") + "\n\n"
            text, mk = self.render_oom_panel()
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return
