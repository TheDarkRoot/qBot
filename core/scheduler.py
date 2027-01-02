from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from api.qbittorrent import QBittorrentClient, QBittorrentError
from core import clock, notices
from core import notify_buttons as nb
from core.formatters import format_limit
from core.i18n import Translator
from core.localize import per_recipient_language, recipients
from core.pausing import HOLD
from telegram.client import TelegramClient, TelegramError


def _parse_hhmm(value: str, fallback: tuple[int, int]) -> tuple[int, int]:
    try:
        parts = str(value).strip().split(":")
        hour = int(parts[0])
        minute = int(parts[1])
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute
    except (ValueError, IndexError):
        pass
    return fallback


DAY_MODES = ("window", "day", "night")   # per weekday: follow the night window, day limits all day, night limits all day


def normalize_day_modes(value: Any) -> list[str]:
    """Seven modes, Monday first; anything unknown becomes "window"."""
    raw = list(value) if isinstance(value, (list, tuple)) else []
    return [str(raw[i]) if i < len(raw) and str(raw[i]) in DAY_MODES else "window" for i in range(7)]


class SpeedScheduler:
    """Zero-dependency day/night global speed profile scheduler."""

    def __init__(
        self,
        qbt: QBittorrentClient,
        tg: TelegramClient,
        translator: Translator,
        notify_chat_ids: Iterable[int],
        stop_event: threading.Event,
        cfg: dict[str, Any],
    ) -> None:
        self._qbt = qbt
        self._tg = tg
        self._tr = translator
        self._chat_ids = list(notify_chat_ids)
        self._stop_event = stop_event
        self._logger = logging.getLogger("qbot.scheduler")
        self._lock = threading.RLock()

        self._enabled = bool(cfg.get("enabled", False))
        self._interval = max(15, int(cfg.get("check_interval", 60)))
        self._night_start = (1, 0)
        self._night_end = (7, 0)
        self._night_dl_kb = 0
        self._night_ul_kb = 0
        self._day_dl_kb = 3072
        self._day_ul_kb = 512
        self._notify = False
        self._day_modes = ["window"] * 7
        self._set_fields({k: v for k, v in cfg.items() if k in self.FIELDS})

        self._active_profile: str | None = None
        self._pending_apply = False  # changed limits that could not be pushed to qBittorrent yet
        self._thread = threading.Thread(
            target=self._run, name="qbot-scheduler", daemon=True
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

    def current_window_profile(self, now: datetime | None = None) -> str:
        cur = now or datetime.now()
        mode = self._day_modes[cur.weekday()]
        if mode != "window":
            return mode          # e.g. the weekend on night limits all day
        cur_min = cur.hour * 60 + cur.minute
        start_min = self._night_start[0] * 60 + self._night_start[1]
        end_min = self._night_end[0] * 60 + self._night_end[1]

        if start_min == end_min:
            return "day"
        if start_min < end_min:
            is_night = start_min <= cur_min < end_min
        else:
            # Ranges that cross midnight (e.g. 23:00 -> 07:00)
            is_night = cur_min >= start_min or cur_min < end_min
        return "night" if is_night else "day"

    def get_summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "current_profile": self.current_window_profile(),
                "applied_profile": self._active_profile,
                "night_start": f"{self._night_start[0]:02d}:{self._night_start[1]:02d}",
                "night_end": f"{self._night_end[0]:02d}:{self._night_end[1]:02d}",
                "night_dl_bytes": self._night_dl_kb * 1024,
                "night_ul_bytes": self._night_ul_kb * 1024,
                "day_dl_bytes": self._day_dl_kb * 1024,
                "day_ul_bytes": self._day_ul_kb * 1024,
                "day_modes": list(self._day_modes),
            }

    FIELDS = ("night_start", "night_end", "night_dl_limit_kb", "night_ul_limit_kb", "day_dl_limit_kb",
              "day_ul_limit_kb", "notify_on_switch", "check_interval", "day_modes")

    def _set_fields(self, changes: dict[str, Any]) -> None:
        with self._lock:
            if "night_start" in changes:
                self._night_start = _parse_hhmm(str(changes["night_start"]), self._night_start)
            if "night_end" in changes:
                self._night_end = _parse_hhmm(str(changes["night_end"]), self._night_end)
            for key, attr in (("night_dl_limit_kb", "_night_dl_kb"), ("night_ul_limit_kb", "_night_ul_kb"),
                              ("day_dl_limit_kb", "_day_dl_kb"), ("day_ul_limit_kb", "_day_ul_kb")):
                if key in changes:
                    setattr(self, attr, max(0, int(changes[key] or 0)))
            if "notify_on_switch" in changes:
                self._notify = bool(changes["notify_on_switch"])
            if "check_interval" in changes:
                self._interval = max(15, int(changes["check_interval"] or 60))
            if "day_modes" in changes:
                self._day_modes = normalize_day_modes(changes["day_modes"])

    def config_values(self) -> dict[str, Any]:
        """Current settings in config.json form (HH:MM strings, KB/s limits)."""
        with self._lock:
            return {
                "enabled": self._enabled,
                "check_interval": self._interval,
                "night_start": f"{self._night_start[0]:02d}:{self._night_start[1]:02d}",
                "night_end": f"{self._night_end[0]:02d}:{self._night_end[1]:02d}",
                "night_dl_limit_kb": self._night_dl_kb,
                "night_ul_limit_kb": self._night_ul_kb,
                "day_dl_limit_kb": self._day_dl_kb,
                "day_ul_limit_kb": self._day_ul_kb,
                "notify_on_switch": self._notify,
                "day_modes": list(self._day_modes),
            }

    def update_config(self, **changes: Any) -> dict[str, Any]:
        """Apply settings changed from Telegram live (no restart needed); return the effective values.

        `enabled` goes through set_enabled; other fields are parsed (e.g. "01:30" -> (1, 30)) and,
        while the scheduler is on, the new limits are applied to qBittorrent immediately.
        """
        if "enabled" in changes:
            self.set_enabled(bool(changes["enabled"]))
        rest = {k: v for k, v in changes.items() if k in self.FIELDS}
        if rest:
            self._set_fields(rest)
            with self._lock:
                self._pending_apply = True  # cleared by a successful apply_now (now, or on the next tick)
            if self.enabled:
                self.apply_now(notify=False)
        return self.config_values()

    def set_enabled(self, state: bool) -> bool:
        with self._lock:
            self._enabled = bool(state)
            if not self._enabled:
                self._active_profile = None
                return False
        self.apply_now(notify=False)
        return True

    def apply_now(self, notify: bool = False) -> str:
        with self._lock:
            profile = self.current_window_profile()
            dl_bytes = (
                self._night_dl_kb if profile == "night" else self._day_dl_kb
            ) * 1024
            ul_bytes = (
                self._night_ul_kb if profile == "night" else self._day_ul_kb
            ) * 1024

        self._qbt.set_global_download_limit(dl_bytes)
        self._qbt.set_global_upload_limit(ul_bytes)

        with self._lock:
            self._active_profile = profile
            self._pending_apply = False

        self._logger.info(
            "Applied '%s' speed profile (DL=%s B/s, UL=%s B/s).",
            profile,
            dl_bytes,
            ul_bytes,
        )
        if notify and self._notify:
            self._send_switch_alert(profile, dl_bytes, ul_bytes)
        return profile

    @per_recipient_language
    def _send_switch_alert(self, profile: str, dl_bytes: int, ul_bytes: int) -> None:
        unlim = self._tr.t("unlimited")
        profile_lbl = self._tr.t(
            "sched_profile_night" if profile == "night" else "sched_profile_day"
        )
        text = self._tr.t(
            "sched_switched",
            profile=profile_lbl,
            dl_limit=format_limit(dl_bytes, unlim),
            ul_limit=format_limit(ul_bytes, unlim),
        )
        markup = nb.with_nav(self._tr, [nb.SCHEDULE, nb.SPEED])
        notices.LOG.add(text, False, nb.page_of(markup))
        for chat_id in recipients(self):
            try:
                self._tg.send_message(chat_id, text, reply_markup=markup)
            except TelegramError as exc:
                self._logger.warning("Scheduler alert failed for %s: %s", chat_id, exc)

    def _run(self) -> None:
        self._logger.info(
            "Speed scheduler thread ready (enabled: %s, interval: %ss).",
            self._enabled,
            self._interval,
        )
        while not self._stop_event.is_set():
            try:
                if self.enabled and clock.time_trusted() and not HOLD.on:   # no switching on a clock that is not set yet
                    target = self.current_window_profile()
                    if target != self._active_profile:
                        self.apply_now(notify=True)
                    elif self._pending_apply:  # a settings change that qBittorrent did not accept yet
                        self.apply_now(notify=False)
            except QBittorrentError as exc:
                self._logger.debug("Scheduler tick skipped (qBittorrent error): %s", exc)
            except Exception as exc:
                self._logger.exception("Unexpected scheduler error: %s", exc)

            self._stop_event.wait(self._interval)
        self._logger.info("Speed scheduler stopped.")
