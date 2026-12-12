"""Password encryption for full backups (format v2) - Python standard library only.

Key derivation (strongest that the device can run, recorded in the file):
  * scrypt (memory-hard) with the OWASP parameter sets, chosen by the memory available right now:
      N=2^17 r=8 p=1 (128 MiB) > N=2^16 p=2 (64 MiB) > N=2^15 p=3 (32 MiB) > N=2^14 p=5 (16 MiB)
      > N=2^13 p=10 (8 MiB). The sets cost about the same CPU time; less memory is offset by more
      parallel lanes.
  * PBKDF2-HMAC-SHA512 with 600,000 iterations when scrypt is not available (Python without OpenSSL
    scrypt) - about three times OWASP's minimum for SHA-512.

Encryption: a 64-byte master key from the KDF and a random 32-byte salt; separate encryption and MAC
keys via HMAC-SHA512 with distinct labels; an HMAC-SHA512 counter-mode keystream with a random 32-byte
nonce; encrypt-then-MAC with HMAC-SHA512 over every header field and the ciphertext, each
length-prefixed (no ambiguity between fields). The MAC is checked in constant time before anything
is decrypted. Passwords are NFC-normalised so the same password typed on another device matches.

Decryption accepts only bounded parameters (a crafted file cannot make the router allocate gigabytes
or spin for hours) and reports a backup that needs more memory than the device has separately from a
wrong password.

A "key record" stores a derived master key together with its KDF parameters and salt. The weekly
automatic backup encrypts with it (fresh nonce each time) without keeping the password on the device;
the files open with the password like any other v2 backup.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import unicodedata
from pathlib import Path
from typing import Any

FORMAT_V2 = "qbot_encrypted_backup_v2"
CIPHER_V2 = "hmac_sha512_ctr"
MIN_PASSWORD_LEN = 8

PBKDF2_ITERATIONS = 600_000
# OWASP scrypt parameter sets, strongest first: (log2 N, r, p)
SCRYPT_LADDER: tuple[tuple[int, int, int], ...] = ((17, 8, 1), (16, 8, 2), (15, 8, 3), (14, 8, 5), (13, 8, 10))

# Accepted when decrypting (anything outside is refused before any work is done)
_MAX_SCRYPT_MEM = 1 << 30
_MAX_SCRYPT_WORK = 1 << 24  # N * r * p
_PBKDF2_RANGE = (100_000, 5_000_000)
_KEY_LEN = 64
_SALT_LEN = 32
_NONCE_LEN = 32


class BackupCryptoError(ValueError):
    """The backup cannot be opened (wrong password, damaged file or unsupported parameters)."""


class InsufficientMemoryError(BackupCryptoError):
    """The backup was made on a device with more memory than this one has available right now."""


def scrypt_memory(log2n: int, r: int, p: int) -> int:
    """Bytes OpenSSL needs for these parameters (V array + B array), plus a little slack."""
    n = 1 << log2n
    return 128 * r * (n + 2) + 128 * r * p + (1 << 20)


def mem_available(meminfo: Path = Path("/proc/meminfo")) -> int | None:
    """MemAvailable in bytes, or None when unknown (not Linux)."""
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def scrypt_available() -> bool:
    try:
        hashlib.scrypt(b"x", salt=b"y" * 16, n=16, r=1, p=1, dklen=16)
        return True
    except (AttributeError, ValueError):
        return False


def choose_kdf(available: int | None = None, use_scrypt: bool | None = None) -> dict[str, Any]:
    """The strongest KDF parameters this device can afford (scrypt may use at most half the free RAM)."""
    if use_scrypt is None:
        use_scrypt = scrypt_available()
    if use_scrypt:
        avail = mem_available() if available is None else available
        for log2n, r, p in SCRYPT_LADDER:
            if avail is None or scrypt_memory(log2n, r, p) <= avail // 2:
                return {"name": "scrypt", "log2n": log2n, "r": r, "p": p}
    return {"name": "pbkdf2_sha512", "iterations": PBKDF2_ITERATIONS}


def _normalize(password: str) -> bytes:
    return unicodedata.normalize("NFC", str(password or "")).encode("utf-8")


def _check_kdf(kdf: dict[str, Any]) -> dict[str, Any]:
    """Validate KDF parameters from a file; returns a clean copy or raises BackupCryptoError."""
    try:
        name = str(kdf["name"])
        if name == "scrypt":
            log2n, r, p = int(kdf["log2n"]), int(kdf["r"]), int(kdf["p"])
            if not (10 <= log2n <= 20 and 1 <= r <= 32 and 1 <= p <= 16):
                raise BackupCryptoError("Unsupported encryption parameters")
            if scrypt_memory(log2n, r, p) > _MAX_SCRYPT_MEM or (1 << log2n) * r * p > _MAX_SCRYPT_WORK:
                raise BackupCryptoError("Unsupported encryption parameters")
            return {"name": name, "log2n": log2n, "r": r, "p": p}
        if name == "pbkdf2_sha512":
            iterations = int(kdf["iterations"])
            if not (_PBKDF2_RANGE[0] <= iterations <= _PBKDF2_RANGE[1]):
                raise BackupCryptoError("Unsupported encryption parameters")
            return {"name": name, "iterations": iterations}
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, BackupCryptoError):
            raise
        raise BackupCryptoError("Corrupted encrypted backup") from exc
    raise BackupCryptoError("Unsupported key derivation")


def derive_master(password: str, salt: bytes, kdf: dict[str, Any]) -> bytes:
    """64-byte master key. Raises InsufficientMemoryError when scrypt cannot get its memory."""
    params = _check_kdf(kdf)
    secret = _normalize(password)
    if params["name"] == "pbkdf2_sha512":
        return hashlib.pbkdf2_hmac("sha512", secret, salt, params["iterations"], dklen=_KEY_LEN)
    log2n, r, p = params["log2n"], params["r"], params["p"]
    need = scrypt_memory(log2n, r, p)
    avail = mem_available()
    if avail is not None and need > avail:
        raise InsufficientMemoryError(f"Needs {need >> 20} MiB of free memory, {avail >> 20} MiB available")
    try:
        return hashlib.scrypt(secret, salt=salt, n=1 << log2n, r=r, p=p, maxmem=need, dklen=_KEY_LEN)
    except MemoryError as exc:
        raise InsufficientMemoryError("Not enough memory for the key derivation") from exc
    except (AttributeError, ValueError) as exc:  # no scrypt in this Python / OpenSSL refused the memory
        raise InsufficientMemoryError(f"scrypt is not available here: {exc}") from exc


def _subkeys(master: bytes) -> tuple[bytes, bytes]:
    enc = hmac.new(master, b"qbot-backup-v2 encryption", hashlib.sha512).digest()
    mac = hmac.new(master, b"qbot-backup-v2 authentication", hashlib.sha512).digest()
    return enc, mac


def _keystream_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    if not data:
        return b""
    blocks = (len(data) + 63) // 64
    stream = b"".join(hmac.new(key, nonce + i.to_bytes(8, "big"), hashlib.sha512).digest() for i in range(blocks))
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream[: len(data)], "big")).to_bytes(len(data), "big")


def _lp(value: bytes) -> bytes:
    return len(value).to_bytes(8, "big") + value


def _mac_input(doc: dict[str, Any], kdf: dict[str, Any], salt: bytes, nonce: bytes, ct: bytes) -> bytes:
    fields = [
        FORMAT_V2.encode(),
        str(doc.get("app_version") or "").encode(),
        str(doc.get("exported_at") or "").encode(),
        json.dumps(kdf, sort_keys=True, separators=(",", ":")).encode(),
        CIPHER_V2.encode(),
        salt,
        nonce,
        ct,
    ]
    return b"qbot-backup-v2\x00" + b"".join(_lp(f) for f in fields)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: Any, length: int | None = None) -> bytes:
    raw = base64.b64decode(str(text), validate=True)
    if length is not None and len(raw) != length:
        raise ValueError("bad length")
    return raw


# ---- key records (weekly automatic backup) ----

def make_key_record(password: str, kdf: dict[str, Any] | None = None) -> str:
    """Derive a master key once and pack it with its parameters: "v2$<kdf json b64>$<salt>$<key>"."""
    if len(str(password or "")) < MIN_PASSWORD_LEN:
        raise BackupCryptoError(f"Password must be at least {MIN_PASSWORD_LEN} characters")
    params = _check_kdf(kdf or choose_kdf())
    salt = secrets.token_bytes(_SALT_LEN)
    master = derive_master(password, salt, params)
    blob = _b64(json.dumps(params, sort_keys=True, separators=(",", ":")).encode())
    return f"v2${blob}${_b64(salt)}${_b64(master)}"


def parse_key_record(record: str) -> tuple[dict[str, Any], bytes, bytes]:
    try:
        version, blob, salt_b64, key_b64 = str(record).split("$")
        if version != "v2":
            raise ValueError("version")
        params = _check_kdf(json.loads(_unb64(blob)))
        return params, _unb64(salt_b64, _SALT_LEN), _unb64(key_b64, _KEY_LEN)
    except (ValueError, TypeError) as exc:
        if isinstance(exc, BackupCryptoError):
            raise
        raise BackupCryptoError("Invalid backup key record") from exc


def describe_kdf(kdf: dict[str, Any]) -> str:
    """Short human label: 'scrypt N=2^17 r=8 p=1 (128 MiB)' / 'PBKDF2-SHA512 600,000×'."""
    if kdf.get("name") == "scrypt":
        mem = 128 * int(kdf["r"]) * (1 << int(kdf["log2n"]))
        return f"scrypt N=2^{kdf['log2n']} r={kdf['r']} p={kdf['p']} ({mem >> 20} MiB)"
    return f"PBKDF2-SHA512 {int(kdf.get('iterations', 0)):,}×"


# ---- encrypt / decrypt ----

def encrypt_document(plaintext: bytes, meta: dict[str, Any], password: str | None = None, key_record: str | None = None) -> dict[str, Any]:
    """Encrypt `plaintext` into a v2 document (meta: app_version, exported_at) with a password or a key record."""
    if key_record:
        kdf, salt, master = parse_key_record(key_record)
    else:
        if len(str(password or "")) < MIN_PASSWORD_LEN:
            raise BackupCryptoError(f"Password must be at least {MIN_PASSWORD_LEN} characters")
        kdf, salt = choose_kdf(), secrets.token_bytes(_SALT_LEN)
        master = derive_master(str(password), salt, kdf)
    enc_key, mac_key = _subkeys(master)
    nonce = secrets.token_bytes(_NONCE_LEN)
    ct = _keystream_xor(enc_key, nonce, plaintext)
    doc: dict[str, Any] = {
        "format": FORMAT_V2,
        "app_version": str(meta.get("app_version") or ""),
        "exported_at": str(meta.get("exported_at") or ""),
        "kdf": dict(kdf, salt=_b64(salt)),
        "cipher": CIPHER_V2,
        "nonce": _b64(nonce),
        "ciphertext": _b64(ct),
    }
    doc["mac"] = hmac.new(mac_key, _mac_input(doc, kdf, salt, nonce, ct), hashlib.sha512).hexdigest()
    return doc


def decrypt_document(doc: dict[str, Any], password: str) -> bytes:
    """Verify and decrypt a v2 document. BackupCryptoError: wrong password / damaged; InsufficientMemoryError."""
    try:
        if doc.get("format") != FORMAT_V2 or doc.get("cipher") != CIPHER_V2:
            raise BackupCryptoError("Unsupported encrypted backup")
        raw_kdf = dict(doc["kdf"])
        salt = _unb64(raw_kdf.pop("salt"), _SALT_LEN)
        nonce = _unb64(doc["nonce"], _NONCE_LEN)
        ct = _unb64(doc["ciphertext"])
        tag = bytes.fromhex(str(doc["mac"]))
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, BackupCryptoError):
            raise
        raise BackupCryptoError("Corrupted encrypted backup") from exc
    kdf = _check_kdf(raw_kdf)
    enc_key, mac_key = _subkeys(derive_master(password, salt, kdf))
    expected = hmac.new(mac_key, _mac_input(doc, kdf, salt, nonce, ct), hashlib.sha512).digest()
    if not hmac.compare_digest(expected, tag):
        raise BackupCryptoError("Wrong password or corrupted file")
    return _keystream_xor(enc_key, nonce, ct)
