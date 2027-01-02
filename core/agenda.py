"""What the bot will do by itself in the next hours, read from the settings (the "What is happening" card)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

Section = Callable[[str], dict[str, Any]]


def _clock(value: Any, fallback: str) -> tuple[int, int]:
    for text in (str(value or ""), fallback):
        hour, _, minute = text.partition(":")
        if hour.isdigit() and minute.isdigit() and int(hour) < 24 and int(minute) < 60:
            return int(hour), int(minute)
    return 0, 0


def _on_day(day: datetime, frequency: str, weekday: int = 0, day_of_month: int = 1) -> bool:
    return frequency == "daily" or (day.day == day_of_month if frequency == "monthly" else day.weekday() == weekday)


def upcoming(section: Section, now: datetime, pcs: list[tuple[str, dict[str, Any]]] | None = None,
             pc_due: Callable[[dict[str, Any], datetime], bool] | None = None, hours: int = 36) -> list[dict[str, Any]]:
    """[{"k": kind, "t": time, "n": name}], the soonest first. `pcs` are the computers' schedules with their names."""
    tasks, digest, backup, smart, speed, limits, flows = (section(s) for s in ("auto_tasks", "digest", "auto_backup", "smart", "speedtest", "scheduler", "flows"))
    out: list[dict[str, Any]] = []
    end = min(now + timedelta(hours=hours), (now + timedelta(days=1)).replace(hour=23, minute=59, second=59))   # the page says "today" or "tomorrow"
    seen: set[tuple[str, str, tuple[int, int]]] = set()

    def add(kind: str, day: datetime, at: tuple[int, int], name: str = "") -> None:
        when = day.replace(hour=at[0], minute=at[1], second=0, microsecond=0)
        if now < when <= end and (kind, name, at) not in seen:   # a daily job only once
            seen.add((kind, name, at))
            out.append({"k": kind, "t": int(when.timestamp()), "n": name})

    for ahead in range(hours // 24 + 2):
        day = now + timedelta(days=ahead)
        if tasks.get("opkg_enabled") and _on_day(day, str(tasks.get("opkg_frequency") or "weekly"), int(tasks.get("opkg_weekday") or 0)):
            add("opkg", day, _clock(tasks.get("opkg_time"), "04:00"))
        if tasks.get("smart_enabled") and day.day == int(tasks.get("smart_day_of_month") or 1):
            add("smart", day, _clock(tasks.get("smart_time"), "05:00"))
        if digest.get("enabled") and _on_day(day, str(digest.get("frequency") or "weekly"), int(digest.get("weekday") or 0)):
            add("digest", day, _clock(digest.get("time"), "21:00"))
        if backup.get("enabled") and backup.get("key") and day.weekday() == int(backup.get("weekday") or 0):
            add("backup", day, _clock(backup.get("time"), "04:30"))
        for kind, sec in (("smart", smart), ("speed", speed)):
            raw = str(sec.get("auto_hour", 4))
            if sec.get("auto_enabled") and _on_day(day, str(sec.get("auto_frequency") or "weekly")):
                add(kind, day, (int(raw) if raw.isdigit() and int(raw) < 24 else 4, 0))
        modes = limits.get("day_modes")
        if limits.get("enabled") and (not isinstance(modes, list) or len(modes) != 7 or modes[day.weekday()] == "window"):
            add("night", day, _clock(limits.get("night_start"), "01:00"))
            add("dayl", day, _clock(limits.get("night_end"), "07:00"))
        goals, rules = flows.get("goals"), flows.get("rules")
        care = goals.get("night") if isinstance(goals, dict) else None
        if isinstance(care, dict) and care.get("on"):
            add("care", day, _clock(care.get("at"), "04:00"))
        for rule in rules if isinstance(rules, list) else []:
            start = rule.get("when") if isinstance(rule, dict) and rule.get("on") else None
            if isinstance(start, dict) and start.get("k") == "time" and (not start.get("days") or day.weekday() in start["days"]):
                add("rule", day, _clock(start.get("at"), "00:00"), str(rule.get("name") or ""))
        for name, job in pcs or []:
            if job.get("enabled") and pc_due is not None and pc_due(job, day):
                add(f"pc-{job.get('action')}", day, _clock(job.get("time"), "00:00"), name)
    return sorted(out, key=lambda r: (r["t"], r["k"]))
