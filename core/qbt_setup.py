"""A qBittorrent that Entware installs: where its settings are, and giving it a password before its first start.

Without a password qBittorrent (4.6.1 and newer) makes up a temporary one and prints it. Entware starts it with
its output thrown away, so nobody ever sees that password. The password is therefore written to the settings
file, in the form qBittorrent keeps it, while qBittorrent is not running.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path

from core.fileio import atomic_write_text

INIT_DIR = Path("/opt/etc/init.d")
DEFAULT_PORT = 9080
USERNAME = "admin"
_ITERATIONS = 100_000            # fixed in qBittorrent (src/base/utils/password.cpp)
_LETTERS = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # without 0/O, 1/l/I
_PASSWORD_RE = re.compile(r"[\x21-\x7e]{8,64}")
_HASH_RE = re.compile(r'(?m)^WebUI\\Password_PBKDF2\s*=\s*"?@ByteArray\(([^:)]+):([^)]+)\)"?\s*$')


@dataclass(frozen=True)
class Service:
    """The init script of qBittorrent and what it passes to the program."""

    script: Path
    conf: Path | None            # None: started in a way this module does not know, so it is left alone
    port: int

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def conf_text(self) -> str:
        """The settings, '' when there are none yet. An unreadable file raises OSError or ValueError."""
        if self.conf is None or not self.conf.exists():
            return ""
        return self.conf.read_text(encoding="utf-8")


def find_service(init_dir: Path | None = None) -> Service | None:
    try:
        scripts = sorted(p for p in (init_dir or INIT_DIR).iterdir() if p.is_file() and re.fullmatch(r"S\d+qbittorrent\S*", p.name, re.I) and not p.name.endswith((".bak", ".orig")))
        text = scripts[0].read_text(encoding="utf-8", errors="replace") if scripts else ""
    except OSError:
        return None
    if not scripts:
        return None

    def option(name: str) -> str:
        found = re.search(rf"--{name}[= ]([^\s\"']+)", text)
        return found.group(1) if found else ""
    port, profile, name = option("webui-port"), option("profile"), option("configuration")
    conf = None
    if profile.startswith("/") and "$" not in profile + name:
        conf = Path(profile) / (f"qBittorrent_{name}" if name else "qBittorrent") / "config" / "qBittorrent.conf"
    return Service(scripts[0], conf, int(port) if port.isdigit() and 0 < int(port) < 65536 else DEFAULT_PORT)


def installed() -> bool:
    return shutil.which("qbittorrent-nox", path="/opt/bin:/opt/sbin:/usr/bin:/usr/local/bin:/bin") is not None


# ---- password ----

def make_password(length: int = 14) -> str:
    return "".join(secrets.choice(_LETTERS) for _ in range(length))


def valid_password(password: str) -> bool:
    return _PASSWORD_RE.fullmatch(password) is not None


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    key = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, _ITERATIONS)
    return f"@ByteArray({base64.b64encode(salt).decode()}:{base64.b64encode(key).decode()})"


def has_password(conf: str) -> bool:
    return re.search(r"(?m)^WebUI\\Password_\w+\s*=\s*\S", conf) is not None


def password_matches(conf: str, password: str) -> bool:
    found = _HASH_RE.search(conf)
    if not found or not password:
        return False
    try:
        salt, key = (base64.b64decode(x, validate=True) for x in found.groups())
    except (binascii.Error, ValueError):
        return False
    return hmac.compare_digest(key, hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, _ITERATIONS))


# ---- settings file ----

def set_values(conf: str, values: dict[tuple[str, str], str]) -> str:
    """Set `key=value` lines inside their sections; every other line stays as it is."""
    lines = conf.splitlines()
    for (section, key), value in values.items():
        head, line = f"[{section}]", f"{key}={value}"
        try:
            start = next(i for i, ln in enumerate(lines) if ln.strip() == head) + 1
        except StopIteration:
            lines += [*([""] if lines else []), head, line]
            continue
        end = next((i for i in range(start, len(lines)) if lines[i].startswith("[")), len(lines))
        at = next((i for i in range(start, end) if lines[i].split("=", 1)[0].strip() == key), None)
        if at is None:
            lines.insert(start, line)
        else:
            lines[at] = line
    return "\n".join(lines) + "\n"


def ini_text(text: str) -> str:
    """A value as Qt writes it: other letters as \\x codes (it reads the file as Latin-1), in quotes where needed."""
    out, after_code = "", False
    for ch in text:
        units = ch.encode("utf-16-be").hex()
        if ch in '\\"':
            out, after_code = out + "\\" + ch, False
        elif not " " <= ch <= "~" or after_code and ch in "0123456789abcdefABCDEF":   # a digit would be read into the code
            out, after_code = out + "".join(f"\\x{int(units[i:i + 4], 16):x}" for i in range(0, len(units), 4)), True
        else:
            out, after_code = out + ch, False
    return f'"{out}"' if re.search(r"[,;= ]", text) else out


def username_of(conf: str) -> str:
    found = re.search(r"(?m)^WebUI\\Username\s*=\s*(\S.*)$", conf)
    return found.group(1).strip().strip('"') if found else USERNAME


def write_first_settings(service: Service, password: str, save_path: str) -> str:
    """Password, download folder and the accepted legal notice. qBittorrent must not be running: it writes
    its settings when it closes. Returns the user name. A file that already has a password is never changed."""
    if service.conf is None:
        raise ValueError("unknown settings file")
    old = service.conf_text()
    if has_password(old):
        raise ValueError("a password is already set")
    user = username_of(old)
    values = {("LegalNotice", "Accepted"): "true", ("Preferences", "WebUI\\Username"): user,
              ("Preferences", "WebUI\\Password_PBKDF2"): f'"{password_hash(password)}"'}
    if save_path:
        values["BitTorrent", "Session\\DefaultSavePath"] = ini_text(save_path)
    service.conf.parent.mkdir(parents=True, exist_ok=True)
    if old:
        keep = service.conf.with_name(service.conf.name + ".qbot.bak")
        if not keep.exists():
            shutil.copy2(service.conf, keep)
    atomic_write_text(service.conf, set_values(old, values))
    return user
