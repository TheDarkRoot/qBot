from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core import clock, push
from core import notify_buttons as nb
from core.automation_parts.backup import AutoBackupMixin
from core.automation_parts.digest import DigestMixin
from core.automation_parts.disk import DiskMixin
from core.automation_parts.health import HealthAlertsMixin
from core.automation_parts.helpers import _fmt_elapsed, fetch_public_trackers, read_live_memory_stats
from core.automation_parts.tasks import AutoTasksMixin
from core.automation_parts.watchlist import WatchlistMixin
from core.device_history import DeviceHistory
from core.disk_forecast import DiskForecaster
from core.formatters import format_size
from core.i18n import Translator
from core.localize import per_recipient_language, recipients
from core.pausing import HOLD
from core.speed_history import SpeedHistory
from core.state import StateStore
from core.traffic import TrafficMeter
from core.wan_monitor import WanMonitor
from telegram.client import TelegramClient, TelegramError

__all__ = ["AutomationService", "_fmt_elapsed", "fetch_public_trackers", "read_live_memory_stats"]

_CAP_TURTLE_KEY = "traffic_cap_turtle"   # the period in which qBot switched turtle mode on (v2.31)


class AutomationService(DiskMixin, AutoBackupMixin, HealthAlertsMixin, DigestMixin, AutoTasksMixin, WatchlistMixin):
    """Single lightweight background thread for OOM Guardian, Digest, Quiet Hours, Auto opkg/SMART & WAN IP."""

    def __init__(
        self,
        qbt: QBittorrentClient,
        tg: TelegramClient,
        translator: Translator,
        notify_chat_ids: Iterable[int],
        stop_event: threading.Event,
        state: StateStore | None = None,
        oom_cfg: dict[str, Any] | None = None,
        digest_cfg: dict[str, Any] | None = None,
        quiet_cfg: dict[str, Any] | None = None,
        auto_tasks_cfg: dict[str, Any] | None = None,
        disk_guard_cfg: dict[str, Any] | None = None,
        traffic_cfg: dict[str, Any] | None = None,
        wan_monitor_cfg: dict[str, Any] | None = None,
        watchdog_restart_cmd: str = "",
        disk_paths: list[str] | None = None,
        smart_devices: list[str] | None = None,
        default_save_path: str = "",
        app_version: str = "",
        github_repo: str = "",
        auto_backup_cfg: dict[str, Any] | None = None,
        disk_forecast_cfg: dict[str, Any] | None = None,
        config_path: Path | None = None,
        watchlist_cfg: dict[str, Any] | None = None,
        search_cfg: dict[str, Any] | None = None,
    ) -> None:
        self._qbt = qbt
        self._app_version = str(app_version or "")
        self._github_repo = str(github_repo or "")
        self._tg = tg
        self._tr = translator
        self._chat_ids = list(notify_chat_ids)
        self._stop_event = stop_event
        self._state = state
        self._lock = threading.RLock()
        self._logger = logging.getLogger("qbot.automation")
        self._periodic: list[list[Any]] = []   # [callable, every_sec, next_due] (v2.31: router jobs)

        oc = oom_cfg or {}
        self._oom: dict[str, Any] = {
            "enabled": bool(oc.get("enabled", False)),
            "check_interval": max(15, int(oc.get("check_interval", 60))),
            "qbt_rss_limit_mb": max(0, int(oc.get("qbt_rss_limit_mb", 90))),
            "ram_warn_percent": max(0, min(100, int(oc.get("ram_warn_percent", 90)))),
            "ram_warn_mb": max(0, int(oc.get("ram_warn_mb", 0))),
            "swap_warn_percent": max(0, min(100, int(oc.get("swap_warn_percent", 85)))),
            "swap_warn_mb": max(0, int(oc.get("swap_warn_mb", 0))),
            "auto_restart_qbt": bool(oc.get("auto_restart_qbt", False)),
            "cooldown_min": max(5, int(oc.get("cooldown_min", 30))),
        }

        dc = digest_cfg or {}
        freq = str(dc.get("frequency") or "weekly").strip().lower()
        self._digest: dict[str, Any] = {
            "enabled": bool(dc.get("enabled", False)),
            "frequency": freq if freq in ("daily", "weekly") else "weekly",
            "weekday": max(0, min(6, int(dc.get("weekday", 6)))),
            "time": self._normalize_hhmm(str(dc.get("time") or "21:00"), "21:00"),
        }

        qc = quiet_cfg or {}
        self._quiet: dict[str, Any] = {
            "enabled": bool(qc.get("enabled", False)),
            "start": self._normalize_hhmm(str(qc.get("start") or "00:00"), "00:00"),
            "end": self._normalize_hhmm(str(qc.get("end") or "08:00"), "08:00"),
        }

        atc = auto_tasks_cfg or {}
        ofreq = str(atc.get("opkg_frequency") or "weekly").strip().lower()
        self._auto_tasks: dict[str, Any] = {
            "opkg_enabled": bool(atc.get("opkg_enabled", False)),
            "opkg_frequency": ofreq if ofreq in ("daily", "weekly") else "weekly",
            "opkg_weekday": max(0, min(6, int(atc.get("opkg_weekday", 6)))),
            "opkg_time": self._normalize_hhmm(str(atc.get("opkg_time") or "04:00"), "04:00"),
            "smart_enabled": bool(atc.get("smart_enabled", False)),
            "smart_day_of_month": max(1, min(28, int(atc.get("smart_day_of_month", 1)))),
            "smart_time": self._normalize_hhmm(str(atc.get("smart_time") or "05:00"), "05:00"),
            "wan_ip_enabled": bool(atc.get("wan_ip_enabled", False)),
            "wan_ip_interval_min": max(5, min(1440, int(atc.get("wan_ip_interval_min", 15)))),
            "qbot_update_enabled": bool(atc.get("qbot_update_enabled", False)),
            "qbot_update_time": self._normalize_hhmm(str(atc.get("qbot_update_time") or "12:00"), "12:00"),
        }

        dgc = disk_guard_cfg or {}
        self._disk_guard: dict[str, Any] = {
            "enabled": bool(dgc.get("enabled", False)),
            "min_free_gb": self._clamp_gb(dgc.get("min_free_gb", 5), 0.5, 5.0),
            "resume_margin_gb": self._clamp_gb(dgc.get("resume_margin_gb", 2), 0.0, 2.0),
            "check_interval": max(30, int(dgc.get("check_interval", 120) or 120)),
            "path": str(dgc.get("path") or "").strip(),
            "suggest_cleanup": bool(dgc.get("suggest_cleanup", True)),
        }
        self._last_disk_check = float("-inf")  # first check right away

        abc = auto_backup_cfg or {}
        self._auto_backup: dict[str, Any] = {
            "enabled": bool(abc.get("enabled", False)),
            "weekday": max(0, min(6, int(abc.get("weekday", 6)))),
            "time": self._normalize_hhmm(str(abc.get("time") or "04:30"), "04:30"),
            "key": str(abc.get("key") or ""),
        }
        self._config_path = Path(config_path) if config_path is not None else None

        dfc = disk_forecast_cfg or {}
        self._disk_forecast: dict[str, Any] = {
            "enabled": bool(dfc.get("enabled", False)),
            "alert_hours": max(1, min(720, int(dfc.get("alert_hours", 48) or 48))),
        }
        self.forecaster = DiskForecaster(state)

        self.traffic = TrafficMeter(state, qbt, enabled=bool((traffic_cfg or {}).get("enabled", False)),
                                    cap_gb=(traffic_cfg or {}).get("monthly_cap_gb", 0),
                                    reset_day=(traffic_cfg or {}).get("cap_reset_day", 1))
        self._cap_action = str((traffic_cfg or {}).get("cap_action") or "none")
        self.speed_history = SpeedHistory(state)
        self.device_history = DeviceHistory(state)
        self._update_channel = "stable"
        self._init_watchlist(watchlist_cfg, search_cfg)
        self._last_speed_sample = float("-inf")
        self.wan = WanMonitor(state, wan_monitor_cfg)

        self._wd_restart_cmd = str(watchdog_restart_cmd or "").strip()
        self._disk_paths = list(disk_paths or [])
        self._smart_devices = list(smart_devices) if smart_devices is not None else ["auto"]
        self._default_save_path = str(default_save_path or "").strip()

        self._last_oom_check = float("-inf")  # monotonic time starts near 0 after a router boot
        self._last_oom_alert = float("-inf")
        self._last_wan_check = float("-inf")
        self._smart_task_running = False
        self._thread = threading.Thread(target=self._run, name="qbot-auto", daemon=True)
        self.add_periodic(self.device_history.sample, 60)

    @staticmethod
    def _normalize_hhmm(val: str, fallback: str = "21:00") -> str:
        raw = str(val or "").strip()
        parts = raw.split(":")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            h, m = int(parts[0]), int(parts[1])
            if 0 <= h <= 23 and 0 <= m <= 59:
                return f"{h:02d}:{m:02d}"
        return fallback

    @staticmethod
    def _clamp_gb(val: Any, minimum: float, fallback: float) -> float:
        try:
            num = float(val)
        except (TypeError, ValueError):
            return fallback
        if math.isnan(num):
            return fallback
        return round(max(minimum, min(10000.0, num)), 2)

    def start(self) -> None:
        self._thread.start()

    _loop_at: float | None = None
    flows: Any = None   # the automation engine (core/flows), set by main.py

    def stuck_for(self) -> float:
        """Seconds since the automation loop last started a round, while its thread runs (else 0)."""
        if self._loop_at is None or not self._thread.is_alive():
            return 0.0
        return time.monotonic() - self._loop_at

    def join(self, timeout: float = 5.0) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    # ---- Quiet hours ----

    def get_quiet_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._quiet)

    def update_quiet_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._quiet["enabled"] = bool(kwargs["enabled"])
            if "start" in kwargs:
                self._quiet["start"] = self._normalize_hhmm(str(kwargs["start"]), self._quiet["start"])
            if "end" in kwargs:
                self._quiet["end"] = self._normalize_hhmm(str(kwargs["end"]), self._quiet["end"])
            return dict(self._quiet)

    def is_quiet_now(self, now_dt: datetime | None = None) -> bool:
        cfg = self.get_quiet_config()
        if not cfg["enabled"]:
            return False
        dt = now_dt or datetime.now()
        cur_m = dt.hour * 60 + dt.minute
        sh, sm = map(int, cfg["start"].split(":"))
        eh, em = map(int, cfg["end"].split(":"))
        start_m = sh * 60 + sm
        end_m = eh * 60 + em
        if start_m == end_m:
            return False
        if start_m < end_m:
            return start_m <= cur_m < end_m
        return cur_m >= start_m or cur_m < end_m

    # ---- OOM, digest and auto-task settings ----

    def get_oom_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._oom)

    def update_oom_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            for k, v in kwargs.items():
                if k not in self._oom:
                    continue
                if k in ("enabled", "auto_restart_qbt"):
                    self._oom[k] = bool(v)
                elif k in ("ram_warn_percent", "swap_warn_percent"):
                    self._oom[k] = max(0, min(100, int(v)))
                elif k in ("qbt_rss_limit_mb", "ram_warn_mb", "swap_warn_mb"):
                    self._oom[k] = max(0, int(v))
                elif k == "cooldown_min":
                    self._oom[k] = max(5, int(v))
                elif k == "check_interval":
                    self._oom[k] = max(15, int(v))
            return dict(self._oom)

    def get_digest_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._digest)

    def update_digest_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._digest["enabled"] = bool(kwargs["enabled"])
            if "frequency" in kwargs and kwargs["frequency"] in ("daily", "weekly"):
                self._digest["frequency"] = kwargs["frequency"]
            if "weekday" in kwargs:
                self._digest["weekday"] = max(0, min(6, int(kwargs["weekday"])))
            if "time" in kwargs:
                self._digest["time"] = self._normalize_hhmm(str(kwargs["time"]), self._digest["time"])
            return dict(self._digest)

    def get_auto_tasks_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._auto_tasks)

    def update_auto_tasks_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "opkg_enabled" in kwargs:
                self._auto_tasks["opkg_enabled"] = bool(kwargs["opkg_enabled"])
            if "opkg_frequency" in kwargs and kwargs["opkg_frequency"] in ("daily", "weekly"):
                self._auto_tasks["opkg_frequency"] = kwargs["opkg_frequency"]
            if "opkg_weekday" in kwargs:
                self._auto_tasks["opkg_weekday"] = max(0, min(6, int(kwargs["opkg_weekday"])))
            if "opkg_time" in kwargs:
                self._auto_tasks["opkg_time"] = self._normalize_hhmm(str(kwargs["opkg_time"]), self._auto_tasks["opkg_time"])
            if "smart_enabled" in kwargs:
                self._auto_tasks["smart_enabled"] = bool(kwargs["smart_enabled"])
            if "smart_day_of_month" in kwargs:
                self._auto_tasks["smart_day_of_month"] = max(1, min(28, int(kwargs["smart_day_of_month"])))
            if "smart_time" in kwargs:
                self._auto_tasks["smart_time"] = self._normalize_hhmm(str(kwargs["smart_time"]), self._auto_tasks["smart_time"])
            if "wan_ip_enabled" in kwargs:
                self._auto_tasks["wan_ip_enabled"] = bool(kwargs["wan_ip_enabled"])
            if "wan_ip_interval_min" in kwargs:
                self._auto_tasks["wan_ip_interval_min"] = max(5, min(1440, int(kwargs["wan_ip_interval_min"])))
            if "qbot_update_enabled" in kwargs:
                self._auto_tasks["qbot_update_enabled"] = bool(kwargs["qbot_update_enabled"])
            if "qbot_update_time" in kwargs:
                self._auto_tasks["qbot_update_time"] = self._normalize_hhmm(str(kwargs["qbot_update_time"]), self._auto_tasks["qbot_update_time"])
            return dict(self._auto_tasks)

    def set_watchdog_restart_cmd(self, cmd: str) -> None:
        with self._lock:
            self._wd_restart_cmd = str(cmd or "").strip()

    def set_default_save_path(self, path: str) -> None:
        with self._lock:
            self._default_save_path = str(path or "").strip()

    def record_seed_target_hit(self) -> None:
        if self._state is None:
            return
        cur = int(self._state.get("digest_seed_hits", 0) or 0)
        self._state.set("digest_seed_hits", cur + 1)

    def _broadcast(
        self,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        critical: bool = False,
    ) -> None:
        silent = False if critical else self.is_quiet_now()
        push.CHANNEL.mirror(text, critical, reply_markup)
        for cid in recipients(self):
            try:
                self._tg.send_message(
                    cid,
                    text,
                    reply_markup=reply_markup,
                    disable_notification=silent,
                )
            except TelegramError as exc:
                self._logger.warning("Automation send failed to %s: %s", cid, exc)

    def set_update_channel(self, channel: str) -> None:
        self._update_channel = "beta" if channel == "beta" else "stable"

    def set_cap_action(self, action: str) -> None:
        with self._lock:
            self._cap_action = "turtle" if action == "turtle" else "none"

    def _check_traffic_cap_once(self) -> None:
        """Traffic limit: tell the admins at 80 % and at 100 % (once each per period); at 100 % switch on
        turtle mode when asked to, and off again when the next period starts (only if qBot did it)."""
        if not self.traffic.enabled:
            return
        status = self.traffic.cap_status()
        self._release_cap_turtle(status)
        level = self.traffic.take_cap_alert()
        if level is None or status is None:
            return
        turtled = False
        with self._lock:
            action = self._cap_action
        if level >= 100 and action == "turtle" and self._state is not None and not HOLD.on:
            try:
                if not self._qbt.get_speed_limits_mode():   # already on by hand: left alone, not reported
                    self._qbt.toggle_speed_limits_mode()
                    self._state.set(_CAP_TURTLE_KEY, status["period"], durable=True)
                    turtled = True
            except QBittorrentError as exc:
                self._logger.warning("Could not switch on turtle mode at the traffic limit: %s", exc)
        self._send_traffic_cap_alert(level, status, turtled)

    def _release_cap_turtle(self, status: dict[str, Any] | None) -> None:
        """A new period (or no limit any more): turn off the turtle mode qBot switched on."""
        if self._state is None:
            return
        period = self._state.get(_CAP_TURTLE_KEY)
        if not period or (status is not None and status["period"] == period):
            return
        self._state.delete(_CAP_TURTLE_KEY, durable=True)
        try:
            if self._qbt.get_speed_limits_mode():
                self._qbt.toggle_speed_limits_mode()
                self._send_cap_turtle_off()
        except QBittorrentError as exc:
            self._logger.warning("Could not switch off turtle mode for the new traffic period: %s", exc)

    @per_recipient_language
    def _send_traffic_cap_alert(self, level: int, status: dict[str, Any], turtled: bool = False) -> None:
        text = self._tr.t("tf_cap_reached" if level >= 100 else "tf_cap_alert", pct=int(status["pct"]),
                          used=format_size(int(status["used"])), cap=format_size(int(status["cap"])), month=status["month"])
        if turtled:
            text += "\n\n" + self._tr.t("tf_cap_turtle_on")
        self._broadcast(text, reply_markup=nb.with_nav(self._tr, [nb.TRAFFIC]), critical=level >= 100)

    @per_recipient_language
    def _send_cap_turtle_off(self) -> None:
        self._broadcast(self._tr.t("tf_cap_turtle_off"), reply_markup=nb.with_nav(self._tr, [nb.TRAFFIC]))

    def _sample_speed(self) -> None:
        """About once a minute: current speeds into the 24-hour history (dashboard mini chart)."""
        now = time.monotonic()
        if now - self._last_speed_sample < 60 or self._qbt is None:
            return
        self._last_speed_sample = now
        info = self._qbt.get_transfer_info()
        self.speed_history.add(float(info.get("dl_info_speed") or 0), float(info.get("up_info_speed") or 0))

    def add_periodic(self, fn: Callable[[], Any], every_sec: float, first_after: float = 60.0) -> None:
        """Run fn from this service's loop about every `every_sec` seconds (other parts' upkeep)."""
        with self._lock:
            self._periodic.append([fn, max(20.0, float(every_sec)), time.monotonic() + max(0.0, first_after)])

    def _run_periodic(self) -> None:
        now = time.monotonic()
        with self._lock:
            due = [job for job in self._periodic if now >= job[2]]
            for job in due:
                job[2] = now + job[1]
        for fn, _every, _next in due:
            try:
                fn()
            except Exception as exc:  # one job's failure must not skip the others
                self._logger.exception("Periodic job %s failed: %s", getattr(fn, "__name__", "?"), exc)

    def _run(self) -> None:
        self._logger.info("Automation service started (OOM, Digest, Quiet Hours, Auto Tasks).")
        checks = (
            self._check_oom_once,
            self._check_disk_guard_once,
            self._check_disk_forecast_once,
            self._check_auto_backup_once,
            self._check_digest_once,
            self._check_auto_opkg_once,
            self._check_qbot_update_once,
            self._check_auto_smart_once,
            self._check_wan_ip_once,
            self.traffic.sample,
            self._check_traffic_cap_once,
            self._check_wan_monitor_once,
            self._sample_speed,
            self._check_watchlist_once,
            self._run_periodic,
        )
        # Steps that depend on the date and time wait until the router's clock is set (core/clock.py).
        timed = {
            self._check_auto_backup_once, self._check_digest_once, self._check_auto_opkg_once,
            self._check_auto_smart_once, self.traffic.sample, self._check_traffic_cap_once,
            self._sample_speed, self._check_watchlist_once,
        }
        acting = {self._check_auto_opkg_once, self._check_auto_smart_once, self._check_watchlist_once}   # not while held (core/pausing.py)
        while not self._stop_event.is_set():
            self._loop_at = time.monotonic()
            trusted = clock.time_trusted()
            # Each step on its own: qBittorrent being down must not stop backups, reports or WAN checks.
            for check in checks:
                if not trusted and check in timed or HOLD.on and check in acting:
                    continue
                try:
                    check()
                except QBittorrentError as exc:
                    self._logger.warning("Automation step %s skipped: %s", getattr(check, "__name__", "?"), exc)
                except Exception as exc:  # a bug: keep the traceback, carry on with the other steps
                    self._logger.exception("Automation step %s failed: %s", getattr(check, "__name__", "?"), exc)
            self._stop_event.wait(20)
        try:
            self.traffic.flush(force=True)
        except Exception as exc:  # keep data loss to a minimum on shutdown
            self._logger.warning("Traffic flush on stop failed: %s", exc)
        self._logger.info("Automation service stopped.")
