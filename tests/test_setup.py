"""Tests for the autonomous setup wizard (setup.py) and the setup summary."""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

import setup as W
from core.state import StateStore
from tests.helpers import bare_router, tmpdir

QBT_CONF = r"""[Preferences]
Session\DefaultSavePath=/tmp/mnt/bfee1e76/Downloads/
WebUI\Port=9080
WebUI\Username=darkroot
WebUI\LocalHostAuth=false
"""

MOUNTS = """/dev/sda2 /opt ext4 rw,noatime 0 0
/dev/sdb1 /tmp/mnt/bfee1e76 ext4 rw,noatime 0 0
/dev/sda2 /tmp/mnt/aaaa1111 ext4 rw,noatime 0 0
tmpfs /tmp tmpfs rw 0 0
"""

ENTWARE_INIT = """#!/bin/sh

ENABLED=yes
PROCS=qbittorrent-nox
ARGS="--profile=/opt/etc"
PREARGS=""
DESC=$PROCS
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

. /opt/etc/init.d/rc.func
"""


class DetectionTests(unittest.TestCase):
    def test_parse_qbt_conf(self):
        info = W.parse_qbt_conf(QBT_CONF)
        self.assertEqual(info["url"], "http://127.0.0.1:9080")
        self.assertEqual(info["username"], "darkroot")
        self.assertEqual(info["save_path"], "/tmp/mnt/bfee1e76/Downloads")
        self.assertTrue(W.parse_qbt_conf("WebUI\\Port=8443\nWebUI\\HTTPS\\Enabled=true\n")["url"].startswith("https://"))

    def test_discover_qbt_from_file(self):
        d = tmpdir()
        conf = d / "qBittorrent.conf"
        conf.write_text(QBT_CONF)
        info = W.discover_qbt([d / "missing.conf", conf])
        self.assertEqual((info["url"], info["username"], info["conf"]), ("http://127.0.0.1:9080", "darkroot", str(conf)))

    def test_token_and_language(self):
        self.assertFalse(W.is_placeholder_token("123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"))
        for bad in ("", "YOUR_TELEGRAM_BOT_TOKEN", "123:abc", "hello"):
            self.assertTrue(W.is_placeholder_token(bad))
        self.assertEqual(W.map_language("tr"), "tr")
        self.assertEqual(W.map_language("pt-br"), "pt")
        self.assertEqual(W.map_language("en-US"), "en")
        self.assertEqual(W.map_language("xx"), "")
        self.assertEqual(W.map_language(None), "")


class WaitMountTests(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(W.plan_wait_mount("/tmp/mnt/bfee1e76/Downloads", MOUNTS), "/tmp/mnt/bfee1e76")
        self.assertEqual(W.plan_wait_mount("/tmp/mnt/aaaa1111/Downloads", MOUNTS), "")  # same disk as /opt
        self.assertEqual(W.plan_wait_mount("/opt/downloads", MOUNTS), "")
        self.assertEqual(W.plan_wait_mount("", MOUNTS), "")

    def test_patch_is_idempotent_and_valid(self):
        new = W.patch_init_script(ENTWARE_INIT, "/tmp/mnt/bfee1e76")
        self.assertIsNotNone(new)
        self.assertLess(new.index("WAIT_MOUNT="), new.index(". /opt/etc/init.d/rc.func"))
        self.assertIsNone(W.patch_init_script(new, "/tmp/mnt/bfee1e76"))
        self.assertIsNone(W.patch_init_script("#!/bin/sh\necho no rc.func\n", "/tmp/mnt/x"))
        d = tmpdir()
        script = d / "S89qbittorrent"
        script.write_text(new)
        import subprocess
        self.assertEqual(subprocess.run(["sh", "-n", str(script)]).returncode, 0)

    def test_apply_wait_mount_writes_backup(self):
        d = tmpdir()
        init = d / "init.d"
        init.mkdir()
        script = init / "S89qbittorrent"
        script.write_text(ENTWARE_INIT)
        real_read = Path.read_text

        def fake_read(self, *a, **k):
            return MOUNTS if str(self) == "/proc/mounts" else real_read(self, *a, **k)

        with mock.patch.object(W, "_INIT_DIR", init), mock.patch.object(Path, "read_text", fake_read), \
             mock.patch.object(W, "find_qbt_init_script", lambda init_dir=init: script):
            self.assertEqual(W.apply_wait_mount("/tmp/mnt/bfee1e76/Downloads"), "patched:/tmp/mnt/bfee1e76")
            self.assertEqual(W.apply_wait_mount("/tmp/mnt/bfee1e76/Downloads"), "already")
        self.assertTrue((init / "S89qbittorrent.qbot.bak").exists())
        self.assertIn("WAIT_MOUNT", script.read_text())

    def test_existing_manual_patch_is_respected(self):
        manual = ENTWARE_INIT.replace("ENABLED=yes", 'ENABLED=yes\nWAIT_MOUNT="/tmp/mnt/bfee1e76"')
        self.assertIsNone(W.patch_init_script(manual, "/tmp/mnt/bfee1e76"))


class _FakeTG:
    def __init__(self, updates):
        self._batches = [list(updates)]

    def get_me(self):
        return {"username": "test_qbot"}

    def get_updates(self, offset=None, timeout=0):
        if timeout == 0:
            return []
        return self._batches.pop(0) if self._batches else []


def _upd(uid, text, chat_type="private", lang="tr", n=1):
    return {"update_id": n, "message": {"text": text, "chat": {"type": chat_type, "id": uid},
                                         "from": {"id": uid, "first_name": "Ali", "language_code": lang}}}


class WizardTests(unittest.TestCase):
    def test_capture_admin_ignores_groups(self):
        tg = _FakeTG([_upd(5, "/start", "group", n=1), _upd(9, "/start abcd1234", lang="ru", n=2)])
        found = W.capture_admin(tg, "test_qbot", "abcd1234", timeout_sec=5)
        self.assertEqual(found, {"id": 9, "name": "Ali", "lang": "ru"})

    def test_protection_pack(self):
        cfg = W.load_config(tmpdir() / "none.json")
        on = W.protection_pack(cfg, "/tmp/mnt/x/dl", "/opt/etc/init.d/S89qbittorrent restart")
        self.assertEqual(on, ["watchdog", "auto_recover", "disk_guard", "oom_guardian", "update_notify"])
        self.assertTrue(cfg["auto_tasks"]["qbot_update_enabled"])
        self.assertTrue(cfg["disk_guard"]["enabled"])
        self.assertEqual(cfg["disk_guard"]["path"], "/tmp/mnt/x/dl")
        self.assertFalse(cfg["oom_guardian"]["auto_restart_qbt"])

    def test_unattended_install(self):
        d = tmpdir()
        cfg_path = d / "config.json"
        tg = _FakeTG([_upd(42, "/start", lang="de")])
        env = {"QBOT_TOKEN": "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", "QBOT_QBT_PASS": "pw", "QBOT_PROTECT": "e"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(W, "TelegramClient", lambda **k: tg), \
             mock.patch.object(W, "_interactive", lambda: False), \
             mock.patch.object(W, "discover_qbt", lambda: {"url": "http://127.0.0.1:9080", "username": "admin", "save_path": "/tmp/mnt/x/dl", "conf": ""}), \
             mock.patch.object(W, "try_qbt_login", lambda url, user, pws: ("ok", "pw", "v5.0.2", "/tmp/mnt/x/dl") if "pw" in pws else ("auth", None, "", "")), \
             mock.patch.object(W, "discover_watchdog_command", lambda: "/opt/etc/init.d/S89qbittorrent restart"), \
             mock.patch.object(W, "apply_wait_mount", lambda p: "patched:/tmp/mnt/x"):
            self.assertEqual(W.run_wizard(cfg_path, no_start=True), 0)
        cfg = json.loads(cfg_path.read_text())
        self.assertEqual(cfg["telegram"]["admin_ids"], [42])
        self.assertEqual(cfg["bot"]["language"], "de")
        self.assertEqual(cfg["qbittorrent"]["password"], "pw")
        self.assertEqual(cfg["qbittorrent"]["default_save_path"], "/tmp/mnt/x/dl")
        self.assertTrue(cfg["auto_recover"]["enabled"])
        self.assertEqual(oct(cfg_path.stat().st_mode & 0o777), "0o600")
        state = json.loads((d / "state.json").read_text())
        self.assertTrue(state["language_selected"])
        self.assertEqual(state["setup_report"]["qbt_version"], "v5.0.2")

    def test_no_token_non_interactive_exits(self):
        with mock.patch.dict(os.environ, {"QBOT_TOKEN": ""}), mock.patch.object(W, "_interactive", lambda: False):
            with self.assertRaises(SystemExit):
                W.step_telegram(W.load_config(tmpdir() / "x.json"), "")

    def test_existing_admin_kept_without_question(self):
        cfg = W.load_config(tmpdir() / "x.json")
        cfg["telegram"]["admin_ids"] = [7]
        self.assertEqual(W.step_admin(cfg, _FakeTG([]), "b")[0], [7])


class SetupReportTests(unittest.TestCase):
    def test_report_sent_once_after_language(self):
        d = tmpdir()
        r = bare_router()
        r._state = StateStore(d / "state.json")
        r._state.set("setup_report", {"qbt_ok": True, "qbt_version": "v5.0.2", "save_path": "/dl",
                                      "protection": ["watchdog", "disk_guard"], "wait_mount": "patched:/tmp/mnt/x"})
        self.assertFalse(r.send_setup_report([7]))  # not sent before a language is chosen
        r._state.set("language_selected", True)
        self.assertTrue(r.send_setup_report([7]))
        text = r.sent_msgs[-1][0]
        for needle in ("v5.0.2", "Çökünce kurtarma", "Disk Koruması", "/tmp/mnt/x"):
            self.assertIn(needle, text)
        self.assertFalse(r.send_setup_report([7]))  # not sent a second time


if __name__ == "__main__":
    unittest.main()
