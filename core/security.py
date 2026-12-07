"""qBot guvenlik katmani (v2.8.0).

- Komut politikasi: watchdog/OOM yeniden baslatma komutu yalnizca izinli
  bicimlerde calistirilir (Entware init betigi veya systemctl).
- PIN: kritik islemler icin PBKDF2 ile saklanan PIN, deneme siniri ve
  dogru PIN sonrasi kisa sureli kilit acma.
- Denetim kaydi: kritik islemler logs/audit.log dosyasina yazilir.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import shlex
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

# =============================================================================
# 1) KOMUT POLITIKASI
# =============================================================================

_INIT_DIR = "/opt/etc/init.d"
_INIT_RE = re.compile(r"^/opt/etc/init\.d/S\d{2}[A-Za-z0-9._-]+$")
_UNIT_RE = re.compile(r"^[A-Za-z0-9@._-]{1,64}$")
_SYSTEMCTL_PATHS = ("systemctl", "/bin/systemctl", "/usr/bin/systemctl")
_ALLOWED_ACTIONS = ("restart", "start")

_policy_lock = threading.Lock()
_policy = {"allow_custom_command": False}  # global degisken yerine kilitli sozluk


def configure_command_policy(allow_custom: bool) -> None:
    """Yalnizca config.json'daki watchdog.allow_custom_command ile acilabilir."""
    with _policy_lock:
        _policy["allow_custom_command"] = bool(allow_custom)


def custom_commands_allowed() -> bool:
    with _policy_lock:
        return _policy["allow_custom_command"]


def list_init_services() -> List[str]:
    """/opt/etc/init.d altindaki SXXad betiklerinin tam yollari."""
    try:
        names = sorted(os.listdir(_INIT_DIR))
    except OSError:
        return []
    return [f"{_INIT_DIR}/{n}" for n in names if _INIT_RE.match(f"{_INIT_DIR}/{n}")]


def safe_command_argv(cmd: str) -> List[str]:
    """Komutu dogrula ve subprocess icin arguman listesine cevir.

    Izinli bicimler:
      /opt/etc/init.d/S89qbittorrent restart|start
      systemctl restart|start qbittorrent-nox
    Uygun degilse ValueError firlatir.
    """
    raw = str(cmd or "").strip()
    if not raw:
        raise ValueError("Empty command")
    if any(ch in raw for ch in ("\n", "\r", "\x00")):
        raise ValueError("Invalid characters in command")
    try:
        tokens = shlex.split(raw)
    except ValueError as exc:
        raise ValueError(f"Cannot parse command: {exc}") from exc
    if not tokens:
        raise ValueError("Empty command")

    if custom_commands_allowed():
        return tokens

    if len(tokens) == 2 and _INIT_RE.match(tokens[0]) and tokens[1] in _ALLOWED_ACTIONS:
        real = os.path.realpath(tokens[0])
        if not real.startswith(_INIT_DIR + "/") or not os.path.isfile(real):
            raise ValueError(f"Init script not found: {tokens[0]}")
        return tokens

    if (
        len(tokens) == 3
        and tokens[0] in _SYSTEMCTL_PATHS
        and tokens[1] in _ALLOWED_ACTIONS
        and _UNIT_RE.match(tokens[2])
    ):
        return tokens

    raise ValueError("Command is not in the allowed list")


# =============================================================================
# 2) PIN
# =============================================================================

_PIN_RE = re.compile(r"^\d{4,8}$")
_PBKDF2_ITER = 60_000


def is_valid_pin_format(pin: str) -> bool:
    return bool(_PIN_RE.match(str(pin or "").strip()))


def _derive(pin: str, salt: bytes, iterations: int) -> bytes:
    data = pin.encode("utf-8")
    try:
        return hashlib.pbkdf2_hmac("sha256", data, salt, iterations)
    except (AttributeError, ValueError):
        # OpenSSL'siz Python icin yedek: ayni PBKDF2-HMAC-SHA256, tek blok.
        u = hmac.new(data, salt + b"\x00\x00\x00\x01", hashlib.sha256).digest()
        out = bytearray(u)
        for _ in range(iterations - 1):
            u = hmac.new(data, u, hashlib.sha256).digest()
            for i, b in enumerate(u):
                out[i] ^= b
        return bytes(out)


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _derive(pin.strip(), salt, _PBKDF2_ITER)
    return f"pbkdf2_sha256${_PBKDF2_ITER}${salt.hex()}${digest.hex()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = str(stored).split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = _derive(str(pin or "").strip(), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(digest.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


class PinGuard:
    """PIN dogrulama, deneme siniri ve kullanici bazli kisa sureli kilit acma."""

    def __init__(
        self,
        pin_hash: str = "",
        grace_min: float = 5,
        max_attempts: int = 5,
        lock_min: float = 15,
    ) -> None:
        self._lock = threading.RLock()
        self._hash = str(pin_hash or "")
        self._grace = max(0.0, float(grace_min)) * 60.0
        self._max_attempts = max(1, int(max_attempts))
        self._lock_sec = max(1.0, float(lock_min)) * 60.0
        self._unlocked_until: Dict[int, float] = {}
        self._fails: Dict[int, int] = {}
        self._locked_until: Dict[int, float] = {}

    @property
    def enabled(self) -> bool:
        with self._lock:
            return bool(self._hash)

    @property
    def grace_minutes(self) -> int:
        return int(round(self._grace / 60.0))

    @property
    def lock_minutes(self) -> int:
        return int(round(self._lock_sec / 60.0))

    def set_hash(self, pin_hash: str) -> None:
        with self._lock:
            self._hash = str(pin_hash or "")
            self._unlocked_until.clear()
            self._fails.clear()

    def is_unlocked(self, user_id: int) -> bool:
        with self._lock:
            if not self._hash:
                return True
            return self._unlocked_until.get(int(user_id), 0.0) > time.monotonic()

    def locked_remaining_min(self, user_id: int) -> int:
        with self._lock:
            left = self._locked_until.get(int(user_id), 0.0) - time.monotonic()
            return int(left // 60) + 1 if left > 0 else 0

    def check(self, user_id: int, pin: str) -> Tuple[str, int]:
        """Sonuc: ("ok", 0) | ("wrong", kalan_deneme) | ("locked", dakika)."""
        uid = int(user_id)
        with self._lock:
            locked = self.locked_remaining_min(uid)
            if locked:
                return "locked", locked
            if self._hash and verify_pin(pin, self._hash):
                self._fails.pop(uid, None)
                self._unlocked_until[uid] = time.monotonic() + self._grace
                return "ok", 0
            fails = self._fails.get(uid, 0) + 1
            if fails >= self._max_attempts:
                self._fails.pop(uid, None)
                self._locked_until[uid] = time.monotonic() + self._lock_sec
                return "locked", self.lock_minutes
            self._fails[uid] = fails
            return "wrong", self._max_attempts - fails


# Kritik islemler: callback_data on ekleri (kind, sub[, alan])
CRITICAL_CALLBACKS: Tuple[Tuple[str, ...], ...] = (
    ("up", "go"),
    ("up", "rbok"),
    ("bk", "fe"),
    ("bk", "ib"),
    ("sv", "ac"),
    ("op", "up"),
    ("cl", "ok"),
    ("dc", "f"),
    ("wd", "rs"),
    ("om", "ar"),
    ("us", "add"),
    ("us", "rm"),
    ("pf", "sw"),
    ("pf", "add"),
    ("pf", "dl"),
    ("pf", "ssl"),
    ("pc", "do"),
    ("pc", "keynew"),
    ("sh", "en"),
    ("cf", "in", "pass"),
    ("cf", "in", "user"),
    ("cf", "in", "url"),
    ("cf", "in", "wd"),
    ("cf", "pin", "set"),
    ("cf", "pin", "rm"),
)


def is_critical_callback(parts: Sequence[str]) -> bool:
    for rule in CRITICAL_CALLBACKS:
        if len(parts) >= len(rule) and tuple(parts[: len(rule)]) == rule:
            return True
    return False


# =============================================================================
# 3) DENETIM KAYDI
# =============================================================================


class AuditLog:
    """logs/audit.log: satir bazli, 256 KB'de dondurulen, chmod 600 kayit."""

    _MAX_BYTES = 262_144

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._logger = logging.getLogger("qbot.audit")

    @staticmethod
    def _clean(value: object, limit: int = 120) -> str:
        return " ".join(str(value).replace("|", "/").split())[:limit]

    def record(self, user_id: object, action: str, result: str = "ok", detail: str = "") -> None:
        line = " | ".join(
            [
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                f"uid={self._clean(user_id, 20)}",
                self._clean(action, 60),
                self._clean(result, 20),
                self._clean(detail),
            ]
        ).rstrip(" |")
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                if self._path.exists() and self._path.stat().st_size > self._MAX_BYTES:
                    os.replace(self._path, self._path.with_name(self._path.name + ".1"))
                fd = os.open(str(self._path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as exc:
                self._logger.warning("Audit log write failed: %s", exc)
        self._logger.info("AUDIT %s", line)

    def tail(self, count: int = 15) -> List[str]:
        with self._lock:
            try:
                size = self._path.stat().st_size
                with self._path.open("rb") as fh:
                    if size > 16_384:
                        fh.seek(size - 16_384)
                    chunk = fh.read().decode("utf-8", errors="replace")
            except OSError:
                return []
        lines = [ln for ln in chunk.splitlines() if ln.strip()]
        if size > 16_384 and lines:
            lines = lines[1:]
        return lines[-max(1, int(count)) :]
