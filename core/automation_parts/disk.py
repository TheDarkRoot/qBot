"""Disk Guard (pause before the disk fills up) and the disk-full forecast."""

from __future__ import annotations

import os
import shutil
import time
from typing import Any

from api.qbittorrent import QBittorrentError
from core import notify_buttons as nb
from core.automation_parts.context import AutomationContext
from core.formatters import format_duration, format_size, is_paused_state
from core.localize import per_recipient_language
from telegram.client import escape_html


class DiskMixin(AutomationContext):
    """Disk Guard and the disk-full forecast."""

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

