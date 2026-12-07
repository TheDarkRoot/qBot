"""Testler icin Ed25519 imzalama ve SSH imzali git etiketi uretimi (RFC 8032 referans, saf Python).

Dogrulayici (core/release_verify.py) ile ayni matematigi paylasir; bu yuzden bagimsiz kanit icin
testlerde ayrica RFC 8032 test vektoru, cryptography capraz kontrolu ve gercek git+ssh-keygen kullanilir.
"""

import base64
import hashlib
import struct
import subprocess

from core import release_verify as rv


def _compress(pt):
    zinv = pow(pt[2], rv._P - 2, rv._P)
    x, y = pt[0] * zinv % rv._P, pt[1] * zinv % rv._P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _expand(secret: bytes):
    h = hashlib.sha512(secret).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(secret: bytes) -> bytes:
    a, _ = _expand(secret)
    return _compress(rv._point_mul(a, rv._G))


def sign(secret: bytes, msg: bytes) -> bytes:
    a, prefix = _expand(secret)
    pub = _compress(rv._point_mul(a, rv._G))
    r = int.from_bytes(hashlib.sha512(prefix + msg).digest(), "little") % rv._L
    rs = _compress(rv._point_mul(r, rv._G))
    h = int.from_bytes(hashlib.sha512(rs + pub + msg).digest(), "little") % rv._L
    return rs + int.to_bytes((r + h * a) % rv._L, 32, "little")


def s(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def key_blob(pub: bytes) -> bytes:
    return s(b"ssh-ed25519") + s(pub)


def signer_line(pub: bytes, email: str = "dev@example.com") -> str:
    return f'{email} namespaces="git" ssh-ed25519 {base64.b64encode(key_blob(pub)).decode()} test'


def sshsig(secret: bytes, payload: bytes, namespace: bytes = b"git", hash_alg: bytes = b"sha512") -> bytes:
    digest = (hashlib.sha512 if hash_alg == b"sha512" else hashlib.sha256)(payload).digest()
    signed = b"SSHSIG" + s(namespace) + s(b"") + s(hash_alg) + s(digest)
    sig = sign(secret, signed)
    blob = b"SSHSIG" + struct.pack(">I", 1) + s(key_blob(public_key(secret))) + s(namespace) + s(b"") + s(hash_alg)
    blob += s(s(b"ssh-ed25519") + s(sig))
    b64 = base64.b64encode(blob).decode()
    lines = [b64[i:i + 70] for i in range(0, len(b64), 70)]
    return ("-----BEGIN SSH SIGNATURE-----\n" + "\n".join(lines) + "\n-----END SSH SIGNATURE-----\n").encode()


def make_signed_tag(repo, name: str, secret: bytes, env=None, *, commit: str = "HEAD", tag_header: str = "",
                    tamper: bool = False, namespace: bytes = b"git") -> str:
    """repo'da SSH imzali bir annotated etiket olusturur (git tag -s ile ayni bicim); nesne SHA'sini dondurur."""
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", f"{commit}^{{commit}}"], capture_output=True,
                         text=True, check=True, env=env).stdout.strip()
    payload = (f"object {sha}\ntype commit\ntag {tag_header or name}\n"
               f"tagger Test <t@t> 1700000000 +0000\n\nqBot {name}\n").encode()
    obj = payload + sshsig(secret, payload, namespace=namespace)
    if tamper:
        obj = obj.replace(b"qBot ", b"qB0t ", 1)
    tag_sha = subprocess.run(["git", "-C", str(repo), "mktag"], input=obj, capture_output=True, check=True,
                             env=env).stdout.decode().strip()
    subprocess.run(["git", "-C", str(repo), "update-ref", f"refs/tags/{name}", tag_sha], check=True, env=env)
    return tag_sha
