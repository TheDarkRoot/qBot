"""Daily / weekly digest report panel."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from handlers.features._shared import _HHMM_RE, _WEEKDAY_KEYS, FeatureBase

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class DigestMixin(FeatureBase):
    """Daily / weekly digest report panel."""

    def render_digest_panel(self) -> tuple[str, dict[str, Any]]:
        auto = self._automation
        cfg = auto.get_digest_config() if auto is not None else self._cfg_section("digest")
        on_lbl = self._tr.t("on_label" if cfg["enabled"] else "off_label")
        freq_lbl = self._tr.t("digest_freq_daily" if cfg["frequency"] == "daily" else "digest_freq_weekly")
        day_lbl = self._tr.t(_WEEKDAY_KEYS[int(cfg.get("weekday", 6)) % 7])

        text = self._tr.t(
            "digest_panel_msg",
            state=on_lbl,
            freq=freq_lbl,
            day=day_lbl if cfg["frequency"] == "weekly" else "—",
            time=cfg["time"],
        )
        rows: list[list[dict[str, str]]] = [
            [
                {"text": f"{'✅' if cfg['enabled'] else '⬜'} {self._tr.t('btn_digest_toggle')}: {on_lbl}", "callback_data": "dg:tg"},
                {"text": f"🔁 {freq_lbl}", "callback_data": "dg:fr"},
            ],
            [
                {"text": f"🕒 {self._tr.t('btn_digest_time')}: {cfg['time']}", "callback_data": "dg:tm"},
                {"text": f"📨 {self._tr.t('btn_digest_now')}", "callback_data": "dg:now"},
            ],
        ]
        if cfg["frequency"] == "weekly":
            cur_wd = int(cfg.get("weekday", 6)) % 7
            rows.append(
                [
                    {"text": f"{'•' if i == cur_wd else ''}{self._tr.t(_WEEKDAY_KEYS[i])[:3]}", "callback_data": f"dg:wd:{i}"}
                    for i in range(4)
                ]
            )
            rows.append(
                [
                    {"text": f"{'•' if i == cur_wd else ''}{self._tr.t(_WEEKDAY_KEYS[i])[:3]}", "callback_data": f"dg:wd:{i}"}
                    for i in range(4, 7)
                ]
            )
        rows.append([self._btn_back("cf:c:ntf"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _cb_dg(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        auto = self._automation
        cur = auto.get_digest_config() if auto is not None else self._cfg_section("digest")
        if sub == "m":
            text, markup = self.render_digest_panel()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub == "tg":
            nv = not bool(cur["enabled"])
            self._save_cfg({("digest", "enabled"): nv})
            text, markup = self.render_digest_panel()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "fr":
            nf = "daily" if cur["frequency"] == "weekly" else "weekly"
            self._save_cfg({("digest", "frequency"): nf})
            text, markup = self.render_digest_panel()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "wd" and len(parts) >= 3 and parts[2].isdigit():
            wd = int(parts[2]) % 7
            self._save_cfg({("digest", "weekday"): wd})
            text, markup = self.render_digest_panel()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "tm":
            self._set_pending(chat_id, user_id, "dg:time", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("dg:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("digest_prompt_time"), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "now":
            if auto is not None:
                self._ack(cb_id, self._tr.t("digest_sending"))
                self._run_bg(auto.send_digest_now, chat_id, False)
            else:
                self._ack(cb_id)

    def _input_dg(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "dg:time":
            banner = ""
            if not cancelled:
                m = _HHMM_RE.match(val)
                if not m:
                    raise ValueError(self._tr.t("err_hhmm", example="21:00"))
                hhmm = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
                self._save_cfg({("digest", "time"): hhmm})
                banner = self._tr.t("settings_saved") + "\n\n"
            text, mk = self.render_digest_panel()
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return
