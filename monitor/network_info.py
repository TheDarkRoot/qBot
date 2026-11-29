from __future__ import annotations

import ipaddress
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SAMPLE_LOCK = threading.Lock()
_LAST_SAMPLE: Dict[str, Tuple[float, int, int]] = {}

_IGNORED_PREFIXES = ("lo", "dummy", "sit", "ip6tnl", "teql", "gre", "ifb", "imq")

_PUBLIC_IP_ENDPOINTS: Tuple[Tuple[str, str], ...] = (
    ("https://api.ipify.org", "ipify.org"),
    ("https://ifconfig.me/ip", "ifconfig.me"),
    ("https://icanhazip.com", "icanhazip.com"),
    ("https://checkip.amazonaws.com", "amazonaws.com"),
)


def detect_default_route_interface() -> str:
    """Read /proc/net/route to identify the active default WAN interface (zero-subprocess)."""
    route_file = Path("/proc/net/route")
    if not route_file.is_file():
        return ""
    try:
        lines = route_file.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return ""
    for line in lines[1:]:
        parts = line.split()
        if len(parts) >= 4 and parts[1] == "00000000":
            flags = int(parts[3], 16) if all(c in "0123456789abcdefABCDEF" for c in parts[3]) else 0
            if flags & 0x2:  # RTF_GATEWAY
                return parts[0]
            return parts[0]
    return ""


def _read_proc_net_dev() -> Dict[str, Tuple[int, int]]:
    """Return {iface: (rx_bytes, tx_bytes)} from /proc/net/dev."""
    dev_file = Path("/proc/net/dev")
    if not dev_file.is_file():
        return {}
    result: Dict[str, Tuple[int, int]] = {}
    try:
        lines = dev_file.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return {}
    for line in lines[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        name = iface.strip()
        if not name or any(name.startswith(p) for p in _IGNORED_PREFIXES):
            continue
        cols = rest.split()
        if len(cols) >= 10 and cols[0].isdigit() and cols[8].isdigit():
            result[name] = (int(cols[0]), int(cols[8]))
    return result


def collect_network_snapshot(sample_sec: float = 0.5) -> Dict[str, Any]:
    """Collect live interface RX/TX totals and real-time speeds (bytes/sec) from /proc/net/dev."""
    first = _read_proc_net_dev()
    if not first:
        return {"supported": False, "default_iface": "", "interfaces": []}

    t1 = time.monotonic()
    default_iface = detect_default_route_interface()

    use_prev = False
    with _SAMPLE_LOCK:
        if _LAST_SAMPLE:
            any_prev = next(iter(_LAST_SAMPLE.values()))
            age = t1 - any_prev[0]
            if 0.8 <= age <= 30.0:
                use_prev = True

    if not use_prev and sample_sec > 0:
        time.sleep(min(1.0, float(sample_sec)))
        second = _read_proc_net_dev()
        t2 = time.monotonic()
        dt = max(0.1, t2 - t1)
        prev_map = {k: (t1, v[0], v[1]) for k, v in first.items()}
        curr_map = second
        now_ts = t2
    else:
        with _SAMPLE_LOCK:
            prev_map = dict(_LAST_SAMPLE)
        curr_map = first
        now_ts = t1
        dt = 0.0

    interfaces: List[Dict[str, Any]] = []
    with _SAMPLE_LOCK:
        for name, (rx_b, tx_b) in curr_map.items():
            prev = prev_map.get(name)
            if prev is not None:
                elapsed = dt if dt > 0 else max(0.1, now_ts - prev[0])
                rx_bps = max(0.0, (rx_b - prev[1]) / elapsed)
                tx_bps = max(0.0, (tx_b - prev[2]) / elapsed)
            else:
                rx_bps = 0.0
                tx_bps = 0.0
            _LAST_SAMPLE[name] = (now_ts, rx_b, tx_b)

            if rx_b == 0 and tx_b == 0 and name != default_iface:
                continue
            interfaces.append(
                {
                    "name": name,
                    "is_default": name == default_iface,
                    "rx_bytes": rx_b,
                    "tx_bytes": tx_b,
                    "rx_bps": int(round(rx_bps)),
                    "tx_bps": int(round(tx_bps)),
                }
            )

    interfaces.sort(
        key=lambda x: (
            1 if x["is_default"] else 0,
            x["rx_bps"] + x["tx_bps"],
            x["rx_bytes"] + x["tx_bytes"],
        ),
        reverse=True,
    )
    return {
        "supported": True,
        "default_iface": default_iface,
        "interfaces": interfaces[:4],
    }


def get_public_ip(timeout: int = 6) -> Tuple[Optional[str], str]:
    """Fetch external WAN IPv4/IPv6 address with multi-provider fallback."""
    ctx = ssl.create_default_context()
    last_err = "no response"
    for url, label in _PUBLIC_IP_ENDPOINTS:
        req = urllib.request.Request(
            url=url,
            headers={"User-Agent": "qBot/2.6"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read().decode("utf-8", errors="ignore").strip()
            candidate = raw.splitlines()[0].strip() if raw else ""
            ip_obj = ipaddress.ip_address(candidate)
            return str(ip_obj), label
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_err = str(exc)[:100]
            continue
    return None, last_err