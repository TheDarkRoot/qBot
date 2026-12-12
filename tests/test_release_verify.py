"""Signed release verification: Ed25519, SSHSIG, git tags and the updater integration."""

import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from core import release_verify as rv
from tests import sigtools as st
from tests.helpers import tmpdir

RFC_SECRET = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
RFC_PUBLIC = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
RFC_SIG = bytes.fromhex(
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
)
KEY_A = bytes(range(32))
KEY_B = bytes(range(1, 33))


class Ed25519Tests(unittest.TestCase):
    def test_rfc8032_vector(self):
        self.assertTrue(rv.ed25519_verify(RFC_PUBLIC, b"", RFC_SIG))
        self.assertFalse(rv.ed25519_verify(RFC_PUBLIC, b"x", RFC_SIG))
        bad = bytearray(RFC_SIG)
        bad[5] ^= 1
        self.assertFalse(rv.ed25519_verify(RFC_PUBLIC, b"", bytes(bad)))
        # the test signer must produce exactly the RFC's (deterministic) signature too
        self.assertEqual(st.public_key(RFC_SECRET), RFC_PUBLIC)
        self.assertEqual(st.sign(RFC_SECRET, b""), RFC_SIG)

    def test_rejects_malformed(self):
        self.assertFalse(rv.ed25519_verify(b"\x00" * 31, b"", RFC_SIG))
        self.assertFalse(rv.ed25519_verify(RFC_PUBLIC, b"", RFC_SIG[:63]))
        high_s = RFC_SIG[:32] + (int.from_bytes(RFC_SIG[32:], "little") + rv._L).to_bytes(32, "little")
        self.assertFalse(rv.ed25519_verify(RFC_PUBLIC, b"", high_s))  # malleability protection

    def test_cross_check_with_cryptography(self):
        try:
            from cryptography.hazmat.primitives.asymmetric import ed25519
        except BaseException as exc:  # broken installs may raise pyo3 PanicException (a BaseException)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            self.skipTest(f"cryptography kullanilamiyor: {type(exc).__name__}")
        for i in range(10):
            k = ed25519.Ed25519PrivateKey.generate()
            msg = os.urandom(i * 13)
            pub = k.public_key().public_bytes_raw()
            sig = k.sign(msg)
            self.assertTrue(rv.ed25519_verify(pub, msg, sig))
            self.assertFalse(rv.ed25519_verify(pub, msg + b"!", sig))


class AllowedSignersTests(unittest.TestCase):
    def test_parsing(self):
        f = tmpdir() / "allowed_signers"
        pa, pb = st.public_key(KEY_A), st.public_key(KEY_B)
        f.write_text("\n".join([
            "# yorum",
            st.signer_line(pa),
            st.signer_line(pb).replace('namespaces="git"', 'namespaces="file"'),  # git not allowed
            "dev@x ssh-rsa AAAAB3NzaC1yc2E bad",
            "garbage line",
        ]))
        self.assertEqual(rv.load_allowed_signers(f), [st.key_blob(pa)])
        self.assertEqual(rv.load_allowed_signers(tmpdir() / "yok"), [])
        self.assertTrue(rv.fingerprint(st.key_blob(pa)).startswith("SHA256:"))


@unittest.skipUnless(shutil.which("git"), "git gerekir")
class TagVerificationTests(unittest.TestCase):
    def setUp(self):
        self.base = tmpdir()
        self.env = dict(os.environ, HOME=str(self.base), GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        self.repo = self.base / "r"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "a.txt").write_text("1")
        self.git("add", "-A")
        self.git("commit", "-qm", "one")
        self.signers = self.base / "allowed_signers"
        self.signers.write_text(st.signer_line(st.public_key(KEY_A)) + "\n")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], env=self.env, check=True, capture_output=True)

    def verify(self, tag):
        return rv.verify_repo_tag(str(self.repo), tag, self.signers)

    def test_valid_signature(self):
        st.make_signed_tag(self.repo, "v1.0.0", KEY_A, self.env)
        code, msg = self.verify("v1.0.0")
        self.assertEqual(code, rv.EXIT_OK, msg)
        self.assertIn("signed by SHA256:", msg)

    def test_unsigned_tags(self):
        self.git("tag", "v1.0.1")
        self.assertEqual(self.verify("v1.0.1")[0], rv.EXIT_UNSIGNED)
        self.git("tag", "-a", "v1.0.2", "-m", "annotated but unsigned")
        self.assertEqual(self.verify("v1.0.2")[0], rv.EXIT_UNSIGNED)

    def test_wrong_key_tamper_rename_namespace(self):
        st.make_signed_tag(self.repo, "v2.0.0", KEY_B, self.env)
        code, msg = self.verify("v2.0.0")
        self.assertEqual(code, rv.EXIT_BAD)
        self.assertIn("unknown key", msg)
        st.make_signed_tag(self.repo, "v2.0.1", KEY_A, self.env, tamper=True)
        self.assertEqual(self.verify("v2.0.1")[0], rv.EXIT_BAD)
        # presenting an old, validly signed tag object under a new name
        sha = st.make_signed_tag(self.repo, "v2.0.2", KEY_A, self.env)
        self.git("update-ref", "refs/tags/v9.9.9", sha)
        code, msg = self.verify("v9.9.9")
        self.assertEqual(code, rv.EXIT_BAD)
        self.assertIn("named", msg)
        st.make_signed_tag(self.repo, "v2.0.3", KEY_A, self.env, namespace=b"file")
        self.assertEqual(self.verify("v2.0.3")[0], rv.EXIT_BAD)

    def test_offline_recovery_key(self):
        """A second, offline key in allowed_signers can sign a release when the primary key is lost."""
        recovery = st.signer_line(st.public_key(KEY_B), "recovery@example.com")
        self.signers.write_text(st.signer_line(st.public_key(KEY_A)) + "\n" + recovery + "\n")
        st.make_signed_tag(self.repo, "v5.0.0", KEY_B, self.env)
        code, msg = self.verify("v5.0.0")
        self.assertEqual(code, rv.EXIT_OK, msg)
        self.assertIn(rv.fingerprint(st.key_blob(st.public_key(KEY_B))), msg)
        st.make_signed_tag(self.repo, "v5.0.1", KEY_A, self.env)
        self.assertEqual(self.verify("v5.0.1")[0], rv.EXIT_OK)

    def test_not_configured(self):
        st.make_signed_tag(self.repo, "v3.0.0", KEY_A, self.env)
        self.signers.write_text("# anahtar yok\n")
        self.assertEqual(self.verify("v3.0.0")[0], rv.EXIT_NOT_CONFIGURED)

    def test_cli_exit_codes(self):
        st.make_signed_tag(self.repo, "v4.0.0", KEY_A, self.env)
        root = Path(__file__).resolve().parent.parent
        run = lambda tag: subprocess.run(["python3", "-B", "-m", "core.release_verify", str(self.repo), tag, str(self.signers)],
                                         cwd=root, capture_output=True, text=True, env=self.env)
        self.assertEqual(run("v4.0.0").returncode, 0)
        self.assertEqual(run("v-yok").returncode, rv.EXIT_BAD)


@unittest.skipUnless(shutil.which("git") and shutil.which("ssh-keygen"), "gercek git + ssh-keygen gerekir (CI'da calisir)")
class RealGitSshSigningInterop(unittest.TestCase):
    def test_git_tag_s_with_ssh_key_is_accepted(self):
        base = tmpdir()
        env = dict(os.environ, HOME=str(base), GIT_CONFIG_NOSYSTEM="1",
                   GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        ver = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout
        m = re.search(r"(\d+)\.(\d+)", ver)
        if not m or (int(m.group(1)), int(m.group(2))) < (2, 34):
            self.skipTest("git >= 2.34 gerekir")
        key = base / "release_key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "qbot", "-f", str(key)], check=True)
        repo = base / "r"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=env, check=True, capture_output=True)
        g("init", "-q")
        (repo / "x").write_text("1")
        g("add", "-A")
        g("commit", "-qm", "c")
        g("-c", "gpg.format=ssh", "-c", f"user.signingkey={key}.pub", "tag", "-s", "v5.0.0", "-m", "qBot v5.0.0")
        signers = base / "allowed_signers"
        signers.write_text("t@t namespaces=\"git\" " + (base / "release_key.pub").read_text())
        code, msg = rv.verify_repo_tag(str(repo), "v5.0.0", signers)
        self.assertEqual(code, rv.EXIT_OK, msg)
        # git's own verification must give the same result
        g("-c", f"gpg.ssh.allowedSignersFile={signers}", "tag", "-v", "v5.0.0")
