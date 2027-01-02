"""S.M.A.R.T. short self-test and disk standby."""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from core.formatters import fmt_hours
from handlers.features._shared import FeatureBase, _fmt_elapsed, auto_hour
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

    def _smart_action_allowed(self, device: str, action: str) -> bool:
        """Can this disk do `action` (self_test, conveyance_test, spindown)? Asked again right before acting:
        an older message may still carry a button the disk does not support (v2.43.2)."""
        from monitor.disk_info import collect_block_devices_info
        info = collect_block_devices_info([device], skip_standby=True)
        return bool(info[0].get(action)) if info else True

    def _run_smart_short_test_bg(self, chat_id: int, device: str, kind: str = "short", announce: bool = True) -> None:
        """Start a self-test, follow it to its end and send the result (chat 0: only keep it, v2.46)."""
        if not self._smart_action_allowed(device, "conveyance_test" if kind == "conveyance" else "self_test"):
            if chat_id:
                self._send_msg(chat_id, self._tr.t("smart_action_unsupported", device=escape_html(device)))
            return
        with self._lock:
            if device in self._smart_running and (time.monotonic() - self._smart_running[device]) < 900:
                if chat_id:
                    self._send_msg(chat_id, self._tr.t("smart_test_busy", device=escape_html(device)))
                return
            self._smart_running[device] = time.monotonic()
        try:
            start_info = start_smart_short_test(device, kind=kind)
            if not start_info.get("ok"):
                self._smart_test_failed(chat_id, device, start_info)
                return
            with self._lock:
                self._smart_live[device] = {"kind": kind, "start": float(start_info["started_ts"]),
                                            "minutes": int(start_info.get("est_minutes", 2)), "left": 100, "error": ""}
            if chat_id and announce:
                self._smart_test_announce(chat_id, device, kind, start_info)
            snap = self._smart_test_wait(device, start_info)
            if snap is None:   # qBot is stopping
                return
            if not snap.get("ok"):
                self._smart_test_failed(chat_id, device, snap)
                return
            self._smart_test_finish(chat_id, device, start_info, snap)
        finally:
            with self._lock:
                self._smart_running.pop(device, None)
                live = self._smart_live.get(device)
                if live is not None and not live["error"]:
                    self._smart_live.pop(device, None)

    def _smart_test_failed(self, chat_id: int, device: str, info: dict[str, Any]) -> None:
        with self._lock:
            self._smart_live[device] = {**self._smart_live.get(device, {}), "error": str(info.get("error") or "failed")[:160]}
        if not chat_id:
            return
        self._send_msg(chat_id, self._tr.t("smart_test_start_fail", device=escape_html(device),
                                           error=escape_html(str(info.get("error", "")))))

    def _smart_test_announce(self, chat_id: int, device: str, kind: str, start_info: dict[str, Any]) -> None:
        snap = get_smart_test_snapshot(device, use_sat=bool(start_info.get("used_sat", False)))
        model = snap.get("model", "Disk") if snap.get("ok") else "Disk"
        self._send_msg(
            chat_id,
            self._tr.t("smart_test_kind_line", type=self._smart_test_type_label(kind)) + "\n" + self._tr.t(
                "smart_test_started", device=escape_html(device), model=escape_html(model),
                started=start_info["started_str"], est_min=int(start_info.get("est_minutes", 2)),
                est_finish=start_info["est_finish_str"]),
        )

    def _smart_test_wait(self, device: str, start_info: dict[str, Any]) -> dict[str, Any] | None:
        """Follow the test until it really ends (at most the estimated duration + 3 min); None: qBot is stopping.

        Long and conveyance tests too (v2.37): those run on a dedicated thread (see dispatch), so a
        multi-hour poll never starves the worker pool."""
        used_sat, est_min = bool(start_info.get("used_sat", False)), int(start_info.get("est_minutes", 2))
        deadline = time.monotonic() + est_min * 60 + 180
        if self._shutdown_event.wait(min(35, max(15, est_min * 15))):
            return None
        snap = get_smart_test_snapshot(device, use_sat=used_sat)
        while (time.monotonic() < deadline and not self._shutdown_event.is_set()
               and snap.get("ok") and snap.get("in_progress")):
            with self._lock:
                if device in self._smart_live and snap.get("remaining_pct") is not None:
                    self._smart_live[device]["left"] = int(snap["remaining_pct"])
            if self._shutdown_event.wait(20):
                return None
            snap = get_smart_test_snapshot(device, use_sat=used_sat)
        return snap

    def _smart_test_finish(self, chat_id: int, device: str, start_info: dict[str, Any], snap: dict[str, Any]) -> None:
        """Build the report, keep it in the history (v2.41.6) and send it as a plain notification."""
        def shown(key: str) -> Any:
            return snap.get(key) if snap.get(key) is not None else "—"

        finished_ts = time.time()
        finished_str = datetime.fromtimestamp(finished_ts).strftime("%d.%m.%Y %H:%M:%S")
        test_type = self._smart_test_type_label(snap["test_type"])
        report = self._tr.t(
            "smart_test_report",
            device=escape_html(device),
            model=escape_html(snap["model"]),
            serial=escape_html(snap["serial"]),
            test_type=escape_html(test_type),
            status=escape_html(self._smart_status_label(snap["test_status"])),
            health=self._smart_health_label(snap["health"]),
            started=start_info["started_str"],
            finished=finished_str,
            elapsed=_fmt_elapsed(int(round(finished_ts - float(start_info["started_ts"])))),
            temp=f"{snap['temp_c']}°C" if snap.get("temp_c") is not None else "—",
            poh=fmt_hours(snap["power_on_hours"]) if snap.get("power_on_hours") is not None else "—",
            lifetime=escape_html(str(snap["test_lifetime_hours"])),
            lba=escape_html(str(snap["test_lba"])),
            reall=shown("reallocated"), pend=shown("pending"), uncorr=shown("uncorrectable"), crc=shown("crc_errors"),
        )
        self._smart_history_add({
            "ts": finished_ts, "when": finished_str, "device": device, "model": str(snap.get("model") or ""),
            "test_type": test_type, "health": str(snap.get("health") or ""), "report": report,
        })
        if chat_id:
            self._send_msg(chat_id, report)

    def _run_disk_standby_bg(self, cb_id: str, chat_id: int, device: str) -> None:
        if not self._smart_action_allowed(device, "spindown"):
            self._ack(cb_id, self._tr.t("smart_action_unsupported", device=device), alert=True)
            return
        ok, msg, tool = standby_disk(device)
        if ok:
            self._ack(cb_id, self._tr.t("disk_standby_ok", device=device))
            self._send_msg(
                chat_id,
                self._tr.t("disk_standby_msg", device=escape_html(device), tool=escape_html(tool or "smartctl")),
            )
        else:
            self._ack(cb_id, msg[:180], alert=True)

    # ---- S.M.A.R.T. test history (v2.41.6, E3) ----

    def _smart_history_add(self, entry: dict[str, Any]) -> None:
        if self._state is None:
            return
        hist = list(self._state.get("smart_history") or [])
        hist.insert(0, entry)
        keep = max(1, int(self._cfg_section("smart").get("history_keep", 20) or 20))
        del hist[keep:]
        self._state.set("smart_history", hist, durable=True)

    def _smart_history(self) -> list[dict[str, Any]]:
        return list((self._state.get("smart_history") if self._state is not None else None) or [])

    def _render_smart_history(self) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        hist = self._smart_history()
        keep = int(self._cfg_section("smart").get("history_keep", 20) or 20)
        if not hist:
            lines = [t("smart_hist_title"), "", t("st_hist_empty")]
        else:
            lines = [t("smart_hist_title"), t("smart_hist_keep", keep=keep), ""]
        rows: list[list[dict[str, str]]] = []
        for i, e in enumerate(hist[:20]):
            hl = str(e.get("health") or "").upper()
            dot = "🟢" if hl in ("PASSED", "PASS", "OK") else ("🔴" if hl == "FAILED" else "⚪")
            short = str(e.get("device") or "?").split("/")[-1]
            rows.append([{"text": f"{dot} {e.get('when', '—')} · {short}", "callback_data": f"sm:hg:{i}"}])
        rows.append([{"text": f"🔢 {t('smart_hist_setkeep')}", "callback_data": "sm:hk"}])
        rows.append([self._btn_back("sy:dsk"), self._btn_refresh("sm:hl"), self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_smart_auto(self) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        sec = self._cfg_section("smart")
        on = bool(sec.get("auto_enabled"))
        freq = str(sec.get("auto_frequency") or "weekly")
        kind = str(sec.get("auto_kind") or "short")
        hour = auto_hour(sec)
        dev = str(sec.get("auto_device") or "") or t("smart_auto_first_disk")
        freq_lbl = {"daily": t("smart_auto_daily"), "weekly": t("smart_auto_weekly"), "monthly": t("smart_auto_monthly")}.get(freq, freq)
        text = t("smart_auto_msg", status=t("on_label" if on else "off_label"), freq=freq_lbl,
                 kind=t("smart_type_extended") if kind == "long" else t("smart_type_short"),
                 hour=f"{hour:02d}:00", device=escape_html(dev))
        cur_dev = str(sec.get("auto_device") or "")
        rows = [
            [{"text": f"{'🟢' if on else '⚪'} {t('smart_auto_toggle')}", "callback_data": "sm:at"}],
            [{"text": f"{'• ' if freq == 'daily' else ''}{t('smart_auto_daily')}", "callback_data": "sm:af:daily"},
             {"text": f"{'• ' if freq == 'weekly' else ''}{t('smart_auto_weekly')}", "callback_data": "sm:af:weekly"},
             {"text": f"{'• ' if freq == 'monthly' else ''}{t('smart_auto_monthly')}", "callback_data": "sm:af:monthly"}],
            [{"text": f"{'• ' if kind == 'short' else ''}{t('smart_type_short')}", "callback_data": "sm:ak:short"},
             {"text": f"{'• ' if kind == 'long' else ''}{t('smart_type_extended')}", "callback_data": "sm:ak:long"}],
            [{"text": f"🕐 {t('smart_auto_sethour')}", "callback_data": "sm:ah"}],
        ]
        # v2.43.0 (H7): pick which disk the scheduled test runs on; "first disk" stays the default (empty).
        devices = self._smart_auto_devices()
        if devices:
            rows.append([{"text": f"{'• ' if not cur_dev else ''}{t('smart_auto_first_disk')}", "callback_data": "sm:ad:-"}])
            pair: list[dict[str, str]] = []
            for i, d in enumerate(devices[:6]):
                short = str(d.get("device") or "").split("/")[-1]
                mark = "• " if str(d.get("device") or "") == cur_dev else ""
                pair.append({"text": f"{mark}💿 {short}", "callback_data": f"sm:ad:{i}"})
                if len(pair) == 2:
                    rows.append(pair)
                    pair = []
            if pair:
                rows.append(pair)
        rows.append([self._btn_back("sy:dsk"), self._btn_refresh("sm:au"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _smart_auto_tick(self, now: datetime) -> None:
        """Start a scheduled S.M.A.R.T. test when one is due (v2.41.6, E4). Called from the power-schedule
        loop; guarded by a per-day last-run date so a test runs at most once per due day."""
        sec = self._cfg_section("smart")
        if not sec.get("auto_enabled"):
            return
        if now.hour != auto_hour(sec):
            return
        today = now.strftime("%Y-%m-%d")
        if str(sec.get("auto_last_run") or "") == today:
            return
        freq = str(sec.get("auto_frequency") or "weekly")
        if freq == "weekly" and now.weekday() != 0:      # Mondays
            return
        if freq == "monthly" and now.day != 1:           # 1st of the month
            return
        device = str(sec.get("auto_device") or "").strip() or self._first_smart_device()
        if not device:
            return
        self._settings.save({("smart", "auto_last_run"): today})
        admins = self._auth.list_admins()
        chat = admins[0] if admins else 0
        if chat:
            self._run_bg(self._run_smart_short_test_bg, chat, device, str(sec.get("auto_kind") or "short"))

    def _smart_auto_devices(self) -> list[dict[str, Any]]:
        """Test-eligible (S.M.A.R.T.-capable) disks in a stable order for the auto-test picker (v2.43.0, H7)."""
        try:
            from monitor.system_info import collect_system_snapshot
            snap = collect_system_snapshot(disk_paths=self._disk_paths, smart_devices=self._smart_devices,
                                           preferred_save_path=self._default_save_path, skip_standby=True)
        except Exception:
            return []
        disks = [d for d in (snap.get("smart") or []) if d.get("self_test", d.get("smart_supported")) and d.get("device")]
        disks.sort(key=lambda d: -int(d.get("physical_bytes") or 0))
        return disks

    def _first_smart_device(self) -> str:
        """First S.M.A.R.T.-capable device path, for an auto test with no device chosen."""
        try:
            from monitor.system_info import collect_system_snapshot
            snap = collect_system_snapshot(disk_paths=self._disk_paths, smart_devices=self._smart_devices,
                                           preferred_save_path=self._default_save_path, skip_standby=True)
        except Exception:
            return ""
        for d in snap.get("smart") or []:
            if d.get("self_test", d.get("smart_supported")) and d.get("device"):
                return str(d["device"])
        return ""

    def _cb_sm_auto(self, ctx: CallbackCtx, sub: str) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        toast = None
        if sub == "at":
            new = not bool(self._cfg_section("smart").get("auto_enabled"))
            self._settings.save({("smart", "auto_enabled"): new})
            toast = self._tr.t("on_label" if new else "off_label")
        elif sub == "af" and len(parts) > 2 and parts[2] in ("daily", "weekly", "monthly"):
            self._settings.save({("smart", "auto_frequency"): parts[2]})
        elif sub == "ak" and len(parts) > 2 and parts[2] in ("short", "long"):
            self._settings.save({("smart", "auto_kind"): parts[2]})
        elif sub == "ad" and len(parts) > 2:   # v2.43.0 (H7): choose the disk the scheduled test runs on
            pick = parts[2]
            if pick == "-":
                self._settings.save({("smart", "auto_device"): ""})
            elif pick.isdigit():
                devices = self._smart_auto_devices()
                i = int(pick)
                if 0 <= i < len(devices):
                    self._settings.save({("smart", "auto_device"): str(devices[i].get("device") or "")})
        elif sub == "ah":
            self._arm_input(chat_id, ctx.user_id, "smart_hour", msg_id, {})
            self._update_msg(chat_id, msg_id, self._tr.t("smart_auto_prompt_hour"),
                             reply_markup={"inline_keyboard": [[self._btn_cancel("sm:au")]]})
            self._ack(cb_id)
            return
        elif sub == "hk":
            self._arm_input(chat_id, ctx.user_id, "smart_keep", msg_id, {})
            self._update_msg(chat_id, msg_id, self._tr.t("smart_hist_prompt_keep"),
                             reply_markup={"inline_keyboard": [[self._btn_cancel("sm:hl")]]})
            self._ack(cb_id)
            return
        text, markup = (self._render_smart_history() if sub == "hk" else self._render_smart_auto())
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)
        self._ack(cb_id, toast)

    def _consume_smart_hour_input(self, chat_id: int, user_id: int, panel_msg_id: int, val: str) -> bool:
        if val.lower() not in ("/cancel", "/iptal"):
            raw = val.strip()
            if not raw.isdigit() or not (0 <= int(raw) <= 23):
                self._arm_input(chat_id, user_id, "smart_hour", panel_msg_id, {})
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('smart_auto_hour_invalid')}\n\n{self._tr.t('smart_auto_prompt_hour')}",
                                 reply_markup={"inline_keyboard": [[self._btn_cancel("sm:au")]]})
                return True
            self._settings.save({("smart", "auto_hour"): int(raw)})
        text, markup = self._render_smart_auto()
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True

    def _consume_smart_keep_input(self, chat_id: int, user_id: int, panel_msg_id: int, val: str) -> bool:
        if val.lower() not in ("/cancel", "/iptal"):
            raw = val.strip()
            if not raw.isdigit() or not (1 <= int(raw) <= 200):
                self._arm_input(chat_id, user_id, "smart_keep", panel_msg_id, {})
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('smart_hist_keep_invalid')}\n\n{self._tr.t('smart_hist_prompt_keep')}",
                                 reply_markup={"inline_keyboard": [[self._btn_cancel("sm:hl")]]})
                return True
            self._settings.save({("smart", "history_keep"): int(raw)})
        text, markup = self._render_smart_history()
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
        return True

    def _cb_sm(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        sub = parts[1] if len(parts) > 1 else ""
        # History / auto-scheduler subcallbacks (v2.41.6, E3/E4) — handled before the disk-index gate.
        if sub == "hl":
            text, markup = self._render_smart_history()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        if sub == "hg" and len(parts) > 2 and parts[2].isdigit():
            hist = self._smart_history()
            i = int(parts[2])
            if 0 <= i < len(hist):
                mk = {"inline_keyboard": [[self._btn_back("sm:hl"), self._btn_home()]]}
                self._update_msg(chat_id, msg_id, str(hist[i].get("report") or "—"), reply_markup=mk)
            self._ack(cb_id)
            return
        if sub == "au":
            text, markup = self._render_smart_auto()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
            return
        if sub in ("at", "af", "ak", "ah", "ad", "hk"):
            self._cb_sm_auto(ctx, sub)
            return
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
            # Short, long and conveyance are all followed to their end so the result arrives (v2.37).
            self._run_bg(self._run_smart_short_test_bg, chat_id, dev, test_kinds[parts[1]])
        elif parts[1] == "sp":
            self._run_bg(self._run_disk_standby_bg, cb_id, chat_id, dev)
        else:
            self._ack(cb_id)
