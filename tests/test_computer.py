"""Bilgisayarim (Wake-on-LAN + uzaktan kapat/uyku/yeniden baslat) testleri."""

import json
import unittest
from pathlib import Path
from unittest import mock

import core.computer as C
from tests.helpers import bare_router, callback, tmpdir


class HelperTests(unittest.TestCase):
    def test_normalize_mac(self):
        self.assertEqual(C.normalize_mac("aa-bb-cc-dd-ee-ff"), "AA:BB:CC:DD:EE:FF")
        self.assertEqual(C.normalize_mac("AABB.CCDD.EEFF"), "AA:BB:CC:DD:EE:FF")
        for bad in ("", "zz:bb:cc:dd:ee:ff", "aa:bb:cc", "00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
            with self.assertRaises(ValueError):
                C.normalize_mac(bad)

    def test_validate_ip_private_only(self):
        self.assertEqual(C.validate_ip(" 192.168.1.10 "), "192.168.1.10")
        for bad in ("8.8.8.8", "192.168.1", "abc", "127.0.0.1", "169.254.1.1"):
            with self.assertRaises(ValueError):
                C.validate_ip(bad)

    def test_validate_user_rejects_injection(self):
        self.assertEqual(C.validate_user("Ahmet"), "Ahmet")
        for bad in ("a b", "x;rm -rf /", "-oProxyCommand=x", "$(id)", ""):
            with self.assertRaises(ValueError):
                C.validate_user(bad)

    def test_magic_packet(self):
        pkt = C.magic_packet("AA:BB:CC:DD:EE:FF")
        self.assertEqual(len(pkt), 102)
        self.assertEqual(pkt[:6], b"\xff" * 6)
        self.assertEqual(pkt[6:12], bytes.fromhex("AABBCCDDEEFF"))
        self.assertEqual(C.broadcast_for("192.168.1.10"), "192.168.1.255")
        self.assertEqual(C.broadcast_for("192.168.1.10", "10.0.0.255"), "10.0.0.255")

    def test_send_wol_uses_udp_broadcast(self):
        sock = mock.MagicMock()
        with mock.patch("socket.socket") as factory:
            factory.return_value.__enter__.return_value = sock
            sent = C.send_wol("AA:BB:CC:DD:EE:FF", "192.168.1.10")
        self.assertGreaterEqual(sent, 2)
        targets = {c.args[1][0] for c in sock.sendto.call_args_list}
        self.assertIn("192.168.1.255", targets)

    def test_read_arp_table(self):
        d = tmpdir()
        arp = d / "arp"
        arp.write_text(
            "IP address       HW type     Flags       HW address            Mask     Device\n"
            "192.168.1.10     0x1         0x2         aa:bb:cc:dd:ee:ff     *        br0\n"
            "192.168.1.11     0x1         0x0         00:00:00:00:00:00     *        br0\n"
            "10.8.0.2         0x1         0x2         11:22:33:44:55:66     *        ppp0\n"
        )
        rows = C.read_arp_table(str(arp))
        self.assertEqual([(x["ip"], x["mac"]) for x in rows], [("192.168.1.10", "AA:BB:CC:DD:EE:FF")])  # bos ve VPN kayitlari elenir

    def test_ssh_argv_is_fixed_and_safe(self):
        d = tmpdir()
        runner = C.SSHRunner(d)
        with mock.patch.object(C.SSHRunner, "_which", side_effect=lambda n: f"/opt/bin/{n}" if n in ("ssh", "ssh-keygen") else None):
            argv = runner.build_argv("Ahmet", "192.168.1.10", 22, "off")
            self.assertEqual(argv[0], "/opt/bin/ssh")
            self.assertIn("BatchMode=yes", argv)
            self.assertEqual(argv[-1], C.WINDOWS_COMMANDS["off"])
            self.assertIn("Ahmet@192.168.1.10", argv)
            with self.assertRaises(ValueError):
                runner.build_argv("Ahmet", "192.168.1.10", 22, "rm -rf /")
            with self.assertRaises(ValueError):
                runner.build_argv("-oProxyCommand=x", "192.168.1.10", 22, "off")
        with mock.patch.object(C.SSHRunner, "_which", side_effect=lambda n: f"/opt/sbin/{n}" if n in ("dbclient", "dropbearkey") else None):
            self.assertEqual(runner.backend(), "dropbear")
            self.assertEqual(runner.build_argv("Ahmet", "192.168.1.10", 22, "test")[0], "/opt/sbin/dbclient")
        with mock.patch.object(C.SSHRunner, "_which", return_value=None):
            self.assertEqual(runner.backend(), "")

    def test_windows_script_contents(self):
        s = C.windows_setup_script("ssh-ed25519 AAAATEST qbot")
        for needle in ("OpenSSH.Server", "administrators_authorized_keys", "ssh-ed25519 AAAATEST qbot",
                       "LocalSubnet", "WakeOnMagicPacket", "powercfg"):
            self.assertIn(needle, s)

    def test_manager_power_requires_setup(self):
        m = C.ComputerManager({"mac": "AA:BB:CC:DD:EE:FF"}, tmpdir())
        self.assertTrue(m.configured())
        self.assertFalse(m.power_ready())
        with self.assertRaises((RuntimeError, ValueError)):
            m.power("off")
        self.assertFalse(C.ComputerManager(None, tmpdir()).configured())


class _NoPanels:
    def handle_callback(self, *a, **k):
        return False


class ComputerUITests(unittest.TestCase):
    def _router(self, cfg=None):
        d = tmpdir()
        cfg_path = d / "config.json"
        cfg_path.write_text(json.dumps({"computer": cfg or {}}))
        r = bare_router(cfg_path)
        from core.auth import AuthManager
        r._auth = AuthManager([7], [8])
        r._ops_handle_callback = r._tools_handle_callback = _NoPanels().handle_callback
        r._computer = C.ComputerManager(cfg or {}, d)
        r._run_bg = lambda fn, *a: fn(*a)
        r._pc_thread = lambda fn, *a: fn(*a)
        import threading
        r._shutdown_event = threading.Event()
        return r, cfg_path

    def test_unconfigured_panel_and_dashboard(self):
        r, _ = self._router()
        r._handle_callback(callback("pc:m"))
        text, markup = r.updates[-1][1], r.updates[-1][2]
        self.assertIn("Kurulum", text)
        self.assertEqual(markup["inline_keyboard"][0][0]["callback_data"], "pc:set")
        self.assertIn("kurulmadı", r._dash_computer_line())

    def test_non_admin_blocked(self):
        r, _ = self._router()
        r._handle_callback(callback("pc:m", user_id=8))
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls))
        self.assertEqual(r.updates, [])

    def test_manual_input_saves_config(self):
        r, cfg_path = self._router()
        r._handle_callback(callback("pc:in:mac"))
        r._consume_pending_input(100, 7, 77, "aa-bb-cc-dd-ee-ff")
        self.assertEqual(json.loads(cfg_path.read_text())["computer"]["mac"], "AA:BB:CC:DD:EE:FF")
        r._handle_callback(callback("pc:in:ip"))
        r._consume_pending_input(100, 7, 78, "8.8.8.8")
        self.assertIn("Geçersiz", r.updates[-1][1])
        self.assertEqual(r._computer.cfg["ip"], "")

    def test_arp_picker(self):
        r, cfg_path = self._router()
        with mock.patch("handlers.router_parts.computer.read_arp_table", return_value=[{"ip": "192.168.1.10", "mac": "AA:BB:CC:DD:EE:FF"}]):
            r._handle_callback(callback("pc:arp"))
        self.assertEqual(r.updates[-1][2]["inline_keyboard"][0][0]["callback_data"], "pc:pk:0")
        r._handle_callback(callback("pc:pk:0"))
        saved = json.loads(cfg_path.read_text())["computer"]
        self.assertEqual((saved["mac"], saved["ip"]), ("AA:BB:CC:DD:EE:FF", "192.168.1.10"))

    def test_wake_flow(self):
        r, _ = self._router({"name": "PC", "mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.10"})
        with mock.patch.object(C.ComputerManager, "is_online", return_value=False), \
             mock.patch.object(C.ComputerManager, "wake", return_value=2) as wake, \
             mock.patch.object(C.ComputerManager, "wait_for", return_value=12.0):
            r._handle_callback(callback("pc:m"))
            cbs = [b["callback_data"] for row in r.updates[-1][2]["inline_keyboard"] for b in row]
            self.assertIn("pc:wk", cbs)
            self.assertNotIn("pc:ask:off", cbs)
            r._handle_callback(callback("pc:wk"))
        wake.assert_called_once()
        self.assertIn("açıldı", r.sent_msgs[-1][0])

    def test_power_flow_confirm_and_execute(self):
        r, _ = self._router({"name": "PC", "mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.10", "ssh_user": "Ahmet"})
        with mock.patch.object(C.SSHRunner, "has_key", return_value=True), \
             mock.patch.object(C.ComputerManager, "is_online", return_value=True), \
             mock.patch.object(C.SSHRunner, "run", return_value=(True, "")) as run, \
             mock.patch.object(C.ComputerManager, "wait_for", return_value=8.0):
            r._handle_callback(callback("pc:m"))
            cbs = [b["callback_data"] for row in r.updates[-1][2]["inline_keyboard"] for b in row]
            for want in ("pc:ask:off", "pc:ask:sl", "pc:ask:rb"):
                self.assertIn(want, cbs)
            r._handle_callback(callback("pc:ask:off"))
            self.assertEqual(r.updates[-1][2]["inline_keyboard"][0][0]["callback_data"], "pc:do:off")
            run.assert_not_called()
            r._handle_callback(callback("pc:do:off"))
        run.assert_called_once_with("Ahmet", "192.168.1.10", 22, "off")
        self.assertIn("tamamlandı", r.sent_msgs[-1][0])
        self.assertIn("pc:off", Path(r._audit._path).read_text())

    def test_key_sends_script(self):
        r, _ = self._router({"mac": "AA:BB:CC:DD:EE:FF"})
        with mock.patch.object(C.SSHRunner, "backend", return_value="openssh"), \
             mock.patch.object(C.SSHRunner, "has_key", return_value=False), \
             mock.patch.object(C.SSHRunner, "generate_key", return_value="ssh-ed25519 AAAATEST qbot"):
            r._handle_callback(callback("pc:key"))
        self.assertEqual(r._tg.docs[-1]["filename"], "qbot_windows_kurulum.ps1")
        self.assertIn(b"AAAATEST", r._tg.docs[-1]["content"])
        self.assertIn("AAAATEST", r.sent_msgs[-1][0])
        self.assertFalse(any(c[0] == "answer" and c[1] and "Yedek" in c[1] for c in r._tg.calls))

    def test_connection_test_shows_progress_and_result(self):
        r, _ = self._router({"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.10", "ssh_user": "Ahmet"})
        with mock.patch.object(C.SSHRunner, "has_key", return_value=True), \
             mock.patch.object(C.SSHRunner, "run", return_value=(True, "desktop\\ahmet")):
            r._handle_callback(callback("pc:test"))
        self.assertIn("test ediliyor", r.updates[-2][1])
        self.assertIn("Bağlantı başarılı", r.updates[-1][1])
        self.assertTrue(any(c[0] == "answer" and c[1] and "test" in c[1] for c in r._tg.calls))

    def test_critical_power_actions_need_pin(self):
        import core.security as S
        self.assertTrue(S.is_critical_callback(["pc", "do", "off"]))
        self.assertTrue(S.is_critical_callback(["pc", "keynew"]))
        self.assertFalse(S.is_critical_callback(["pc", "m"]))


if __name__ == "__main__":
    unittest.main()
