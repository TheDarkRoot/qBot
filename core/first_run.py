"""The first visit after an installation: a one-time code that lets the person at the keyboard make the first account.

`setup.py --web` writes the code (as a digest) next to config.json, prints it as a link and a QR code, and
starts the bot. The code works in the home network only, for an hour, and for a few wrong tries.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from core.fileio import atomic_write_text

FILE_NAME = ".first_run.json"
VALID_SEC = 3600
TRIES = 10
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # without those that look alike

# The ranges routers use at home. ipaddress's own `is_private` also counts others, such as those for examples.
_HOME = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128", "fc00::/7", "fe80::/10")]


def _digest(code: str) -> str:
    return hashlib.sha256("".join(c for c in code.upper() if c in LETTERS).encode("ascii")).hexdigest()


def begin(config_path: Path) -> str:
    """A new code; an earlier one stops working."""
    code = "-".join("".join(secrets.choice(LETTERS) for _ in range(4)) for _ in range(2))
    atomic_write_text(config_path.with_name(FILE_NAME), json.dumps({"code": _digest(code), "until": int(time.time()) + VALID_SEC, "left": TRIES}))
    return code


class FirstRun:
    """What the running bot knows about the code."""

    def __init__(self, config_path: Path) -> None:
        self.path = config_path.with_name(FILE_NAME)
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) and isinstance(data.get("code"), str) else {}

    @property
    def open(self) -> bool:
        """Somebody ran the installer and nobody has used the code yet. The clock of a router can be wrong
        until it reaches the internet, so a code that seems to come from the future is good as well."""
        data = self._read()
        return bool(data) and int(data.get("left") or 0) > 0 and time.time() < float(data.get("until") or 0)

    def check(self, code: str) -> bool:
        with self._lock:
            data = self._read()
            if not data or not self.open:
                return False
            if hmac.compare_digest(str(data["code"]), _digest(str(code)[:40])):
                return True
            data["left"] = int(data["left"]) - 1
            atomic_write_text(self.path, json.dumps(data))
            return False

    def close(self) -> None:
        with self._lock:
            try:
                self.path.unlink()
            except OSError:
                pass


def at_home(addr: str) -> bool:
    """A visitor from the home network; "" (somebody a proxy did not name) is not."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in net for net in _HOME)


def home_address(interfaces: Iterable[dict[str, str]], ssh: str = "") -> str:
    """This device's address in the home network: the one the person reached by SSH, else the bridge's."""
    found = [i for i in interfaces if at_home(i.get("ip", "")) and not i["ip"].startswith(("127.", "169.254."))]
    parts = ssh.split()
    if len(parts) == 4 and any(i["ip"] == parts[2] for i in found):
        return parts[2]
    found.sort(key=lambda i: (not i["name"].startswith("br"), not i["ip"].startswith("192.168."), i["name"]))
    return found[0]["ip"] if found else ""


def ssh_connection() -> str:
    return os.environ.get("SSH_CONNECTION", "")
