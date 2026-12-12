from __future__ import annotations

import logging
import math
import os
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core import notify_buttons as nb
from core.disk_forecast import DiskForecaster
from core.formatters import fmt_hours, fmt_num, fmt_pct_sign, format_duration, format_size, is_paused_state
from core.i18n import Translator
from core.localize import per_recipient_language, recipients
from core.release_check import fetch_latest_version, is_newer
from core.security import safe_command_argv
from core.state import StateStore
from core.traffic import TrafficMeter
from core.wan_monitor import WanMonitor, fmt_duration, fmt_range
from monitor.backup_ops import build_encrypted_backup
from monitor.entware_ops import (
    check_opkg_updates,
    get_smart_test_snapshot,
    start_smart_short_test,
)
from monitor.network_info import get_public_ip
from monitor.system_info import collect_system_snapshot
from telegram.client import TelegramClient, TelegramError, escape_html

_FALLBACK_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://tracker.bittor.pw:1337/announce",
    "udp://public.popcorn-tracker.org:6969/announce",
    "udp://tracker.dler.org:6969/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://open.demonii.com:1337/announce",
    "http://tracker.opentrackr.org:1337/announce",
    "udp://tracker.tiny-vps.com:6969/announce",
    "udp://tracker.moeking.me:6969/announce",
    "udp://explodie.org:6969/announce",
)


def _fmt_elapsed(seconds: int) -> str:
    return format_duration(seconds, 2, empty="")


def fetch_public_trackers(url: str, max_count: int = 25) -> tuple[list[str], bool]:
    """Fetch best public trackers from URL, falling back to built-in list on network failure."""
    cleaned_url = str(url or "").strip()
    if cleaned_url.startswith(("http://", "https://")):
        ctx = ssl.create_default_context()
        req = urllib.request.Request(
            url=cleaned_url,
            headers={"User-Agent": "qBot"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            found: list[str] = []
            seen = set()
            for line in raw.splitlines():
                t = line.strip()
                if t.startswith(("udp://", "http://", "https://", "wss://")) and t not in seen:
                    seen.add(t)
                    found.append(t)
                    if len(found) >= max_count:
                        break
            if found:
                return found, False
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
    return list(_FALLBACK_TRACKERS[:max_count]), True


def read_live_memory_stats() -> dict[str, Any]:
    """Zero-subprocess /proc reader for RAM, Swap, and qBittorrent RSS (MB & %)."""
    stats: dict[str, Any] = {
        "ram_total_mb": 0.0,
        "ram_used_mb": 0.0,
        "ram_pct": 0.0,
        "swap_total_mb": 0.0,
        "swap_used_mb": 0.0,
        "swap_pct": 0.0,
        "qbt_rss_mb": 0.0,
    }
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        vals: dict[str, int] = {}
        try:
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ":" not in line:
                    continue
                k, rest = line.split(":", 1)
                toks = rest.strip().split()
                if toks and toks[0].isdigit():
                    vals[k.strip()] = int(toks[0]) * 1024
            mem_tot = vals.get("MemTotal", 0)
            mem_avail = vals.get(
                "MemAvailable",
                vals.get("MemFree", 0) + vals.get("Buffers", 0) + vals.get("Cached", 0),
            )
            mem_used = max(0, mem_tot - mem_avail)
            sw_tot = vals.get("SwapTotal", 0)
            sw_free = vals.get("SwapFree", 0)
            sw_used = max(0, sw_tot - sw_free)

            if mem_tot > 0:
                stats["ram_total_mb"] = mem_tot / 1_048_576
                stats["ram_used_mb"] = mem_used / 1_048_576
                stats["ram_pct"] = (mem_used / mem_tot) * 100.0
            if sw_tot > 0:
                stats["swap_total_mb"] = sw_tot / 1_048_576
                stats["swap_used_mb"] = sw_used / 1_048_576
                stats["swap_pct"] = (sw_used / sw_tot) * 100.0
        except OSError:
            pass

    proc_root = Path("/proc")
    if proc_root.is_dir():
        qbt_rss_bytes = 0
        try:
            for entry in proc_root.iterdir():
                if not entry.name.isdigit():
                    continue
                try:
                    comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip().lower()
                    if "qbittorrent" not in comm:
                        continue
                    for line in (entry / "status").read_text(encoding="utf-8", errors="ignore").splitlines():
                        if line.startswith("VmRSS:"):
                            toks = line.split()
                            if len(toks) >= 2 and toks[1].isdigit():
                                qbt_rss_bytes += int(toks[1]) * 1024
                            break
                except OSError:
                    continue
        except OSError:
            pass
        stats["qbt_rss_mb"] = qbt_rss_bytes / 1_048_576

    return stats


class AutomationService:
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

        self.traffic = TrafficMeter(state, qbt, enabled=bool((traffic_cfg or {}).get("enabled", False)))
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

    # ---- Disk guard (pause automatically before the disk fills up) ----

    _DL_STATES = (
        "downloading", "stalledDL", "metaDL", "forcedDL", "queuedDL",
        "checkingDL", "forcedMetaDL", "allocating",
    )

    def get_disk_guard_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._disk_guard)

    def update_disk_guard_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._disk_guard["enabled"] = bool(kwargs["enabled"])
            if "min_free_gb" in kwargs:
                self._disk_guard["min_free_gb"] = self._clamp_gb(kwargs["min_free_gb"], 0.5, self._disk_guard["min_free_gb"])
            if "resume_margin_gb" in kwargs:
                self._disk_guard["resume_margin_gb"] = self._clamp_gb(kwargs["resume_margin_gb"], 0.0, self._disk_guard["resume_margin_gb"])
            if "path" in kwargs:
                self._disk_guard["path"] = str(kwargs["path"] or "").strip()
            self._last_disk_check = float("-inf")  # first check right away
            return dict(self._disk_guard)

    # ---- Weekly encrypted backup ----

    def get_auto_backup_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._auto_backup)

    def update_auto_backup_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._auto_backup["enabled"] = bool(kwargs["enabled"])
            if "weekday" in kwargs:
                self._auto_backup["weekday"] = max(0, min(6, int(kwargs["weekday"])))
            if "time" in kwargs:
                self._auto_backup["time"] = self._normalize_hhmm(str(kwargs["time"]), self._auto_backup["time"])
            if "key" in kwargs:
                self._auto_backup["key"] = str(kwargs["key"] or "")
            return dict(self._auto_backup)

    def _check_auto_backup_once(self, now_dt: datetime | None = None) -> None:
        cfg = self.get_auto_backup_config()
        if not (cfg["enabled"] and cfg["key"]) or self._config_path is None:
            return
        now_dt = now_dt or datetime.now()
        hh, mm = map(int, cfg["time"].split(":"))
        if now_dt.weekday() != cfg["weekday"] or (now_dt.hour, now_dt.minute) < (hh, mm):
            return
        today = now_dt.strftime("%Y-%m-%d")
        if self._state is None or str(self._state.get("auto_backup_last") or "") == today:
            return
        self._state.set("auto_backup_last", today)
        self.send_auto_backup_now()

    def send_auto_backup_now(self, chat_id: int | None = None) -> bool:
        """Build the weekly encrypted backup with the stored key and send it to the admins (or one chat)."""
        cfg = self.get_auto_backup_config()
        if not cfg["key"] or self._config_path is None:
            return False
        try:
            filename, content = build_encrypted_backup(
                self._config_path, self._config_path.parent / "state.json",
                app_version=self._app_version, key_record=cfg["key"], prefix="qbot_weekly_backup",
            )
        except (OSError, ValueError) as exc:
            self._logger.error("Weekly backup failed: %s", exc)
            self._send_key_alert("ab_failed", [], True, error=escape_html(str(exc)[:200]))
            return False
        if self._state is not None:
            self._state.set("auto_backup_last_sent", datetime.now().strftime("%Y-%m-%d %H:%M"))
        if chat_id is not None:
            with self._tr.using(self._tr.user_language(int(chat_id))):
                return self._send_backup_file(int(chat_id), filename, content)
        self._send_auto_backup(filename, content)
        return True

    def _send_backup_file(self, chat_id: int, filename: str, content: bytes) -> bool:
        caption = self._tr.t("ab_caption", size=format_size(len(content)))
        try:
            self._tg.send_document(chat_id=chat_id, filename=filename, content=content, caption=caption)
            return True
        except TelegramError as exc:
            self._logger.warning("Weekly backup could not be sent to %s: %s", chat_id, exc)
            return False

    @per_recipient_language
    def _send_auto_backup(self, filename: str, content: bytes) -> None:
        for cid in recipients(self):
            self._send_backup_file(cid, filename, content)

    # ---- Disk-full forecast ----

    def get_disk_forecast_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._disk_forecast)

    def update_disk_forecast_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._disk_forecast["enabled"] = bool(kwargs["enabled"])
            if "alert_hours" in kwargs:
                self._disk_forecast["alert_hours"] = max(1, min(720, int(kwargs["alert_hours"])))
            return dict(self._disk_forecast)

    def disk_forecast(self, now: float | None = None) -> dict[str, Any] | None:
        """Current forecast for the watched disk (reserve = the Disk Guard minimum when it is on)."""
        guard = self.get_disk_guard_config()
        reserve = int(guard["min_free_gb"] * 1024**3) if guard["enabled"] else 0
        return self.forecaster.forecast(reserve_bytes=reserve, now=now)

    def _check_disk_forecast_once(self, now: float | None = None) -> None:
        cfg = self.get_disk_forecast_config()
        if not cfg["enabled"] or not self.forecaster.sample_due(now):
            return
        path, free = self.disk_guard_free_bytes()
        if free is None:
            return
        self.forecaster.add_sample(path, free, now)
        fc = self.disk_forecast(now)
        if fc is None or fc["hours"] is None or fc["hours"] > cfg["alert_hours"]:
            return
        ts = time.time() if now is None else now
        last = float(self._state.get("disk_forecast_alerted_at", 0) or 0) if self._state is not None else 0.0
        if ts - last < 12 * 3600:
            return
        if self._state is not None:
            self._state.set("disk_forecast_alerted_at", ts)
        self._send_forecast_alert(path, fc)

    @per_recipient_language
    def _send_forecast_alert(self, path: str, fc: dict[str, Any]) -> None:
        text = self._tr.t(
            "df_alert",
            path=escape_html(path),
            eta=format_duration(int(fc["hours"] * 3600), 2),
            rate=format_size(abs(int(fc["rate_per_day"]))),
            free=format_size(int(fc["free"])),
        )
        self._broadcast(text, reply_markup=nb.with_nav(self._tr, [("💽", "btn_disk_guard", "dk:m")]), critical=True)

    def disk_guard_paused_hashes(self) -> list[str]:
        raw = self._state.get("disk_guard_paused", []) if self._state is not None else []
        return [str(h) for h in raw if isinstance(h, str)] if isinstance(raw, list) else []

    def _set_disk_guard_paused(self, hashes: list[str]) -> None:
        if self._state is not None:
            self._state.set("disk_guard_paused", sorted(set(hashes)))

    def resolve_disk_guard_path(self) -> str:
        cfg = self.get_disk_guard_config()
        with self._lock:
            path = cfg["path"] or self._default_save_path
        if not path:
            try:
                path = str((self._qbt.get_preferences() or {}).get("save_path") or "").strip()
            except QBittorrentError:
                path = ""
        return path

    def disk_guard_free_bytes(self) -> tuple[str, int | None]:
        path = self.resolve_disk_guard_path()
        if not path or not os.path.isdir(path):
            return path, None
        try:
            return path, int(shutil.disk_usage(path).free)
        except OSError:
            return path, None

    @staticmethod
    def _same_device(path_a: str, path_b: str) -> bool:
        """Is the torrent's save path on the same physical device as the watched disk? (True when unknown)"""
        try:
            return os.stat(path_a).st_dev == os.stat(path_b).st_dev
        except OSError:
            return True

    def resume_disk_guard_now(self) -> int:
        """Resume the torrents the bot paused; return how many were resumed."""
        hashes = self.disk_guard_paused_hashes()
        if not hashes:
            return 0
        try:
            current = {str(t.get("hash")): str(t.get("state", "")) for t in self._qbt.get_torrents(hashes=hashes)}
        except QBittorrentError as exc:
            self._logger.warning("Disk guard: cannot read torrents for resume: %s", exc)
            return 0
        to_resume = [h for h, st in current.items() if is_paused_state(st)]
        if to_resume:
            try:
                self._qbt.resume_torrents(to_resume)
            except QBittorrentError as exc:
                self._logger.warning("Disk guard: resume failed: %s", exc)
                return 0
        self._set_disk_guard_paused([])
        return len(to_resume)

    def _check_disk_guard_once(self) -> None:
        cfg = self.get_disk_guard_config()
        if not cfg["enabled"]:
            return
        now = time.monotonic()
        if (now - self._last_disk_check) < cfg["check_interval"]:
            return
        self._last_disk_check = now

        path, free = self.disk_guard_free_bytes()
        if free is None:
            return
        gib = 1024 ** 3
        min_free = int(cfg["min_free_gb"] * gib)
        resume_at = int((cfg["min_free_gb"] + cfg["resume_margin_gb"]) * gib)
        paused = self.disk_guard_paused_hashes()

        if free < min_free:
            try:
                torrents = self._qbt.get_torrents()
            except QBittorrentError as exc:
                self._logger.warning("Disk guard: cannot list torrents: %s", exc)
                return
            targets = [
                str(t["hash"])
                for t in torrents
                if t.get("hash")
                and str(t.get("state", "")) in self._DL_STATES
                and self._same_device(str(t.get("save_path") or path), path)
            ]
            if not targets:
                return
            try:
                self._qbt.pause_torrents(targets)
            except QBittorrentError as exc:
                self._logger.warning("Disk guard: pause failed: %s", exc)
                return
            first_trigger = not paused
            self._set_disk_guard_paused(paused + targets)
            self._logger.warning("Disk guard paused %d torrent(s); free=%s < %s", len(targets), format_size(free), format_size(min_free))
            if first_trigger:
                self._send_dg_alert(path, free, min_free, len(targets))
            return

        if paused and free >= resume_at:
            count = self.resume_disk_guard_now()
            self._logger.info("Disk guard resumed %d torrent(s); free=%s", count, format_size(free))
            self._send_dg_resumed(free, count)

    @per_recipient_language
    def _send_dg_alert(self, path: str, free: int, min_free: int, count: int) -> None:
        text = self._tr.t(
            "dg_alert_msg",
            path=escape_html(path),
            free=format_size(free),
            min_free=format_size(min_free),
            count=count,
        )
        self._broadcast(text, reply_markup=nb.with_nav(self._tr, [nb.DISK_GUARD, nb.LIST_DL, nb.CLEANUP]), critical=True)

    @per_recipient_language
    def _send_dg_resumed(self, free: int, count: int) -> None:
        self._broadcast(
            self._tr.t("dg_resumed_msg", free=format_size(free), count=count),
            reply_markup=nb.with_nav(self._tr, [nb.DISK_GUARD, nb.LIST_DL]),
            critical=False,
        )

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

        if cfg["auto_restart_qbt"] and wd_cmd:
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

        latest, err = fetch_latest_version(self._github_repo, self._app_version)
        prev = self._state.get("update_cache")
        prev_latest = str(prev.get("latest") or "") if isinstance(prev, dict) else ""
        # the status panel on the main menu uses this result as well
        self._state.set("update_cache", {"latest": latest or prev_latest, "error": err, "checked_at": time.time()})
        if not is_newer(latest, self._app_version) or str(self._state.get("auto_upd_notified") or "") == latest:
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

    def _run(self) -> None:
        self._logger.info("Automation service started (OOM, Digest, Quiet Hours, Auto Tasks).")
        while not self._stop_event.is_set():
            try:
                self._check_oom_once()
                self._check_disk_guard_once()
                self._check_disk_forecast_once()
                self._check_auto_backup_once()
                self._check_digest_once()
                self._check_auto_opkg_once()
                self._check_qbot_update_once()
                self._check_auto_smart_once()
                self._check_wan_ip_once()
                self.traffic.sample()
                self._check_wan_monitor_once()
            except Exception as exc:
                self._logger.error("Unexpected automation error: %s", exc)
            self._stop_event.wait(20)
        try:
            self.traffic.flush(force=True)
        except Exception as exc:  # keep data loss to a minimum on shutdown
            self._logger.warning("Traffic flush on stop failed: %s", exc)
        self._logger.info("Automation service stopped.")