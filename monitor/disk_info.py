"""Physical disks: hardware details from /sys and S.M.A.R.T. values from smartctl (split from system_info, v2.45.0)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _format_usb_speed(raw_speed: str) -> str:
    cleaned = raw_speed.strip()
    if not cleaned:
        return ""
    mapping = {
        "1.5": "USB 1.0 (1.5 Mbps)",
        "12": "USB 1.1 (12 Mbps)",
        "480": "USB 2.0 (480 Mbps)",
        "5000": "USB 3.0 (5 Gbps)",
        "10000": "USB 3.1 (10 Gbps)",
        "20000": "USB 3.2 (20 Gbps)",
    }
    return mapping.get(cleaned, f"USB ({cleaned} Mbps)")


def _read_sysfs_block_info(device_path: str) -> dict[str, Any]:
    """Read hardware vendor, model, USB serial, removable flag, link speed, and physical size."""
    dev_name = Path(device_path).name
    block_dir = Path("/sys/block") / dev_name
    info: dict[str, Any] = {
        "device": device_path,
        "vendor": "",
        "model": "",
        "serial": "",
        "firmware": "",
        "usb_speed": "",
        "removable": False,
        "media_type": "",
        "physical_bytes": 0,
    }
    if not block_dir.exists():
        return info

    size_sectors = _read_text(block_dir / "size")
    if size_sectors.isdigit():
        info["physical_bytes"] = int(size_sectors) * 512

    removable = _read_text(block_dir / "removable") == "1"
    info["removable"] = removable

    rot = _read_text(block_dir / "queue" / "rotational")
    if removable:
        info["media_type"] = "USB_FLASH"
    elif rot == "1":
        info["media_type"] = "HDD"
    elif rot == "0":
        info["media_type"] = "SSD"

    dev_dir = block_dir / "device"
    info["vendor"] = _read_text(dev_dir / "vendor")
    info["model"] = _read_text(dev_dir / "model")
    info["firmware"] = _read_text(dev_dir / "rev")

    try:
        cur = dev_dir.resolve()
        for _ in range(8):
            if (cur / "idVendor").exists() and (cur / "idProduct").exists():
                usb_mfg = _read_text(cur / "manufacturer")
                usb_prod = _read_text(cur / "product")
                usb_ser = _read_text(cur / "serial")
                usb_spd = _read_text(cur / "speed")
                if usb_ser and not info["serial"]:
                    info["serial"] = usb_ser
                if usb_spd:
                    info["usb_speed"] = _format_usb_speed(usb_spd)
                if not info["vendor"] and usb_mfg:
                    info["vendor"] = usb_mfg
                if not info["model"] and usb_prod:
                    info["model"] = usb_prod
                break
            if cur.parent == cur:
                break
            cur = cur.parent
    except OSError:
        pass

    return info


def _run_smartctl_json(
    smartctl_bin: str,
    device: str,
    sat_mode: bool = False,
    skip_standby: bool = False,
    identify_only: bool = False,
) -> dict[str, Any]:
    cmd = [smartctl_bin]
    if sat_mode:
        cmd.extend(["-d", "sat"])
    if skip_standby:
        cmd.extend(["-n", "standby"])
    cmd.extend(["-i"] if identify_only else ["-i", "-H", "-c", "-A"])
    cmd.extend(["-j", device])
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=6,
        check=False,
    )
    data = json.loads(proc.stdout) if proc.stdout else {}
    if isinstance(data, dict):
        data["_returncode"] = proc.returncode
    return data


def _extract_attr_raw(attrs_by_id: dict[int, dict[str, Any]], attr_id: int) -> int | None:
    attr = attrs_by_id.get(attr_id)
    if not attr:
        return None
    raw = attr.get("raw") or {}
    val = raw.get("value")
    if isinstance(val, int):
        return val
    raw_str = str(raw.get("string") or "").strip()
    if raw_str:
        first = raw_str.split()[0]
        if first.lstrip("-").isdigit():
            return int(first)
    return None


def _extract_temperature(data: dict[str, Any], attrs_by_id: dict[int, dict[str, Any]]) -> int | None:
    temp_obj = data.get("temperature") or {}
    if isinstance(temp_obj, dict) and isinstance(temp_obj.get("current"), int):
        return temp_obj["current"]

    for attr_id in (194, 190):
        attr = attrs_by_id.get(attr_id)
        if not attr:
            continue
        raw = attr.get("raw") or {}
        raw_str = str(raw.get("string") or "").strip()
        if raw_str:
            first = raw_str.split()[0]
            if first.lstrip("-").isdigit():
                return int(first)
        raw_val = raw.get("value")
        if isinstance(raw_val, int):
            return raw_val & 0xFF
    return None


def _is_standby_response(data: dict[str, Any]) -> bool:
    power_mode = str(data.get("power_mode") or "").upper()
    if "STANDBY" in power_mode or "SLEEP" in power_mode:
        return True
    for msg in (data.get("smartctl") or {}).get("messages") or []:
        txt = str(msg.get("string") or "").upper()
        if "STANDBY" in txt or "SLEEP" in txt:
            return True
    return False


# What an awake disk said about itself, kept for the times it is (or claims to be) asleep. Many USB sticks
# answer "standby" to the power-mode question through `-d sat`, so standby alone proves nothing.
_SMART_VERDICTS: dict[tuple[str, str, str, int], dict[str, bool]] = {}
_NO_SMART = {"smart_supported": False, "self_test": False, "conveyance_test": False, "spindown": False}


def _smart_verdict(data: dict[str, Any]) -> dict[str, bool]:
    """Which S.M.A.R.T. actions the disk itself reports as available (v2.43.2)."""
    support = data.get("smart_support")
    available = support.get("available") if isinstance(support, dict) else None
    status = data.get("smart_status")
    has_status = isinstance(status, dict) and "passed" in status
    has_attrs = bool((data.get("ata_smart_attributes") or {}).get("table"))
    is_ata = bool(data.get("ata_version") or data.get("sata_version"))
    supported = bool(available) if available is not None else (has_status or has_attrs or is_ata)
    if not supported:
        return dict(_NO_SMART)
    caps = (data.get("ata_smart_data") or {}).get("capabilities") or {}
    nvme = str((data.get("device") or {}).get("protocol") or "").upper() == "NVME"
    return {
        "smart_supported": True,
        "self_test": bool(caps.get("self_tests_supported", True)),
        "conveyance_test": bool(caps.get("conveyance_self_test_supported", False)),
        "spindown": not nvme,
    }


def _sleeping_verdict(smartctl_bin: str, device: str) -> dict[str, bool]:
    """Verdict for a disk that reports standby and was never seen awake: identify it only, which does not
    spin the platters up. No evidence of S.M.A.R.T. means "not supported"."""
    for sat_mode in (False, True):
        data = _run_smartctl_json(smartctl_bin, device, sat_mode=sat_mode, identify_only=True)
        verdict = _smart_verdict(data)
        if verdict["smart_supported"]:
            return verdict
    return dict(_NO_SMART)


def _find_smartctl() -> str | None:
    return shutil.which("smartctl") or next(
        (p for p in ("/opt/sbin/smartctl", "/usr/sbin/smartctl", "/sbin/smartctl") if Path(p).exists()), None)


def _blank_record(device: str, sys_info: dict[str, Any]) -> dict[str, Any]:
    """What /sys says about the disk; the S.M.A.R.T. values are filled in later, if there are any."""
    from_sys = ("vendor", "model", "serial", "firmware", "usb_speed", "removable", "media_type", "physical_bytes")
    unknown = ("passed", "temp_c", "power_on_hours", "power_cycles", "reallocated", "pending", "uncorrectable", "crc_errors")
    return {"device": device, **{k: sys_info[k] for k in from_sys}, "rpm": None, "power_state": "",
            **_NO_SMART, **dict.fromkeys(unknown)}


class _SmartReading:
    """One smartctl answer with the parts qBot looks at."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.standby = _is_standby_response(data)
        table = (data.get("ata_smart_attributes") or {}).get("table") or []
        self.attrs: dict[int, dict[str, Any]] = {int(a["id"]): a for a in table if "id" in a}
        status = data.get("smart_status")
        self.has_status = isinstance(status, dict) and "passed" in status
        self.temp_c = _extract_temperature(data, self.attrs)


def _read_smart(smartctl_bin: str, device: str, skip_standby: bool) -> _SmartReading:
    """Ask the disk directly, then through the USB-SATA bridge (`-d sat`) when the first answer says nothing."""
    reading = _SmartReading(_run_smartctl_json(smartctl_bin, device, sat_mode=False, skip_standby=skip_standby))
    if not reading.standby and not reading.has_status and reading.temp_c is None:
        reading = _SmartReading(_run_smartctl_json(smartctl_bin, device, sat_mode=True, skip_standby=skip_standby))
    return reading


def _apply_smart(record: dict[str, Any], reading: _SmartReading) -> None:
    """Copy the values of an awake disk that supports S.M.A.R.T. into its record."""
    data, attrs = reading.data, reading.attrs
    record["power_state"] = "active"
    for field, key in (("model", "model_name"), ("serial", "serial_number"), ("firmware", "firmware_version")):
        if data.get(key):
            record[field] = str(data[key]).strip()
    cap = (data.get("user_capacity") or {}).get("bytes")
    if isinstance(cap, int) and cap > 0:
        record["physical_bytes"] = cap

    rpm = data.get("rotation_rate")
    if isinstance(rpm, int) and rpm > 0:
        record["rpm"] = rpm
        record["media_type"] = "HDD"
    elif rpm == 0:
        record["media_type"] = "SSD"

    if reading.has_status:
        record["passed"] = bool(data["smart_status"]["passed"])
    record["temp_c"] = reading.temp_c
    hours = (data.get("power_on_time") or {}).get("hours")
    record["power_on_hours"] = int(hours) if isinstance(hours, int) else _extract_attr_raw(attrs, 9)
    cycles = data.get("power_cycle_count")
    record["power_cycles"] = int(cycles) if isinstance(cycles, int) else _extract_attr_raw(attrs, 12)
    for field, attr_id in (("reallocated", 5), ("pending", 197), ("uncorrectable", 198), ("crc_errors", 199)):
        record[field] = _extract_attr_raw(attrs, attr_id)


def _fill_smart(record: dict[str, Any], smartctl_bin: str, skip_standby: bool) -> None:
    device = record["device"]
    vkey = (device, str(record["serial"]), str(record["model"]), int(record["physical_bytes"] or 0))
    reading = _read_smart(smartctl_bin, device, skip_standby)
    if reading.standby:
        if vkey not in _SMART_VERDICTS:
            _SMART_VERDICTS[vkey] = _sleeping_verdict(smartctl_bin, device)
        record.update(_SMART_VERDICTS[vkey])
        record["power_state"] = "standby"
        return
    _SMART_VERDICTS[vkey] = _smart_verdict(reading.data)
    record.update(_SMART_VERDICTS[vkey])
    if record["smart_supported"]:
        _apply_smart(record, reading)


def collect_block_devices_info(
    devices: list[str], skip_standby: bool = False
) -> list[dict[str, Any]]:
    """Collect /sys hardware details + full S.M.A.R.T. metrics for all physical disks."""
    smartctl_bin = _find_smartctl()
    output: list[dict[str, Any]] = []
    seen = set()
    for dev in devices:
        cleaned = str(dev or "").strip()
        if not cleaned or cleaned in seen or not Path(cleaned).exists():
            continue
        seen.add(cleaned)
        record = _blank_record(cleaned, _read_sysfs_block_info(cleaned))
        if smartctl_bin:
            try:
                _fill_smart(record, smartctl_bin, skip_standby)
            except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
                pass   # what is known so far is still shown

        # Do not mark removable USB sticks as HDDs by mistake
        if not record["smart_supported"] and (record["removable"] or record["usb_speed"]):
            if record["rpm"] is None and record["physical_bytes"] <= 128 * 1024**3:
                record["media_type"] = "USB_FLASH"
        output.append(record)
    return output


def _discover_physical_block_devices(mounts: list[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    sys_block = Path("/sys/block")
    if sys_block.exists():
        try:
            for entry in sorted(sys_block.iterdir()):
                name = entry.name
                if re.match(r"^(sd[a-z]+|hd[a-z]+|vd[a-z]+|nvme\d+n\d+|mmcblk\d+)$", name):
                    dev_path = f"/dev/{name}"
                    if dev_path not in found:
                        found.append(dev_path)
        except OSError:
            pass

    for m in mounts:
        parent = m.get("parent_device")
        if parent and parent not in found:
            found.append(parent)

    return found
