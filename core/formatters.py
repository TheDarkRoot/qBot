from __future__ import annotations

import urllib.parse
from typing import Any

from telegram.client import escape_html

# The formatters are bound to the translator at module level (main.py / BotRouter). The translator
# picks the language per thread (Translator.using), so every message uses the recipient's numbers and units.
_CTX: dict = {"tr": None}


def set_translator(translator: Any) -> None:
    _CTX["tr"] = translator


def _loc(key: str, default: str, **kwargs: Any) -> str:
    tr = _CTX["tr"]
    if tr is None:
        return default.format(**kwargs) if kwargs else default
    val = tr.t(key, **kwargs)
    if val == key:
        return default.format(**kwargs) if kwargs else default
    return str(val)


def tr_text(key: str, default: str, **kwargs: Any) -> str:
    """Module-level access to the translator (`default` when there is none)."""
    return _loc(key, default, **kwargs)


def fmt_num(value: float, digits: int = 1) -> str:
    """Write the decimal separator for the language: 1.5 -> '1,5' (tr, de, fr, ...)."""
    text = f"{float(value):.{max(0, int(digits))}f}"
    sep = _loc("num_decimal", ".")
    return text.replace(".", sep) if sep != "." else text


def fmt_pct_sign(value: float, digits: int = 1) -> str:
    """Percentage with its sign, per language: 42.5 -> '42.5%' (en), '%42,5' (tr), '42,5 %' (fr)."""
    return _loc("pct_fmt", "{n}%", n=fmt_num(value, digits))


def format_size(num_bytes: int | float) -> str:
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{fmt_num(value, 2)} {unit}"
        value /= 1024.0
    return f"{fmt_num(value, 2)} TB"


def format_speed(bytes_per_sec: int | float) -> str:
    return f"{format_size(bytes_per_sec)}{_loc('speed_suffix', '/s')}"


def format_limit(bytes_per_sec: int | float, unlimited_label: str = "∞") -> str:
    val = int(bytes_per_sec or 0)
    if val <= 0:
        return unlimited_label
    return format_speed(val)


def _dur(unit: str, n: object) -> str:
    return _loc(f"dur_{unit}", "{n}" + unit, n=n)


def format_duration(seconds: Any, max_parts: int = 2, empty: str = "—", pad: bool = False) -> str:
    """Write a duration for the language: 93784 -> '1d 2h' (en) / '1 g 2 sa' (tr). Starts at the largest unit."""
    try:
        sec = int(round(float(seconds or 0)))
    except (TypeError, ValueError):
        return empty
    if sec <= 0:
        return empty if empty else _dur("s", 0)
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    units = [("d", days), ("h", hours), ("m", mins), ("s", secs)]
    first = next(i for i, (_, v) in enumerate(units) if v)
    parts: list = []
    for unit, val in units[first:first + max(1, int(max_parts))]:
        parts.append(_loc(f"dur_{unit}", "{n}" + unit, n=f"{val:02d}" if (pad and parts) else val))
    return " ".join(parts)


def fmt_hours(hours: int) -> str:
    """Number of hours (with thousands separator): 5123 -> '5,123h' (en) / '5.123 sa' (tr)."""
    grouped = f"{int(hours):,}"
    if _loc("num_decimal", ".") == ",":
        grouped = grouped.replace(",", ".")
    return _dur("h", grouped)


def format_hours_total(seconds: Any) -> str:
    """Seeding/download time: above one day, total hours plus days in brackets ('50h 5m (2d 2h)')."""
    try:
        sec = int(seconds or 0)
    except (TypeError, ValueError):
        return "—"
    if sec <= 0:
        return "—"
    total_hours, rem = divmod(sec, 3600)
    if total_hours >= 24:
        return f"{_dur('h', total_hours)} {_dur('m', rem // 60)} ({format_duration(sec, 2)})"
    return format_duration(sec, 2)


def format_eta(seconds: int) -> str:
    if seconds < 0 or seconds >= 8_640_000:
        return "∞"
    if seconds == 0:
        return _dur("s", 0)
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(_dur("d", days))
    if hours:
        parts.append(_dur("h", hours))
    if minutes and not days:
        parts.append(_dur("m", minutes))
    if not parts:
        parts.append(_dur("s", secs))
    return " ".join(parts)


def truncate(text: str, max_len: int = 52) -> str:
    cleaned = text.strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"


# qBittorrent state code -> (icon, translation key, English fallback)
_STATES = {
    "downloading": ("⬇️", "state_downloading", "Downloading"),
    "forcedDL": ("⏬", "state_forcedDL", "Forced download"),
    "metaDL": ("🔎", "state_metaDL", "Fetching metadata"),
    "forcedMetaDL": ("🔎", "state_metaDL", "Fetching metadata"),
    "stalledDL": ("⏳", "state_stalledDL", "Stalled (no sources)"),
    "queuedDL": ("🕒", "state_queuedDL", "Queued"),
    "checkingDL": ("🔍", "state_checking", "Checking"),
    "allocating": ("💾", "state_allocating", "Allocating space"),
    "uploading": ("⬆️", "state_uploading", "Seeding"),
    "forcedUP": ("⏫", "state_forcedUP", "Forced seeding"),
    "stalledUP": ("🌱", "state_stalledUP", "Seeding (idle)"),
    "queuedUP": ("🕒", "state_queuedUP", "Queued for seeding"),
    "checkingUP": ("🔍", "state_checking", "Checking"),
    "pausedDL": ("⏸", "state_paused", "Paused"),
    "stoppedDL": ("⏸", "state_paused", "Paused"),
    "pausedUP": ("✅", "state_completed", "Completed"),
    "stoppedUP": ("✅", "state_completed", "Completed"),
    "error": ("❌", "state_error", "Error"),
    "missingFiles": ("⚠️", "state_missingFiles", "Missing files"),
    "moving": ("📦", "state_moving", "Moving"),
    "checkingResumeData": ("🔍", "state_checking", "Checking"),
}


def format_state(state: str) -> str:
    entry = _STATES.get(str(state or ""))
    if entry is None:
        return f"ℹ️ {_loc('state_unknown', 'Unknown')} ({escape_html(str(state or '?'))})"
    icon, key, default = entry
    return f"{icon} {_loc(key, default)}"


def is_paused_state(state: str) -> bool:
    return state in ("pausedDL", "pausedUP", "stoppedDL", "stoppedUP")


def safe_category(category: str | None) -> str:
    return escape_html(category) if category else "—"


_TRACKER_STATUS = {
    0: ("⚪", "trk_disabled", "Disabled"),
    1: ("⏳", "trk_not_contacted", "Not contacted yet"),
    2: ("🟢", "trk_working", "Working"),
    3: ("🔄", "trk_updating", "Updating"),
    4: ("🔴", "trk_error", "Error"),
}


def format_tracker_status(status: int) -> str:
    try:
        entry = _TRACKER_STATUS.get(int(status))
    except (TypeError, ValueError):
        entry = None
    if entry is None:
        return f"ℹ️ {_loc('state_unknown', 'Unknown')}"
    icon, key, default = entry
    return f"{icon} {_loc(key, default)}"


def safe_tracker_host(url: str) -> str:
    """Return tracker host only so private passkeys in announce URLs never leak."""
    raw = str(url or "").strip()
    if raw.startswith("**"):
        return escape_html(raw.strip("* []"))
    parsed = urllib.parse.urlparse(raw)
    host = parsed.netloc or raw.split("?")[0]
    return escape_html(truncate(host, 36))
