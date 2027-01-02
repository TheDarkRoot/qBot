"""OOM Guardian, internet outage reports and WAN IP change alerts."""

from __future__ import annotations

import subprocess
import time
from datetime import datetime
from typing import Any

from api.qbittorrent import QBittorrentError
from core import notify_buttons as nb
from core.automation_parts.context import AutomationContext
from core.automation_parts.helpers import read_live_memory_stats
from core.formatters import fmt_num, fmt_pct_sign
from core.localize import per_recipient_language
from core.pausing import HOLD
from core.security import safe_command_argv
from core.wan_monitor import fmt_duration, fmt_range
from monitor.network_info import get_public_ip
from telegram.client import escape_html


class HealthAlertsMixin(AutomationContext):
    """OOM Guardian, WAN outages and WAN IP changes."""

    # ---- WAN outage monitoring ----

    def _check_wan_monitor_once(self) -> None:
        if not self.wan.due():
            return
        event = self.wan.check()
        if not event:
            return
        count, total = self.wan.stats(30)
        self._logger.warning("WAN outage ended: %s", fmt_range(event["start"], event["end"]))
        self._send_wan_restored(event, count, total)

    @per_recipient_language
    def _send_wan_restored(self, event: dict[str, Any], count: int, total: float) -> None:
        text = self._tr.t(
            "wn_restored_msg",
            range=fmt_range(event["start"], event["end"]),
            dur=fmt_duration(event["end"] - event["start"]),
            count=count,
            total=fmt_duration(total),
        )
        self._broadcast(text, reply_markup=nb.with_nav(self._tr, [nb.OUTAGES, nb.TRAFFIC]), critical=False)

    # ---- OOM guardian (always critical / audible) ----

    def _check_oom_once(self) -> None:
        cfg = self.get_oom_config()
        if not cfg["enabled"]:
            return

        now = time.monotonic()
        if (now - self._last_oom_check) < cfg["check_interval"]:
            return
        self._last_oom_check = now

        stats = read_live_memory_stats()
        if not self._oom_reasons(stats, cfg):
            return

        if (now - self._last_oom_alert) < (cfg["cooldown_min"] * 60):
            return
        self._last_oom_alert = now

        with self._lock:
            wd_cmd = self._wd_restart_cmd

        self._send_oom_alert(stats, cfg, bool(wd_cmd and not cfg["auto_restart_qbt"]))

        if cfg["auto_restart_qbt"] and wd_cmd and not HOLD.on:
            self._auto_restart_qbt(wd_cmd)

    @staticmethod
    def _oom_reasons(stats: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
        reasons: list[str] = []
        if cfg["qbt_rss_limit_mb"] > 0 and stats["qbt_rss_mb"] >= cfg["qbt_rss_limit_mb"]:
            reasons.append(f"qBittorrent RSS: {fmt_num(stats['qbt_rss_mb'], 1)} MB ≥ {cfg['qbt_rss_limit_mb']} MB")
        if cfg["ram_warn_percent"] > 0 and stats["ram_pct"] >= cfg["ram_warn_percent"]:
            reasons.append(f"RAM: {fmt_pct_sign(stats['ram_pct'], 1)} ≥ {fmt_pct_sign(cfg['ram_warn_percent'], 0)}")
        if cfg["ram_warn_mb"] > 0 and stats["ram_used_mb"] >= cfg["ram_warn_mb"]:
            reasons.append(f"RAM: {stats['ram_used_mb']:.0f} MB ≥ {cfg['ram_warn_mb']} MB")
        if cfg["swap_warn_percent"] > 0 and stats["swap_pct"] >= cfg["swap_warn_percent"]:
            reasons.append(f"Swap: {fmt_pct_sign(stats['swap_pct'], 1)} ≥ {fmt_pct_sign(cfg['swap_warn_percent'], 0)}")
        if cfg["swap_warn_mb"] > 0 and stats["swap_used_mb"] >= cfg["swap_warn_mb"]:
            reasons.append(f"Swap: {stats['swap_used_mb']:.0f} MB ≥ {cfg['swap_warn_mb']} MB")
        return reasons

    @per_recipient_language
    def _send_oom_alert(self, stats: dict[str, Any], cfg: dict[str, Any], restart_button: bool) -> None:
        text = self._tr.t(
            "oom_alert_msg",
            reasons="\n".join(f"• {escape_html(r)}" for r in self._oom_reasons(stats, cfg)),
            qbt_rss=f"{fmt_num(stats['qbt_rss_mb'], 1)} MB",
            ram=f"{stats['ram_used_mb']:.0f} / {stats['ram_total_mb']:.0f} MB ({fmt_pct_sign(stats['ram_pct'], 1)})",
            swap=f"{stats['swap_used_mb']:.0f} / {stats['swap_total_mb']:.0f} MB ({fmt_pct_sign(stats['swap_pct'], 1)})",
        )
        markup: dict[str, Any] | None = None
        if restart_button:
            markup = {
                "inline_keyboard": [
                    [{"text": f"🔄 {self._tr.t('btn_watchdog_restart')}", "callback_data": "wd:rs"}]
                ]
            }
        markup = nb.with_nav(self._tr, [nb.OOM, nb.SYSINFO], markup)
        self._broadcast(text, reply_markup=markup, critical=True)

    @per_recipient_language
    def _send_key_alert(self, key: str, items: list[Any], critical: bool, **params: Any) -> None:
        """A notification built from one translation key; the parameters must not depend on the language."""
        self._broadcast(self._tr.t(key, **params), reply_markup=nb.with_nav(self._tr, items), critical=critical)

    def _auto_restart_qbt(self, cmd: str) -> None:
        self._logger.warning("OOM Guardian triggering qBittorrent restart: %s", cmd)
        try:
            # Only allowed command forms are run (core/security.py)
            proc = subprocess.run(
                safe_command_argv(cmd), capture_output=True, text=True, timeout=30, check=False
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                self._send_key_alert("oom_autorestart_fail", [nb.LOGS_QBT, nb.SERVICES], True, error=escape_html(err[:180]))
                return
            time.sleep(4.0)
            self._qbt.login()
            ver = self._qbt.get_app_version()
            self._send_key_alert("oom_autorestart_ok", [nb.STATUS, nb.OOM], True, version=escape_html(ver))
        except (OSError, ValueError, subprocess.TimeoutExpired, QBittorrentError) as exc:
            self._send_key_alert("oom_autorestart_fail", [nb.LOGS_QBT, nb.SERVICES], True, error=escape_html(str(exc)[:180]))

    # ---- WAN IP change tracking ----

    def _check_wan_ip_once(self) -> None:
        cfg = self.get_auto_tasks_config()
        if not cfg["wan_ip_enabled"]:
            return

        now = time.monotonic()
        if (now - self._last_wan_check) < (cfg["wan_ip_interval_min"] * 60):
            return
        self._last_wan_check = now

        ip, provider = get_public_ip(timeout=6)
        if not ip:
            return

        prev_ip = str(self._state.get("last_wan_ip") or "").strip() if self._state else ""
        if self._state is not None and ip != prev_ip:
            self._state.set("last_wan_ip", ip)

        if prev_ip and ip != prev_ip:
            self._send_key_alert("wan_ip_changed_msg", [nb.OUTAGES, nb.SYSINFO], False,
                                 old_ip=escape_html(prev_ip), new_ip=escape_html(ip), provider=escape_html(provider),
                                 time=datetime.now().strftime("%d.%m.%Y %H:%M"))

