"""Time zone panel: the zone qBot uses for every schedule and every time it shows (core/clock.py)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core import clock
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

# Zones listed on the panel (after the suggestions for the admin's language).
_PANEL_ZONES = ("UTC", "Europe/London", "Europe/Berlin", "Europe/Istanbul", "Europe/Moscow", "Asia/Dubai",
                "Asia/Tehran", "Asia/Kolkata", "Asia/Shanghai", "Asia/Tokyo", "America/New_York",
                "America/Sao_Paulo")


class TimezoneMixin(FeatureBase):
    """Settings → Backup & Interface → Time zone."""

    def _tz_setting(self) -> str:
        return str(self._cfg_section("bot").get("timezone") or "")

    def render_timezone_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        setting = self._tz_setting()
        if not clock.supported():
            text = t("tz_panel_windows", now=escape_html(clock.now_label()))
            return text, {"inline_keyboard": [[self._btn_back("cf:c:mnt"), self._btn_home()]]}
        text = t(
            "tz_panel_msg",
            now=escape_html(clock.now_label()),
            setting=escape_html(setting) if setting else t("tz_system"),
        )
        if clock.system_clock_is_utc():
            text += "\n\n" + t("tz_utc_warning")
        if banner:
            text = f"{banner}\n\n{text}"
        zones: list[str] = []
        for zone in (*clock.suggestions(self._tr.language), *_PANEL_ZONES):
            if zone not in zones:
                zones.append(zone)
        rows: list[list[dict[str, str]]] = []
        pair: list[dict[str, str]] = []
        for zone in zones:
            mark = "✅ " if zone == setting else ""
            pair.append({"text": f"{mark}{zone}", "callback_data": f"tz:z:{zone}"})
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([
            {"text": f"± {t('btn_tz_offset')}", "callback_data": "tz:of"},
            {"text": f"✍️ {t('btn_tz_custom')}", "callback_data": "tz:in"},
        ])
        rows.append([{"text": f"{'✅ ' if not setting else ''}🖥 {t('tz_system')}", "callback_data": "tz:sys"}])
        rows.append([self._btn_back("cf:c:mnt"), self._btn_refresh("tz:m"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _render_tz_offsets(self) -> tuple[str, dict[str, Any]]:
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for hours in clock.OFFSET_CHOICES:
            label = clock.format_offset(hours * 60)
            row.append({"text": label, "callback_data": f"tz:o:{hours}"})
            if len(row) == 5:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([self._btn_back("tz:m"), self._btn_home()])
        return self._tr.t("tz_offset_prompt"), {"inline_keyboard": rows}

    def _tz_save(self, value: str) -> str:
        """Save and apply; returns the banner to show."""
        normalized = clock.normalize(value)
        self._save_cfg({("bot", "timezone"): normalized})
        return self._tr.t("tz_saved", now=escape_html(clock.now_label()))

    def _cb_tz(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        sub = parts[1]
        banner = ""
        if sub == "of":
            text, markup = self._render_tz_offsets()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        if sub == "in":
            self._set_pending(chat_id, ctx.user_id, "tz:name", msg_id)
            self._update_msg(chat_id, msg_id, self._tr.t("tz_custom_prompt"),
                             reply_markup={"inline_keyboard": [[self._btn_cancel("tz:m")]]})
            self._ack(cb_id)
            return
        try:
            if sub == "z" and len(parts) >= 3:
                banner = self._tz_save(":".join(parts[2:]))
            elif sub == "o" and len(parts) >= 3 and parts[2].lstrip("-").isdigit():
                banner = self._tz_save(clock.format_offset(int(parts[2]) * 60))
            elif sub == "sys":
                banner = self._tz_save("")
        except ValueError:
            banner = self._tr.t("tz_invalid")
        text, markup = self.render_timezone_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id)

    def _input_tz(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        banner = ""
        if not cancelled:
            try:
                banner = self._tz_save(val.strip())
            except ValueError:
                banner = self._tr.t("tz_invalid")
        text, markup = self.render_timezone_panel(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
