"""qBot security layer (v2.8.0).

- Command policy: the watchdog/OOM restart command only runs in allowed forms
  (an Entware init script or systemctl).
- PIN: a PBKDF2-stored PIN for critical actions, an attempt limit and a short
  unlock window after the correct PIN.
- Audit log: critical actions are written to logs/audit.log.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
import os
import re
import secrets
import shlex
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

# =============================================================================
# 1) COMMAND POLICY
# =============================================================================

_INIT_DIR = "/opt/etc/init.d"
_INIT_RE = re.compile(r"^/opt/etc/init\.d/S\d{2}[A-Za-z0-9._-]+$")
_UNIT_RE = re.compile(r"^[A-Za-z0-9@._-]{1,64}$")
_SYSTEMCTL_PATHS = ("systemctl", "/bin/systemctl", "/usr/bin/systemctl")
_ALLOWED_ACTIONS = ("restart", "start")

_policy_lock = threading.Lock()
_policy = {"allow_custom_command": False}  # a locked dict instead of a global variable


def configure_command_policy(allow_custom: bool) -> None:
    """Can only be enabled with watchdog.allow_custom_command in config.json."""
    with _policy_lock:
        _policy["allow_custom_command"] = bool(allow_custom)


def custom_commands_allowed() -> bool:
    with _policy_lock:
        return _policy["allow_custom_command"]


def list_init_services() -> list[str]:
    """Full paths of the SXXname scripts in /opt/etc/init.d."""
    try:
        names = sorted(os.listdir(_INIT_DIR))
    except OSError:
        return []
    return [f"{_INIT_DIR}/{n}" for n in names if _INIT_RE.match(f"{_INIT_DIR}/{n}")]


def safe_command_argv(cmd: str) -> list[str]:
    """Validate the command and turn it into an argument list for subprocess.

    Allowed forms:
      /opt/etc/init.d/S89qbittorrent restart|start
      systemctl restart|start qbittorrent-nox
    Raises ValueError otherwise.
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

_PIN_RE = re.compile(r"^\d{6,12}$")   # new PINs; PINs saved by older versions (4-8 digits) keep working
_PBKDF2_ITER = 60_000


def is_valid_pin_format(pin: str) -> bool:
    return bool(_PIN_RE.match(str(pin or "").strip()))


def _derive(pin: str, salt: bytes, iterations: int) -> bytes:
    data = pin.encode("utf-8")
    try:
        return hashlib.pbkdf2_hmac("sha256", data, salt, iterations)
    except (AttributeError, ValueError):
        # Fallback for Python without OpenSSL: the same PBKDF2-HMAC-SHA256, single block.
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
    """PIN check, attempt limit and a short per-user unlock window.

    With "one password" on (security.one_password), whoever has a WebUI account proves themselves with that
    account's password instead: `accounts` names the account behind a user (its number and password hash).
    Everybody else goes on with the PIN.

    After max_attempts wrong PINs the user is locked out; every further lock-out doubles the time (15,
    30, 60 minutes … at most 24 hours) until a correct PIN resets it. Failed attempts and lock-outs are
    kept in state.json (wall-clock time), so restarting the bot does not reset them.
    """

    MAX_LOCK_SEC = 24 * 3600.0
    _STATE_KEY = "pin_locks"

    def __init__(
        self,
        pin_hash: str = "",
        grace_min: float = 5,
        max_attempts: int = 5,
        lock_min: float = 15,
        state: Any = None,
    ) -> None:
        self._lock = threading.RLock()
        self._hash = str(pin_hash or "")
        self._grace = max(0.0, float(grace_min)) * 60.0
        self._max_attempts = max(1, int(max_attempts))
        self._lock_sec = max(1.0, float(lock_min)) * 60.0
        self._state = state
        self._unlocked_until: dict[int, tuple[float, str]] = {}   # until when, and by which secret
        self._accounts: Callable[[int], tuple[int, str] | None] = lambda uid: None
        self._one = False
        # uid -> {"fails": int, "until": epoch seconds, "level": number of lock-outs so far}
        self._records: dict[int, dict[str, float]] = {}
        self._load()

    def _load(self) -> None:
        raw = self._state.get(self._STATE_KEY) if self._state is not None else None
        if not isinstance(raw, dict):
            return
        for key, rec in raw.items():
            if str(key).lstrip("-").isdigit() and isinstance(rec, dict):
                self._records[int(key)] = {
                    "fails": float(rec.get("fails") or 0),
                    "until": float(rec.get("until") or 0),
                    "level": float(rec.get("level") or 0),
                }

    def _save_locked(self) -> None:
        if self._state is None:
            return
        data = {str(uid): rec for uid, rec in self._records.items() if any(rec.values())}
        self._state.set(self._STATE_KEY, data, durable=True)

    @property
    def enabled(self) -> bool:
        with self._lock:
            return bool(self._hash)

    @property
    def grace_minutes(self) -> int:
        return int(round(self._grace / 60.0))

    # ---- one password for everything ----

    def attach(self, accounts: Callable[[int], tuple[int, str] | None]) -> None:
        self._accounts = accounts

    def set_one(self, on: bool) -> None:
        with self._lock:
            self._one = on

    @property
    def one(self) -> bool:
        return self._one

    def _secret(self, user_id: int, chat: bool = False) -> tuple[int, str]:
        """(whose wrong tries are counted, the hash to compare with). A chat only ever takes the PIN."""
        mine = self._accounts(int(user_id)) if self._one and not chat else None
        return mine if mine and mine[1] else (int(user_id), self._hash)

    def by_password(self, user_id: int) -> bool:
        """Whether this person confirms with a password instead of the PIN."""
        return self._one and bool((self._accounts(int(user_id)) or (0, ""))[1])

    def asks(self, user_id: int) -> bool:
        """Whether this person has to confirm critical actions at all."""
        with self._lock:
            return bool(self._secret(user_id)[1])

    # ---- the check ----

    def set_hash(self, pin_hash: str) -> None:
        with self._lock:
            self._hash = str(pin_hash or "")
            self._unlocked_until.clear()
            for rec in self._records.values():
                rec["fails"] = 0
            self._save_locked()

    def is_unlocked(self, user_id: int) -> bool:
        with self._lock:
            secret = self._secret(user_id)[1]
            until, by = self._unlocked_until.get(int(user_id), (0.0, ""))
            return not secret or by == secret and until > time.monotonic()

    def grant(self, user_id: int) -> None:
        """Open the short window without PIN for someone who proved themselves another way (fingerprint)."""
        with self._lock:
            self._unlocked_until[int(user_id)] = (time.monotonic() + self._grace, self._secret(user_id)[1])

    def seal(self, secret: str, user_id: int = 0) -> str:
        """A digest of `secret` that is worth nothing any more once the PIN or the password changes."""
        with self._lock:
            return hashlib.sha256(f"{self._secret(user_id)[1]}|{secret}".encode()).hexdigest()

    def locked_remaining_min(self, user_id: int) -> int:
        with self._lock:
            left = self._records.get(self._secret(user_id)[0], {}).get("until", 0.0) - time.time()
            return math.ceil(left / 60) if left > 0 else 0

    def check(self, user_id: int, pin: str, chat: bool = False, against: str = "") -> tuple[str, int]:
        """Result: ("ok", 0) | ("wrong", attempts_left) | ("locked", minutes). `against`: another hash to compare with."""
        with self._lock:
            locked = self.locked_remaining_min(user_id)
            if locked:
                return "locked", locked
            uid, secret = self._secret(user_id)[0], against or self._secret(user_id, chat)[1]
            rec = self._records.setdefault(uid, {"fails": 0.0, "until": 0.0, "level": 0.0})
            if secret and verify_pin(pin, secret):
                self._records.pop(uid, None)
                self.grant(user_id)
                self._save_locked()
                return "ok", 0
            rec["fails"] += 1
            if rec["fails"] >= self._max_attempts:
                seconds = min(self.MAX_LOCK_SEC, self._lock_sec * (2 ** int(rec["level"])))
                rec.update({"fails": 0.0, "until": time.time() + seconds, "level": rec["level"] + 1})
                self._save_locked()
                return "locked", int(round(seconds / 60.0))
            self._save_locked()
            return "wrong", self._max_attempts - int(rec["fails"])


# Critical actions: callback_data prefixes (kind, sub[, field])
CRITICAL_CALLBACKS: tuple[tuple[str, ...], ...] = (
    ("up", "go"),
    ("up", "rbok"),
    ("bk", "fe"),
    ("bk", "ib"),
    ("bk", "wu"),
    ("sv", "ac"),
    ("op", "up"),
    ("qs", "pk"),          # install missing Entware packages (v2.31)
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
    ("ab", "pw"),
    ("cg", "dl"),
    ("us", "op"),
    ("pc", "del"),
    ("pc", "sb", "off"),   # new shutdown / sleep schedules need the PIN like the buttons do
    ("pc", "sb", "sl"),
    ("pc", "st"),
    ("pc", "sx"),          # deleting a power schedule needs the PIN (v2.38)
    ("cf", "in", "pass"),
    ("cf", "in", "user"),
    ("cf", "in", "url"),
    ("cf", "in", "wd"),
    ("cf", "pin", "set"),
    ("cf", "pin", "rm"),
    ("su", "go"),          # setup: install packages, set the qBittorrent password (v2.47)
    ("fm", "pu"),          # out of the trash for good (v2.48)
    ("fm", "emp"),
    ("dk", "cd"),          # delete the torrents of a disk cleanup offer, with their files
    ("fw", "yd"),          # yes to an automation that deletes files or turns something off (v2.48)
)


def is_critical_callback(parts: Sequence[str]) -> bool:
    for rule in CRITICAL_CALLBACKS:
        if len(parts) >= len(rule) and tuple(parts[: len(rule)]) == rule:
            return True
    return False


# =============================================================================
# 3) AUDIT LOG
# =============================================================================


class AuditLog:
    """logs/audit.log: one line per entry, rotated at 256 KB, chmod 600."""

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

    def everything(self) -> str:
        """The whole current log (rotated at 256 KB) as text."""
        with self._lock:
            try:
                return self._path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return ""

    def tail(self, count: int = 15) -> list[str]:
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
