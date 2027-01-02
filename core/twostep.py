"""The second step of signing in: six-digit codes of an authenticator app (RFC 6238), codes for emergencies,
and a fingerprint, face or security key (WebAuthn with ES256). Standard library only."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import struct
import time
from typing import Any
from urllib.parse import quote, urlsplit

STEP_SEC, DIGITS = 30, 6
SPARE_CODES = 8
MAX_KEYS = 8

# ---- codes that change every 30 seconds ----


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def totp_uri(secret: str, account: str) -> str:
    return f"otpauth://totp/{quote('qBot:' + account)}?secret={secret}&issuer=qBot"


def _code(secret: str, step: int) -> str:
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = mac[-1] & 15
    return str((struct.unpack(">I", mac[at:at + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS).zfill(DIGITS)


def check_totp(secret: str, code: str, used: int = 0, now: float | None = None) -> int:
    """The step a code belongs to, 0 when it is wrong. One step to either side is allowed for clocks that
    differ, and a step that was used before (or an older one) is refused: nobody can use a code twice."""
    text = "".join(ch for ch in code if ch in "0123456789")
    if len(text) != DIGITS:
        return 0
    middle, found = int((time.time() if now is None else now) // STEP_SEC), 0
    for step in (middle - 1, middle, middle + 1):
        if hmac.compare_digest(_code(secret, step), text) and step > used:
            found = step
    return found


# ---- codes to write down ----


def new_spares() -> list[str]:
    letters = "abcdefghjkmnpqrstuvwxyz23456789"   # without those that look alike
    return ["-".join("".join(secrets.choice(letters) for _ in range(5)) for _ in range(2)) for _ in range(SPARE_CODES)]


def spare_digest(code: str) -> str:
    return hashlib.sha256("".join(ch for ch in code.lower() if ch.isalnum()).encode()).hexdigest()


# ---- fingerprint, face, security key ----

_P = 2 ** 256 - 2 ** 224 + 2 ** 192 + 2 ** 96 - 1
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296, 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)
_SPKI = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200" + "04")   # an EC P-256 key, uncompressed

_Point = tuple[int, int, int]   # Jacobian; z == 0 is the point at infinity


def _double(a: _Point) -> _Point:
    x, y, z = a
    if not z or not y:
        return 0, 1, 0
    zz, yy = z * z % _P, y * y % _P
    s, m = 4 * x * yy % _P, 3 * (x - zz) * (x + zz) % _P
    nx = (m * m - 2 * s) % _P
    return nx, (m * (s - nx) - 8 * yy * yy) % _P, 2 * y * z % _P


def _add(a: _Point, b: _Point) -> _Point:
    if not a[2]:
        return b
    if not b[2]:
        return a
    za, zb = a[2] * a[2] % _P, b[2] * b[2] % _P
    ua, ub = a[0] * zb % _P, b[0] * za % _P
    sa, sb = a[1] * zb * b[2] % _P, b[1] * za * a[2] % _P
    if ua == ub:
        return _double(a) if sa == sb else (0, 1, 0)
    h, r = (ub - ua) % _P, (sb - sa) % _P
    hh = h * h % _P
    hhh, v = h * hh % _P, ua * hh % _P
    nx = (r * r - hhh - 2 * v) % _P
    return nx, (r * (v - nx) - sa * hhh) % _P, h * a[2] * b[2] % _P


def _affine(p: _Point) -> tuple[int, int]:
    inv = pow(p[2], -1, _P)
    return p[0] * inv * inv % _P, p[1] * inv * inv * inv % _P


def multiply_base(number: int) -> tuple[int, int]:
    """The public key of a private one."""
    g, out = (_G[0], _G[1], 1), (0, 1, 0)
    for bit in range(255, -1, -1):   # the same steps for every bit
        out = _double(out)
        more = _add(out, g)
        out = more if number >> bit & 1 else out
    return _affine(out)


def sign_es256(key: int, message: bytes) -> bytes:
    """r and s, 32 bytes each, as JSON Web Tokens want them."""
    e = int.from_bytes(hashlib.sha256(message).digest(), "big")
    while True:
        k = secrets.randbelow(_N - 1) + 1
        r = multiply_base(k)[0] % _N
        s = pow(k, -1, _N) * (e + r * key) % _N
        if r and s:
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _der_pair(sig: bytes) -> tuple[int, int]:
    """r and s of a DER signature."""
    if len(sig) < 8 or sig[0] != 0x30 or sig[1] != len(sig) - 2:
        raise ValueError("signature")
    out, at = [], 2
    for _ in range(2):
        if at + 2 > len(sig) or sig[at] != 2 or at + 2 + sig[at + 1] > len(sig):
            raise ValueError("signature")
        out.append(int.from_bytes(sig[at + 2:at + 2 + sig[at + 1]], "big"))
        at += 2 + sig[at + 1]
    if at != len(sig):
        raise ValueError("signature")
    return out[0], out[1]


def verify_es256(key: tuple[int, int], message: bytes, signature: bytes) -> bool:
    x, y = key
    if not (0 <= x < _P and 0 <= y < _P) or (y * y - (x * x * x - 3 * x + _B)) % _P:
        return False
    try:
        r, s = _der_pair(signature)
    except ValueError:
        return False
    if not (0 < r < _N and 0 < s < _N):
        return False
    w = pow(s, -1, _N)
    u, v = int.from_bytes(hashlib.sha256(message).digest(), "big") * w % _N, r * w % _N
    g, q = (_G[0], _G[1], 1), (x, y, 1)
    both, out = _add(g, q), (0, 1, 0)
    for bit in range(255, -1, -1):
        out = _double(out)
        pick = (u >> bit & 1, v >> bit & 1)
        if pick != (0, 0):
            out = _add(out, both if pick == (1, 1) else g if pick == (1, 0) else q)
    if not out[2]:
        return False
    inv = pow(out[2], -1, _P)
    return bool(out[0] * inv * inv % _P % _N == r)


def unb64(text: Any) -> bytes:
    """base64url without padding, as the browser's page sends it."""
    raw = str(text or "")
    if len(raw) > 4096:
        raise ValueError("too long")
    try:
        return base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("base64") from exc


def _client(raw: bytes, kind: str, challenge: str) -> str:
    """The host the browser says it was on; ValueError when it answers another question."""
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or data.get("type") != kind or not hmac.compare_digest(str(data.get("challenge")), challenge):
        raise ValueError("client data")
    where = urlsplit(str(data.get("origin") or ""))
    if where.scheme != "https" and where.hostname != "localhost" or not where.hostname:
        raise ValueError("origin")
    return where.hostname


def _confirmed(auth: bytes, host: str) -> bool:
    """The device's part names this host, and the person was there and was recognised."""
    return len(auth) >= 37 and hmac.compare_digest(auth[:32], hashlib.sha256(host.encode()).digest()) and auth[32] & 5 == 5


def read_new_key(answer: dict[str, Any], challenge: str) -> dict[str, Any]:
    """A key the browser has just made, as it is stored. ValueError when something does not fit."""
    host = _client(unb64(answer.get("client")), "webauthn.create", challenge)
    spki, name = unb64(answer.get("key")), str(answer.get("id") or "")
    if not _confirmed(unb64(answer.get("auth")), host) or not name or len(name) > 1400 or len(spki) != 91 or not spki.startswith(_SPKI):
        raise ValueError("key")
    unb64(name)
    return {"id": name, "host": host, "x": spki[27:59].hex(), "y": spki[59:].hex()}


def check_key(key: dict[str, Any], answer: dict[str, Any], challenge: str) -> bool:
    """Whether the browser's answer to the challenge was signed with this key, at the address it was made for."""
    try:
        client, auth = unb64(answer.get("client")), unb64(answer.get("auth"))
        if _client(client, "webauthn.get", challenge) != key["host"] or not _confirmed(auth, str(key["host"])):
            return False
        return verify_es256((int(key["x"], 16), int(key["y"], 16)), auth + hashlib.sha256(client).digest(), unb64(answer.get("sig")))
    except (ValueError, KeyError, TypeError):
        return False


def new_challenge() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
