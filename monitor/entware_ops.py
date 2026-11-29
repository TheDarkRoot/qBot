from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_LOGGER = logging.getLogger("qbot.entware")

_INIT_DIR = Path("/opt/etc/init.d")
_SERVICE_NAME_RE = re.compile(r"^S[0-9A-Za-z._-]{1,64}$")
_DEVICE_RE = re.compile(r"^/dev/[a-zA-Z0-9/_-]{1,64}$")

_OPKG_CANDIDATES = ("/opt/bin/opkg", "/sbin/opkg", "/bin/opkg")
_SMARTCTL_CANDIDATES = ("/opt/sbin/smartctl", "/opt/bin/smartctl", "/usr/sbin/smartctl", "/sbin/smartctl")
_HDPARM_CANDIDATES = ("/opt/sbin/hdparm", "/opt/bin/hdparm", "/sbin/hdparm", "/usr/sbin/hdparm")


def _find_binary(candidates: Tuple[str, ...], name: str) -> Optional[str]:
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return shutil.which(name)


def is_entware_available() -> bool:
    return _INIT_DIR.is_dir() or (_find_binary(_OPKG_CANDIDATES, "opkg") is not None)


# =============================================================================
# 1. ENTWARE SERVIS YONETICISI (/opt/etc/init.d/S*)
# =============================================================================

def _detect_status_subcmd(script_path: Path) -> str:
    """Detect whether an init script uses Entware rc.func ('check') or custom 'status'."""
    try:
        head = script_path.read_text(encoding="utf-8", errors="ignore")[:4096]
        if "rc.func" in head:
            return "check"
        if re.search(r"(?m)^\s*status\s*[\)|]", head):
            return "status"
    except OSError:
        pass
    return "check"


def _parse_service_running(returncode: int, output: str) -> str:
    low = output.lower()
    if any(tok in low for tok in ("alive", "is running", "running (", "running.")):
        return "running"
    if any(tok in low for tok in ("dead", "not running", "stopped", "inactive")):
        return "stopped"
    return "running" if returncode == 0 else "stopped"


def list_entware_services(init_dir: Path = _INIT_DIR) -> List[Dict[str, str]]:
    """List /opt/etc/init.d/S* services and probe their live status."""
    if not init_dir.is_dir():
        return []

    services: List[Dict[str, str]] = []
    entries = sorted(
        p for p in init_dir.iterdir()
        if p.is_file() and _SERVICE_NAME_RE.match(p.name)
    )
    for script in entries:
        status = "unknown"
        detail = ""
        subcmd = _detect_status_subcmd(script)
        try:
            proc = subprocess.run(
                [str(script), subcmd],
                capture_output=True,
                text=True,
                timeout=6,
                check=False,
            )
            out = (proc.stdout or proc.stderr or "").strip()
            detail = out.splitlines()[-1][:100] if out else ""
            status = _parse_service_running(proc.returncode, out)
        except (OSError, subprocess.TimeoutExpired) as exc:
            detail = str(exc)[:80]

        services.append(
            {
                "name": script.name,
                "path": str(script),
                "status": status,
                "detail": detail,
                "is_self": "true" if script.name == "S99qbot" else "false",
            }
        )
    return services


def control_entware_service(
    service_name: str, action: str, init_dir: Path = _INIT_DIR
) -> Tuple[bool, str]:
    """Start, stop, or restart a validated Entware init.d service."""
    if action not in ("start", "stop", "restart"):
        return False, f"Invalid action: {action}"
    if not _SERVICE_NAME_RE.match(service_name or ""):
        return False, f"Invalid service name: {service_name}"

    script = init_dir / service_name
    if not script.is_file():
        return False, f"Service not found: {service_name}"

    # Botun kendi servisi yeniden baslatiliyorsa Telegram cevabinin gitmesi icin arka planda gecikmeli calistir
    if service_name == "S99qbot" and action in ("restart", "stop"):
        try:
            subprocess.Popen(
                ["sh", "-c", f"sleep 2; {script} {action}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True, f"Scheduled self {action} (2s)..."
        except OSError as exc:
            return False, str(exc)[:180]

    try:
        proc = subprocess.run(
            [str(script), action],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        output = (proc.stdout or proc.stderr or "").strip()
        summary = " | ".join(line.strip() for line in output.splitlines()[-3:] if line.strip())
        if proc.returncode == 0:
            return True, summary or "OK"
        return False, summary or f"exit code {proc.returncode}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)[:180]


# =============================================================================
# 2. ENTWARE OPKG PAKET GUNCELLEME DENETIMI VE RAPORLU YUKSELTME
# =============================================================================

def _parse_opkg_installed(opkg_bin: str) -> Dict[str, str]:
    installed: Dict[str, str] = {}
    try:
        proc = subprocess.run(
            [opkg_bin, "list-installed"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        for line in proc.stdout.splitlines():
            parts = [p.strip() for p in line.split(" - ", 1)]
            if len(parts) == 2 and parts[0]:
                installed[parts[0]] = parts[1]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return installed


def check_opkg_updates() -> Dict[str, Any]:
    """Run 'opkg update' and 'opkg list-upgradable', returning available package updates."""
    opkg_bin = _find_binary(_OPKG_CANDIDATES, "opkg")
    if not opkg_bin:
        return {"supported": False, "ok": False, "error": "opkg binary not found", "packages": []}

    try:
        upd = subprocess.run(
            [opkg_bin, "update"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if upd.returncode != 0:
            err_msg = (upd.stderr or upd.stdout or f"opkg update exit {upd.returncode}").strip()
            return {"supported": True, "ok": False, "error": err_msg[-240:], "packages": []}

        lst = subprocess.run(
            [opkg_bin, "list-upgradable"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"supported": True, "ok": False, "error": str(exc)[:200], "packages": []}

    packages: List[Dict[str, str]] = []
    for line in lst.stdout.splitlines():
        cleaned = line.strip()
        if not cleaned or " - " not in cleaned:
            continue
        parts = [p.strip() for p in cleaned.split(" - ")]
        if len(parts) >= 3:
            packages.append(
                {
                    "name": parts[0],
                    "old": parts[1],
                    "new": " - ".join(parts[2:]),
                }
            )

    return {
        "supported": True,
        "ok": True,
        "error": "",
        "packages": packages,
        "checked_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
    }


def run_opkg_upgrade(expected_packages: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """Run 'opkg upgrade' and report upgraded packages with old -> new versions."""
    opkg_bin = _find_binary(_OPKG_CANDIDATES, "opkg")
    if not opkg_bin:
        return {"ok": False, "error": "opkg binary not found", "upgraded": [], "remaining": [], "duration_sec": 0}

    before_list = list(expected_packages or [])
    if not before_list:
        chk = check_opkg_updates()
        if not chk.get("ok"):
            return {"ok": False, "error": chk.get("error", "check failed"), "upgraded": [], "remaining": [], "duration_sec": 0}
        before_list = chk.get("packages", [])

    started = time.monotonic()
    try:
        proc = subprocess.run(
            [opkg_bin, "upgrade"],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "ok": False,
            "error": str(exc)[:220],
            "upgraded": [],
            "remaining": before_list,
            "duration_sec": int(round(time.monotonic() - started)),
        }

    duration_sec = int(round(time.monotonic() - started))
    installed_after = _parse_opkg_installed(opkg_bin)

    upgraded: List[Dict[str, str]] = []
    remaining: List[Dict[str, str]] = []
    for pkg in before_list:
        name = pkg["name"]
        old_ver = pkg["old"]
        target_ver = pkg["new"]
        actual_ver = installed_after.get(name, "")
        if actual_ver and actual_ver != old_ver:
            upgraded.append({"name": name, "old": old_ver, "new": actual_ver})
        else:
            remaining.append({"name": name, "old": old_ver, "new": target_ver})

    err_tail = ""
    if proc.returncode != 0:
        raw_err = (proc.stderr or proc.stdout or "").strip()
        err_tail = "\n".join(raw_err.splitlines()[-4:])[:240]

    return {
        "ok": proc.returncode == 0 or bool(upgraded),
        "returncode": proc.returncode,
        "error": err_tail,
        "upgraded": upgraded,
        "remaining": remaining,
        "duration_sec": duration_sec,
    }


# =============================================================================
# 3. S.M.A.R.T. KISA TESTI (DETAYLI RAPOR) VE DISK UYUTMA
# =============================================================================

def _run_smartctl(
    device: str, args: List[str], force_sat: bool = False, timeout: int = 20
) -> Tuple[Optional[subprocess.CompletedProcess[str]], bool, str]:
    smartctl = _find_binary(_SMARTCTL_CANDIDATES, "smartctl")
    if not smartctl:
        return None, False, "smartctl is not installed"
    if not _DEVICE_RE.match(device or ""):
        return None, False, f"Invalid device path: {device}"

    cmd_modes = [True] if force_sat else [False, True]
    last_proc: Optional[subprocess.CompletedProcess[str]] = None
    for use_sat in cmd_modes:
        cmd = [smartctl] + (["-d", "sat"] if use_sat else []) + args + [device]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
            last_proc = proc
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if not use_sat and any(
                hint in combined.lower()
                for hint in ("unknown usb bridge", "please specify device type", "unable to detect device type")
            ):
                continue
            return proc, use_sat, ""
        except (OSError, subprocess.TimeoutExpired) as exc:
            return None, use_sat, str(exc)[:180]
    return last_proc, True, ""


def start_smart_short_test(device: str) -> Dict[str, Any]:
    """Start a S.M.A.R.T. short self-test and return start time & estimated wait duration."""
    started_ts = time.time()
    proc, used_sat, err = _run_smartctl(device, ["-t", "short"], timeout=20)
    if err or proc is None:
        return {"ok": False, "device": device, "error": err or "smartctl failed"}

    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    low = combined.lower()

    if "can't start self-test without aborting" in low or "already in progress" in low:
        return {
            "ok": True,
            "already_running": True,
            "device": device,
            "used_sat": used_sat,
            "started_ts": started_ts,
            "started_str": datetime.fromtimestamp(started_ts).strftime("%d.%m.%Y %H:%M:%S"),
            "est_minutes": 2,
            "est_finish_str": datetime.fromtimestamp(started_ts + 120).strftime("%H:%M:%S"),
        }

    if "testing has begun" not in low and proc.returncode not in (0, 4, 64):
        short_err = " | ".join(line.strip() for line in combined.splitlines()[-4:] if line.strip())
        return {"ok": False, "device": device, "error": short_err[:220] or f"exit {proc.returncode}"}

    est_min = 2
    m_wait = re.search(r"please wait\s+(\d+)\s+minute", low)
    if m_wait:
        est_min = max(1, min(30, int(m_wait.group(1))))

    return {
        "ok": True,
        "already_running": False,
        "device": device,
        "used_sat": used_sat,
        "started_ts": started_ts,
        "started_str": datetime.fromtimestamp(started_ts).strftime("%d.%m.%Y %H:%M:%S"),
        "est_minutes": est_min,
        "est_finish_str": datetime.fromtimestamp(started_ts + est_min * 60).strftime("%H:%M:%S"),
    }


def _extract_attr_raw(text: str, attr_ids: Tuple[int, ...]) -> Optional[int]:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 10 and parts[0].isdigit() and int(parts[0]) in attr_ids:
            raw_token = parts[9].split("/")[0]
            m = re.match(r"(\d+)", raw_token)
            if m:
                return int(m.group(1))
    return None


def get_smart_test_snapshot(device: str, use_sat: bool = False) -> Dict[str, Any]:
    """Read S.M.A.R.T. info, health, attributes, and latest self-test log entry."""
    proc, sat_flag, err = _run_smartctl(device, ["-i", "-H", "-A", "-l", "selftest"], force_sat=use_sat, timeout=20)
    if err or proc is None:
        return {"ok": False, "device": device, "error": err or "smartctl failed"}

    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    low = out.lower()

    model = ""
    serial = ""
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        kl = k.strip().lower()
        if kl in ("device model", "model number", "product") and not model:
            model = v.strip()
        elif kl in ("serial number",) and not serial:
            serial = v.strip()

    health = "UNKNOWN"
    if "passed" in low or "smart health status: ok" in low:
        health = "PASSED"
    elif "failed" in low:
        health = "FAILED"

    in_progress = "self-test routine in progress" in low or "in progress" in low.split("self-test execution status")[-1][:160]
    rem_pct: Optional[int] = None
    m_rem = re.search(r"(\d+)%\s+of test remaining", low)
    if m_rem:
        rem_pct = int(m_rem.group(1))
        in_progress = True

    latest_type = "Short offline"
    latest_status = "—"
    latest_hours = "—"
    latest_lba = "—"

    # Ornek: # 1  Short offline       Completed without error       00%      5123         -
    m_log = re.search(
        r"(?m)^#\s*1\s+(.+?)\s{2,}(.+?)\s{2,}(\d+%)\s+(\d+)\s+(\S+)",
        out,
    )
    if m_log:
        latest_type = m_log.group(1).strip()
        latest_status = m_log.group(2).strip()
        latest_hours = m_log.group(4).strip()
        latest_lba = m_log.group(5).strip()
    else:
        m_cap = re.search(r"(?i)Self-test execution status:\s*\(\s*\d+\)\s*(.+)", out)
        if m_cap:
            latest_status = m_cap.group(1).strip()

    temp_c = _extract_attr_raw(out, (194, 190))
    if temp_c is None:
        m_t = re.search(r"(?i)Current Drive Temperature:\s*(\d+)\s*C", out)
        if m_t:
            temp_c = int(m_t.group(1))

    return {
        "ok": True,
        "device": device,
        "used_sat": sat_flag,
        "model": model or "Disk",
        "serial": serial or "—",
        "health": health,
        "in_progress": in_progress,
        "remaining_pct": rem_pct,
        "test_type": latest_type,
        "test_status": latest_status,
        "test_lifetime_hours": latest_hours,
        "test_lba": latest_lba,
        "temp_c": temp_c,
        "power_on_hours": _extract_attr_raw(out, (9,)),
        "reallocated": _extract_attr_raw(out, (5,)),
        "pending": _extract_attr_raw(out, (197,)),
        "uncorrectable": _extract_attr_raw(out, (198,)),
        "crc_errors": _extract_attr_raw(out, (199,)),
    }


def standby_disk(device: str) -> Tuple[bool, str, str]:
    """Put a physical disk into standby (spindown) using hdparm or smartctl."""
    if not _DEVICE_RE.match(device or ""):
        return False, f"Invalid device path: {device}", ""

    hdparm = _find_binary(_HDPARM_CANDIDATES, "hdparm")
    if hdparm:
        try:
            proc = subprocess.run(
                [hdparm, "-y", device],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0:
                return True, "Disk spun down to standby.", "hdparm"
        except (OSError, subprocess.TimeoutExpired):
            pass

    proc, _sat, err = _run_smartctl(device, ["-s", "standby,now"], timeout=15)
    if err or proc is None:
        return False, err or "Neither hdparm nor smartctl succeeded", ""
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if proc.returncode == 0 or "standby" in out.lower():
        return True, "Disk spun down to standby.", "smartctl"
    short_err = " | ".join(l.strip() for l in out.splitlines()[-3:] if l.strip())
    return False, short_err[:180] or f"exit {proc.returncode}", "smartctl"