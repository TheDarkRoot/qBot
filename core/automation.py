from __future__ import annotations

import logging
import shlex
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core.formatters import format_size, is_paused_state
from core.i18n import Translator
from core.state import StateStore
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
    sec = max(0, int(seconds))
    mins, rem = divmod(sec, 60)
    return f"{mins}m {rem}s" if mins > 0 else f"{rem}s"


def fetch_public_trackers(url: str, max_count: int = 25) -> Tuple[List[str], bool]:
    """Fetch best public trackers from URL, falling back to built-in list on network failure."""
    cleaned_url = str(url or "").strip()
    if cleaned_url.startswith(("http://", "https://")):
        ctx = ssl.create_default_context()
        req = urllib.request.Request(
            url=cleaned_url,
            headers={"User-Agent": "qbot/2.6"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            found: List[str] = []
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


def read_live_memory_stats() -> Dict[str, Any]:
    """Zero-subprocess /proc reader for RAM, Swap, and qBittorrent RSS (MB & %)."""
    stats: Dict[str, Any] = {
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
        vals: Dict[str, int] = {}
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
        state: Optional[StateStore] = None,
        oom_cfg: Optional[Dict[str, Any]] = None,
        digest_cfg: Optional[Dict[str, Any]] = None,
        quiet_cfg: Optional[Dict[str, Any]] = None,
        auto_tasks_cfg: Optional[Dict[str, Any]] = None,
        watchdog_restart_cmd: str = "",
        disk_paths: Optional[List[str]] = None,
        smart_devices: Optional[List[str]] = None,
        default_save_path: str = "",
    ) -> None:
        self._qbt = qbt
        self._tg = tg
        self._tr = translator
        self._chat_ids = list(notify_chat_ids)
        self._stop_event = stop_event
        self._state = state
        self._lock = threading.RLock()
        self._logger = logging.getLogger("qbot.automation")

        oc = oom_cfg or {}
        self._oom: Dict[str, Any] = {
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
        self._digest: Dict[str, Any] = {
            "enabled": bool(dc.get("enabled", False)),
            "frequency": freq if freq in ("daily", "weekly") else "weekly",
            "weekday": max(0, min(6, int(dc.get("weekday", 6)))),
            "time": self._normalize_hhmm(str(dc.get("time") or "21:00"), "21:00"),
        }

        qc = quiet_cfg or {}
        self._quiet: Dict[str, Any] = {
            "enabled": bool(qc.get("enabled", False)),
            "start": self._normalize_hhmm(str(qc.get("start") or "00:00"), "00:00"),
            "end": self._normalize_hhmm(str(qc.get("end") or "08:00"), "08:00"),
        }

        atc = auto_tasks_cfg or {}
        ofreq = str(atc.get("opkg_frequency") or "weekly").strip().lower()
        self._auto_tasks: Dict[str, Any] = {
            "opkg_enabled": bool(atc.get("opkg_enabled", False)),
            "opkg_frequency": ofreq if ofreq in ("daily", "weekly") else "weekly",
            "opkg_weekday": max(0, min(6, int(atc.get("opkg_weekday", 6)))),
            "opkg_time": self._normalize_hhmm(str(atc.get("opkg_time") or "04:00"), "04:00"),
            "smart_enabled": bool(atc.get("smart_enabled", False)),
            "smart_day_of_month": max(1, min(28, int(atc.get("smart_day_of_month", 1)))),
            "smart_time": self._normalize_hhmm(str(atc.get("smart_time") or "05:00"), "05:00"),
            "wan_ip_enabled": bool(atc.get("wan_ip_enabled", False)),
            "wan_ip_interval_min": max(5, min(1440, int(atc.get("wan_ip_interval_min", 15)))),
        }

        self._wd_restart_cmd = str(watchdog_restart_cmd or "").strip()
        self._disk_paths = list(disk_paths or [])
        self._smart_devices = list(smart_devices) if smart_devices is not None else ["auto"]
        self._default_save_path = str(default_save_path or "").strip()

        self._last_oom_check = 0.0
        self._last_oom_alert = 0.0
        self._last_wan_check = 0.0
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

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float = 5.0) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    # ---- Sessiz Saatler (Quiet Hours) ----

    def get_quiet_config(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._quiet)

    def update_quiet_config(self, **kwargs: Any) -> Dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._quiet["enabled"] = bool(kwargs["enabled"])
            if "start" in kwargs:
                self._quiet["start"] = self._normalize_hhmm(str(kwargs["start"]), self._quiet["start"])
            if "end" in kwargs:
                self._quiet["end"] = self._normalize_hhmm(str(kwargs["end"]), self._quiet["end"])
            return dict(self._quiet)

    def is_quiet_now(self, now_dt: Optional[datetime] = None) -> bool:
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

    # ---- OOM, Digest ve Auto-Tasks Yapilandirmalari ----

    def get_oom_config(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._oom)

    def update_oom_config(self, **kwargs: Any) -> Dict[str, Any]:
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

    def get_digest_config(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._digest)

    def update_digest_config(self, **kwargs: Any) -> Dict[str, Any]:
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

    def get_auto_tasks_config(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._auto_tasks)

    def update_auto_tasks_config(self, **kwargs: Any) -> Dict[str, Any]:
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
        reply_markup: Optional[Dict[str, Any]] = None,
        critical: bool = False,
    ) -> None:
        silent = False if critical else self.is_quiet_now()
        for cid in self._chat_ids:
            try:
                self._tg.send_message(
                    cid,
                    text,
                    reply_markup=reply_markup,
                    disable_notification=silent,
                )
            except TelegramError as exc:
                self._logger.warning("Automation send failed to %s: %s", cid, exc)

    # ---- OOM Koruyucu (Her Zaman Kritik / Sesli) ----

    def _check_oom_once(self) -> None:
        cfg = self.get_oom_config()
        if not cfg["enabled"]:
            return

        now = time.monotonic()
        if (now - self._last_oom_check) < cfg["check_interval"]:
            return
        self._last_oom_check = now

        stats = read_live_memory_stats()
        reasons: List[str] = []

        if cfg["qbt_rss_limit_mb"] > 0 and stats["qbt_rss_mb"] >= cfg["qbt_rss_limit_mb"]:
            reasons.append(f"qBittorrent RSS: {stats['qbt_rss_mb']:.1f} MB ≥ {cfg['qbt_rss_limit_mb']} MB")
        if cfg["ram_warn_percent"] > 0 and stats["ram_pct"] >= cfg["ram_warn_percent"]:
            reasons.append(f"RAM: {stats['ram_pct']:.1f}% ≥ {cfg['ram_warn_percent']}%")
        if cfg["ram_warn_mb"] > 0 and stats["ram_used_mb"] >= cfg["ram_warn_mb"]:
            reasons.append(f"RAM: {stats['ram_used_mb']:.0f} MB ≥ {cfg['ram_warn_mb']} MB")
        if cfg["swap_warn_percent"] > 0 and stats["swap_pct"] >= cfg["swap_warn_percent"]:
            reasons.append(f"Swap: {stats['swap_pct']:.1f}% ≥ {cfg['swap_warn_percent']}%")
        if cfg["swap_warn_mb"] > 0 and stats["swap_used_mb"] >= cfg["swap_warn_mb"]:
            reasons.append(f"Swap: {stats['swap_used_mb']:.0f} MB ≥ {cfg['swap_warn_mb']} MB")

        if not reasons:
            return

        if (now - self._last_oom_alert) < (cfg["cooldown_min"] * 60):
            return
        self._last_oom_alert = now

        with self._lock:
            wd_cmd = self._wd_restart_cmd

        text = self._tr.t(
            "oom_alert_msg",
            reasons="\n".join(f"• {escape_html(r)}" for r in reasons),
            qbt_rss=f"{stats['qbt_rss_mb']:.1f} MB",
            ram=f"{stats['ram_used_mb']:.0f} / {stats['ram_total_mb']:.0f} MB ({stats['ram_pct']:.1f}%)",
            swap=f"{stats['swap_used_mb']:.0f} / {stats['swap_total_mb']:.0f} MB ({stats['swap_pct']:.1f}%)",
        )
        markup: Optional[Dict[str, Any]] = None
        if wd_cmd and not cfg["auto_restart_qbt"]:
            markup = {
                "inline_keyboard": [
                    [{"text": f"🔄 {self._tr.t('btn_watchdog_restart')}", "callback_data": "wd:rs"}]
                ]
            }
        self._broadcast(text, reply_markup=markup, critical=True)

        if cfg["auto_restart_qbt"] and wd_cmd:
            self._auto_restart_qbt(wd_cmd)

    def _auto_restart_qbt(self, cmd: str) -> None:
        self._logger.warning("OOM Guardian triggering qBittorrent restart: %s", cmd)
        try:
            proc = subprocess.run(
                shlex.split(cmd), capture_output=True, text=True, timeout=30, check=False
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                self._broadcast(
                    self._tr.t("oom_autorestart_fail", error=escape_html(err[:180])),
                    critical=True,
                )
                return
            time.sleep(4.0)
            self._qbt.login()
            ver = self._qbt.get_app_version()
            self._broadcast(
                self._tr.t("oom_autorestart_ok", version=escape_html(ver)),
                critical=True,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired, QBittorrentError) as exc:
            self._broadcast(
                self._tr.t("oom_autorestart_fail", error=escape_html(str(exc)[:180])),
                critical=True,
            )

    # ---- Gunluk / Haftalik Ozet Raporu (Digest) ----

    def build_digest_text(self) -> str:
        cfg = self.get_digest_config()
        period_lbl = self._tr.t("digest_freq_daily" if cfg["frequency"] == "daily" else "digest_freq_weekly")

        torrents: List[Dict[str, Any]] = []
        transfer: Dict[str, Any] = {}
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
            f"({snap['mem_used'] / snap['mem_total'] * 100.0:.1f}%)"
            if snap.get("mem_total", 0) > 0
            else "—"
        )
        swap_str = (
            f"{format_size(snap['swap_used'])} / {format_size(snap['swap_total'])} "
            f"({snap['swap_used'] / snap['swap_total'] * 100.0:.1f}%)"
            if snap.get("swap_total", 0) > 0
            else "—"
        )

        disk_str = "—"
        for d in snap.get("disks") or []:
            if d.get("exists"):
                disk_str = f"{format_size(d['free'])} / {format_size(d['total'])} ({d['used_pct']:.1f}%)"
                break

        temps = [s["temp_c"] for s in (snap.get("smart") or []) if s.get("temp_c") is not None]
        temp_str = f"{max(temps)}°C" if temps else "—"

        return self._tr.t(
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

    def send_digest_now(self, chat_id: Optional[int] = None, reset_counter: bool = False) -> bool:
        text = self.build_digest_text()
        if chat_id is not None:
            self._tg.send_message(chat_id, text)
        else:
            self._broadcast(text, critical=False)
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

    # ---- Zamanli Otomatik opkg Denetimi ----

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
        if not res.get("supported") or not res.get("ok"):
            return
        pkgs = res.get("packages") or []
        if not pkgs:
            return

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
        self._broadcast("\n".join(lines), reply_markup=mk, critical=False)

    # ---- Aylik Otomatik S.M.A.R.T. Kisa Testi ----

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

                finished_ts = time.time()
                hl = final_snap["health"]
                hl_disp = "🟢 PASSED" if hl == "PASSED" else ("🔴 FAILED" if hl == "FAILED" else "⚪ —")
                temp_disp = f"{final_snap['temp_c']}°C" if final_snap.get("temp_c") is not None else "—"
                poh_disp = f"{final_snap['power_on_hours']:,}h" if final_snap.get("power_on_hours") is not None else "—"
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
                self._broadcast(report, critical=(hl == "FAILED"))
        finally:
            with self._lock:
                self._smart_task_running = False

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

    # ---- WAN IP Degisim Takibi ----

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
            text = self._tr.t(
                "wan_ip_changed_msg",
                old_ip=escape_html(prev_ip),
                new_ip=escape_html(ip),
                provider=escape_html(provider),
                time=datetime.now().strftime("%d.%m.%Y %H:%M"),
            )
            self._broadcast(text, critical=False)

    def _run(self) -> None:
        self._logger.info("Automation service started (OOM, Digest, Quiet Hours, Auto Tasks).")
        while not self._stop_event.is_set():
            try:
                self._check_oom_once()
                self._check_digest_once()
                self._check_auto_opkg_once()
                self._check_auto_smart_once()
                self._check_wan_ip_once()
            except Exception as exc:
                self._logger.error("Unexpected automation error: %s", exc)
            self._stop_event.wait(20)
        self._logger.info("Automation service stopped.")