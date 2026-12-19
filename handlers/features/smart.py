"""S.M.A.R.T. short self-test and disk standby."""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING

from core.formatters import fmt_hours
from handlers.features._shared import FeatureBase, _fmt_elapsed
from monitor.entware_ops import get_smart_test_snapshot, standby_disk, start_smart_short_test
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class SmartMixin(FeatureBase):
    """S.M.A.R.T. short self-test and disk standby."""

    def set_smart_devices_cache(self, chat_id: int, devices: list[str]) -> None:
        with self._lock:
            self._smart_devs_cache[chat_id] = list(devices)

    # The S.M.A.R.T. report values below come from smartctl in English; map the common ones to the user's
    # language and fall back to the raw text for anything unexpected (bug C, v2.33.2).
    def _smart_health_label(self, health: str) -> str:
        h = str(health or "").upper()
        if h == "PASSED":
            return f"🟢 {self._tr.t('smart_health_passed')}"
        if h == "FAILED":
            return f"🔴 {self._tr.t('smart_health_failed')}"
        return "⚪ —"

    def _smart_test_type_label(self, test_type: str) -> str:
        low = str(test_type or "").lower()
        if "conveyance" in low:
            return self._tr.t("smart_type_conveyance")
        if "extended" in low or "long" in low:
            return self._tr.t("smart_type_extended")
        if "short" in low:
            return self._tr.t("smart_type_short")
        return str(test_type or "—")

    def _smart_status_label(self, status: str) -> str:
        low = str(status or "").lower()
        if "without error" in low or "completed" in low and "error" not in low:
            return self._tr.t("smart_status_ok")
        if "in progress" in low or "progress" in low:
            return self._tr.t("smart_status_progress")
        if "interrupted" in low:
            return self._tr.t("smart_status_interrupted")
        if "aborted" in low:
            return self._tr.t("smart_status_aborted")
        if "read failure" in low or "failure" in low or "failed" in low:
            return self._tr.t("smart_status_failed")
        return str(status or "—")

    def _run_smart_short_test_bg(self, chat_id: int, device: str, kind: str = "short") -> None:
        with self._lock:
            if device in self._smart_running and (time.monotonic() - self._smart_running[device]) < 900:
                self._send_msg(chat_id, self._tr.t("smart_test_busy", device=escape_html(device)))
                return
            self._smart_running[device] = time.monotonic()

        try:
            start_info = start_smart_short_test(device, kind=kind)
            if not start_info.get("ok"):
                self._send_msg(
                    chat_id,
                    self._tr.t(
                        "smart_test_start_fail",
                        device=escape_html(device),
                        error=escape_html(str(start_info.get("error", ""))),
                    ),
                )
                return

            used_sat = bool(start_info.get("used_sat", False))
            started_ts = float(start_info["started_ts"])
            est_min = int(start_info.get("est_minutes", 2))
            pre_snap = get_smart_test_snapshot(device, use_sat=used_sat)
            model = pre_snap.get("model", "Disk") if pre_snap.get("ok") else "Disk"

            self._send_msg(
                chat_id,
                self._tr.t(
                    "smart_test_started",
                    device=escape_html(device),
                    model=escape_html(model),
                    started=start_info["started_str"],
                    est_min=est_min,
                    est_finish=start_info["est_finish_str"],
                ),
            )

            # A long or conveyance test can run for hours; start it and let the user check the Disks tab
            # later, rather than holding a worker thread (enh G, v2.33.2). Only the short test is followed.
            if kind != "short":
                return

            # Follow the test until it really ends (at most the estimated duration + 3 min)
            max_wait_sec = est_min * 60 + 180
            deadline = time.monotonic() + max_wait_sec
            initial_wait = min(35, max(15, est_min * 15))
            if self._shutdown_event.wait(initial_wait):
                return

            final_snap = get_smart_test_snapshot(device, use_sat=used_sat)
            while (
                time.monotonic() < deadline
                and not self._shutdown_event.is_set()
                and final_snap.get("ok")
                and final_snap.get("in_progress")
            ):
                if self._shutdown_event.wait(20):
                    return
                final_snap = get_smart_test_snapshot(device, use_sat=used_sat)

            finished_ts = time.time()
            elapsed_str = _fmt_elapsed(int(round(finished_ts - started_ts)))
            finished_str = datetime.fromtimestamp(finished_ts).strftime("%d.%m.%Y %H:%M:%S")

            if not final_snap.get("ok"):
                self._send_msg(
                    chat_id,
                    self._tr.t(
                        "smart_test_start_fail",
                        device=escape_html(device),
                        error=escape_html(str(final_snap.get("error", ""))),
                    ),
                )
                return

            hl_disp = self._smart_health_label(final_snap["health"])
            temp_disp = f"{final_snap['temp_c']}°C" if final_snap.get("temp_c") is not None else "—"
            poh_disp = fmt_hours(final_snap['power_on_hours']) if final_snap.get("power_on_hours") is not None else "—"

            report = self._tr.t(
                "smart_test_report",
                device=escape_html(device),
                model=escape_html(final_snap["model"]),
                serial=escape_html(final_snap["serial"]),
                test_type=escape_html(self._smart_test_type_label(final_snap["test_type"])),
                status=escape_html(self._smart_status_label(final_snap["test_status"])),
                health=hl_disp,
                started=start_info["started_str"],
                finished=finished_str,
                elapsed=elapsed_str,
                temp=temp_disp,
                poh=poh_disp,
                lifetime=escape_html(str(final_snap["test_lifetime_hours"])),
                lba=escape_html(str(final_snap["test_lba"])),
                reall=final_snap.get("reallocated") if final_snap.get("reallocated") is not None else "—",
                pend=final_snap.get("pending") if final_snap.get("pending") is not None else "—",
                uncorr=final_snap.get("uncorrectable") if final_snap.get("uncorrectable") is not None else "—",
                crc=final_snap.get("crc_errors") if final_snap.get("crc_errors") is not None else "—",
            )
            mk = {"inline_keyboard": [[{"text": f"🩺 {self._tr.t('sysinfo_tab_disks')}", "callback_data": "sy:dsk"}]]}
            self._send_msg(chat_id, report, reply_markup=mk)
        finally:
            with self._lock:
                self._smart_running.pop(device, None)

    def _run_disk_standby_bg(self, cb_id: str, chat_id: int, device: str) -> None:
        ok, msg, tool = standby_disk(device)
        if ok:
            self._ack(cb_id, self._tr.t("disk_standby_ok", device=device))
            self._send_msg(
                chat_id,
                self._tr.t("disk_standby_msg", device=escape_html(device), tool=escape_html(tool or "smartctl")),
            )
        else:
            self._ack(cb_id, msg[:180], alert=True)

    def _cb_sm(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        if len(parts) < 3 or not parts[2].isdigit():
            self._ack(ctx.cb_id)
            return
        idx = int(parts[2])
        if parts[1] == "d":   # open the disk panel (enh H): capacity, identity, health, test choices
            text, markup = self.render_disk_panel(chat_id, idx)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        with self._lock:
            devs = list(self._smart_devs_cache.get(chat_id, []))
        if not (0 <= idx < len(devs)):
            self._ack(cb_id, self._tr.t("sysinfo_no_disks"), alert=True)
            return
        dev = devs[idx]
        test_kinds = {"st": "short", "lt": "long", "ct": "conveyance"}
        if parts[1] in test_kinds:
            self._ack(cb_id, self._tr.t("smart_test_starting", device=dev))
            self._run_bg(self._run_smart_short_test_bg, chat_id, dev, test_kinds[parts[1]])
        elif parts[1] == "sp":
            self._run_bg(self._run_disk_standby_bg, cb_id, chat_id, dev)
        else:
            self._ack(cb_id)
