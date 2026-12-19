"""Main menu (status panel) and hub pages: Torrents, System (v2.16.0)."""

from __future__ import annotations

import os
import shutil
import threading
import time
from datetime import datetime
from typing import Any

from api.qbittorrent import QBittorrentError
from core import clock
from core.formatters import fmt_num, format_size, format_speed, is_paused_state, truncate
from core.release_check import version_key
from core.speed_history import sparkline
from handlers.router_parts.base import RouterContext
from handlers.router_parts.common import _SORT_MODES
from monitor.entware_ops import check_opkg_updates
from telegram.client import escape_html

_UPDATE_CACHE_KEY = "update_cache"
_OPKG_CACHE_KEY = "opkg_cache"
_UPDATE_CACHE_TTL = 6 * 3600
_OPKG_CACHE_TTL = 12 * 3600
_DL_STATES = ("downloading", "forcedDL", "metaDL", "stalledDL", "forcedMetaDL", "queuedDL")
_UP_STATES = ("uploading", "forcedUP", "stalledUP", "queuedUP")
_ERR_STATES = ("error", "missingFiles")
_cache_lock = threading.Lock()
_cache_refreshing = {"flag": False}


class MenuMixin(RouterContext):
    """Main menu status panel, plus the Torrents and System hub pages."""

    # ------------------------------------------------------------------ #
    # Status cache (GitHub version, Entware packages)                     #
    # ------------------------------------------------------------------ #

    def _cache_get(self, key: str) -> dict[str, Any]:
        raw = self._state.get(key) if self._state is not None else None
        return raw if isinstance(raw, dict) else {}

    def _status_caches_stale(self) -> bool:
        now = time.time()
        upd = self._cache_get(_UPDATE_CACHE_KEY)
        opk = self._cache_get(_OPKG_CACHE_KEY)
        upd_stale = now - float(upd.get("checked_at") or 0) > _UPDATE_CACHE_TTL
        opkg_stale = opk.get("supported", True) and now - float(opk.get("checked_at") or 0) > _OPKG_CACHE_TTL
        return bool(upd_stale or opkg_stale)

    def _record_update_check(self, latest: str | None, err: str = "") -> None:
        """Store the GitHub version check result in the panel cache (manual or automatic)."""
        if self._state is None:
            return
        upd = self._cache_get(_UPDATE_CACHE_KEY)
        self._state.set(_UPDATE_CACHE_KEY, {"latest": latest or upd.get("latest") or "", "error": err, "checked_at": time.time()})

    def _record_opkg_check(self, res: dict[str, Any]) -> None:
        """Store the opkg check result in the panel cache (manual or automatic)."""
        if self._state is None:
            return
        self._state.set(
            _OPKG_CACHE_KEY,
            {
                "supported": bool(res.get("supported")),
                "ok": bool(res.get("ok")),
                "count": len(res.get("packages") or []),
                "checked_at": time.time(),
            },
        )

    def _refresh_status_caches(self, force: bool = False, min_interval: float = 60.0) -> None:
        """Refresh the stale status entries (or all of them with force).

        force: the Refresh button; still nothing is queried again within {min_interval} s of the last
        check (protects GitHub's anonymous rate limit). A refresh already running is waited for.
        """
        deadline = time.monotonic() + 120
        while True:
            with _cache_lock:
                if not _cache_refreshing["flag"]:
                    _cache_refreshing["flag"] = True
                    break
            if not force or time.monotonic() > deadline:
                return
            time.sleep(0.5)
        try:
            now = time.time()
            if self._state is None:
                return
            upd_age = now - float(self._cache_get(_UPDATE_CACHE_KEY).get("checked_at") or 0)
            if upd_age > _UPDATE_CACHE_TTL or (force and upd_age > min_interval):
                latest, err = self._fetch_latest_github_version()
                self._record_update_check(latest, err)
            opk = self._cache_get(_OPKG_CACHE_KEY)
            opk_age = now - float(opk.get("checked_at") or 0)
            if opk.get("supported", True) and (opk_age > _OPKG_CACHE_TTL or (force and opk_age > min_interval)):
                self._record_opkg_check(check_opkg_updates())
        finally:
            with _cache_lock:
                _cache_refreshing["flag"] = False

    def _dashboard_force_refresh(self, chat_id: int, msg_id: int, is_admin: bool) -> None:
        """Refresh: check qBot and Entware right away, then update the same panel."""
        try:
            self._refresh_status_caches(force=True)
        finally:
            self._dash_checking = False
        text, markup = self._render_menu(is_admin=is_admin)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    # ------------------------------------------------------------------ #
    # Status panel                                                        #
    # ------------------------------------------------------------------ #

    def _checked_label(self, ts: Any) -> str:
        try:
            dt = datetime.fromtimestamp(float(ts))
        except (TypeError, ValueError, OSError):
            return ""
        fmt = "%H:%M" if dt.date() == datetime.now().date() else "%d.%m %H:%M"
        return self._tr.t("dash_checked", time=dt.strftime(fmt))

    @staticmethod
    def _dash_line(on: bool, name: str, detail: str = "") -> str:
        """Only enabled systems are listed: an empty text when off (dropped from the section)."""
        if not on:
            return ""
        return f"🟢 <b>{name}</b>" + (f" — {detail}" if detail else "")

    def _dash_qbt_section(self, is_admin: bool) -> tuple[list[str], list[dict[str, Any]]]:
        lines: list[str] = []
        torrents: list[dict[str, Any]] = []
        try:
            ver = self._qbt.get_app_version()
            tr_info = self._qbt.get_transfer_info() or {}
            torrents = self._visible(self._qbt.get_torrents())   # own torrents only, when set so
        except QBittorrentError as exc:
            lines.append(self._tr.t("dash_qbt_down", error=escape_html(str(exc)[:120])))
            return lines, torrents
        online = str(tr_info.get("connection_status") or "").lower() != "disconnected"
        conn = self._tr.t("dash_conn_ok" if online else "dash_conn_off")
        lines.append(self._tr.t("dash_qbt", ver=escape_html(ver), conn=conn))
        lines.append(
            self._tr.t(
                "dash_speed",
                dl=format_speed(tr_info.get("dl_info_speed", 0)),
                ul=format_speed(tr_info.get("up_info_speed", 0)),
            )
        )
        lines.extend(self._dash_speed_chart())
        lines.append(
            self._tr.t(
                "dash_torrents",
                total=len(torrents),
                downloading=sum(1 for t in torrents if t.get("state") in _DL_STATES),
                seeding=sum(1 for t in torrents if t.get("state") in _UP_STATES),
                paused=sum(1 for t in torrents if is_paused_state(str(t.get("state", "")))),
                errored=sum(1 for t in torrents if t.get("state") in _ERR_STATES),
            )
        )
        return lines, torrents

    def _dash_speed_chart(self) -> list[str]:
        """Mini chart of the last 24 hours (hourly averages), once there are at least two hours of data."""
        hist = getattr(self._automation, "speed_history", None) if self._automation is not None else None
        if hist is None or not hist.has_data():
            return []
        dl, ul, peak_dl, peak_ul = hist.series()
        return [
            self._tr.t("dash_chart_dl", chart=sparkline(dl), peak=format_speed(peak_dl)),
            self._tr.t("dash_chart_ul", chart=sparkline(ul), peak=format_speed(peak_ul)),
        ]

    def _dash_disk_line(self) -> str | None:
        path = ""
        if self._automation is not None:
            try:
                path = self._automation.resolve_disk_guard_path()
            except Exception:
                path = ""
        path = path or self._default_save_path
        if not path or not os.path.isdir(path):
            return None
        try:
            usage = shutil.disk_usage(path)
        except OSError:
            return None
        pct = int(round((usage.total - usage.free) * 100 / usage.total)) if usage.total else 0
        return self._tr.t("dash_disk", free=format_size(usage.free), total=format_size(usage.total), pct=pct)

    def _dash_updates_section(self) -> list[str]:
        lines = [self._tr.t("dash_section_updates")]
        if getattr(self, "_dash_checking", False):
            lines.append(self._tr.t("dash_checking"))
        upd = self._cache_get(_UPDATE_CACHE_KEY)
        cur = f"v{self._app_version}"
        latest = str(upd.get("latest") or "")
        checked = self._checked_label(upd.get("checked_at"))
        if not latest:
            lines.append(self._tr.t("dash_qbot_unknown", ver=cur))
        elif version_key(latest) > version_key(self._app_version):
            lines.append(self._tr.t("dash_qbot_new", ver=cur, latest=escape_html(latest), checked=checked))
        else:
            lines.append(self._tr.t("dash_qbot_latest", ver=cur, checked=checked))
        opk = self._cache_get(_OPKG_CACHE_KEY)
        if opk.get("supported", True):
            if not opk.get("checked_at"):
                lines.append(self._tr.t("dash_opkg_unknown"))
            elif int(opk.get("count") or 0) > 0:
                lines.append(self._tr.t("dash_opkg_some", count=int(opk["count"]), checked=self._checked_label(opk.get("checked_at"))))
            else:
                lines.append(self._tr.t("dash_opkg_none", checked=self._checked_label(opk.get("checked_at"))))
        return lines

    def _dash_automation_section(self, torrents: list[dict[str, Any]]) -> list[str]:
        t = self._tr.t
        lines = [t("dash_section_auto")]
        auto = self._automation
        notifier = self._notifier
        gib = 1024 ** 3

        # Disk guard
        if auto is not None:
            dg = auto.get_disk_guard_config()
            _p, free = auto.disk_guard_free_bytes()
            detail = t("dash_dg", threshold=format_size(int(dg["min_free_gb"] * gib)), free=format_size(free) if free is not None else "—")
            paused = len(auto.disk_guard_paused_hashes())
            if paused:
                detail += " · " + t("dash_dg_paused", count=paused)
            lines.append(self._dash_line(dg["enabled"], t("btn_disk_guard"), detail))

        # Auto recovery
        if notifier is not None:
            errored = sum(1 for x in torrents if x.get("state") in _ERR_STATES)
            lines.append(self._dash_line(notifier.recover_enabled, t("btn_recover"), t("dash_rc", errored=errored)))

        # Watchdog
        wd_on = bool(getattr(notifier, "_wd_enabled", False)) if notifier is not None else False
        cmd = (self._watchdog_restart_cmd or "").strip()
        wd_detail = t("dash_wd", cmd=escape_html(os.path.basename(cmd.split()[0]))) if cmd else t("dash_wd_nocmd")
        lines.append(self._dash_line(wd_on, "Watchdog", wd_detail))

        if auto is not None:
            oom = auto.get_oom_config()
            lines.append(self._dash_line(oom["enabled"], t("settings_btn_oom"), t("dash_oom", ram=oom["ram_warn_percent"], swap=oom["swap_warn_percent"])))

        # Zamanlayici
        if self._scheduler is not None:
            sm = self._scheduler.get_summary()
            prof = sm.get("current_profile") or "day"
            dl = sm["night_dl_bytes"] if prof == "night" else sm["day_dl_bytes"]
            ul = sm["night_ul_bytes"] if prof == "night" else sm["day_ul_bytes"]
            lines.append(
                self._dash_line(
                    bool(sm.get("enabled")),
                    t("menu_btn_schedule"),
                    t("dash_sched", profile=t("sched_profile_night" if prof == "night" else "sched_profile_day"),
                      dl=format_speed(dl) if dl else "∞", ul=format_speed(ul) if ul else "∞"),
                )
            )

        # Smart rules and seeding target
        if notifier is not None:
            sr = notifier.get_smart_rules_config()
            lines.append(
                self._dash_line(
                    sr["enabled"],
                    t("settings_btn_rules"),
                    t("dash_rules", ratio=fmt_num(sr['ratio_limit'], 2) if sr["ratio_limit"] else "—",
                      stalled=sr["stalled_days"] or "—", action=t("dash_act_pause" if sr["action"] == "pause" else "dash_act_notify")),
                )
            )
            hours = int(self._seed_target_hours)
            lines.append(
                self._dash_line(
                    hours > 0,
                    t("dash_seed_name"),
                    t("dash_seed", hours=hours, autopause=t("dash_seed_ap") if notifier.global_auto_pause else ""),
                )
            )

        if auto is not None:
            qh = auto.get_quiet_config()
            lines.append(self._dash_line(qh["enabled"], t("settings_btn_quiet"), t("dash_quiet", start=qh["start"], end=qh["end"])))
            dg_cfg = auto.get_digest_config()
            freq = t("digest_freq_daily" if dg_cfg["frequency"] == "daily" else "digest_freq_weekly")
            lines.append(self._dash_line(dg_cfg["enabled"], t("settings_btn_digest"), t("dash_digest", freq=freq, time=dg_cfg["time"])))
            at = auto.get_auto_tasks_config()
            tasks = []
            if at["opkg_enabled"]:
                tasks.append(t("dash_task_opkg", freq=t("digest_freq_daily" if at["opkg_frequency"] == "daily" else "digest_freq_weekly")))
            if at["smart_enabled"]:
                tasks.append(t("dash_task_smart", day=at["smart_day_of_month"]))
            if at["wan_ip_enabled"]:
                tasks.append(t("dash_task_wan", minutes=at["wan_ip_interval_min"]))
            lines.append(self._dash_line(bool(tasks), t("settings_btn_autotasks"), ", ".join(tasks)))

        if self._watcher is not None:
            lines.append(
                self._dash_line(
                    self._watcher.enabled,
                    t("settings_btn_monitor"),
                    t("dash_health", disk=getattr(self._watcher, "_disk_warn_pct", "—"), temp=getattr(self._watcher, "_temp_warn_c", "—")),
                )
            )

        if auto is not None:
            today = auto.traffic.summary()["today"]
            lines.append(self._dash_line(auto.traffic.enabled, t("btn_traffic"), t("dash_traffic", dl=format_size(today[0]), ul=format_size(today[1]))))
            since = auto.wan.outage_since()
            if since is not None:
                wan_detail = t("dash_wan_offline", since=datetime.fromtimestamp(since).strftime("%d.%m %H:%M"))
            else:
                wan_detail = t("dash_wan_online", count=auto.wan.stats(30)[0])
            lines.append(self._dash_line(auto.wan.enabled, t("btn_wan_monitor"), wan_detail))

        lines.append(self._dash_line(self._pin.enabled, t("btn_pin"), t("dash_pin", minutes=self._pin.grace_minutes)))
        active = [ln for ln in lines[1:] if ln]
        return [lines[0]] + (active or [t("dash_auto_none")])

    def _render_dashboard_text(self, is_admin: bool) -> str:
        parts: list[str] = [self._tr.t("menu_title"), ""]
        qbt_lines, torrents = self._dash_qbt_section(is_admin)
        parts.extend(qbt_lines)
        if not is_admin:
            return "\n".join(parts)
        disk = self._dash_disk_line()
        if disk:
            parts.append(disk)
        system_lines = [
            line for line in (
                self._dash_computer_line() if hasattr(self, "_dash_computer_line") else None,
                self._dash_terminal_line() if hasattr(self, "_dash_terminal_line") else None,
            ) if line
        ]
        if system_lines:
            parts.append("")
            parts.append(f"<b>{self._tr.t('btn_system')}</b>")
            parts.extend(system_lines)
        parts.append("")
        parts.extend(self._dash_updates_section())
        # The Protection & Automation block moved to its own "Active Tasks" screen (enh I, v2.33.3),
        # to keep the main panel short; open it from the ⚡ button.
        if clock.supported() and clock.system_clock_is_utc():
            parts.extend(["", self._tr.t("dash_tz_warning")])
        if self._status_caches_stale():
            self._run_bg(self._refresh_status_caches, quiet=True)
        return "\n".join(parts)

    def _render_menu(self, is_admin: bool) -> tuple[str, dict[str, Any]]:
        text = self._render_dashboard_text(is_admin)
        t = self._tr.t
        if not is_admin:
            user_rows = [[
                {"text": f"📋 {t('menu_btn_list')}", "callback_data": "hb:tr"},
                self._btn_refresh("mn:home"),
            ]]
            return text, {"inline_keyboard": user_rows}
        # Main menu order: My Computer, System, Terminal, Torrents, Settings
        main: list[dict[str, str]] = [
            {"text": f"💻 {t('btn_computer')}", "callback_data": "pc:m"},
            {"text": f"🖥 {t('btn_system')}", "callback_data": "hb:sy"},
            {"text": f"⌨️ {t('btn_terminal')}", "callback_data": "sh:m"},
            {"text": f"📋 {t('menu_btn_list')}", "callback_data": "hb:tr"},
            {"text": f"⚡ {t('btn_active_tasks')}", "callback_data": "az:m"},
        ]
        main.append({"text": f"⚙️ {t('menu_btn_settings')}", "callback_data": "cf:m"})
        rows: list[list[dict[str, str]]] = [main[i:i + 2] for i in range(0, len(main), 2)]
        pins = []
        for code in self.get_pinned_shortcuts():
            emoji, lkey, cb = self._pinnable_map()[code]
            pins.append({"text": f"{emoji} {t(lkey)}", "callback_data": cb})
        rows.extend(pins[i:i + 2] for i in range(0, len(pins), 2))
        rows.append([self._btn_refresh("mn:rf")])
        return text, {"inline_keyboard": rows}

    @staticmethod
    def _pinnable_map() -> dict[str, tuple[str, str, str]]:
        from handlers.features._shared import PINNABLE_MAP

        return PINNABLE_MAP

    def render_active_tasks(self) -> tuple[str, dict[str, Any]]:
        """The Active Tasks screen (enh I, v2.33.3): the Protection & Automation overview on its own page."""
        t = self._tr.t
        try:
            torrents = self._qbt.get_torrents()
        except QBittorrentError:
            torrents = []
        lines = [t("active_tasks_title"), ""]
        lines.extend(self._dash_automation_section(torrents))
        markup = {"inline_keyboard": [self._nav_row(back="mn:home", refresh="az:m")]}
        return "\n".join(lines), markup

    # ------------------------------------------------------------------ #
    # Hub pages                                                           #
    # ------------------------------------------------------------------ #

    def _render_torrents_hub(self, is_admin: bool, notice: str = "", chat_id: int | None = None, can_control: bool | None = None) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        sort_code = self._get_sort(chat_id) if chat_id is not None else "ad"
        sf, sr, sk = _SORT_MODES.get(sort_code, _SORT_MODES["ad"])
        try:
            torrents = self._visible(self._qbt.get_torrents(sort=sf, reverse=sr))
        except QBittorrentError as exc:
            torrents = []
            notice = notice or t("dash_qbt_down", error=escape_html(str(exc)[:120]))
        text = t(
            "hub_torrents_msg",
            total=len(torrents),
            downloading=sum(1 for x in torrents if x.get("state") in _DL_STATES),
            seeding=sum(1 for x in torrents if x.get("state") in _UP_STATES),
            paused=sum(1 for x in torrents if is_paused_state(str(x.get("state", "")))),
            errored=sum(1 for x in torrents if x.get("state") in _ERR_STATES),
        )
        if torrents:
            head, sep, rest = text.partition("\n\n")
            names = self._hub_torrent_names(torrents, t(sk))
            text = f"{head}\n\n{names}{sep}{rest}" if sep else f"{text}\n\n{names}"
        if notice:
            text = f"{notice}\n\n{text}"
        rows: list[list[dict[str, str]]] = [[{"text": f"📋 {t('filter_all')}", "callback_data": "ls:all:0"}]]
        if is_admin if can_control is None else can_control:  # operators: search and the control buttons
            rows[0].append({"text": f"🔎 {t('menu_btn_search')}", "callback_data": "sr:m"})
        if is_admin:
            rows.append([{"text": f"🏷 {t('menu_btn_categories')}", "callback_data": "ct:m"}, {"text": f"📡 {t('menu_btn_rss')}", "callback_data": "rs:fd"}])
            rows.append([{"text": f"⚡ {t('settings_cat_dl')}", "callback_data": "cf:c:dl"}])
        rows.append([self._btn_home(), self._btn_refresh("hb:tr")])
        return text, {"inline_keyboard": rows}

    @staticmethod
    def _hub_torrent_names(torrents: list[dict[str, Any]], sort_label: str, limit: int = 60) -> str:
        """Torrent names (in the chosen sort order), as many as fit Telegram's 4096-character limit."""
        icons = {**{s: "⬇️" for s in _DL_STATES}, **{s: "⬆️" for s in _UP_STATES}, **{s: "⚠️" for s in _ERR_STATES}}
        lines = [f"🔀 <i>{escape_html(sort_label)}</i>"]
        budget = 2600
        for idx, tor in enumerate(torrents[:limit], start=1):
            state = str(tor.get("state", ""))
            icon = "⏸" if is_paused_state(state) else icons.get(state, "✅" if float(tor.get("progress", 0)) >= 1 else "•")
            line = f"{idx}. {icon} {escape_html(truncate(str(tor.get('name', '')), 42))}"
            budget -= len(line) + 1
            if budget < 0:
                lines.append(f"… +{len(torrents) - idx + 1}")
                break
            lines.append(line)
        else:
            if len(torrents) > limit:
                lines.append(f"… +{len(torrents) - limit}")
        return "\n".join(lines)

    def _render_system_hub(self) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        rows = [
            [{"text": f"🖥 {t('menu_btn_sysinfo')}", "callback_data": "sy:sum"}, {"text": f"📶 {t('btn_traffic')}", "callback_data": "tf:m"}],
            [{"text": f"🌐 {t('btn_wan_monitor')}", "callback_data": "wn:m"}, {"text": f"🧩 {t('menu_btn_services')}", "callback_data": "sv:ls"}],
            [{"text": f"📦 {t('menu_btn_opkg')}", "callback_data": "op:ck"}, {"text": f"⬆️ {t('menu_btn_update')}", "callback_data": "up:ck"}],
            [{"text": f"📜 {t('menu_btn_logs')}", "callback_data": "lg:qbot"}, {"text": f"🧹 {t('menu_btn_cleanup')}", "callback_data": "cl:sc"}],
            [{"text": f"📁 {t('menu_btn_files')}", "callback_data": "fm:m"}],
            [self._btn_home(), self._btn_refresh("hb:sy")],
        ]
        lines = [t("hub_system_msg"), ""]
        lines.extend(self._system_hub_summary_lines())
        lines.extend(self._dash_updates_section())
        return "\n".join(lines), {"inline_keyboard": rows}

    def _system_hub_summary_lines(self) -> list[str]:
        """A short traffic / outages / services summary on the System panel (enh J, v2.33.2)."""
        from monitor.entware_ops import count_entware_services
        t = self._tr.t
        lines: list[str] = []
        auto = self._automation
        if auto is not None:
            today = auto.traffic.summary()["today"]
            lines.append("📶 " + t("dash_traffic", dl=format_size(today[0]), ul=format_size(today[1])))
            since = auto.wan.outage_since()
            if since is not None:
                lines.append("🌐 " + t("dash_wan_offline", since=datetime.fromtimestamp(since).strftime("%d.%m %H:%M")))
            else:
                lines.append("🌐 " + t("dash_wan_online", count=auto.wan.stats(30)[0]))
        svc = count_entware_services()
        if svc:
            lines.append("🧩 " + t("hub_services_count", count=svc))
        return ([*lines, ""] if lines else [])

    def _handle_hub_callback(self, cb_id: str, chat_id: int, msg_id: int, parts: list[str], is_admin: bool, can_control: bool | None = None) -> None:
        if parts[1] == "tr":
            text, markup = self._render_torrents_hub(is_admin, chat_id=chat_id, can_control=can_control)
        elif parts[1] == "sy" and is_admin:
            text, markup = self._render_system_hub()
        else:
            self._deny(cb_id)
            return
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id)
