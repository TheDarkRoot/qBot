"""Helpers shared by the automations (also imported by some panels)."""

from __future__ import annotations

import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from core.formatters import format_duration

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
    return format_duration(seconds, 2, empty="")


def fetch_public_trackers(url: str, max_count: int = 25) -> tuple[list[str], bool]:
    """Fetch best public trackers from URL, falling back to built-in list on network failure."""
    cleaned_url = str(url or "").strip()
    if cleaned_url.startswith(("http://", "https://")):
        ctx = ssl.create_default_context()
        req = urllib.request.Request(
            url=cleaned_url,
            headers={"User-Agent": "qBot"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
                raw = resp.read(1_048_576).decode("utf-8", errors="ignore")   # a tracker list is a few KB
            found: list[str] = []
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


def read_live_memory_stats() -> dict[str, Any]:
    """Zero-subprocess /proc reader for RAM, Swap, and qBittorrent RSS (MB & %)."""
    stats: dict[str, Any] = {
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
        vals: dict[str, int] = {}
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
