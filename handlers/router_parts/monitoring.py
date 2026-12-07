"""Izleme panelleri: otomatik kurtarma, WAN kesinti, trafik ve disk korumasi."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from api.qbittorrent import QBittorrentError
from core.config import ConfigError, update_config_values
from core.formatters import format_size
from core.wan_monitor import fmt_duration, fmt_range
from handlers.router_parts.base import RouterContext
from telegram.client import escape_html


class MonitoringMixin(RouterContext):
    """Izleme panelleri: otomatik kurtarma, WAN kesinti, trafik ve disk korumasi."""


    # ---- Otomatik Kurtarma (v2.14.0) ----

    def _render_recover_panel(self, banner: str = "") -> Tuple[str, Dict[str, Any]]:
        home = {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}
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
            {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:aut"},
            {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "rc:m"},
            home,
        ])
        return text, {"inline_keyboard": rows}

    def _handle_recover_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        n = self._notifier
        if n is None:
            self._tg.answer_callback_query(cb_id)
            return
        banner = ""
        toast: Optional[str] = None
        if parts[1] == "tg":
            new_val = not n.recover_enabled
            n.set_recover_enabled(new_val)
            if self._config_path is not None:
                update_config_values(self._config_path, {("auto_recover", "enabled"): new_val})
            self._cfg.setdefault("auto_recover", {})["enabled"] = new_val
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif parts[1] == "run":
            banner = self._tr.t("rc_run_done", count=n.recover_now())
        text, markup = self._render_recover_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    # ---- WAN Kesinti Izleme (v2.13.0) ----

    def _render_wan_panel(self, banner: str = "") -> Tuple[str, Dict[str, Any]]:
        home = {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}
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
            {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "hb:sy"},
            {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "wn:m"},
            home,
        ])
        return text, {"inline_keyboard": rows}

    def _handle_wan_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        if self._automation is None:
            self._tg.answer_callback_query(cb_id)
            return
        wan = self._automation.wan
        sub = parts[1]
        banner = ""
        toast: Optional[str] = None
        if sub == "tg":
            new_val = not wan.enabled
            wan.set_enabled(new_val)
            if self._config_path is not None:
                update_config_values(self._config_path, {("wan_monitor", "enabled"): new_val})
            self._cfg.setdefault("wan_monitor", {})["enabled"] = new_val
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif sub == "cl":
            markup = {
                "inline_keyboard": [
                    [{"text": f"🗑 {self._tr.t('btn_wn_clear_yes')}", "callback_data": "wn:clok"}],
                    [{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "wn:m"}],
                ]
            }
            self._update_msg(chat_id, msg_id, self._tr.t("wn_clear_confirm"), reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        elif sub == "clok":
            wan.clear_history()
            banner = self._tr.t("wn_clear_done")
        text, markup = self._render_wan_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    # ---- Trafik Ozeti (v2.12.0) ----

    def _render_traffic_panel(self, banner: str = "") -> Tuple[str, Dict[str, Any]]:
        home = {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}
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
        if not meter.enabled:
            text += "\n\n" + self._tr.t("tf_disabled_hint")
        if banner:
            text = f"{banner}\n\n{text}"
        rows = [
            [{"text": f"{'🟢' if meter.enabled else '⚪'} {self._tr.t('btn_tf_toggle')}", "callback_data": "tf:tg"}],
            [{"text": f"🗑 {self._tr.t('btn_tf_reset')}", "callback_data": "tf:rs"}],
            [
                {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "hb:sy"},
                {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "tf:m"},
                home,
            ],
        ]
        return text, {"inline_keyboard": rows}

    def _handle_traffic_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: List[str]) -> None:
        if self._automation is None:
            self._tg.answer_callback_query(cb_id)
            return
        meter = self._automation.traffic
        sub = parts[1]
        banner = ""
        toast: Optional[str] = None
        if sub == "tg":
            new_val = not meter.enabled
            meter.set_enabled(new_val)
            if self._config_path is not None:
                update_config_values(self._config_path, {("traffic", "enabled"): new_val})
            self._cfg.setdefault("traffic", {})["enabled"] = new_val
            if new_val:
                meter.sample()
            toast = self._tr.t("on_label" if new_val else "off_label")
        elif sub == "rs":
            markup = {
                "inline_keyboard": [
                    [{"text": f"🗑 {self._tr.t('btn_tf_reset_yes')}", "callback_data": "tf:rsok"}],
                    [{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "tf:m"}],
                ]
            }
            self._update_msg(chat_id, msg_id, self._tr.t("tf_reset_confirm"), reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        elif sub == "rsok":
            meter.reset()
            banner = self._tr.t("tf_reset_done")
        text, markup = self._render_traffic_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

    # ---- Disk Korumasi (v2.10.0) ----

    def _render_disk_guard_panel(self, banner: str = "") -> Tuple[str, Dict[str, Any]]:
        auto = self._automation
        if auto is None:
            return self._tr.t("api_error", error="automation unavailable"), {"inline_keyboard": [[{"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"}]]}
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
        if banner:
            text = f"{banner}\n\n{text}"
        rows: List[List[Dict[str, str]]] = [
            [{"text": f"{'🟢' if cfg['enabled'] else '⚪'} {self._tr.t('btn_dg_toggle')}", "callback_data": "dk:tg"}],
            [
                {"text": f"📉 {self._tr.t('btn_dg_min')}", "callback_data": "dk:in:min"},
                {"text": f"📈 {self._tr.t('btn_dg_margin')}", "callback_data": "dk:in:mg"},
            ],
        ]
        if auto.disk_guard_paused_hashes():
            rows.append([{"text": f"▶️ {self._tr.t('btn_dg_resume')}", "callback_data": "dk:rs"}])
        rows.append([
            {"text": f"⬅️ {self._tr.t('btn_back')}", "callback_data": "cf:c:aut"},
            {"text": f"🔄 {self._tr.t('btn_refresh')}", "callback_data": "dk:m"},
            {"text": f"🏠 {self._tr.t('btn_menu')}", "callback_data": "mn:home"},
        ])
        return text, {"inline_keyboard": rows}

    def _save_disk_guard(self, **kwargs: Any) -> None:
        if self._automation is None:
            return
        cfg = self._automation.update_disk_guard_config(**kwargs)
        updates = {("disk_guard", k): cfg[k] for k in kwargs if k in cfg}
        if self._config_path is not None and updates:
            update_config_values(self._config_path, updates)
        sec = self._cfg.setdefault("disk_guard", {})
        for (_s, k), v in updates.items():
            sec[k] = v

    def _handle_disk_guard_callback(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: List[str]) -> None:
        sub = parts[1]
        toast: Optional[str] = None
        banner = ""
        if self._automation is None:
            self._tg.answer_callback_query(cb_id)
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
        elif sub == "in" and len(parts) >= 3 and parts[2] in ("min", "mg"):
            field = "dk_min" if parts[2] == "min" else "dk_mg"
            self._arm_input(chat_id, user_id, field, msg_id, {})
            markup = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "dk:m"}]]}
            self._update_msg(chat_id, msg_id, self._tr.t("dg_prompt_min" if field == "dk_min" else "dg_prompt_margin"), reply_markup=markup)
            self._tg.answer_callback_query(cb_id)
            return
        text, markup = self._render_disk_guard_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._tg.answer_callback_query(cb_id, text=toast)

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
                markup = {"inline_keyboard": [[{"text": f"❌ {self._tr.t('btn_cancel')}", "callback_data": "dk:m"}]]}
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
