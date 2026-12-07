"""Imzali surum dogrulamasi (v2.23.0) - yalnizca Python standart kutuphanesi.

Git'in SSH imzali etiketlerini (``git tag -s`` + ``gpg.format=ssh``, Ed25519) dogrular:

1. ``git cat-file tag <etiket>`` ile etiket nesnesi okunur; sondaki
   ``-----BEGIN SSH SIGNATURE-----`` blogu imza, oncesi imzalanan veridir.
2. SSHSIG blogu (OpenSSH PROTOCOL.sshsig) cozulur: ad alani ``git`` olmali, imzalayan anahtar
   ``deploy/allowed_signers`` dosyasindaki anahtarlardan biri olmali.
3. Ed25519 imzasi RFC 8032'deki referans algoritmayla dogrulanir.
4. Etiket nesnesindeki ``tag`` adi istenen etiketle, ``object`` ise etiketin isaret ettigi
   commit ile ayni olmali (eski imzali bir etiketin baska adla sunulmasi engellenir).

Guven kaynagi, KURULU (guvenilen) surumdeki ``deploy/allowed_signers`` dosyasidir; guncelleyici
yeni surume gecmeden once bu dosyayla dogrular. Anahtar degisimi ancak eski anahtarla imzalanmis
bir surumle yapilabilir.

Komut satiri:  python3 -m core.release_verify <depo_dizini> <etiket> <allowed_signers>
Cikis kodu: 0 gecerli imza, 1 gecersiz/yanlis anahtar, 2 imzasiz, 3 dogrulama yapilandirilmamis.
"""

from __future__ import annotations

import base64
import hashlib
import struct
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SIG_BEGIN = b"-----BEGIN SSH SIGNATURE-----"
SIG_END = b"-----END SSH SIGNATURE-----"
NAMESPACE = b"git"

EXIT_OK, EXIT_BAD, EXIT_UNSIGNED, EXIT_NOT_CONFIGURED = 0, 1, 2, 3


class VerifyError(Exception):
    """Imza dogrulanamadi; mesaj kullaniciya gosterilir."""


# ---------------------------------------------------------------------------
# Ed25519 dogrulama (RFC 8032, bolum 6'daki referans kod)
# ---------------------------------------------------------------------------

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)

Point = Tuple[int, int, int, int]


def _point_add(a: Point, b: Point) -> Point:
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _point_mul(s: int, pt: Point) -> Point:
    q: Point = (0, 1, 1, 0)  # notr eleman
    while s > 0:
        if s & 1:
            q = _point_add(q, pt)
        pt = _point_add(pt, pt)
        s >>= 1
    return q


def _point_equal(a: Point, b: Point) -> bool:
    if (a[0] * b[2] - b[0] * a[2]) % _P != 0:
        return False
    return (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _recover_x(y: int, sign: int) -> Optional[int]:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _point_decompress(s: bytes) -> Optional[Point]:
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0) or 0  # sabit taban noktasi (her zaman var); modul yuklenirken bir kez
_G: Point = (_GX, _GY, 1, _GX * _GY % _P)


def ed25519_verify(public: bytes, msg: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    a_pt = _point_decompress(public)
    r_pt = _point_decompress(signature[:32])
    if a_pt is None or r_pt is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public + msg).digest(), "little") % _L
    return _point_equal(_point_mul(s, _G), _point_add(r_pt, _point_mul(h, a_pt)))


# ---------------------------------------------------------------------------
# SSH bicimleri
# ---------------------------------------------------------------------------

def _read_string(buf: bytes, pos: int) -> Tuple[bytes, int]:
    if pos + 4 > len(buf):
        raise VerifyError("truncated SSH data")
    (n,) = struct.unpack(">I", buf[pos:pos + 4])
    pos += 4
    if pos + n > len(buf):
        raise VerifyError("truncated SSH data")
    return buf[pos:pos + n], pos + n


def _ssh_string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _ed25519_from_blob(blob: bytes) -> bytes:
    kind, pos = _read_string(blob, 0)
    if kind != b"ssh-ed25519":
        raise VerifyError(f"unsupported key type {kind.decode('ascii', 'replace')} (only ssh-ed25519)")
    pub, pos = _read_string(blob, pos)
    if len(pub) != 32 or pos != len(blob):
        raise VerifyError("malformed ed25519 key")
    return pub


def fingerprint(blob: bytes) -> str:
    """ssh-keygen -l ile ayni bicim: SHA256:<base64, dolgusuz>."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")


def load_allowed_signers(path: Path) -> List[bytes]:
    """allowed_signers dosyasindaki ssh-ed25519 anahtar bloklari (ad alani git'e izin verenler)."""
    keys: List[bytes] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return keys
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if "ssh-ed25519" not in parts:
            continue
        i = parts.index("ssh-ed25519")
        namespaces = [o.split("=", 1)[1].strip('"') for o in parts[1:i] if o.startswith("namespaces=")]
        if namespaces and "git" not in namespaces[0].split(","):
            continue
        try:
            blob = base64.b64decode(parts[i + 1], validate=True)
            _ed25519_from_blob(blob)
        except (IndexError, ValueError, VerifyError):
            continue
        keys.append(blob)
    return keys


def split_signed_tag(raw: bytes) -> Tuple[bytes, Optional[bytes]]:
    """Etiket nesnesini (imzalanan veri, zirhli imza) olarak ayirir."""
    idx = raw.rfind(SIG_BEGIN)
    if idx < 0:
        return raw, None
    return raw[:idx], raw[idx:]


def parse_sshsig(armored: bytes) -> Tuple[bytes, bytes, bytes, bytes]:
    """(imzalayan anahtar blogu, ad alani, ozet algoritmasi, ed25519 imzasi)."""
    body = armored.strip()
    if not body.startswith(SIG_BEGIN) or SIG_END not in body:
        raise VerifyError("signature block is not an SSH signature")
    b64 = b"".join(body[len(SIG_BEGIN):body.index(SIG_END)].split())
    try:
        blob = base64.b64decode(b64, validate=True)
    except ValueError as exc:
        raise VerifyError("signature is not valid base64") from exc
    if blob[:6] != b"SSHSIG":
        raise VerifyError("missing SSHSIG magic")
    if len(blob) < 10 or struct.unpack(">I", blob[6:10])[0] != 1:
        raise VerifyError("unsupported SSHSIG version")
    pos = 10
    pubkey, pos = _read_string(blob, pos)
    namespace, pos = _read_string(blob, pos)
    _reserved, pos = _read_string(blob, pos)
    hash_alg, pos = _read_string(blob, pos)
    sig_wrapped, pos = _read_string(blob, pos)
    kind, spos = _read_string(sig_wrapped, 0)
    if kind != b"ssh-ed25519":
        raise VerifyError("only ssh-ed25519 signatures are supported")
    sig, _ = _read_string(sig_wrapped, spos)
    return pubkey, namespace, hash_alg, sig


def verify_tag_object(raw: bytes, allowed: List[bytes], expected_tag: str = "", expected_object: str = "") -> str:
    """Gecerliyse imzalayan anahtarin parmak izini dondurur; degilse VerifyError."""
    payload, armored = split_signed_tag(raw)
    if armored is None:
        raise VerifyError("tag is not signed")
    headers: Dict[bytes, str] = {}
    for line in payload.split(b"\n\n", 1)[0].split(b"\n"):
        key, _, val = line.partition(b" ")
        headers.setdefault(key, val.decode("utf-8", "replace"))
    if expected_tag and headers.get(b"tag") != expected_tag:
        raise VerifyError(f"tag object is named {headers.get(b'tag')!r}, expected {expected_tag!r}")
    if expected_object and headers.get(b"object") != expected_object:
        raise VerifyError("tag object points to a different commit")
    pubkey, namespace, hash_alg, sig = parse_sshsig(armored)
    if namespace != NAMESPACE:
        raise VerifyError("signature namespace is not 'git'")
    if pubkey not in allowed:
        raise VerifyError(f"signed by an unknown key ({fingerprint(pubkey)})")
    if hash_alg == b"sha512":
        digest = hashlib.sha512(payload).digest()
    elif hash_alg == b"sha256":
        digest = hashlib.sha256(payload).digest()
    else:
        raise VerifyError("unsupported signature hash")
    signed = b"SSHSIG" + _ssh_string(namespace) + _ssh_string(b"") + _ssh_string(hash_alg) + _ssh_string(digest)
    if not ed25519_verify(_ed25519_from_blob(pubkey), signed, sig):
        raise VerifyError("signature does not match (tag was modified or signed with another key)")
    return fingerprint(pubkey)


def _git(repo: str, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", repo, *args], capture_output=True, timeout=30, check=False)
    if proc.returncode != 0:
        raise VerifyError((proc.stderr.decode("utf-8", "replace").strip() or "git failed")[:150])
    return proc.stdout


def verify_repo_tag(repo: str, tag: str, signers_file: Path) -> Tuple[int, str]:
    allowed = load_allowed_signers(signers_file)
    if not allowed:
        return EXIT_NOT_CONFIGURED, "release signing is not configured (no key in deploy/allowed_signers)"
    try:
        if _git(repo, "cat-file", "-t", f"refs/tags/{tag}").strip() != b"tag":
            return EXIT_UNSIGNED, f"{tag} is a lightweight tag (not signed)"
        raw = _git(repo, "cat-file", "tag", f"refs/tags/{tag}")
        commit = _git(repo, "rev-parse", f"refs/tags/{tag}^{{commit}}").decode().strip()
        fp = verify_tag_object(raw, allowed, expected_tag=tag, expected_object=commit)
    except VerifyError as exc:
        code = EXIT_UNSIGNED if "not signed" in str(exc) else EXIT_BAD
        return code, f"{tag}: {exc}"
    return EXIT_OK, f"{tag} signed by {fp}"


def main(argv: List[str]) -> int:
    if len(argv) != 4:
        print("usage: python3 -m core.release_verify <repo> <tag> <allowed_signers>")
        return 64
    code, msg = verify_repo_tag(argv[1], argv[2], Path(argv[3]))
    print(msg)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
