"""Monitoring panels: auto recovery, WAN outages, traffic and disk guard."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from api.qbittorrent import QBittorrentError
from core.config import ConfigError
from core.disk_forecast import ALERT_STEPS
from core.formatters import format_duration, format_size
from core.traffic import MAX_CAP_GB
from core.wan_monitor import fmt_duration, fmt_range
from handlers.router_parts.base import RouterContext
from telegram.client import escape_html


class MonitoringMixin(RouterContext):
    """Monitoring panels: auto recovery, WAN outages, traffic and disk guard."""


    # ---- Auto recovery (v2.14.0) ----

    def _render_recover_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        home = self._btn_home()
        n = self._notifier
        if n is None:
            return self._tr.t("api_error", error="notifier unavailable"), {"inline_keyboard": [[home]]}
        try:
            errored = [t for t in self._qbt.get_torrents() if str(t.get("state", "")) in ("missingFiles", "error")]
        except QBittorrentError:
            errored = []
        text = self._tr.t(
            "rc_panel_msg",
            status=self._tr.t("on_label" if n.recover_enabled else "off_label"),
            errored=len(errored),
        )
        if not n.qbt_is_local():
            text += "\n\n" + self._tr.t("rc_local_only")
        if banner:
            text = f"{banner}\n\n{text}"
        rows = [[{"text": f"{'🟢' if n.recover_enabled else '⚪'} {self._tr.t('btn_rc_toggle')}", "callback_data": "rc:tg"}]]
        if errored:
            rows.append([
                {"text": f"🩺 {self._tr.t('btn_rc_run')}", "callback_data": "rc:run"},
                {"text": f"⚠️ {self._tr.t('filter_er')} ({len(errored)})", "callback_data": "ls:er:0"},
            ])
        rows.append([
            self._btn_back("cf:c:aut"),
            self._btn_refresh("rc:m"),
            home,
        ])
        return text, {"inline_keyboard": rows}

    def _handle_recover_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str]) -> None:
        n = self._notifier
        if n is None:
            self._ack(cb_id)
            return
        banner = ""
        toast: str | None = None
        if parts[1] == "tg":
            new_val = not n.recover_enabled
            self._settings.save({("auto_recover", "enabled"): new_val})
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif parts[1] == "run":
            banner = self._tr.t("rc_run_done", count=n.recover_now())
        text, markup = self._render_recover_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    # ---- WAN outage monitoring (v2.13.0) ----

    def _render_wan_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        home = self._btn_home()
        if self._automation is None:
            return self._tr.t("api_error", error="automation unavailable"), {"inline_keyboard": [[home]]}
        wan = self._automation.wan
        since = wan.outage_since()
        if since is not None:
            now_state = self._tr.t("wn_state_offline", since=datetime.fromtimestamp(since).strftime("%d.%m %H:%M"))
        else:
            now_state = self._tr.t("wn_state_online")
        count, total = wan.stats(30)
        text = self._tr.t(
            "wn_panel_msg",
            status=self._tr.t("on_label" if wan.enabled else "off_label"),
            now_state=now_state,
            count=count,
            total=fmt_duration(total),
        )
        hist = list(reversed(wan.history()))[:10]
        if hist:
            lines = [f"{fmt_range(h['start'], h['end'])}  {fmt_duration(h['end'] - h['start'])}" for h in hist]
            text += f"\n\n{self._tr.t('wn_history_title')}\n<pre>" + escape_html("\n".join(lines)) + "</pre>"
        else:
            text += "\n\n" + self._tr.t("wn_history_empty")
        if not wan.enabled:
            text += "\n\n" + self._tr.t("wn_disabled_hint")
        if banner:
            text = f"{banner}\n\n{text}"
        rows = [
            [{"text": f"{'🟢' if wan.enabled else '⚪'} {self._tr.t('btn_wn_toggle')}", "callback_data": "wn:tg"}],
        ]
        if hist:
            rows.append([{"text": f"🗑 {self._tr.t('btn_wn_clear')}", "callback_data": "wn:cl"}])
        rows.append([
            self._btn_back("hb:sy"),
            self._btn_refresh("wn:m"),
            home,
        ])
        return text, {"inline_keyboard": rows}

    def _handle_wan_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str]) -> None:
        if self._automation is None:
            self._ack(cb_id)
            return
        wan = self._automation.wan
        sub = parts[1]
        banner = ""
        toast: str | None = None
        if sub == "tg":
            new_val = not wan.enabled
            self._settings.save({("wan_monitor", "enabled"): new_val})
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif sub == "cl":
            markup = {
                "inline_keyboard": [
                    [{"text": f"🗑 {self._tr.t('btn_wn_clear_yes')}", "callback_data": "wn:clok"}],
                    [self._btn_cancel("wn:m")],
                ]
            }
            self._update_msg(chat_id, msg_id, self._tr.t("wn_clear_confirm"), reply_markup=markup)
            self._ack(cb_id)
            return
        elif sub == "clok":
            wan.clear_history()
            banner = self._tr.t("wn_clear_done")
        text, markup = self._render_wan_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    # ---- Traffic summary (v2.12.0) ----

    def _render_traffic_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        home = self._btn_home()
        if self._automation is None:
            return self._tr.t("api_error", error="automation unavailable"), {"inline_keyboard": [[home]]}
        meter = self._automation.traffic
        sm = meter.summary()
        fs = format_size
        text = self._tr.t(
            "tf_msg",
            iface=escape_html(sm["iface"]),
            status=self._tr.t("on_label" if meter.enabled else "off_label"),
            today_dl=fs(sm["today"][0]), today_ul=fs(sm["today"][1]),
            yday_dl=fs(sm["yesterday"][0]), yday_ul=fs(sm["yesterday"][1]),
            week_dl=fs(sm["week"][0]), week_ul=fs(sm["week"][1]),
            month=sm["month_key"], month_dl=fs(sm["month"][0]), month_ul=fs(sm["month"][1]),
            pmonth=sm["prev_month_key"], pmonth_dl=fs(sm["prev_month"][0]), pmonth_ul=fs(sm["prev_month"][1]),
            since=escape_html(sm["since"]),
        )
        m_dl, m_ul, q_dl, q_ul = sm["month"]
        if q_dl or q_ul:
            def pct(part: int, whole: int) -> int:
                return int(round(min(part, whole) * 100 / whole)) if whole else 0
            text += "\n" + self._tr.t("tf_qbt_share", dl=fs(q_dl), dl_pct=pct(q_dl, m_dl), ul=fs(q_ul), ul_pct=pct(q_ul, m_ul))
        peak = max((d + u for _lbl, d, u in sm["chart"]), default=0)
        if peak > 0:
            chart_lines = []
            for lbl, d, u in sm["chart"]:
                bars = int(round((d + u) * 10 / peak))
                chart_lines.append(f"{lbl} {'█' * bars}{'·' * (10 - bars)} {fs(d + u)}")
            text += f"\n\n{self._tr.t('tf_chart_title')}\n<pre>" + escape_html("\n".join(chart_lines)) + "</pre>"
        cap = meter.cap_status()
        if cap is not None:
            filled = min(10, int(cap["pct"]) // 10)
            text += "\n\n" + self._tr.t("tf_cap_line", used=fs(cap["used"]), cap=fs(cap["cap"]), pct=int(cap["pct"]),
                                         bar="█" * filled + "·" * (10 - filled))
            if meter.reset_day != 1:
                text += "\n" + self._tr.t("tf_cap_period", period=cap["month"])
        if not meter.enabled:
            text += "\n\n" + self._tr.t("tf_disabled_hint")
        if banner:
            text = f"{banner}\n\n{text}"
        cap_label = f"{meter.cap_gb:g} GB" if meter.cap_gb else self._tr.t("off_label")
        rows = [
            [{"text": f"{'🟢' if meter.enabled else '⚪'} {self._tr.t('btn_tf_toggle')}", "callback_data": "tf:tg"}],
            [{"text": f"📏 {self._tr.t('btn_tf_cap')}: {cap_label}", "callback_data": "tf:cap"}],
        ]
        if meter.cap_gb:
            turtle = str(self._cfg_section("traffic").get("cap_action") or "none") == "turtle"
            rows.append([{"text": f"📅 {self._tr.t('btn_tf_reset_day', day=meter.reset_day)}", "callback_data": "tf:rd"},
                         {"text": f"{'🐢' if turtle else '⬜'} {self._tr.t('btn_tf_cap_turtle')}", "callback_data": "tf:ct"}])
        rows += [
            [{"text": f"🗑 {self._tr.t('btn_tf_reset')}", "callback_data": "tf:rs"}],
            [
                self._btn_back("hb:sy"),
                self._btn_refresh("tf:m"),
                home,
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_traffic_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str], user_id: int = 0) -> None:
        if self._automation is None:
            self._ack(cb_id)
            return
        meter = self._automation.traffic
        sub = parts[1]
        banner = ""
        toast: str | None = None
        if sub == "tg":
            new_val = not meter.enabled
            self._settings.save({("traffic", "enabled"): new_val})
            if new_val:
                meter.sample()
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif sub == "rs":
            markup = {
                "inline_keyboard": [
                    [{"text": f"🗑 {self._tr.t('btn_tf_reset_yes')}", "callback_data": "tf:rsok"}],
                    [self._btn_cancel("tf:m")],
                ]
            }
            self._update_msg(chat_id, msg_id, self._tr.t("tf_reset_confirm"), reply_markup=markup)
            self._ack(cb_id)
            return
        elif sub == "rsok":
            meter.reset()
            banner = self._tr.t("tf_reset_done")
        elif sub in ("cap", "rd"):
            field, prompt = ("tf_cap", "tf_prompt_cap") if sub == "cap" else ("tf_rd", "tf_prompt_reset_day")
            self._arm_input(chat_id, user_id, field, msg_id, {})
            self._update_msg(chat_id, msg_id, self._tr.t(prompt),
                             reply_markup={"inline_keyboard": [[self._btn_cancel("tf:m")]]})
            self._ack(cb_id)
            return
        elif sub == "ct":
            turtle = str(self._cfg_section("traffic").get("cap_action") or "none") == "turtle"
            self._settings.save({("traffic", "cap_action"): "none" if turtle else "turtle"})
            toast = self._tr.t("off_label" if turtle else "on_label")
        text, markup = self._render_traffic_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _consume_traffic_reset_day_input(self, chat_id: int, user_id: int, panel_msg_id: int, val: str) -> bool:
        banner = ""
        if val.lower() not in ("/cancel", "/iptal"):
            day = int(val.strip()) if val.strip().isdigit() else 0
            if not 1 <= day <= 28:
                self._arm_input(chat_id, user_id, "tf_rd", panel_msg_id, {})
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('tf_reset_day_invalid')}\n\n{self._tr.t('tf_prompt_reset_day')}",
                                 reply_markup={"inline_keyboard": [[self._btn_cancel("tf:m")]]})
                return True
            try:
                self._settings.save({("traffic", "cap_reset_day"): day})
                banner = self._tr.t("settings_saved")
            except ConfigError as exc:
                banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        text, markup = self._render_traffic_panel(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True

    def _consume_traffic_cap_input(self, chat_id: int, user_id: int, panel_msg_id: int, val: str) -> bool:
        banner = ""
        if val.lower() not in ("/cancel", "/iptal"):
            try:
                gb = float(val.lower().replace("gb", "").replace(",", ".").strip())
                if not 0 <= gb <= MAX_CAP_GB:
                    raise ValueError
            except ValueError:
                self._arm_input(chat_id, user_id, "tf_cap", panel_msg_id, {})
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('tf_cap_invalid')}\n\n{self._tr.t('tf_prompt_cap')}",
                                 reply_markup={"inline_keyboard": [[self._btn_cancel("tf:m")]]})
                return True
            try:
                self._settings.save({("traffic", "monthly_cap_gb"): round(gb, 1)})
                banner = self._tr.t("settings_saved")
            except ConfigError as exc:
                banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        text, markup = self._render_traffic_panel(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True

    # ---- Disk guard (v2.10.0) ----

    def _render_disk_guard_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        auto = self._automation
        if auto is None:
            return self._tr.t("api_error", error="automation unavailable"), {"inline_keyboard": [[self._btn_home()]]}
        cfg = auto.get_disk_guard_config()
        path, free = auto.disk_guard_free_bytes()
        gib = 1024 ** 3
        text = self._tr.t(
            "dg_panel_msg",
            status=self._tr.t("on_label" if cfg["enabled"] else "off_label"),
            path=escape_html(path or "—"),
            free=format_size(free) if free is not None else "—",
            min_free=format_size(int(cfg["min_free_gb"] * gib)),
            resume_at=format_size(int((cfg["min_free_gb"] + cfg["resume_margin_gb"]) * gib)),
            paused=len(auto.disk_guard_paused_hashes()),
        )
        fc_cfg = auto.get_disk_forecast_config()
        text += "\n\n" + self._forecast_text(auto, fc_cfg)
        if banner:
            text = f"{banner}\n\n{text}"
        t = self._tr.t
        rows: list[list[dict[str, str]]] = [
            [{"text": f"{'🟢' if cfg['enabled'] else '⚪'} {self._tr.t('btn_dg_toggle')}", "callback_data": "dk:tg"}],
            [
                {"text": f"📉 {self._tr.t('btn_dg_min')}", "callback_data": "dk:in:min"},
                {"text": f"📈 {self._tr.t('btn_dg_margin')}", "callback_data": "dk:in:mg"},
            ],
            [
                {"text": f"🔮 {t('btn_df_toggle')}: {t('on_label' if fc_cfg['enabled'] else 'off_label')}", "callback_data": "dk:fc"},
                {"text": f"⏳ {t('btn_df_hours', hours=int(fc_cfg['alert_hours']))}", "callback_data": "dk:fh"},
            ],
        ]
        rows.append([{"text": f"🧹 {t('btn_dg_suggest')}: {t('on_label' if cfg.get('suggest_cleanup', True) else 'off_label')}",
                      "callback_data": "dk:sc"}])
        if auto.disk_guard_paused_hashes():
            rows.append([{"text": f"▶️ {self._tr.t('btn_dg_resume')}", "callback_data": "dk:rs"}])
        rows.append([
            self._btn_back("cf:c:aut"),
            self._btn_refresh("dk:m"),
            self._btn_home(),
        ])
        return text, {"inline_keyboard": rows}

    def _forecast_text(self, auto: Any, fc_cfg: dict[str, Any]) -> str:
        """The forecast block of the Disk Guard panel."""
        t = self._tr.t
        if not fc_cfg["enabled"]:
            return t("df_off")
        fc = auto.disk_forecast()
        if fc is None:
            return t("df_learning")
        if fc["hours"] is None:
            return t("df_stable", rate=format_size(abs(int(fc["rate_per_day"]))))
        return t("df_eta", eta=format_duration(int(fc["hours"] * 3600), 2), rate=format_size(abs(int(fc["rate_per_day"]))))

    def _save_disk_guard(self, **kwargs: Any) -> None:
        if self._automation is None:
            return
        self._settings.save({("disk_guard", k): v for k, v in kwargs.items()})

    def _handle_disk_guard_callback(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: list[str]) -> None:
        sub = parts[1]
        toast: str | None = None
        banner = ""
        if self._automation is None:
            self._ack(cb_id)
            return
        if sub == "tg":
            new_val = not self._automation.get_disk_guard_config()["enabled"]
            self._save_disk_guard(enabled=new_val)
            if not new_val:
                count = self._automation.resume_disk_guard_now()
                if count:
                    banner = self._tr.t("dg_resume_done", count=count)
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif sub == "rs":
            count = self._automation.resume_disk_guard_now()
            banner = self._tr.t("dg_resume_done", count=count)
        elif sub in ("cd", "ck") and len(parts) >= 3:   # cleanup offer: delete / keep
            self._disk_cleanup_answer(cb_id, chat_id, msg_id, user_id, parts[2], delete=sub == "cd")
            return
        elif sub == "sc":
            new_val = not self._automation.get_disk_guard_config().get("suggest_cleanup", True)
            self._save_disk_guard(suggest_cleanup=new_val)
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif sub == "fc":
            new_val = not self._automation.get_disk_forecast_config()["enabled"]
            self._settings.save({("disk_forecast", "enabled"): new_val})
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif sub == "fh":
            cur = int(self._automation.get_disk_forecast_config()["alert_hours"])
            nxt = ALERT_STEPS[(ALERT_STEPS.index(cur) + 1) % len(ALERT_STEPS)] if cur in ALERT_STEPS else 48
            self._settings.save({("disk_forecast", "alert_hours"): nxt})
            toast = self._tr.t("settings_saved")
        elif sub == "in" and len(parts) >= 3 and parts[2] in ("min", "mg"):
            field = "dk_min" if parts[2] == "min" else "dk_mg"
            self._arm_input(chat_id, user_id, field, msg_id, {})
            markup = {"inline_keyboard": [[self._btn_cancel("dk:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("dg_prompt_min" if field == "dk_min" else "dg_prompt_margin"), reply_markup=markup)
            self._ack(cb_id)
            return
        text, markup = self._render_disk_guard_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _disk_cleanup_answer(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, offer_id: str, delete: bool) -> None:
        offer = self._automation.take_cleanup_offer(offer_id) if self._automation is not None else None
        if offer is None:
            self._ack(cb_id, self._tr.t("dg_cleanup_gone"), alert=True)
            return
        if not delete:
            self._ack(cb_id)
            self._update_msg(chat_id, msg_id, self._tr.t("dg_cleanup_kept"))
            return
        self._ack(cb_id, self._tr.t("dg_cleanup_running"))
        self._run_bg(self._disk_cleanup_bg, chat_id, msg_id, user_id, [str(h) for h in offer.get("hashes") or []])

    def _disk_cleanup_bg(self, chat_id: int, msg_id: int, user_id: int, hashes: list[str]) -> None:
        present = self._qbt.get_torrents(hashes=hashes) if hashes else []
        found = [str(t["hash"]) for t in present if t.get("hash")]
        freed = sum(int(t.get("size") or t.get("total_size") or 0) for t in present)
        if found:
            self._qbt.delete_torrents(found, delete_files=True)
        self._audit.record(user_id, "dk:cleanup", "files", f"{len(found)} torrents, {freed} bytes")
        self._update_msg(chat_id, msg_id, self._tr.t("dg_cleanup_done", count=len(found), size=format_size(freed)))

    def _consume_disk_guard_input(self, chat_id: int, user_id: int, field: str, panel_msg_id: int, val: str) -> bool:
        banner = ""
        if val.lower() not in ("/cancel", "/iptal"):
            try:
                num = float(val.replace(",", "."))
                lo = 0.5 if field == "dk_min" else 0.0
                if not (lo <= num <= 10000):
                    raise ValueError
            except ValueError:
                self._arm_input(chat_id, user_id, field, panel_msg_id, {})
                markup = {"inline_keyboard": [[self._btn_cancel("dk:m")]]}
                prompt = self._tr.t("dg_prompt_min" if field == "dk_min" else "dg_prompt_margin")
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('dg_invalid')}\n\n{prompt}", reply_markup=markup)
                return True
            try:
                if field == "dk_min":
                    self._save_disk_guard(min_free_gb=num)
                else:
                    self._save_disk_guard(resume_margin_gb=num)
                banner = self._tr.t("settings_saved")
            except ConfigError as exc:
                banner = self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        text, markup = self._render_disk_guard_panel(banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True
