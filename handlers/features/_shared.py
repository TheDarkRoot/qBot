"""Shared helpers for the feature panels (handlers/features)."""

from __future__ import annotations

import re
import time
from typing import Any

from core.formatters import format_duration, format_limit, tr_text
from handlers.router_parts.base import RouterContext

_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
def short_days(tr: Any) -> list[str]:
    """Monday to Sunday, short: cutting the full names made Monday and Sunday the same in some languages."""
    return str(tr.t("wd_short")).split()


_WEEKDAY_KEYS = ("wd_mon", "wd_tue", "wd_wed", "wd_thu", "wd_fri", "wd_sat", "wd_sun")
_SEARCH_PER_PAGE = 5
_PEERS_PER_PAGE = 6
_MAX_PINNED_SHORTCUTS = 6
PINNABLE_SHORTCUTS: tuple[tuple[str, str, str, str], ...] = (
    ("computer", "💻", "btn_computer", "pc:m"),
    ("terminal", "⌨️", "btn_terminal", "sh:m"),
    # Torrentler
    ("torrents", "📋", "menu_btn_list", "hb:tr"),
    ("search", "🔎", "menu_btn_search", "sr:m"),
    ("categories", "🏷", "menu_btn_categories", "ct:m"),
    ("rss", "📡", "menu_btn_rss", "rs:fd"),
    ("speed", "⚡", "btn_speed", "sp:m"),
    ("schedule", "⏰", "menu_btn_schedule", "sc:rf"),
    # Sistem
    ("system", "🖥", "btn_system", "hb:sy"),
    ("sysinfo", "📊", "menu_btn_sysinfo", "sy:sum"),
    ("traffic", "📶", "btn_traffic", "tf:m"),
    ("services", "🧩", "menu_btn_services", "sv:ls"),
    ("opkg", "📦", "menu_btn_opkg", "op:ck"),
    ("update", "⬆️", "menu_btn_update", "up:ck"),
    ("logs", "📜", "menu_btn_logs", "lg:qbot"),
    # Automations and notifications
    ("diskguard", "💽", "btn_disk_guard", "dk:m"),
    ("recover", "🩺", "btn_recover", "rc:m"),
    ("rules", "🧠", "settings_btn_rules", "rl:m"),
    ("oom", "🛡", "settings_btn_oom", "om:m"),
    ("autotasks", "🤖", "settings_btn_autotasks", "at:m"),
    ("digest", "📈", "menu_btn_digest", "dg:m"),
    ("quiet", "🌙", "settings_btn_quiet", "qh:m"),
    # Security and maintenance
    ("audit", "🧾", "btn_audit", "cf:aud"),
    ("profiles", "🖥", "menu_btn_profiles", "pf:m"),
    ("backup", "💾", "menu_btn_backup", "bk:m"),
)
PINNABLE_MAP: dict[str, tuple[str, str, str]] = {
    code: (emoji, lkey, cb) for code, emoji, lkey, cb in PINNABLE_SHORTCUTS
}


def _fmt_elapsed(seconds: int) -> str:
    return format_duration(seconds, 2, empty="")


def _fmt_limit_kb(kb: int, unlim: str) -> str:
    val = max(0, int(kb or 0))
    if val == 0:
        return unlim
    return format_limit(val * 1024, unlim)


def _parse_speed_to_kb(raw: str) -> int:
    """Accept MB/s (e.g. '3.5' or '3.5m') or KB/s (e.g. '512k'), 0 = unlimited."""
    s = raw.strip().lower().replace(",", ".")
    if s in ("0", "0k", "0m", "unlimited", "off"):
        return 0
    if s.endswith("k") or s.endswith("kb"):
        num = float(re.sub(r"[^0-9.]", "", s))
        if num < 0:
            raise ValueError(tr_text("err_not_negative", "Must be 0 or greater"))
        return int(round(num))
    if s.endswith("m") or s.endswith("mb"):
        num = float(re.sub(r"[^0-9.]", "", s))
        if num < 0:
            raise ValueError(tr_text("err_not_negative", "Must be 0 or greater"))
        return int(round(num * 1024))
    num = float(s)
    if num < 0:
        raise ValueError(tr_text("err_not_negative", "Must be 0 or greater"))
    # whole numbers from 100 up are KB/s, smaller values MB/s
    return int(round(num)) if num >= 100 else int(round(num * 1024))


def auto_hour(section: dict[str, Any]) -> int:
    """Hour of day of a scheduled test. Midnight (0) is a valid choice, only a missing value means 4."""
    raw = section.get("auto_hour", 4)
    return int(raw) if raw is not None and str(raw).isdigit() else 4


class FeatureBase(RouterContext):
    """Common state and helpers for every feature mixin."""

    def _init_feature_state(self) -> None:
        self._services_cache: dict[int, list[dict[str, str]]] = {}
        self._opkg_cache: dict[int, list[dict[str, str]]] = {}
        self._rss_feeds_cache: dict[int, list[str]] = {}
        self._rss_rules_cache: dict[int, list[str]] = {}
        self._rss_pending: dict[str, dict[str, Any]] = {}
        self._tm_cats_cache: dict[int, list[str]] = {}
        self._tm_tags_cache: dict[int, list[str]] = {}
        self._smart_devs_cache: dict[int, list[str]] = {}
        self._smart_running: dict[str, float] = {}
        self._smart_live: dict[str, dict[str, Any]] = {}   # device -> progress of its test, for the Mini App
        self._search_cache: dict[str, dict[str, Any]] = {}
        self._peers_cache: dict[int, list[dict[str, Any]]] = {}
        self._cats_cache: dict[int, list[str]] = {}
        self._pending_backups: dict[str, dict[str, Any]] = {}
        self._cg_cats_cache: dict[int, list[str]] = {}
        # File Manager (v2.35): per-chat browser state {dir, entries, page, move_src}.
        self._fm_state: dict[int, dict[str, Any]] = {}

    def _cfg_section(self, name: str) -> dict[str, Any]:
        """Defaults merged with the live values of one config section (a copy)."""
        return self._settings.section(name)

    def _save_cfg(self, updates: dict[tuple[str, str], Any]) -> None:
        """Validate, apply live, persist and mirror settings (see core.settings_store)."""
        self._settings.save(updates)

    def _set_pending(
        self,
        chat_id: int,
        user_id: int,
        field: str,
        msg_id: int,
        meta: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._pending_inputs[chat_id] = {
                "user_id": user_id,
                "field": field,
                "msg_id": msg_id,
                "meta": meta or {},
                "created_at": time.monotonic(),
            }
