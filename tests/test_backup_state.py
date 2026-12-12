import base64
import io
import json
import os
import unittest

import core.security as S
import monitor.backup_ops as B
from core.logger import setup_logger
from core.state import StateStore
from monitor.maintenance import safe_delete_orphan
from tests.helpers import encrypt_v1_payload, tmpdir

PIN = S.hash_pin("4321")
CFG = {
    "telegram": {"bot_token": "111:SECRET_TOKEN_abc", "admin_ids": [7]},
    "qbittorrent": {"url": "http://x", "password": "QBT_SECRET_PW"},
    "servers": {"profiles": [{"name": "nas", "url": "http://n", "password": "NAS_SECRET"}]},
    "security": {"pin_hash": PIN},
}
SECRETS = ["SECRET_TOKEN_abc", "QBT_SECRET_PW", "NAS_SECRET", PIN]


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.cfg = self.d / "config.json"
        self.state = self.d / "state.json"
        self.cfg.write_text(json.dumps(CFG))
        self.state.write_text(json.dumps({"language": "tr"}))

    def test_restore_validation_and_lockout(self):
        bad = {"config": {"telegram": {"bot_token": "", "admin_ids": []}, "qbittorrent": {}}}
        self.assertFalse(B.restore_full_bot_backup(bad, self.cfg, self.state)["ok"])
        good = {"config": {"telegram": {"bot_token": "1:b", "admin_ids": [9]}, "qbittorrent": {"url": "http://y"}}}
        res = B.restore_full_bot_backup(good, self.cfg, self.state, requester_id=7)
        self.assertFalse(res["ok"])
        self.assertIn("lockout", res["error"])
        res = B.restore_full_bot_backup(good, self.cfg, self.state, requester_id=9)
        self.assertTrue(res["ok"])
        self.assertEqual(json.loads((self.d / "config.json.bak").read_text())["telegram"]["admin_ids"], [7])

    def test_masked_backup_keeps_device_secrets(self):
        _fn, content = B.build_full_bot_backup(self.cfg, self.state, masked=True)
        for s in SECRETS:
            self.assertNotIn(s.encode(), content)
        parsed = B.parse_backup_document(content)
        self.assertTrue(parsed["masked"])
        self.assertTrue(B.restore_full_bot_backup(parsed, self.cfg, self.state, requester_id=7)["ok"])
        now = json.loads(self.cfg.read_text())
        self.assertEqual(now["telegram"]["bot_token"], "111:SECRET_TOKEN_abc")
        self.assertEqual(now["servers"]["profiles"][0]["password"], "NAS_SECRET")
        self.assertEqual(now["security"]["pin_hash"], PIN)

    def test_encryption_roundtrip_and_tamper(self):
        for pt in (b"", b"a", os.urandom(3000)):
            doc = encrypt_v1_payload(pt, "password123", iterations=20000)
            self.assertEqual(B.decrypt_payload(doc, "password123"), pt)
        doc = encrypt_v1_payload(b"hello", "password123", iterations=20000)
        with self.assertRaises(ValueError):
            B.decrypt_payload(doc, "wrongpass")
        ct = bytearray(base64.b64decode(doc["ciphertext"]))
        ct[0] ^= 1
        with self.assertRaises(ValueError):
            B.decrypt_payload(dict(doc, ciphertext=base64.b64encode(bytes(ct)).decode()), "password123")
        with self.assertRaises(ValueError):
            B.decrypt_payload(dict(doc, iterations=1), "password123")

    def test_encrypted_full_backup(self):
        _fn, enc = B.build_encrypted_backup(self.cfg, self.state, "correct horse")
        for s in SECRETS:
            self.assertNotIn(s.encode(), enc)
        parsed = B.parse_backup_document(enc)
        self.assertEqual(parsed["kind"], "bot_encrypted")
        with self.assertRaises(ValueError):
            B.decrypt_backup_document(parsed, "nope nope")
        inner = B.decrypt_backup_document(parsed, "correct horse")
        fresh = self.d / "fresh.json"
        fresh.write_text("{}")
        self.assertTrue(B.restore_full_bot_backup(inner, fresh, self.d / "s2.json", requester_id=7)["ok"])
        with self.assertRaises(ValueError):
            B.build_encrypted_backup(self.cfg, self.state, "short")


class StateLoggerMaintenanceTests(unittest.TestCase):
    def test_runtime_secret_redaction(self):
        secrets = ["123456:ABCDEF", "initialpass"]
        lg = setup_logger(secrets=secrets)
        buf = io.StringIO()
        lg.handlers[0].stream = buf
        secrets.append("newpass99")
        lg.info("pw=newpass99 old=initialpass")
        self.assertNotIn("newpass99", buf.getvalue())
        self.assertNotIn("initialpass", buf.getvalue())

    @unittest.skipUnless(os.name == "posix", "POSIX izinleri")
    def test_state_permissions(self):
        d = tmpdir()
        st = StateStore(d / "s.json")
        st.set("k", 1)
        self.assertEqual(os.stat(d / "s.json").st_mode & 0o777, 0o600)

    @unittest.skipUnless(os.name == "posix", "symlink")
    def test_orphan_delete_symlink_safety(self):
        d = tmpdir()
        (d / "active").mkdir()
        (d / "active" / "f").write_text("x")
        os.symlink(d / "active", d / "link")
        ok, err = safe_delete_orphan(str(d), str(d / "link"))
        self.assertTrue(ok, err)
        self.assertTrue((d / "active" / "f").exists())
        self.assertFalse(safe_delete_orphan(str(d), str(d / "active" / "f"))[0])
        self.assertFalse(safe_delete_orphan(str(d), "/etc/passwd")[0])


if __name__ == "__main__":
    unittest.main()
