"""Heartbeat panel: pings to an external monitor (healthchecks.io, Uptime Kuma, ...)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from core.heartbeat import INTERVAL_STEPS, url_host, validate_ping_url
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class HeartbeatMixin(FeatureBase):
    """Heartbeat panel: pings to an external monitor (healthchecks.io, Uptime Kuma, ...)."""

    def _hk_state(self) -> dict[str, Any]:
        hb = getattr(self, "_heartbeat", None)
        if hb is not None:
            return hb.status()
        return {**self._cfg_section("heartbeat"), "at": 0.0, "ok": None, "detail": ""}

    def render_heartbeat_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        st = self._hk_state()
        if st.get("at"):
            when = datetime.fromtimestamp(float(st["at"])).strftime("%d.%m.%Y %H:%M")
            last = f"{when} · {'✅' if st.get('ok') else '❌'} {escape_html(str(st.get('detail') or ''))}"
        else:
            last = "—"
        text = t(
            "hk_panel_msg",
            interval=int(st["interval_min"]),
            status=t("on_label" if st["enabled"] else "off_label"),
            host=escape_html(url_host(st["url"])) if st["url"] else t("hk_no_url"),
            last=last,
        )
        if banner:
            text = f"{banner}\n\n{text}"
        on = bool(st["enabled"])
        rows: list[list[dict[str, str]]] = [
            [{"text": f"{'💓' if on else '🤍'} {t('btn_hk_toggle')}: {t('on_label' if on else 'off_label')}", "callback_data": "hk:tg"}],
            [
                {"text": f"🔗 {t('btn_hk_url')}", "callback_data": "hk:url"},
                {"text": f"⏱ {t('btn_hk_interval', min=int(st['interval_min']))}", "callback_data": "hk:iv"},
            ],
        ]
        if st["url"]:
            rows.append([
                {"text": f"🧪 {t('btn_hk_test')}", "callback_data": "hk:ts"},
                {"text": f"🗑 {t('btn_hk_clear')}", "callback_data": "hk:cl"},
            ])
        rows.append([self._btn_back("cf:c:aut"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _hk_redraw(self, cb_id: str, chat_id: int, msg_id: int, banner: str = "", toast: str | None = None) -> None:
        text, markup = self.render_heartbeat_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _cb_hk(self, ctx: CallbackCtx) -> None:
        t = self._tr.t
        st = self._hk_state()
        sub = ctx.sub
        if sub == "tg":
            if not st["url"] and not st["enabled"]:
                self._ack(ctx.cb_id, t("hk_need_url"), alert=True)
                return
            self._save_cfg({("heartbeat", "enabled"): not st["enabled"]})
            self._hk_redraw(ctx.cb_id, ctx.chat_id, ctx.msg_id, toast=t("settings_saved"))
        elif sub == "iv":
            cur = int(st["interval_min"])
            nxt = INTERVAL_STEPS[(INTERVAL_STEPS.index(cur) + 1) % len(INTERVAL_STEPS)] if cur in INTERVAL_STEPS else 5
            self._save_cfg({("heartbeat", "interval_min"): nxt})
            self._hk_redraw(ctx.cb_id, ctx.chat_id, ctx.msg_id, toast=t("settings_saved"))
        elif sub == "url":
            self._set_pending(ctx.chat_id, ctx.user_id, "hk:url", ctx.msg_id)
            self._update_msg(ctx.chat_id, ctx.msg_id, t("hk_prompt_url"), reply_markup={"inline_keyboard": [[self._btn_cancel("hk:m")]]})
            self._ack(ctx.cb_id)
        elif sub == "cl":
            self._save_cfg({("heartbeat", "url"): "", ("heartbeat", "enabled"): False})
            self._hk_redraw(ctx.cb_id, ctx.chat_id, ctx.msg_id, toast=t("settings_saved"))
        elif sub == "ts":
            self._ack(ctx.cb_id, t("hk_testing"))
            self._run_bg(self._hk_test_bg, ctx.chat_id, ctx.msg_id)
        else:
            self._hk_redraw(ctx.cb_id, ctx.chat_id, ctx.msg_id)

    def _hk_test_bg(self, chat_id: int, msg_id: int) -> None:
        hb = getattr(self, "_heartbeat", None)
        ok, detail = hb.ping_now() if hb is not None else (False, "—")
        key = "hk_test_ok" if ok else "hk_test_fail"
        text, markup = self.render_heartbeat_panel(self._tr.t(key, detail=escape_html(detail)))
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _input_hk(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        banner = ""
        if not cancelled:
            try:
                url = validate_ping_url(val)
            except ValueError as exc:
                raise ValueError(self._tr.t("hk_bad_url")) from exc
            self._save_cfg({("heartbeat", "url"): url, ("heartbeat", "enabled"): True})
            banner = self._tr.t("hk_saved")
        text, markup = self.render_heartbeat_panel(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
