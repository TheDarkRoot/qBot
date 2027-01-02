"""What the engine's goals and rules may say. Nothing gets into config.json without passing through here."""

from __future__ import annotations

import re
import secrets
import zlib
from collections.abc import Callable
from typing import Any

LEVELS = ("tell", "ask", "do")          # only say so / ask me / do it yourself
TORRENT_WHEN = ("done", "added", "error", "stalled")
WHEN: dict[str, tuple[str, ...]] = {
    "done": (), "added": (), "error": (), "stalled": ("hours",), "free": ("gb",), "time": ("at", "days"), "traffic": ("pct",),
    "net": (), "qbt": ("min",), "pc_on": ("pc",), "pc_off": ("pc",),
}
IFS = ("cat", "name", "bigger", "smaller", "ratio", "hours", "days", "free_less", "free_more", "pc_on", "pc_off")
TORRENT_IFS = ("cat", "name", "bigger", "smaller", "ratio")
TORRENT_THEN = ("pause", "resume", "recheck", "reannounce", "cat", "move", "unpack", "delete")
THEN = (*TORRENT_THEN, "tell", "pause_all", "resume_all", "slow_on", "slow_off", "trash", "restart_qbt", "pc_wake", "pc_sl", "pc_off", "media")
DANGER = frozenset({"delete", "trash", "pc_sl", "pc_off", "opkg"})          # asked about until it has been approved a few times
HARMLESS = frozenset({"tell", "reannounce", "recheck", "media"})            # nothing to ask about
MAX_RULES, MAX_SHOWS, MAX_THEN, MAX_IFS = 30, 30, 4, 6
QUALITY = ("", "720p", "1080p", "2160p")
_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

GOALS: dict[str, dict[str, Any]] = {
    "series": {"on": False, "level": "ask", "every": 6, "shows": []},
    "disk": {"on": False, "level": "ask", "gb": 20, "trash": 7, "days": 3, "ratio": 1.0, "keep": []},
    "repair": {"on": False, "level": "ask", "hours": 24, "drop": 7},
    "night": {"on": False, "level": "ask", "at": "04:00", "opkg": True, "trash": 30},
}
DEFAULTS: dict[str, Any] = {"max_day": 40, "goals": {}, "rules": []}


class FlowError(ValueError):
    """A field that does not fit; the message is its name."""


def _number(value: Any, low: float, high: float, name: str, whole: bool = True) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high or (whole and int(value) != value):
        raise FlowError(name)
    return int(value) if whole else round(float(value), 2)


def _text(value: Any, longest: int, name: str, shortest: int = 1) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not shortest <= len(text) <= longest or not text.isprintable():
        raise FlowError(name)
    return text


def _choice(value: Any, allowed: Any, name: str) -> Any:
    if value not in allowed:
        raise FlowError(name)
    return value


def _clock(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _HHMM.fullmatch(value):
        raise FlowError(name)
    return value


def _days(value: Any, name: str) -> list[int]:
    if not isinstance(value, list) or any(type(d) is not int or not 0 <= d <= 6 for d in value):
        raise FlowError(name)
    return sorted(set(value))


def _path(value: Any, name: str) -> str:
    text = str(value or "").strip().rstrip("/")
    if not text.startswith("/") or len(text) > 400 or ".." in text.split("/") or not text.isprintable():
        raise FlowError(name)
    return text


def clean_show(raw: Any) -> dict[str, Any]:
    """One series that is followed. `last` is the newest episode that is already there, [0, 0] when unknown."""
    if not isinstance(raw, dict):
        raise FlowError("show")
    last = raw.get("last") or [0, 0]
    if not isinstance(last, list) or len(last) != 2 or any(type(n) is not int or not 0 <= n <= 999 for n in last):
        raise FlowError("last")
    path = str(raw.get("path") or "").strip()
    name = _text(raw.get("name"), 80, "name", 2)
    return {"id": str(raw.get("id") or f"{zlib.crc32(name.encode()):08x}")[:16], "name": name, "on": bool(raw.get("on", True)),
            "q": _choice(raw.get("q") or "", QUALITY, "q"), "max": _number(raw.get("max") or 0, 0, 500, "max", whole=False),
            "seeds": _number(raw.get("seeds") if raw.get("seeds") is not None else 3, 0, 10_000, "seeds"),
            "cat": str(raw.get("cat") or "").strip()[:120], "path": _path(path, "path") if path else "",
            "keep": _number(raw.get("keep") or 0, 0, 3650, "keep"), "last": last}


def clean_goal(name: str, raw: Any, old: dict[str, Any] | None = None) -> dict[str, Any]:
    """A goal's settings; what is not given stays as it was."""
    if name not in GOALS or not isinstance(raw, dict):
        raise FlowError("goal")
    now = {**GOALS[name], **{k: v for k, v in (old or {}).items() if k in GOALS[name]}, **{k: v for k, v in raw.items() if k in GOALS[name]}}
    checks: dict[str, Callable[[Any], Any]] = {
        "on": bool, "level": lambda v: _choice(v, LEVELS, "level"), "every": lambda v: _choice(v, (1, 3, 6, 12, 24), "every"),
        "gb": lambda v: _number(v, 1, 20_000, "gb"), "trash": lambda v: _number(v, 0, 365, "trash"), "days": lambda v: _number(v, 0, 3650, "days"),
        "ratio": lambda v: _number(v, 0, 100, "ratio", whole=False), "hours": lambda v: _number(v, 1, 720, "hours"), "drop": lambda v: _number(v, 0, 365, "drop"),
        "at": lambda v: _clock(v, "at"), "opkg": bool, "keep": lambda v: [_text(c, 120, "keep") for c in (v if isinstance(v, list) else [])][:30],
        "shows": lambda v: [clean_show(s) for s in (v if isinstance(v, list) else [])][:MAX_SHOWS],
    }
    return {k: checks[k](v) for k, v in now.items()}


def _clean_when(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FlowError("when")
    kind = _choice(raw.get("k"), WHEN, "when")
    out: dict[str, Any] = {"k": kind}
    if kind == "stalled":
        out["hours"] = _number(raw.get("hours"), 1, 2160, "hours")
    elif kind == "free":
        out["gb"] = _number(raw.get("gb"), 1, 50_000, "gb")
    elif kind == "time":
        out["at"], out["days"] = _clock(raw.get("at"), "at"), _days(raw.get("days") or [], "days")
    elif kind == "traffic":
        out["pct"] = _number(raw.get("pct"), 1, 100, "pct")
    elif kind == "qbt":
        out["min"] = _number(raw.get("min"), 1, 720, "min")
    elif kind in ("pc_on", "pc_off"):
        out["pc"] = _number(raw.get("pc") or 0, 0, 20, "pc")
    return out


def _clean_if(raw: Any, about_torrent: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FlowError("if")
    kind = _choice(raw.get("k"), IFS if about_torrent else [k for k in IFS if k not in TORRENT_IFS], "if")
    value = raw.get("v")
    if kind == "cat":
        value = [str(c)[:120] for c in value] if isinstance(value, list) and value and len(value) <= 30 else _choice(None, (), "cat")
    elif kind == "name":
        value = _text(value, 200, "word")
    elif kind in ("bigger", "smaller", "free_less", "free_more"):
        value = _number(value, 0, 50_000, "gb", whole=False)
    elif kind == "ratio":
        value = _number(value, 0, 1000, "ratio", whole=False)
    elif kind == "hours":
        value = [_clock(v, "hours") for v in value] if isinstance(value, list) and len(value) == 2 else _choice(None, (), "hours")
    elif kind == "days":
        value = _days(value, "days") or _choice(None, (), "days")
    else:
        value = _number(value or 0, 0, 20, "pc")
    return {"k": kind, "v": value}


def _clean_then(raw: Any, about_torrent: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FlowError("then")
    kind = _choice(raw.get("k"), THEN if about_torrent else [k for k in THEN if k not in TORRENT_THEN], "then")
    out: dict[str, Any] = {"k": kind}
    if kind == "cat":
        out["v"] = _text(raw.get("v"), 120, "cat")
    elif kind == "move":
        out["v"] = _path(raw.get("v"), "path")
    elif kind == "delete":
        out["v"] = bool(raw.get("v", True))   # with the files
    elif kind == "tell":
        out["v"] = _text(raw.get("v"), 300, "text")
    elif kind == "trash":
        out["v"] = _number(raw.get("v"), 0, 365, "trash")
    elif kind.startswith("pc_"):
        out["v"] = _number(raw.get("v") or 0, 0, 20, "pc")
    return out


def clean_rule(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FlowError("rule")
    when = _clean_when(raw.get("when"))
    about = when["k"] in TORRENT_WHEN
    ifs, then = raw.get("ifs") or [], raw.get("then")
    if not isinstance(ifs, list) or len(ifs) > MAX_IFS:
        raise FlowError("if")
    if not isinstance(then, list) or not 1 <= len(then) <= MAX_THEN:
        raise FlowError("then")
    done = [_clean_then(t, about) for t in then]
    if any(t["k"] == "delete" for t in done[:-1]):   # nothing can be done with a torrent that is gone
        raise FlowError("then")
    return {"id": str(raw.get("id") or secrets.token_hex(4))[:16], "name": _text(raw.get("name"), 60, "name"), "on": bool(raw.get("on", True)),
            "level": _choice(raw.get("level") or "ask", LEVELS, "level"), "trial": bool(raw.get("trial", False)),
            "when": when, "ifs": [_clean_if(i, about) for i in ifs], "then": done}


def clean_flows(raw: Any) -> dict[str, Any]:
    """The whole section as the engine uses it. What no longer fits is left out, so one bad rule stops nothing."""
    raw = raw if isinstance(raw, dict) else {}
    goals, given = {}, raw.get("goals") if isinstance(raw.get("goals"), dict) else {}
    for name in GOALS:
        try:
            goals[name] = clean_goal(name, given.get(name) or {})
        except FlowError:
            goals[name] = dict(GOALS[name])
    rules = []
    for rule in (raw.get("rules") if isinstance(raw.get("rules"), list) else [])[:MAX_RULES]:
        try:
            rules.append(clean_rule(rule))
        except FlowError:
            continue
    most = raw.get("max_day")
    return {"max_day": most if isinstance(most, int) and not isinstance(most, bool) and 1 <= most <= 500 else DEFAULTS["max_day"], "goals": goals, "rules": rules}
