"""Daily / weekly summary report (digest)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from api.qbittorrent import QBittorrentError
from core import notify_buttons as nb
from core.automation_parts.context import AutomationContext
from core.formatters import fmt_pct_sign, format_size, is_paused_state
from core.localize import per_recipient_language
from monitor.system_info import collect_system_snapshot


class DigestMixin(AutomationContext):
    """Digest report."""

    # ---- Daily / weekly summary report (digest) ----

    def build_digest_text(self) -> str:
        cfg = self.get_digest_config()
        period_lbl = self._tr.t("digest_freq_daily" if cfg["frequency"] == "daily" else "digest_freq_weekly")

        torrents: list[dict[str, Any]] = []
        transfer: dict[str, Any] = {}
        try:
            torrents = self._qbt.get_torrents()
            transfer = self._qbt.get_transfer_info()
        except QBittorrentError:
            pass

        dl_cnt = sum(1 for t in torrents if t.get("state") in ("downloading", "forcedDL", "metaDL", "stalledDL"))
        up_cnt = sum(1 for t in torrents if t.get("state") in ("uploading", "forcedUP", "stalledUP"))
        ps_cnt = sum(1 for t in torrents if is_paused_state(str(t.get("state", ""))))
        er_cnt = sum(1 for t in torrents if t.get("state") in ("error", "missingFiles"))

        total_dl_all = sum(int(t.get("downloaded", 0) or 0) for t in torrents)
        total_ul_all = sum(int(t.get("uploaded", 0) or 0) for t in torrents)
        seed_hits = int(self._state.get("digest_seed_hits", 0) or 0) if self._state else 0

        with self._lock:
            dpaths = list(self._disk_paths)
            sdevs = list(self._smart_devices)
            spath = self._default_save_path

        snap = collect_system_snapshot(
            disk_paths=dpaths,
            smart_devices=sdevs,
            preferred_save_path=spath,
            skip_standby=True,
        )

        ram_str = (
            f"{format_size(snap['mem_used'])} / {format_size(snap['mem_total'])} "
            f"({fmt_pct_sign(snap['mem_used'] / snap['mem_total'] * 100.0, 1)})"
            if snap.get("mem_total", 0) > 0
            else "—"
        )
        swap_str = (
            f"{format_size(snap['swap_used'])} / {format_size(snap['swap_total'])} "
            f"({fmt_pct_sign(snap['swap_used'] / snap['swap_total'] * 100.0, 1)})"
            if snap.get("swap_total", 0) > 0
            else "—"
        )

        disk_str = "—"
        for d in snap.get("disks") or []:
            if d.get("exists"):
                disk_str = f"{format_size(d['free'])} / {format_size(d['total'])} ({fmt_pct_sign(d['used_pct'], 1)})"
                break

        temps = [s["temp_c"] for s in (snap.get("smart") or []) if s.get("temp_c") is not None]
        temp_str = f"{max(temps)}°C" if temps else "—"

        text = self._tr.t(
            "digest_report_msg",
            period=period_lbl,
            date=datetime.now().strftime("%d.%m.%Y %H:%M"),
            total=len(torrents),
            downloading=dl_cnt,
            seeding=up_cnt,
            paused=ps_cnt,
            errored=er_cnt,
            dl_session=format_size(transfer.get("dl_info_data", 0)),
            ul_session=format_size(transfer.get("up_info_data", 0)),
            dl_total=format_size(total_dl_all),
            ul_total=format_size(total_ul_all),
            seed_hits=seed_hits,
            ram=ram_str,
            swap=swap_str,
            disk=disk_str,
            temp=temp_str,
        )
        if self.traffic.enabled:
            week = self.traffic.summary()["week"]
            text += "\n" + self._tr.t("digest_traffic_line", dl=format_size(week[0]), ul=format_size(week[1]))
        return text

    def _digest_markup(self) -> dict[str, Any]:
        items = [nb.STATUS, nb.LIST_ALL] + ([nb.TRAFFIC] if self.traffic.enabled else []) + [nb.SYSINFO]
        return nb.with_nav(self._tr, items)

    @per_recipient_language
    def _broadcast_digest(self) -> None:
        self._broadcast(self.build_digest_text(), reply_markup=self._digest_markup(), critical=False)

    def send_digest_now(self, chat_id: int | None = None, reset_counter: bool = False) -> bool:
        if chat_id is not None:
            self._tg.send_message(chat_id, self.build_digest_text(), reply_markup=self._digest_markup())
        else:
            self._broadcast_digest()
        if reset_counter and self._state is not None:
            self._state.set("digest_seed_hits", 0)
        return True

    def _check_digest_once(self) -> None:
        cfg = self.get_digest_config()
        if not cfg["enabled"]:
            return

        now_dt = datetime.now()
        if cfg["frequency"] == "weekly" and now_dt.weekday() != cfg["weekday"]:
            return

        hh, mm = map(int, cfg["time"].split(":"))
        if (now_dt.hour, now_dt.minute) < (hh, mm):
            return

        today_key = now_dt.strftime("%Y-%m-%d")
        last_sent = str(self._state.get("digest_last_sent") or "") if self._state else ""
        if last_sent == today_key:
            return

        if self._state is not None:
            self._state.set("digest_last_sent", today_key)
        self.send_digest_now(chat_id=None, reset_counter=True)

