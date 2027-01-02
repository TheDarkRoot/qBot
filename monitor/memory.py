"""Who uses the memory, what kind of swap there is, and how early the system moves idle programs there.

Routers differ: some have no swap, some keep it compressed in memory (zRAM), some have it on a disk. The
advice and the bot's own caution follow what is found, never what one device happens to have.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

PROC = Path("/proc")
ROOMY_KB = 1024 * 1024
TIGHT_KB = 64 * 1024
# How early to swap. zRAM is quick, so idle programs may go there soon; a disk is slow, so only when needed.
ADVICE = {"zram": 100, "disk": 30}


def _meminfo() -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        for line in (PROC / "meminfo").read_text(encoding="ascii", errors="replace").splitlines():
            name, _, rest = line.partition(":")
            if rest.split() and rest.split()[0].isdigit():
                out[name] = int(rest.split()[0])
    except OSError:
        pass
    return out


def swaps() -> list[dict[str, Any]]:
    """[{"n", "kind": "zram" | "disk", "used", "total"}] in bytes."""
    try:
        rows = [ln.split() for ln in (PROC / "swaps").read_text(encoding="utf-8", errors="replace").splitlines()[1:]]
    except OSError:
        return []
    return [{"n": r[0].replace("\\040", " "), "kind": "zram" if os.path.basename(r[0]).startswith("zram") else "disk",
             "total": int(r[2]) * 1024, "used": int(r[3]) * 1024} for r in rows if len(r) >= 4 and r[2].isdigit() and r[3].isdigit()]


def tier() -> str:
    """"roomy", "zram", "disk" or "none" (little memory and no swap)."""
    if _meminfo().get("MemTotal", ROOMY_KB) >= ROOMY_KB:
        return "roomy"
    kinds = {s["kind"] for s in swaps()}
    return "zram" if "zram" in kinds else "disk" if kinds else "none"


def tight() -> bool:
    """Little memory left: heavy work should go one step at a time. Unknown counts as enough."""
    info = _meminfo()
    left = info.get("MemAvailable", info.get("MemFree", TIGHT_KB))
    return left < TIGHT_KB


def swappiness() -> int | None:
    try:
        return int((PROC / "sys/vm/swappiness").read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def set_swappiness(value: int) -> bool:
    try:
        (PROC / "sys/vm/swappiness").write_text(str(max(0, min(100, int(value)))), encoding="ascii")
    except OSError:
        return False
    return swappiness() == max(0, min(100, int(value)))


def programs(limit: int = 8) -> list[dict[str, Any]]:
    """The programs that use the most memory: [{"n", "ram", "swap", "count"}] in bytes; same names are added up."""
    found: dict[str, list[int]] = {}
    try:
        pids = [p for p in os.listdir(PROC) if p.isdigit()]
    except OSError:
        return []
    for pid in pids:
        name, ram, swap = "", 0, 0
        try:
            text = (PROC / pid / "status").read_text(encoding="utf-8", errors="replace")
        except OSError:   # it ended meanwhile
            continue
        for line in text.splitlines():
            key, _, val = line.partition(":")
            if key == "Name":
                name = val.strip()
            elif key in ("VmRSS", "VmSwap") and val.split() and val.split()[0].isdigit():
                if key == "VmRSS":
                    ram = int(val.split()[0]) * 1024
                else:
                    swap = int(val.split()[0]) * 1024
        if name and ram + swap:
            row = found.setdefault(name, [0, 0, 0])
            row[0], row[1], row[2] = row[0] + ram, row[1] + swap, row[2] + 1
    most = sorted(found.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))[:limit]
    return [{"n": n, "ram": v[0], "swap": v[1], "count": v[2]} for n, v in most]


def report() -> dict[str, Any]:
    info, kind, now = _meminfo(), tier(), swappiness()
    advice = ADVICE.get(kind)
    return {"tier": kind, "total": info.get("MemTotal", 0) * 1024, "left": info.get("MemAvailable", info.get("MemFree", 0)) * 1024,
            "swaps": swaps(), "programs": programs(), "swappiness": now, "advice": advice if now is not None else None}
