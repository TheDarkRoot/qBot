"""Scheduled tasks: opkg check, daily qBot version check and the monthly S.M.A.R.T. test."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any

from core import notify_buttons as nb
from core.app_release import RELEASE
from core.automation_parts.context import AutomationContext
from core.automation_parts.helpers import _fmt_elapsed
from core.formatters import fmt_hours
from core.localize import per_recipient_language
from core.release_check import fetch_latest_version, is_newer
from monitor.entware_ops import (
    check_opkg_updates,
    get_smart_test_snapshot,
    start_smart_short_test,
)
from monitor.system_info import collect_system_snapshot
from telegram.client import escape_html


class AutoTasksMixin(AutomationContext):
    """Scheduled opkg check, qBot version check and S.M.A.R.T. test."""

    # ---- Scheduled automatic opkg check ----

    def _check_auto_opkg_once(self) -> None:
        cfg = self.get_auto_tasks_config()
        if not cfg["opkg_enabled"]:
            return

        now_dt = datetime.now()
        if cfg["opkg_frequency"] == "weekly" and now_dt.weekday() != cfg["opkg_weekday"]:
            return

        hh, mm = map(int, cfg["opkg_time"].split(":"))
        if (now_dt.hour, now_dt.minute) < (hh, mm):
            return

        today_key = now_dt.strftime("%Y-%m-%d")
        last_run = str(self._state.get("auto_opkg_last_run") or "") if self._state else ""
        if last_run == today_key:
            return
        if self._state is not None:
            self._state.set("auto_opkg_last_run", today_key)

        res = check_opkg_updates()
        if self._state is not None:
            # the status panel on the main menu uses this result as well
            self._state.set("opkg_cache", {"supported": bool(res.get("supported")), "ok": bool(res.get("ok")),
                                           "count": len(res.get("packages") or []), "checked_at": time.time()})
        if not res.get("supported") or not res.get("ok"):
            return
        pkgs = res.get("packages") or []
        if not pkgs:
            return
        self._send_opkg_notice(pkgs)

    @per_recipient_language
    def _send_opkg_notice(self, pkgs: list[dict[str, str]]) -> None:
        lines = [self._tr.t("auto_opkg_notify_header", count=len(pkgs)), ""]
        for p in pkgs[:20]:
            lines.append(
                f"• <b>{escape_html(p['name'])}</b>: <code>{escape_html(p['old'])}</code> → <code>{escape_html(p['new'])}</code>"
            )
        if len(pkgs) > 20:
            lines.append(f"<i>… +{len(pkgs) - 20}</i>")
        mk = {
            "inline_keyboard": [
                [{"text": f"⬆️ {self._tr.t('btn_opkg_upgrade', count=len(pkgs))}", "callback_data": "op:up"}]
            ]
        }
        mk = nb.with_nav(self._tr, [nb.OPKG, nb.SERVICES], mk)
        self._broadcast("\n".join(lines), reply_markup=mk, critical=False)

    # ---- Daily qBot version check ----

    def _check_qbot_update_once(self) -> None:
        """Check GitHub's newest release once a day; announce a new version only ONCE."""
        cfg = self.get_auto_tasks_config()
        if not cfg["qbot_update_enabled"] or not self._app_version or not self._github_repo:
            return
        now_dt = datetime.now()
        hh, mm = map(int, cfg["qbot_update_time"].split(":"))
        if (now_dt.hour, now_dt.minute) < (hh, mm):
            return
        today_key = now_dt.strftime("%Y-%m-%d")
        if self._state is None or str(self._state.get("auto_upd_last_run") or "") == today_key:
            return
        self._state.set("auto_upd_last_run", today_key)

        channel = str(getattr(self, "_update_channel", "stable") or "stable")
        RELEASE.look(self._github_repo, self._app_version, self._state, channel == "beta")
        latest, err = fetch_latest_version(self._github_repo, self._app_version, channel=channel)
        prev = self._state.get("update_cache")
        prev_latest = str(prev.get("latest") or "") if isinstance(prev, dict) else ""
        # the status panel on the main menu uses this result as well
        self._state.set("update_cache", {"latest": latest or prev_latest, "error": err, "checked_at": time.time()})
        if not is_newer(latest, self._app_version, allow_pre=channel == "beta") or str(self._state.get("auto_upd_notified") or "") == latest:
            return
        self._state.set("auto_upd_notified", latest)
        self._send_key_alert("auto_upd_notify", [nb.UPDATE], False,
                             latest=escape_html(str(latest)), current=escape_html(f"v{self._app_version}"))

    # ---- Monthly automatic S.M.A.R.T. short test ----

    def _run_scheduled_smart_bg(self) -> None:
        try:
            with self._lock:
                dpaths = list(self._disk_paths)
                sdevs = list(self._smart_devices)
                spath = self._default_save_path

            snap = collect_system_snapshot(
                disk_paths=dpaths,
                smart_devices=sdevs,
                preferred_save_path=spath,
                skip_standby=False,
            )
            smart_list = [
                str(s.get("device") or "")
                for s in (snap.get("smart") or [])
                if s.get("smart_supported") and s.get("device")
            ]
            for dev in smart_list[:4]:
                if self._stop_event.is_set():
                    return
                start_info = start_smart_short_test(dev)
                if not start_info.get("ok"):
                    continue
                used_sat = bool(start_info.get("used_sat", False))
                started_ts = float(start_info["started_ts"])
                est_min = int(start_info.get("est_minutes", 2))
                if self._stop_event.wait(min(35, max(15, est_min * 15))):
                    return

                deadline = time.monotonic() + est_min * 60 + 180
                final_snap = get_smart_test_snapshot(dev, use_sat=used_sat)
                while (
                    time.monotonic() < deadline
                    and not self._stop_event.is_set()
                    and final_snap.get("ok")
                    and final_snap.get("in_progress")
                ):
                    if self._stop_event.wait(20):
                        return
                    final_snap = get_smart_test_snapshot(dev, use_sat=used_sat)

                if not final_snap.get("ok"):
                    continue

                self._send_smart_report(dev, final_snap, start_info, started_ts, time.time())
        finally:
            with self._lock:
                self._smart_task_running = False

    @per_recipient_language
    def _send_smart_report(self, dev: str, final_snap: dict[str, Any], start_info: dict[str, Any],
                           started_ts: float, finished_ts: float) -> None:
        hl = final_snap["health"]
        hl_disp = "🟢 PASSED" if hl == "PASSED" else ("🔴 FAILED" if hl == "FAILED" else "⚪ —")
        temp_disp = f"{final_snap['temp_c']}°C" if final_snap.get("temp_c") is not None else "—"
        poh_disp = fmt_hours(final_snap['power_on_hours']) if final_snap.get("power_on_hours") is not None else "—"
        report = self._tr.t(
            "smart_test_report",
            device=escape_html(dev),
            model=escape_html(final_snap["model"]),
            serial=escape_html(final_snap["serial"]),
            test_type=escape_html(final_snap["test_type"]),
            status=escape_html(final_snap["test_status"]),
            health=hl_disp,
            started=start_info["started_str"],
            finished=datetime.fromtimestamp(finished_ts).strftime("%d.%m.%Y %H:%M:%S"),
            elapsed=_fmt_elapsed(int(round(finished_ts - started_ts))),
            temp=temp_disp,
            poh=poh_disp,
            lifetime=escape_html(str(final_snap["test_lifetime_hours"])),
            lba=escape_html(str(final_snap["test_lba"])),
            reall=final_snap.get("reallocated") if final_snap.get("reallocated") is not None else "—",
            pend=final_snap.get("pending") if final_snap.get("pending") is not None else "—",
            uncorr=final_snap.get("uncorrectable") if final_snap.get("uncorrectable") is not None else "—",
            crc=final_snap.get("crc_errors") if final_snap.get("crc_errors") is not None else "—",
        )
        self._broadcast(report, reply_markup=nb.with_nav(self._tr, [nb.DISKS]), critical=(hl == "FAILED"))

    def _check_auto_smart_once(self) -> None:
        cfg = self.get_auto_tasks_config()
        if not cfg["smart_enabled"]:
            return

        now_dt = datetime.now()
        if now_dt.day != cfg["smart_day_of_month"]:
            return

        hh, mm = map(int, cfg["smart_time"].split(":"))
        if (now_dt.hour, now_dt.minute) < (hh, mm):
            return

        month_key = now_dt.strftime("%Y-%m")
        last_run = str(self._state.get("auto_smart_last_month") or "") if self._state else ""
        if last_run == month_key:
            return

        with self._lock:
            if self._smart_task_running:
                return
            self._smart_task_running = True

        if self._state is not None:
            self._state.set("auto_smart_last_month", month_key)

        threading.Thread(
            target=self._run_scheduled_smart_bg,
            name="qbot-auto-smart",
            daemon=True,
        ).start()

