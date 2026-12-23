from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from typing import Any

from core import notify_buttons as nb
from core import push
from core.formatters import fmt_num, format_size, truncate
from core.i18n import Translator
from core.localize import per_recipient_language, recipients
from monitor.system_info import collect_system_snapshot
from telegram.client import TelegramClient, TelegramError, escape_html


class HealthWatcher:
    """Background disk space, temperature, and S.M.A.R.T. health alert monitor."""

    def __init__(
        self,
        tg: TelegramClient,
        translator: Translator,
        notify_chat_ids: Iterable[int],
        stop_event: threading.Event,
        cfg: dict[str, Any],
        preferred_save_path: str = "",
    ) -> None:
        self._tg = tg
        self._tr = translator
        self._chat_ids = list(notify_chat_ids)
        self._stop_event = stop_event
        self._preferred_save_path = preferred_save_path
        self._logger = logging.getLogger("qbot.health")
        self._lock = threading.RLock()

        self._enabled = bool(cfg.get("enabled", False))
        self._disk_paths: list[str] = list(cfg.get("disk_paths", []))
        self._smart_devices: list[str] = list(cfg.get("smart_devices", ["auto"]))
        self._interval = max(60, int(cfg.get("check_interval", 300)))
        self._disk_warn_pct = max(50, min(99, int(cfg.get("disk_warn_percent", 90))))
        self._temp_warn_c = max(30, min(85, int(cfg.get("temp_warn_celsius", 50))))
        self._cooldown_sec = max(300, int(cfg.get("alert_cooldown_min", 60)) * 60)

        self._last_alert_at: dict[str, float] = {}
        self._thread = threading.Thread(
            target=self._run, name="qbot-health", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float = 5.0) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def update_config(self, **changes: Any) -> dict[str, Any]:
        """Apply thresholds live (when changed from Telegram) with the same bounds as at start-up."""
        with self._lock:
            if "enabled" in changes:
                self._enabled = bool(changes["enabled"])
            if "disk_warn_percent" in changes:
                self._disk_warn_pct = max(50, min(99, int(changes["disk_warn_percent"])))
            if "temp_warn_celsius" in changes:
                self._temp_warn_c = max(30, min(85, int(changes["temp_warn_celsius"])))
            if "alert_cooldown_min" in changes:
                self._cooldown_sec = max(300, int(changes["alert_cooldown_min"]) * 60)
            if "check_interval" in changes:
                self._interval = max(60, int(changes["check_interval"]))
            return {
                "enabled": self._enabled,
                "check_interval": self._interval,
                "disk_warn_percent": self._disk_warn_pct,
                "temp_warn_celsius": self._temp_warn_c,
                "alert_cooldown_min": self._cooldown_sec // 60,
            }

    def set_enabled(self, state: bool) -> bool:
        with self._lock:
            self._enabled = bool(state)
            return self._enabled

    def _can_send(self, key: str) -> bool:
        now = time.monotonic()
        last = self._last_alert_at.get(key)
        if last is not None and (now - last) < self._cooldown_sec:
            return False
        self._last_alert_at[key] = now
        return True

    @per_recipient_language
    def _send_alert(self, key: str, items: Any = None, **params: Any) -> None:
        """Single-key health alert; parameters are raw values, formatted in the recipient's language."""
        if "free" in params:
            params["free"] = format_size(params["free"])
        if "total" in params:
            params["total"] = format_size(params["total"])
        if "pct" in params:
            params["pct"] = fmt_num(params["pct"], 1)
        self._broadcast(self._tr.t(key, **params), items)

    def _broadcast(self, text: str, items: Any = None) -> None:
        markup = nb.with_nav(self._tr, items or [nb.DISKS, nb.SYSINFO])
        push.CHANNEL.mirror(text, True)   # disk, temperature and SMART alerts all count as important
        for chat_id in recipients(self):
            try:
                self._tg.send_message(chat_id, text, reply_markup=markup)
            except TelegramError as exc:
                self._logger.warning("Health alert failed for %s: %s", chat_id, exc)

    def _check_once(self) -> None:
        snap = collect_system_snapshot(
            disk_paths=self._disk_paths,
            smart_devices=self._smart_devices,
            preferred_save_path=self._preferred_save_path,
            skip_standby=True,
        )

        # 1. Disk usage check
        for d in snap.get("disks") or []:
            if not d.get("exists"):
                continue
            used_pct = float(d.get("used_pct", 0.0))
            if used_pct >= self._disk_warn_pct:
                key = f"disk:{d.get('path')}"
                if self._can_send(key):
                    self._send_alert(
                        "alert_disk_full",
                        [nb.CLEANUP, nb.DISK_GUARD, nb.DISKS],
                        label=escape_html(str(d.get("label") or d["path"])),
                        path=escape_html(truncate(str(d["path"]), 36)),
                        pct=used_pct,
                        free=d.get("free", 0),
                        total=d.get("total", 0),
                    )

        # 2. S.M.A.R.T. temperature and health check (without waking a sleeping disk)
        for s in snap.get("smart") or []:
            if not s.get("smart_supported"):
                continue
            dev = str(s.get("device") or "")
            model = escape_html(str(s.get("model") or "Disk"))

            temp_c = s.get("temp_c")
            if isinstance(temp_c, int) and temp_c >= self._temp_warn_c:
                if self._can_send(f"temp:{dev}"):
                    self._send_alert("alert_high_temp", None, device=escape_html(dev), model=model,
                                     temp=temp_c, limit=self._temp_warn_c)

            reasons: list[str] = []
            if s.get("passed") is False:
                reasons.append("SMART FAIL")
            for label, field in (
                ("Reallocated", "reallocated"),
                ("Pending", "pending"),
                ("Uncorrectable", "uncorrectable"),
            ):
                val = s.get(field)
                if isinstance(val, int) and val > 0:
                    reasons.append(f"{label}={val}")

            if reasons and self._can_send(f"smart:{dev}:{'+'.join(reasons)}"):
                self._send_alert("alert_smart_fail", None, device=escape_html(dev), model=model,
                                 reason=escape_html(", ".join(reasons)))

    def _run(self) -> None:
        self._logger.info(
            "Health watcher thread ready (enabled: %s, interval: %ss, disk>=%s%%, temp>=%sC).",
            self._enabled,
            self._interval,
            self._disk_warn_pct,
            self._temp_warn_c,
        )
        # Short wait so the first start does not load the system
        self._stop_event.wait(15)
        while not self._stop_event.is_set():
            try:
                if self.enabled:
                    self._check_once()
            except Exception as exc:
                self._logger.exception("Health watcher tick failed: %s", exc)
            self._stop_event.wait(self._interval)
        self._logger.info("Health watcher stopped.")
