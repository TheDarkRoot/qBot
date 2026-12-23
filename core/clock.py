"""The time zone used for every schedule and every time the bot shows.

Routers often run their system clock on UTC (Entware has no time zone unless one is installed), which
would move quiet hours, digests, backups and schedules by hours. qBot can therefore set its own time
zone: an IANA name ("Europe/Istanbul") or a fixed UTC offset ("+03:00"). It is applied process-wide
through the POSIX TZ variable and time.tzset(), so time.localtime(), datetime.now() and
datetime.fromtimestamp() all follow it. Common zones carry their POSIX rule here, so no tzdata files
are needed for them; other names are read from the system's zoneinfo files when present.

Windows has no tzset(): qBot uses the Windows time zone there.
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

_ORIGINAL_TZ = os.environ.get("TZ")
_lock = threading.Lock()
_active = {"setting": ""}   # the setting in effect ("" = system time zone)

# POSIX TZ rules (from the tzdata footers) for the zones offered as buttons.
KNOWN_ZONES: dict[str, str] = {
    "UTC": "UTC0",
    "Europe/Istanbul": "<+03>-3",
    "Europe/London": "GMT0BST,M3.5.0/1,M10.5.0",
    "Europe/Lisbon": "WET0WEST,M3.5.0/1,M10.5.0",
    "Europe/Berlin": "CET-1CEST,M3.5.0,M10.5.0/3",
    "Europe/Paris": "CET-1CEST,M3.5.0,M10.5.0/3",
    "Europe/Rome": "CET-1CEST,M3.5.0,M10.5.0/3",
    "Europe/Madrid": "CET-1CEST,M3.5.0,M10.5.0/3",
    "Europe/Warsaw": "CET-1CEST,M3.5.0,M10.5.0/3",
    "Europe/Amsterdam": "CET-1CEST,M3.5.0,M10.5.0/3",
    "Europe/Kyiv": "EET-2EEST,M3.5.0/3,M10.5.0/4",
    "Europe/Athens": "EET-2EEST,M3.5.0/3,M10.5.0/4",
    "Europe/Moscow": "MSK-3",
    "Asia/Tehran": "<+0330>-3:30",
    "Asia/Riyadh": "<+03>-3",
    "Asia/Dubai": "<+04>-4",
    "Asia/Baku": "<+04>-4",
    "Asia/Tashkent": "<+05>-5",
    "Asia/Almaty": "<+05>-5",
    "Asia/Kolkata": "IST-5:30",
    "Asia/Jakarta": "WIB-7",
    "Asia/Ho_Chi_Minh": "<+07>-7",
    "Asia/Bangkok": "<+07>-7",
    "Asia/Shanghai": "CST-8",
    "Asia/Tokyo": "JST-9",
    "Asia/Seoul": "KST-9",
    "Australia/Sydney": "AEST-10AEDT,M10.1.0,M4.1.0/3",
    "America/New_York": "EST5EDT,M3.2.0,M11.1.0",
    "America/Chicago": "CST6CDT,M3.2.0,M11.1.0",
    "America/Denver": "MST7MDT,M3.2.0,M11.1.0",
    "America/Los_Angeles": "PST8PDT,M3.2.0,M11.1.0",
    "America/Mexico_City": "CST6",
    "America/Sao_Paulo": "<-03>3",
}

# The zones suggested first for each bot language.
SUGGESTED_BY_LANGUAGE: dict[str, tuple[str, ...]] = {
    "tr": ("Europe/Istanbul",),
    "en": ("Europe/London", "America/New_York"),
    "de": ("Europe/Berlin",),
    "fr": ("Europe/Paris",),
    "it": ("Europe/Rome",),
    "es": ("Europe/Madrid", "America/Mexico_City"),
    "pt": ("Europe/Lisbon", "America/Sao_Paulo"),
    "id": ("Asia/Jakarta",),
    "ru": ("Europe/Moscow",),
    "uk": ("Europe/Kyiv",),
    "fa": ("Asia/Tehran",),
    "ar": ("Asia/Riyadh",),
    "zh": ("Asia/Shanghai",),
    "ja": ("Asia/Tokyo",),
    "ko": ("Asia/Seoul",),
    "pl": ("Europe/Warsaw",),
    "vi": ("Asia/Ho_Chi_Minh",),
}

# Whole-hour offsets offered on the offset picker.
OFFSET_CHOICES = tuple(range(-12, 15))

_ZONEINFO_DIRS = ("/opt/share/zoneinfo", "/usr/share/zoneinfo", "/usr/lib/zoneinfo", "/usr/share/lib/zoneinfo",
                  "/etc/zoneinfo")
_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE)
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+){0,2}$")


def supported() -> bool:
    """Whether qBot can set its own time zone here (not on Windows)."""
    return os.name == "posix" and hasattr(time, "tzset")


def parse_offset(value: str) -> int | None:
    """"+03:00" / "-5" / "UTC+5:30" / "+0545" -> offset in minutes east of UTC, else None."""
    m = _OFFSET_RE.match(value.strip())
    if not m:
        return None
    hours, minutes = int(m.group(2)), int(m.group(3) or 0)
    if hours > 14 or minutes >= 60 or (hours == 14 and minutes):
        return None
    total = hours * 60 + minutes
    return -total if m.group(1) == "-" else total


def format_offset(minutes: int) -> str:
    sign = "-" if minutes < 0 else "+"
    minutes = abs(minutes)
    return f"{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def _posix_for_offset(minutes: int) -> str:
    label = format_offset(minutes).replace(":", "")
    hours, mins = divmod(abs(minutes), 60)
    west = "-" if minutes > 0 else ""   # POSIX counts hours WEST of UTC
    rule = f"{hours}:{mins:02d}" if mins else f"{hours}"
    return f"<{label}>{west}{rule}" if minutes else "UTC0"


def _posix_from_zoneinfo(name: str, dirs: tuple[str, ...] = _ZONEINFO_DIRS) -> str | None:
    """The POSIX rule in the footer of a TZif v2+ file (the system's tzdata), when the file exists."""
    for base in dirs:
        path = Path(base) / name
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if not data.startswith(b"TZif") or not data.endswith(b"\n"):
            return None
        footer = data[:-1].rsplit(b"\n", 1)[-1].decode("ascii", errors="ignore").strip()
        return footer or None
    return None


def normalize(value: str) -> str:
    """The canonical form of a setting: "" (system), "+03:00" or a zone name. Raises ValueError."""
    value = (value or "").strip()
    if not value or value.lower() in ("system", "-"):
        return ""
    minutes = parse_offset(value)
    if minutes is not None:
        return format_offset(minutes)
    if value.upper() in ("UTC", "GMT", "Z"):
        return "UTC"
    for known in KNOWN_ZONES:
        if known.lower() == value.lower():
            return known
    if not _NAME_RE.match(value) or ".." in value:
        raise ValueError("invalid time zone name")
    if _posix_from_zoneinfo(value) is None:
        raise ValueError("unknown time zone")
    return value


def posix_rule(value: str) -> str | None:
    """The TZ string for a normalized setting, or None for the system time zone."""
    if not value:
        return None
    minutes = parse_offset(value)
    if minutes is not None:
        return _posix_for_offset(minutes)
    return KNOWN_ZONES.get(value) or _posix_from_zoneinfo(value)


def apply(value: str) -> bool:
    """Use this time zone from now on (process-wide). Returns False where it cannot be applied."""
    if not supported():
        return False
    try:
        normalized = normalize(value)
    except ValueError:
        return False
    rule = posix_rule(normalized)
    with _lock:
        if rule is None:
            if _ORIGINAL_TZ is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = _ORIGINAL_TZ
        else:
            os.environ["TZ"] = rule
        time.tzset()
        _active["setting"] = normalized
    return True


def current() -> str:
    """The setting in effect ("" = the system time zone)."""
    return _active["setting"]


def utc_offset_minutes(at: float | None = None) -> int:
    lt = time.localtime(at)
    return int(lt.tm_gmtoff // 60) if lt.tm_gmtoff is not None else 0


def now_label() -> str:
    """"14:05 (UTC+03:00)" — the time the bot uses right now."""
    return f"{time.strftime('%H:%M')} (UTC{format_offset(utc_offset_minutes())})"


def system_clock_is_utc() -> bool:
    """True when no zone is set here and the system itself runs on UTC (schedules would be off)."""
    if _active["setting"]:
        return False
    return utc_offset_minutes() == 0


def suggestions(language: str) -> tuple[str, ...]:
    return SUGGESTED_BY_LANGUAGE.get((language or "").split("-")[0].lower(), ())


# ---- Is the router's clock set? (v2.32.0) ----------------------------------------------------------
# Routers without a battery-backed clock start with an old time after a power cut and get the right one
# from a time server a little later. Until then, schedules, daily tasks and the traffic meter wait.

# The earliest believable time: this version was released after it (2026-12-01 00:00 UTC).
EARLIEST_PLAUSIBLE_TS = 1796083200.0
# After this long since the system started the clock is used as it is (no time server is reachable).
CLOCK_WAIT_SEC = 900.0

_real_time = time.time            # bound once: tests that patch time.time do not change what this sees
_process_start = time.monotonic()
_trust = {"ok": False}


def system_uptime(path: str = "/proc/uptime") -> float | None:
    """Seconds since the system started (Linux), else None."""
    try:
        with open(path, encoding="ascii") as fh:
            return float(fh.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def plausible(now: float | None = None) -> bool:
    """Does the clock show a time after this version was released?"""
    return (_real_time() if now is None else float(now)) >= EARLIEST_PLAUSIBLE_TS


def time_trusted(now: float | None = None, uptime: float | None = None) -> bool:
    """May time-based work run? Yes once the clock is plausible, or CLOCK_WAIT_SEC after the system
    started anyway. Once yes, it stays yes for the rest of the run."""
    if _trust["ok"]:
        return True
    if plausible(now):
        _trust["ok"] = True
        return True
    up = system_uptime() if uptime is None else uptime
    if up is None:
        up = time.monotonic() - _process_start
    if up >= CLOCK_WAIT_SEC:
        _trust["ok"] = True
    return _trust["ok"]


def reset_trust() -> None:
    """For tests."""
    _trust["ok"] = False
