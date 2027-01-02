from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from monitor.disk_info import _discover_physical_block_devices, _read_text, collect_block_devices_info

_REAL_FS_TYPES = {
    "ext2",
    "ext3",
    "ext4",
    "xfs",
    "btrfs",
    "f2fs",
    "vfat",
    "msdos",
    "exfat",
    "ntfs",
    "ntfs3",
    "fuseblk",
    "ubifs",
    "jffs2",
    "yaffs2",
    "overlay",
    "zfs",
    "hfsplus",
    "apfs",
}


def _read_meminfo() -> dict[str, int]:
    """Read /proc/meminfo values in bytes on Linux/Entware/OpenWrt/RPi."""
    info: dict[str, int] = {}
    path = Path("/proc/meminfo")
    if not path.exists():
        return info
    for line in _read_text(path).splitlines():
        parts = line.split(":")
        if len(parts) != 2:
            continue
        key = parts[0].strip()
        tokens = parts[1].strip().split()
        if tokens and tokens[0].isdigit():
            info[key] = int(tokens[0]) * 1024
    return info


def _read_process_rss(keyword: str) -> int:
    """Find a running process matching keyword in /proc and return its VmRSS in bytes."""
    proc_dir = Path("/proc")
    if not proc_dir.exists():
        return 0
    needle = keyword.lower()
    my_pid = str(os.getpid())
    try:
        for entry in proc_dir.iterdir():
            name = entry.name
            if not name.isdigit() or name == my_pid:
                continue
            comm = _read_text(entry / "comm").lower()
            matched = needle in comm
            if not matched:
                # the program itself, not a shell or an editor that only names it in its arguments
                matched = needle in _read_text(entry / "cmdline").split("\x00", 1)[0].rsplit("/", 1)[-1].lower()
            if not matched:
                continue
            status_txt = _read_text(entry / "status")
            for line in status_txt.splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1]) * 1024
    except OSError:
        pass
    return 0


def _read_swaps() -> list[dict[str, Any]]:
    """Read active swap partitions and zRAM devices from /proc/swaps."""
    swaps: list[dict[str, Any]] = []
    path = Path("/proc/swaps")
    if not path.exists():
        return swaps
    lines = _read_text(path).splitlines()
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            total = int(parts[2]) * 1024
            used = int(parts[3]) * 1024
            pct = (used / total * 100.0) if total > 0 else 0.0
            swaps.append(
                {
                    "name": parts[0],
                    "type": parts[1],
                    "total": total,
                    "used": used,
                    "used_pct": pct,
                }
            )
        except ValueError:
            continue
    return swaps


def _read_thermal_zones() -> list[dict[str, Any]]:
    """Read SoC/board thermal sensors from /sys/class/thermal if available."""
    zones: list[dict[str, Any]] = []
    base = Path("/sys/class/thermal")
    if not base.exists():
        return zones
    try:
        for entry in sorted(base.iterdir()):
            if not entry.name.startswith("thermal_zone"):
                continue
            raw_temp = _read_text(entry / "temp")
            if not raw_temp or not raw_temp.lstrip("-").isdigit():
                continue
            val = int(raw_temp)
            temp_c = val / 1000.0 if abs(val) >= 1000 else float(val)
            if 0.0 < temp_c < 150.0:
                ztype = _read_text(entry / "type") or entry.name
                zones.append({"name": ztype, "temp_c": round(temp_c, 1)})
    except OSError:
        pass
    return zones


def read_load_sample() -> dict[str, float | None]:
    """Memory and swap in use (percent) and the hottest sensor: a few small reads, for the 24-hour chart."""
    mem = _read_meminfo()
    total, swap = mem.get("MemTotal", 0), mem.get("SwapTotal", 0)
    free = mem.get("MemAvailable", mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0))
    temps = [float(z["temp_c"]) for z in _read_thermal_zones()]
    return {"mem": (total - free) / total * 100 if total else None,
            "swap": (swap - mem.get("SwapFree", 0)) / swap * 100 if swap else None, "temp": max(temps) if temps else None}


_ticks: list[int] = [0, 0]   # all and idle time of the processors at the last look


def _busy() -> float:
    """How busy the processors were since the last look, from 0 to 1."""
    try:
        found = [int(v) for v in (_read_text(Path("/proc/stat")) or "").split("\n", 1)[0].split()[1:9]]
    except ValueError:
        return 0.0
    if len(found) < 5:
        return 0.0
    total, idle = sum(found), found[3] + found[4]
    passed, rested = total - _ticks[0], idle - _ticks[1]
    _ticks[:] = [total, idle]
    return round(min(1.0, max(0.0, 1 - rested / passed)), 2) if passed > 0 else 0.0


def device_figures() -> dict[str, Any]:
    """Temperature, memory, processor, load and running time, without a look at the disks."""
    mem, ul = _read_meminfo(), _read_uptime_and_load()
    total = mem.get("MemTotal", 0)
    free = mem.get("MemAvailable", 0) or mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0)
    heat = [z["temp_c"] for z in _read_thermal_zones()]
    up, load = int(ul["uptime_sec"] or 0), str(ul["load"]).split(" ")[0]
    return {"temp": round(heat[0]) if heat else None, "ram": round((total - free) / total, 2) if total else 0.0, "cpu": _busy(),
            "load": float(load) if load.replace(".", "", 1).isdigit() else 0.0, "uptime": up // 3600 * 3600 if up >= 3600 else up // 60 * 60}


def _read_uptime_and_load() -> dict[str, Any]:
    uptime_sec = 0.0
    load_str = "—"
    uptime_text = _read_text(Path("/proc/uptime"))
    if uptime_text:
        try:
            uptime_sec = float(uptime_text.split()[0])
        except (ValueError, IndexError):
            pass

    load_text = _read_text(Path("/proc/loadavg"))
    if load_text:
        tokens = load_text.split()[:3]
        if tokens:
            load_str = " / ".join(tokens)

    if uptime_sec <= 0.0 and hasattr(os, "getloadavg"):
        try:
            l1, l5, l15 = os.getloadavg()
            load_str = f"{l1:.2f} / {l5:.2f} / {l15:.2f}"
        except OSError:
            pass

    return {"uptime_sec": int(uptime_sec), "load": load_str}


def _parent_block_device(dev_path: str) -> str | None:
    if not dev_path or not dev_path.startswith("/dev/"):
        return None
    if re.search(r"(nvme\d+n\d+|mmcblk\d+)p\d+$", dev_path):
        return re.sub(r"p\d+$", "", dev_path)
    if re.match(r"^/dev/(sd[a-z]+|hd[a-z]+|vd[a-z]+)\d+$", dev_path):
        return re.sub(r"\d+$", "", dev_path)
    if re.match(r"^/dev/(sd[a-z]+|hd[a-z]+|vd[a-z]+|nvme\d+n\d+|mmcblk\d+)$", dev_path):
        return dev_path
    return None


def _get_partition_label(dev_path: str) -> str:
    """Resolve real filesystem volume label (e.g. Keeneticloud) via by-label or blkid."""
    if not dev_path or not dev_path.startswith("/dev/"):
        return ""
    by_label = Path("/dev/disk/by-label")
    if by_label.exists():
        try:
            target = os.path.realpath(dev_path)
            for item in by_label.iterdir():
                if os.path.realpath(str(item)) == target:
                    return item.name.replace("\\x20", " ")
        except OSError:
            pass

    blkid_bin = shutil.which("blkid") or next(
        (p for p in ("/opt/sbin/blkid", "/sbin/blkid", "/usr/sbin/blkid") if Path(p).exists()),
        None,
    )
    if blkid_bin:
        try:
            proc = subprocess.run(
                [blkid_bin, "-s", "LABEL", "-o", "value", dev_path],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            lbl = (proc.stdout or "").strip()
            if lbl:
                return lbl
        except (OSError, subprocess.TimeoutExpired):
            pass
    return ""


def _mount_priority(mount_path: str, preferred_path: str = "") -> int:
    if preferred_path:
        try:
            pref_real = os.path.realpath(preferred_path)
            if pref_real == mount_path or pref_real.startswith(mount_path.rstrip("/") + "/"):
                return 0
        except OSError:
            pass
    if mount_path == "/opt":
        return 1
    if mount_path == "/storage":
        return 2
    if mount_path.startswith("/tmp/mnt/"):
        return 3
    if mount_path == "/":
        return 4
    return 5


def _classify_mount(
    mount_path: str, fstype: str, device: str, preferred_path: str = ""
) -> dict[str, str]:
    vol_label = _get_partition_label(device)
    if mount_path == "/opt":
        return {"label": "Entware", "label_key": "", "vol_label": vol_label}
    if (
        mount_path == "/storage"
        or fstype in ("ubifs", "jffs2", "yaffs2")
        or "ubi" in device
        or "mtd" in device
    ):
        return {"label": "", "label_key": "sysinfo_label_internal", "vol_label": vol_label}
    if vol_label:
        return {"label": vol_label, "label_key": "", "vol_label": vol_label}
    if preferred_path:
        try:
            pref_real = os.path.realpath(preferred_path)
            if pref_real == mount_path or pref_real.startswith(mount_path.rstrip("/") + "/"):
                leaf = Path(pref_real).name
                return {"label": leaf or "Storage", "label_key": "", "vol_label": ""}
        except OSError:
            pass
    if mount_path == "/":
        return {"label": "", "label_key": "sysinfo_label_root", "vol_label": ""}
    if mount_path.startswith("/tmp/mnt/"):
        return {"label": "", "label_key": "sysinfo_label_external", "vol_label": ""}
    return {"label": Path(mount_path).name or mount_path, "label_key": "", "vol_label": ""}


def _stat_path_usage(path_str: str) -> dict[str, Any] | None:
    p = Path(path_str)
    try:
        if not p.exists():   # raises on an I/O error or a mount this user may not enter
            return None
        if hasattr(os, "statvfs"):
            st = os.statvfs(str(p))
            total = int(st.f_blocks * st.f_frsize)
            free = int(st.f_bavail * st.f_frsize)
        else:
            du = shutil.disk_usage(str(p))
            total = int(du.total)
            free = int(du.free)
        if total <= 0:
            return None
        used = max(0, total - free)
        used_pct = used / total * 100.0
        free_pct = max(0.0, 100.0 - used_pct)
        return {
            "total": total,
            "used": used,
            "free": free,
            "used_pct": used_pct,
            "free_pct": free_pct,
        }
    except OSError:
        return None


def _compact_mount_path(mount_path: str) -> str:
    # Keep long Keenetic UUID mount paths (/tmp/mnt/bfee1e76-...) short
    m = re.match(r"^(/tmp/mnt/)([0-9a-fA-F-]{16,})(.*)$", mount_path)
    if m:
        prefix, uuid_part, rest = m.groups()
        return f"{prefix}{uuid_part[:8]}…{rest}"
    return mount_path


def _fallback_storage(explicit_paths: list[str] | None, preferred_path: str) -> list[dict[str, Any]]:
    """Without /proc/mounts (e.g. Windows/macOS while testing): report the configured paths only."""
    paths = list(explicit_paths or [])
    if preferred_path and preferred_path not in paths:
        paths.append(preferred_path)
    results: list[dict[str, Any]] = []
    for raw in paths or [str(Path.cwd())]:
        usage = _stat_path_usage(raw)
        if usage:
            results.append({"label": Path(raw).name or raw, "label_key": "", "path": raw, "display_path": raw, "device": "",
                            "parent_device": None, "fstype": "", "exists": True, **usage})
        else:
            results.append({"label": raw, "label_key": "", "path": raw, "display_path": raw, "exists": False})
    return results


def _read_mount_table(mounts_file: Path) -> list[dict[str, str]]:
    table: list[dict[str, str]] = []
    for line in _read_text(mounts_file).splitlines():
        parts = line.split()
        if len(parts) >= 3:
            table.append({"device": parts[0], "mount": parts[1].replace("\\040", " "), "fstype": parts[2].lower()})
    return table


def _mount_containing(path: str, table: list[dict[str, str]]) -> dict[str, str] | None:
    """The mount entry with the longest mount point that contains `path`."""
    target = os.path.realpath(path)
    best: dict[str, str] | None = None
    best_len = -1
    for entry in table:
        m = entry["mount"].rstrip("/") or "/"
        if (target == m or m == "/" or target.startswith(m + "/")) and len(m) > best_len:
            best, best_len = entry, len(m)
    return best


def _storage_candidate(entry: dict[str, str], preferred_path: str) -> tuple[int, dict[str, Any]] | None:
    """(st_dev, item) for a mounted filesystem, or None when it cannot be read."""
    dev, mnt, fstype = entry["device"], entry["mount"], entry["fstype"]
    usage = _stat_path_usage(mnt)
    if not usage:
        return None
    try:
        st_dev = os.stat(mnt).st_dev
    except OSError:
        return None
    meta = _classify_mount(mnt, fstype, dev, preferred_path)
    return st_dev, {
        "label": meta["label"],
        "label_key": meta["label_key"],
        "path": mnt,
        "display_path": _compact_mount_path(mnt),
        "device": dev,
        "parent_device": _parent_block_device(dev),
        "fstype": fstype,
        "exists": True,
        "_prio": _mount_priority(mnt, preferred_path),
        **usage,
    }


def discover_storage_mounts(
    explicit_paths: list[str] | None = None,
    preferred_path: str = "",
) -> list[dict[str, Any]]:
    """Discover all real mounted storage filesystems (internal flash, Entware, external HDD/USB).

    Bind mounts and aliases of the same filesystem (same st_dev) are reported once, under the most
    meaningful mount point (lowest priority value, then the shortest path).
    """
    mounts_file = Path("/proc/mounts")
    if not mounts_file.exists():
        return _fallback_storage(explicit_paths, preferred_path)

    table = _read_mount_table(mounts_file)
    entries = [e for e in table if (e["fstype"] in _REAL_FS_TYPES or e["mount"] in ("/opt", "/storage")) and e["fstype"] != "squashfs"]
    for raw in explicit_paths or []:
        cleaned = str(raw or "").strip()
        if cleaned and Path(cleaned).exists():
            owner = _mount_containing(cleaned, table)
            if owner:
                entries.append(owner)

    by_st_dev: dict[int, dict[str, Any]] = {}
    for entry in entries:
        found = _storage_candidate(entry, preferred_path)
        if found is None:
            continue
        st_dev, cand = found
        existing = by_st_dev.get(st_dev)
        if existing is None or (cand["_prio"], len(cand["path"])) < (existing["_prio"], len(existing["path"])):
            by_st_dev[st_dev] = cand

    items = sorted(by_st_dev.values(), key=lambda x: (x["_prio"], x["path"]))
    for item in items:
        item.pop("_prio", None)
    return items


def collect_system_snapshot(
    disk_paths: list[str] | None = None,
    smart_devices: list[str] | None = None,
    preferred_save_path: str = "",
    skip_standby: bool = False,
) -> dict[str, Any]:
    mem = _read_meminfo()
    ul = _read_uptime_and_load()

    mem_total = mem.get("MemTotal", 0)
    mem_avail = mem.get("MemAvailable", 0)
    if mem_total > 0 and mem_avail <= 0:
        mem_avail = mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0)
    mem_used = max(0, mem_total - mem_avail) if mem_total > 0 else 0

    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free) if swap_total > 0 else 0

    try:
        bot_rss = int(os.sysconf("SC_PAGE_SIZE")) * int(
            Path("/proc/self/statm").read_text(encoding="utf-8").split()[1]
        )
    except (OSError, ValueError, IndexError, AttributeError):
        bot_rss = 0

    qbt_rss = _read_process_rss("qbittorrent")

    mounts = discover_storage_mounts(
        explicit_paths=disk_paths,
        preferred_path=preferred_save_path,
    )

    resolved_devices: list[str] = []
    req_devices = list(smart_devices) if smart_devices is not None else ["auto"]
    for item in req_devices:
        if str(item).strip().lower() == "auto":
            for dev in _discover_physical_block_devices(mounts):
                if dev not in resolved_devices:
                    resolved_devices.append(dev)
        else:
            cleaned = str(item).strip()
            if cleaned and cleaned not in resolved_devices:
                resolved_devices.append(cleaned)

    return {
        "os_name": f"{os.uname().sysname}, {os.uname().machine}"
        if hasattr(os, "uname")
        else os.name,
        "uptime_sec": ul["uptime_sec"],
        "load": ul["load"],
        "thermals": _read_thermal_zones(),
        "mem_total": mem_total,
        "mem_used": mem_used,
        "mem_avail": mem_avail,
        "swap_total": swap_total,
        "swap_used": swap_used,
        "swaps": _read_swaps(),
        "bot_rss": bot_rss,
        "qbt_rss": qbt_rss,
        "disks": mounts,
        "smart": collect_block_devices_info(resolved_devices, skip_standby=skip_standby),
    }
