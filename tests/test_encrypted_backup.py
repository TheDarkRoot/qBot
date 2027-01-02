"""Encrypted and weekly backups."""

from __future__ import annotations

import json
import threading
import unittest
from unittest import mock

from tests.helpers import bare_router, encrypt_v1_payload, press, tmpdir


class BackupCryptoTests(unittest.TestCase):
    META = {"app_version": "2.28.0", "exported_at": "2026-12-12 03:00:00"}

    def setUp(self) -> None:
        import core.backup_crypto as BC

        self.BC = BC
        # keep the tests fast: the weakest ladder step (8 MiB) still exercises the real scrypt path
        self._p = mock.patch.object(BC, "choose_kdf", lambda available=None, use_scrypt=None: {"name": "scrypt", "log2n": 13, "r": 8, "p": 10})
        self._p.start()
        self.addCleanup(self._p.stop)

    def test_roundtrip_wrong_password_and_tampering(self) -> None:
        BC = self.BC
        doc = BC.encrypt_document(b"secret config", self.META, password="correct horse")
        self.assertEqual(doc["format"], BC.FORMAT_V2)
        self.assertEqual(len(BC._unb64(doc["kdf"]["salt"])), 32)
        self.assertEqual(len(BC._unb64(doc["nonce"])), 32)
        self.assertEqual(len(doc["mac"]), 128)
        self.assertEqual(BC.decrypt_document(doc, "correct horse"), b"secret config")
        with self.assertRaises(BC.BackupCryptoError):
            BC.decrypt_document(doc, "wrong horse!")
        for field, value in (("app_version", "9.9.9"), ("exported_at", "x"), ("nonce", BC._b64(b"\x00" * 32)),
                             ("ciphertext", BC._b64(b"Xecret config"))):
            with self.assertRaises(BC.BackupCryptoError, msg=field):
                BC.decrypt_document(dict(doc, **{field: value}), "correct horse")
        with self.assertRaises(BC.BackupCryptoError):
            BC.decrypt_document(dict(doc, kdf=dict(doc["kdf"], p=9)), "correct horse")
        with self.assertRaises(BC.BackupCryptoError):
            BC.decrypt_document(dict(doc, mac="zz"), "correct horse")
        with self.assertRaises(BC.BackupCryptoError):
            BC.encrypt_document(b"x", self.META, password="short")

    def test_parameters_are_bounded_before_any_work(self) -> None:
        BC = self.BC
        doc = BC.encrypt_document(b"x", self.META, password="correct horse")
        for kdf in ({"name": "scrypt", "log2n": 25, "r": 8, "p": 1}, {"name": "scrypt", "log2n": 20, "r": 32, "p": 16},
                    {"name": "pbkdf2_sha512", "iterations": 10**9}, {"name": "argon9"}, {"name": "scrypt"}):
            bad = dict(doc, kdf=dict(kdf, salt=doc["kdf"]["salt"]))
            with mock.patch("hashlib.scrypt", side_effect=AssertionError("must not run")), \
                    mock.patch("hashlib.pbkdf2_hmac", side_effect=AssertionError("must not run")):
                with self.assertRaises(BC.BackupCryptoError, msg=str(kdf)):
                    BC.decrypt_document(bad, "correct horse")

    def test_memory_aware_ladder_and_insufficient_memory(self) -> None:
        BC = self.BC
        self._p.stop()
        self.assertEqual(BC.choose_kdf(available=8 << 30, use_scrypt=True)["log2n"], 17)
        self.assertEqual(BC.choose_kdf(available=150 << 20, use_scrypt=True), {"name": "scrypt", "log2n": 16, "r": 8, "p": 2})
        self.assertEqual(BC.choose_kdf(available=70 << 20, use_scrypt=True)["log2n"], 15)
        self.assertEqual(BC.choose_kdf(available=10 << 20, use_scrypt=True)["name"], "pbkdf2_sha512")
        self.assertEqual(BC.choose_kdf(use_scrypt=False), {"name": "pbkdf2_sha512", "iterations": 600_000})
        self._p.start()
        doc = BC.encrypt_document(b"x", self.META, password="correct horse")
        with mock.patch.object(BC, "mem_available", return_value=1 << 20):
            with self.assertRaises(BC.InsufficientMemoryError):
                BC.decrypt_document(doc, "correct horse")
        self.assertIn("MiB", BC.describe_kdf({"name": "scrypt", "log2n": 17, "r": 8, "p": 1}))
        self.assertIn("600,000", BC.describe_kdf({"name": "pbkdf2_sha512", "iterations": 600_000}))

    def test_pbkdf2_fallback_and_unicode_passwords(self) -> None:
        BC = self.BC
        with mock.patch.object(BC, "choose_kdf", lambda *a, **k: {"name": "pbkdf2_sha512", "iterations": 100_000}):
            doc = BC.encrypt_document(b"data", self.META, password="Şifre-güçlü")
        decomposed = "Şifre-güçlü"  # the same password typed with combining marks
        self.assertEqual(BC.decrypt_document(doc, decomposed), b"data")

    def test_key_record_for_automatic_backups(self) -> None:
        BC = self.BC
        record = BC.make_key_record("correct horse")
        self.assertTrue(record.startswith("v2$"))
        self.assertNotIn("correct", record)
        docs = [BC.encrypt_document(b"weekly", self.META, key_record=record) for _ in range(2)]
        self.assertNotEqual(docs[0]["nonce"], docs[1]["nonce"])
        self.assertEqual(docs[0]["kdf"], docs[1]["kdf"])
        for doc in docs:
            self.assertEqual(BC.decrypt_document(doc, "correct horse"), b"weekly")
        with self.assertRaises(BC.BackupCryptoError):
            BC.parse_key_record("v1$x$y$z")
        with self.assertRaises(BC.BackupCryptoError):
            BC.make_key_record("short")

    def test_backup_files_v2_and_v1_compatibility(self) -> None:
        import monitor.backup_ops as B

        d = tmpdir()
        cfg = d / "config.json"
        cfg.write_text(json.dumps({"telegram": {"bot_token": "1:SECRET", "admin_ids": [7]}, "qbittorrent": {"url": "http://x", "password": "pw"},
                                   "auto_backup": {"key": "v2$abc"}, "heartbeat": {"url": "https://hc.example/ping/uuid"}}))
        state = d / "state.json"
        state.write_text("{}")
        _fn, content = B.build_encrypted_backup(cfg, state, "correct horse", app_version="2.28.0")
        self.assertNotIn(b"SECRET", content)
        parsed = B.parse_backup_document(content)
        self.assertEqual(parsed["kind"], "bot_encrypted")
        self.assertEqual(json.loads(content)["format"], "qbot_encrypted_backup_v2")
        inner = B.decrypt_backup_document(parsed, "correct horse")
        self.assertEqual(inner["config"]["telegram"]["bot_token"], "1:SECRET")
        v1 = {"format": B.ENCRYPTED_BACKUP_FORMAT, "app_version": "2.20.0", "exported_at": "-"}
        v1.update(encrypt_v1_payload(json.dumps({"format": B.FULL_BACKUP_FORMAT, "config": inner["config"], "state": {}}).encode(), "old password", iterations=20_000))
        old = B.parse_backup_document(json.dumps(v1).encode())
        self.assertEqual(B.decrypt_backup_document(old, "old password")["kind"], "bot_full")
        masked, count = B.mask_secrets(json.loads(cfg.read_text()))
        self.assertEqual((masked["auto_backup"]["key"], masked["heartbeat"]["url"]), (B.MASK, B.MASK))
        self.assertGreaterEqual(count, 4)


class WeeklyBackupTests(unittest.TestCase):
    def setUp(self) -> None:
        import core.backup_crypto as BC

        p = mock.patch.object(BC, "choose_kdf", lambda available=None, use_scrypt=None: {"name": "scrypt", "log2n": 13, "r": 8, "p": 10})
        p.start()
        self.addCleanup(p.stop)

    def test_due_once_on_the_weekday_and_decryptable(self) -> None:
        from datetime import datetime

        import monitor.backup_ops as B
        from core.automation import AutomationService
        from core.backup_crypto import make_key_record
        from core.state import StateStore
        from tests.helpers import FakeTG, translator

        d = tmpdir()
        (d / "config.json").write_text(json.dumps({"telegram": {"bot_token": "1:TOKEN", "admin_ids": [1]}, "qbittorrent": {"url": "http://x"}}))
        (d / "state.json").write_text("{}")
        state = StateStore(d / "state.json")
        tg = FakeTG()
        record = make_key_record("weekly password")
        auto = AutomationService(mock.Mock(), tg, translator(), [1], threading.Event(), state=state, config_path=d / "config.json",
                                 auto_backup_cfg={"enabled": True, "weekday": 6, "time": "04:30", "key": record})
        auto._check_auto_backup_once(datetime(2026, 12, 13, 4, 0))   # Sunday, too early
        auto._check_auto_backup_once(datetime(2026, 12, 12, 5, 0))   # Saturday
        self.assertEqual(tg.docs, [])
        auto._check_auto_backup_once(datetime(2026, 12, 13, 4, 31))
        auto._check_auto_backup_once(datetime(2026, 12, 13, 9, 0))   # once a day
        self.assertEqual(len(tg.docs), 1)
        doc = tg.docs[0]
        self.assertTrue(doc["filename"].startswith("qbot_weekly_backup_"))
        self.assertNotIn(b"TOKEN", doc["content"])
        inner = B.decrypt_backup_document(B.parse_backup_document(doc["content"]), "weekly password")
        self.assertEqual(inner["config"]["telegram"]["bot_token"], "1:TOKEN")

    def test_panel_sets_key_without_storing_the_password(self) -> None:
        from tests.helpers import consume

        cfg = tmpdir() / "config.json"
        cfg.write_text("{}")
        r = bare_router(cfg)
        r._run_bg = lambda fn, *a, **k: fn(*a)
        press(r, "ab:tg")
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls), "needs a password first")
        press(r, "ab:pw")
        self.assertTrue(consume(r, "ab:pw", "short"))
        self.assertTrue(consume(r, "ab:pw", "a long backup password"))
        saved = json.loads(cfg.read_text())["auto_backup"]
        self.assertTrue(saved["enabled"])
        self.assertTrue(saved["key"].startswith("v2$"))
        self.assertNotIn("long backup", cfg.read_text())
        self.assertTrue(consume(r, "ab:tm", "5:05"))
        self.assertEqual(json.loads(cfg.read_text())["auto_backup"]["time"], "05:05")
        press(r, "ab:dy")
        self.assertEqual(json.loads(cfg.read_text())["auto_backup"]["weekday"], 0)


if __name__ == "__main__":
    unittest.main()
