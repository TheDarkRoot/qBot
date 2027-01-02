"""Installer password capture and the setup wizard in Telegram."""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest import mock

import setup
from api.qbittorrent import QBittorrentError
from core import qbt_setup as Q
from core.security import PinGuard, is_critical_callback
from handlers.features import setup_wizard as W
from tests import test_miniapp as shared
from tests.helpers import callback, password_matches, tmpdir
from tests.test_miniapp import OPERATOR

SCRIPT = '''#!/bin/sh
ENABLED=yes
PROCS=qbittorrent-nox
ARGS="--webui-port=9080 --profile={profile} --configuration=entware -d"
. /opt/etc/init.d/rc.func
'''


class TempPasswordCaptureTests(unittest.TestCase):
    def test_capture_from_log_text(self) -> None:
        log = ("qBittorrent v4.6.0\nThe WebUI administrator username is: admin\n"
               "A temporary password is provided for this session: Ab3@kZ9qLm\n")
        self.assertEqual(setup.capture_qbt_temp_password(log), "Ab3@kZ9qLm")

    def test_latest_password_wins(self) -> None:
        log = ("temporary password is provided for this session: OLDone\n"
               "...restart...\ntemporary password is provided for this session: NEWone\n")
        self.assertEqual(setup.capture_qbt_temp_password(log), "NEWone")

    def test_no_password(self) -> None:
        self.assertEqual(setup.capture_qbt_temp_password("nothing to see"), "")

    def test_discover_reads_newest_file(self) -> None:
        with TemporaryDirectory() as td:
            old = Path(td) / "old.log"
            new = Path(td) / "new.log"
            old.write_text("temporary password is provided for this session: OLD\n", encoding="utf-8")
            new.write_text("temporary password is provided for this session: NEW\n", encoding="utf-8")
            os.utime(old, (1000, 1000))
            os.utime(new, (2000, 2000))
            self.assertEqual(setup.discover_qbt_temp_password([old, new]), "NEW")


class NothingInstalledTests(unittest.TestCase):
    def test_the_console_installer_leaves_it_to_the_bot(self) -> None:
        cfg = {"qbittorrent": {"url": "", "username": "", "password": ""}}
        with mock.patch.object(setup, "discover_qbt", lambda: {"url": "http://127.0.0.1:9080", "username": "admin", "save_path": "", "conf": ""}), \
             mock.patch.object(setup, "find_qbt_init_script", lambda: None), mock.patch.object(setup, "qbt_installed", lambda: False), \
             mock.patch.object(setup, "discover_qbt_temp_password", lambda: ""), mock.patch.object(setup, "try_qbt_login", lambda *a: ("down", None, "", "")), \
             mock.patch.object(setup, "_interactive", lambda: True), mock.patch.object(setup, "_prompt", side_effect=AssertionError("asked")):
            self.assertTrue(setup.step_qbittorrent(cfg)["missing"])


class SettingsFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tmpdir()
        (self.dir / "S89qbittorrent").write_text(SCRIPT.format(profile=self.dir), encoding="utf-8")
        found = Q.find_service(self.dir)
        assert found is not None
        self.service = found

    def test_the_service_script_says_where_the_settings_are(self) -> None:
        self.assertEqual(self.service.conf, self.dir / "qBittorrent_entware" / "config" / "qBittorrent.conf")
        self.assertEqual(self.service.url, "http://127.0.0.1:9080")
        (self.dir / "S89qbittorrent").write_text("#!/bin/sh\nexec qbittorrent-nox\n", encoding="utf-8")
        other = Q.find_service(self.dir)
        assert other is not None
        self.assertIsNone(other.conf)
        self.assertIsNone(Q.find_service(self.dir / "none"))

    def test_the_hash_is_the_one_qbittorrent_uses(self) -> None:
        # written by qBittorrent 4.6 itself for the default password of its older versions
        conf = 'WebUI\\Password_PBKDF2="@ByteArray(ARQ77eY1NUZaQsuDHbIMCA==:0WMRkYTUWVT9wVvdDtHAjU9b3b7uB8NR1Gur2hmQCvCDpm39Q+PsJRJPaCU51dEiz+dTzh8qbPsL8WkFljQYFQ==)"\n'
        self.assertTrue(password_matches(conf, "adminadmin"))
        self.assertFalse(password_matches(conf, "adminadmin2"))
        self.assertFalse(password_matches("", "adminadmin"))

    def test_first_settings_keep_everything_else(self) -> None:
        conf = self.service.conf
        assert conf is not None
        conf.parent.mkdir(parents=True)
        conf.write_text("[BitTorrent]\nSession\\Port=5000\nSession\\DefaultSavePath=/old\n\n[Preferences]\nWebUI\\Port=9080\nWebUI\\Username=ali\n", encoding="utf-8")
        self.assertEqual(Q.write_first_settings(self.service, "Gizli.1234", "/mnt/Film dizi"), "ali")
        text = self.service.conf_text()
        for line in ("Session\\Port=5000", 'Session\\DefaultSavePath="/mnt/Film dizi"', "WebUI\\Port=9080", "Accepted=true"):
            self.assertEqual(text.splitlines().count(line), 1, line)
        self.assertTrue(password_matches(text, "Gizli.1234"))
        self.assertEqual(conf.stat().st_mode & 0o777, 0o600)
        self.assertIn("/old", conf.with_name("qBittorrent.conf.qbot.bak").read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):   # a password that is there is never replaced
            Q.write_first_settings(self.service, "Baska.1234", "/mnt")
        self.assertEqual(self.service.conf_text(), text)

    def test_paths_as_qt_reads_them(self) -> None:
        self.assertEqual(Q.ini_text("/opt/dl"), "/opt/dl")
        self.assertEqual(Q.ini_text("/İa"), "/\\x130\\x61")
        self.assertEqual(Q.ini_text('/a"b c'), '"/a\\"b c"')

    def test_passwords(self) -> None:
        made = {Q.make_password() for _ in range(50)}
        self.assertEqual(len(made), 50)
        self.assertTrue(all(Q.valid_password(p) for p in made))
        for bad in ("kisa", "bos luk 123", "şifre12345", "x" * 65, "a\nbcdefgh"):
            self.assertFalse(Q.valid_password(bad), bad)


class SetupTests(shared.MiniAppTests):
    """The whole way with a made-up Entware: installing, starting and signing in."""

    PIN = "482913"

    def setUp(self) -> None:
        super().setUp()
        self.init = self.base / "init.d"
        self.init.mkdir()
        self.disk = self.base / "disk"
        self.running, self.accepts = False, ""
        self.calls: list[Any] = []
        self.install_error = ""
        r = self.router
        r._default_save_path = ""
        r._settings.save({("web", "enabled"): True})
        self.qbt.get_app_version = self.version
        self.qbt.test_and_update_credentials = self.sign_in
        for target, name, value in (
            (Q, "INIT_DIR", self.init), (Q, "installed", lambda: False), (W, "opkg_available", lambda: True), (W, "install_opkg_packages", self.install),
            (W, "control_entware_service", self.control), (W, "_read_process_rss", lambda _n: 1 if self.running else 0), (W, "CONNECT_SEC", 0),
            (W, "discover_storage_mounts", lambda **k: [{"path": "/flash", "total": 9 << 20, "free": 9 << 20}, {"path": str(self.disk), "total": 900 << 30, "free": 300 << 30}]),
            (setup, "apply_wait_mount", lambda p: "not_needed"), (W, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda s: None)),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        r._setup_free = lambda: 10 << 30
        self.token = self.login()

    def version(self) -> str:
        if not (self.running and self.accepts):
            raise QBittorrentError("down")
        return "v4.6.7"

    def sign_in(self, base_url: str, username: str, password: str) -> str:
        self.calls.append(("sign_in", base_url, username, password))
        service = Q.find_service()
        assert service is not None
        if not self.running or not password_matches(service.conf_text(), password):
            raise QBittorrentError("refused")
        self.accepts = password
        return "v4.6.7"

    def install(self, packages: list[str], timeout: int = 0) -> dict[str, Any]:
        self.calls.append(("install", *packages))
        if self.install_error:
            return {"ok": False, "error": self.install_error}
        if "qbittorrent" in packages:
            self.add_service()
        return {"ok": True, "error": ""}

    def add_service(self) -> None:
        (self.init / "S89qbittorrent").write_text(SCRIPT.format(profile=self.base), encoding="utf-8")

    def control(self, name: str, action: str, init_dir: Path) -> tuple[bool, str]:
        self.calls.append((action, name))
        self.running = action == "start"
        return True, "OK"

    def view(self) -> dict[str, Any]:
        for _ in range(100):
            data = self.api("setup", None, self.token)[1]
            if not data["job"]["running"]:
                return data
            time.sleep(0.02)
        raise AssertionError("still running")

    def go(self, **body: Any) -> dict[str, Any]:
        self.api("pin", {"pin": self.PIN}, self.token)
        self.assertEqual(self.api("setup", body, self.token), (200, {"ok": True}))
        return self.view()

    def saved(self) -> dict[str, Any]:
        return self.router._cfg_section("qbittorrent")

    def test_admins_only_and_with_a_pin(self) -> None:
        self.assertEqual(self.api("setup", None, self.login(OPERATOR))[0], 403)
        self.assertEqual(self.api("setup", {"a": "qbt"}, self.token)[1]["error"], "pin")
        self.assertEqual(self.api("setup", {"a": "x"}, self.token)[0], 400)
        self.assertEqual(self.calls, [])
        self.assertTrue(is_critical_callback(["su", "go", "q"]))

    def test_installs_sets_a_password_and_connects(self) -> None:
        first = self.view()
        self.assertEqual((first["state"], first["done"]["qbt"], [f["path"] for f in first["folders"]]), ("missing", False, [f"{self.disk}/Downloads"]))
        done = self.go(a="qbt", path=f"{self.disk}/Downloads")
        self.assertEqual((done["job"]["ok"], done["state"], done["done"]["qbt"], done["done"]["path"]), (True, "connected", True, True))
        self.assertEqual([c[0] for c in self.calls], ["install", "start", "sign_in"])   # the password is there before the first start
        password = done["new"]["password"]
        self.assertEqual((self.saved()["password"], self.saved()["url"], self.saved()["default_save_path"]), (password, "http://127.0.0.1:9080", f"{self.disk}/Downloads"))
        self.assertTrue((self.disk / "Downloads").is_dir())
        self.assertIn(password, self.router._secrets)
        self.assertNotIn(password, (self.base / "audit.log").read_text(encoding="utf-8"))
        self.assertEqual(self.router._cfg_section("watchdog")["restart_command"], f"{self.init}/S89qbittorrent restart")
        self.api("setup", {"a": "seen"}, self.token)
        self.assertEqual(self.view()["new"], {})
        self.calls.clear()
        self.go(a="qbt")                      # nothing left to do
        self.assertEqual(self.calls, [])

    def test_own_password_and_refused_values(self) -> None:
        self.api("pin", {"pin": self.PIN}, self.token)
        for bad in ({"password": "kısa"}, {"path": "/etc"}):
            self.assertEqual(self.api("setup", {"a": "qbt", **bad}, self.token)[0], 400)
        done = self.go(a="qbt", path=f"{self.disk}/Downloads", password="Benim.Parolam1")
        self.assertEqual(done["new"]["password"], "Benim.Parolam1")
        self.assertEqual(self.accepts, "Benim.Parolam1")

    def test_a_failed_part_says_why_and_can_be_repeated(self) -> None:
        self.install_error = "no space"
        self.assertEqual(self.go(a="qbt")["job"]["error"], "no space")
        self.install_error = ""
        with mock.patch.object(self.qbt, "test_and_update_credentials", side_effect=QBittorrentError("timeout")):
            self.assertIn("timeout", self.go(a="qbt")["job"]["error"])
        self.running = False
        self.assertEqual(self.view()["state"], "stopped")
        self.assertTrue(self.go(a="qbt")["job"]["ok"])      # goes on with the password it already set
        self.assertEqual(self.accepts, self.saved()["password"])

    def test_a_qbittorrent_with_a_password_is_left_alone(self) -> None:
        self.add_service()
        service = Q.find_service()
        assert service is not None and service.conf is not None
        Q.write_first_settings(service, "Eskiden.Beri1", "")
        before, self.running = service.conf_text(), True
        data = self.view()
        self.assertEqual(data["state"], "login")
        self.assertFalse(self.go(a="qbt", password="Yeni.Parola1")["job"]["ok"])
        self.assertEqual((service.conf_text(), self.calls), (before, []))

    def test_a_temporary_password_is_replaced(self) -> None:
        self.add_service()
        self.running = True
        self.assertEqual(self.view()["state"], "temp")
        self.assertTrue(self.go(a="qbt")["job"]["ok"])
        self.assertEqual([c[0] for c in self.calls], ["stop", "start", "sign_in"])

    def test_too_little_space(self) -> None:
        self.router._setup_free = lambda: 5 << 20
        self.assertIn("150", self.go(a="qbt")["job"]["error"])
        self.assertEqual(self.calls, [])

    def test_ssh_folder_and_protection(self) -> None:
        ssh = mock.patch.object(type(self.router._computer.ssh), "backend", lambda s: "openssh" if self.calls else "")
        with ssh:
            self.assertFalse(self.view()["done"]["pc"])
            self.assertTrue(self.go(a="ssh")["done"]["pc"])
        self.assertEqual(self.calls, [("install", "openssh-client", "openssh-keygen")])
        self.assertTrue(self.go(a="path", path=f"{self.disk}/Downloads")["done"]["path"])
        self.router._default_save_path = f"{self.disk}/Downloads"
        self.assertTrue(self.go(a="prot")["done"]["prot"])
        self.assertEqual(self.router._cfg_section("disk_guard")["path"], f"{self.disk}/Downloads")

    # ---- the chat ----

    def press(self, data: str) -> tuple[str, list[str]]:
        self.router._pin = PinGuard("")
        with mock.patch.object(self.router, "_update_msg") as shown, mock.patch.object(self.router, "_run_bg", lambda fn, *a, **k: fn(*a)), mock.patch.object(W.threading, "Timer"):
            self.router.handle_update({"update_id": 1, "callback_query": callback(data)})
        text, markup = shown.call_args.args[2], shown.call_args.kwargs["reply_markup"]
        self.steps = [c.args[2] for c in shown.call_args_list]
        return text, [b["callback_data"] for row in markup["inline_keyboard"] for b in row]

    def test_the_chat_does_the_same(self) -> None:
        _t, buttons = self.press("su:r")
        for step in ("ln:open", "su:q", "su:d", "su:c", "sh:m", "su:p"):
            self.assertIn(step, buttons)
        self.assertIn("su:go:q", self.press("su:q")[1])
        self.press("su:qf")
        self.assertIn(f"{self.disk}/Downloads", self.press("su:qs:0")[0])
        self.router._input_su(100, "su:pw", 5, "Sohbet.Parola1", {"uid": 7}, False)
        with self.assertRaises(ValueError):
            self.router._input_su(100, "su:pw", 5, "kısa", {"uid": 7}, False)
        text, buttons = self.press("su:go:q")
        self.assertIn("Sohbet.Parola1", text)
        self.assertEqual(buttons, ["su:x"])
        self.assertGreaterEqual(len(self.steps), 4)          # every part is shown while it runs
        self.assertNotIn("Sohbet.Parola1", self.press("su:x")[0])
        self.assertNotIn("su:go:q", self.press("su:q")[1])
        self.press("su:go:c")
        self.press("su:go:p")
        self.assertTrue(self.router._setup_protected())

    def test_two_at_a_time_are_refused(self) -> None:
        self.assertTrue(self.router._setup_begin("qbt"))
        self.api("pin", {"pin": self.PIN}, self.token)
        self.assertEqual(self.api("setup", {"a": "ssh"}, self.token)[1]["error"], "busy")
        self.assertIn("parts", self.api("setup", None, self.token)[1]["job"])


for _name in [n for n in dir(shared.MiniAppTests) if n.startswith("test_")]:   # they ran in test_miniapp already
    setattr(SetupTests, _name, None)


if __name__ == "__main__":
    unittest.main()
