import os
import re
import unittest
from unittest import mock

import core.security as S
from tests.helpers import tmpdir


class CommandPolicyTests(unittest.TestCase):
    def setUp(self):
        self.dir = str(tmpdir() / "init.d")
        os.makedirs(self.dir)
        open(os.path.join(self.dir, "S89qbittorrent"), "w").close()
        self.patches = [
            mock.patch.object(S, "_INIT_DIR", self.dir),
            mock.patch.object(S, "_INIT_RE", re.compile(rf"^{re.escape(self.dir)}/S\d{{2}}[A-Za-z0-9._-]+$")),
        ]
        for p in self.patches:
            p.start()
        S.configure_command_policy(False)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        S.configure_command_policy(False)

    def test_allowed(self):
        cmd = f"{self.dir}/S89qbittorrent restart"
        self.assertEqual(S.safe_command_argv(cmd), [f"{self.dir}/S89qbittorrent", "restart"])
        self.assertEqual(S.safe_command_argv("systemctl restart qbittorrent-nox")[0], "systemctl")

    def test_rejected(self):
        for bad in [
            "rm -rf /",
            f"{self.dir}/S89qbittorrent restart; reboot",
            f"{self.dir}/S89qbittorrent stop",
            f"{self.dir}/S00missing restart",
            "sh -c 'reboot'",
            "systemctl restart 'a;b'",
            "",
        ]:
            with self.subTest(cmd=bad), self.assertRaises(ValueError):
                S.safe_command_argv(bad)

    def test_custom_allowed_only_via_config(self):
        S.configure_command_policy(True)
        self.assertEqual(S.safe_command_argv("echo hi"), ["echo", "hi"])

    def test_list_services(self):
        self.assertEqual(S.list_init_services(), [f"{self.dir}/S89qbittorrent"])


class PinTests(unittest.TestCase):
    def test_hash_and_verify(self):
        h = S.hash_pin("1234")
        self.assertTrue(S.verify_pin("1234", h))
        self.assertFalse(S.verify_pin("1235", h))
        self.assertFalse(S.verify_pin("1234", "garbage"))

    def test_fallback_matches_pbkdf2(self):
        import hashlib

        ref = hashlib.pbkdf2_hmac("sha256", b"1234", b"s" * 16, 500)
        with mock.patch.object(hashlib, "pbkdf2_hmac", side_effect=AttributeError):
            self.assertEqual(S._derive("1234", b"s" * 16, 500), ref)

    def test_lockout_and_grace(self):
        g = S.PinGuard(S.hash_pin("4321"), grace_min=5, max_attempts=3, lock_min=15)
        self.assertFalse(g.is_unlocked(1))
        self.assertEqual(g.check(1, "0000"), ("wrong", 2))
        self.assertEqual(g.check(1, "0000"), ("wrong", 1))
        self.assertEqual(g.check(1, "0000")[0], "locked")
        self.assertEqual(g.check(1, "4321")[0], "locked")
        self.assertEqual(g.check(2, "4321"), ("ok", 0))
        self.assertTrue(g.is_unlocked(2))

    def test_format(self):
        self.assertTrue(S.is_valid_pin_format("123456"))
        self.assertTrue(S.is_valid_pin_format("123456789012"))
        self.assertFalse(S.is_valid_pin_format("1234"))          # new PINs: 6-12 digits
        self.assertFalse(S.is_valid_pin_format("1234567890123"))
        self.assertFalse(S.is_valid_pin_format("12ab56"))
        self.assertTrue(S.verify_pin("1234", S.hash_pin("1234")))   # older 4-digit PINs still work

    def test_critical_callbacks(self):
        self.assertTrue(S.is_critical_callback(["up", "go"]))
        self.assertTrue(S.is_critical_callback(["cf", "in", "pass"]))
        self.assertTrue(S.is_critical_callback(["bk", "fe"]))
        self.assertTrue(S.is_critical_callback(["pf", "ssl", "0"]))
        self.assertFalse(S.is_critical_callback(["cf", "in", "path"]))
        self.assertFalse(S.is_critical_callback(["bk", "fb"]))
        self.assertFalse(S.is_critical_callback(["st"]))


class AuditTests(unittest.TestCase):
    def test_record_and_tail(self):
        path = tmpdir() / "logs" / "audit.log"
        a = S.AuditLog(path)
        a.record(7, "up:go", "ok", "detail | with pipe")
        lines = a.tail(5)
        self.assertEqual(len(lines), 1)
        self.assertIn("uid=7 | up:go | ok", lines[0])
        if os.name == "posix":
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
