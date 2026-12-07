"""PIN korumali Telegram terminali testleri."""

import json
import threading
import time
import unittest
from pathlib import Path

import core.security as S
from core.auth import AuthManager
from core.terminal import TerminalManager, classify
from tests.helpers import bare_router, callback, tmpdir


class ClassifyTests(unittest.TestCase):
    def test_classify(self):
        cases = {
            "df -h": "ok", "opkg list-upgradable": "ok", "ping -c 2 1.1.1.1": "ok", "python3 -V": "ok",
            "rm -rf /opt/x": "danger", "reboot": "danger", "opkg remove foo": "danger", "kill 1": "danger",
            "/opt/etc/init.d/S99qbot restart": "danger", "dd if=/dev/zero of=/dev/sda": "danger",
            "nano /opt/etc/x": "interactive", "top": "interactive", "tail -f log": "interactive",
            "ping 8.8.8.8": "interactive", "python3": "interactive", "ssh root@x": "interactive",
            "   ": "empty",
        }
        for cmd, want in cases.items():
            self.assertEqual(classify(cmd)[0], want, cmd)
        self.assertEqual(classify("ping 8.8.8.8")[1], "ping -c 4 8.8.8.8")
        self.assertIn("-bn1", classify("top")[1])


class RunTests(unittest.TestCase):
    def setUp(self):
        self.d = tmpdir()
        self.t = TerminalManager({"enabled": True, "command_timeout": 5, "idle_minutes": 5}, str(self.d))
        self.s = self.t.open(1, 7)

    def test_output_rc_and_ansi(self):
        r = self.t.run(self.s, "echo hello; printf '\\033[31mred\\033[0m\\n'; exit 3")
        self.assertEqual(r.rc, 3)
        self.assertEqual(r.output, "hello\nred\n")
        self.assertEqual(self.s.count, 1)

    def test_cd_is_kept_between_commands(self):
        (self.d / "sub").mkdir()
        self.assertEqual(self.t.run(self.s, "cd sub").rc, 0)
        self.assertEqual(self.t.run(self.s, "pwd").output.strip(), str(self.d / "sub"))
        self.assertEqual(self.t.run(self.s, "cd /does/not/exist").rc, 1)
        self.assertEqual(self.s.cwd, str(self.d / "sub"))
        self.t.run(self.s, "cd")
        self.assertEqual(self.s.cwd, str(self.d))

    def test_timeout_kills_process_group(self):
        self.t.timeout = 1
        start = time.monotonic()
        r = self.t.run(self.s, "sleep 30 & sleep 30")
        self.assertTrue(r.timed_out)
        self.assertLess(time.monotonic() - start, 10)

    def test_stdin_is_closed(self):
        r = self.t.run(self.s, "read x; echo got=$x")
        self.assertIn("got=", r.output)

    def test_output_cap(self):
        r = self.t.run(self.s, "yes | head -c 2000000")
        self.assertTrue(r.truncated)
        self.assertEqual(len(r.output), 512 * 1024)

    def test_kill_running(self):
        res = {}
        th = threading.Thread(target=lambda: res.setdefault("r", self.t.run(self.s, "sleep 20")))
        th.start()
        for _ in range(50):
            if self.s.busy:
                break
            time.sleep(0.05)
        self.assertTrue(self.t.kill(self.s))
        th.join(5)
        self.assertTrue(res["r"].killed)
        self.assertFalse(self.s.busy)

    def test_idle_expiry(self):
        self.assertFalse(self.t.expired(self.s))
        self.s.last -= 301
        self.assertTrue(self.t.expired(self.s))
        self.assertEqual(self.t.open_sessions(), [])


class TerminalUITests(unittest.TestCase):
    def _router(self, enabled=False, pin="1234"):
        d = tmpdir()
        cfg = d / "config.json"
        cfg.write_text(json.dumps({"terminal": {"enabled": enabled}}))
        r = bare_router(cfg)
        r._auth = AuthManager([7], [8])
        r._ops_handle_callback = r._tools_handle_callback = _NoPanels().handle_callback
        r._pin = S.PinGuard(S.hash_pin(pin) if pin else "", 5, 3, 15)
        r._terminal = TerminalManager({"enabled": enabled, "command_timeout": 5}, str(d))
        r._shutdown_event = threading.Event()
        r._sh_spawn = lambda fn, *a: None if fn.__name__ == "_sh_watch" else fn(*a)
        return r, cfg

    def _say(self, r, text, mid=900, chat_type="private"):
        r._handle_message({"chat": {"id": 100, "type": chat_type}, "from": {"id": 7}, "message_id": mid, "text": text})

    def test_disabled_without_pin_cannot_enable(self):
        r, _ = self._router(pin="")
        r._handle_callback(callback("sh:m"))
        cbs = [b["callback_data"] for row in r.updates[-1][2]["inline_keyboard"] for b in row]
        self.assertIn("cf:pin", cbs)
        self.assertNotIn("sh:en", cbs)
        r._handle_callback(callback("sh:en"))
        self.assertFalse(r._terminal.enabled)

    def test_enable_is_pin_gated_and_saved(self):
        r, cfg = self._router()
        self.assertTrue(S.is_critical_callback(["sh", "en"]))
        r._pin.check(7, "1234")  # PIN kapisi gecildi
        r._handle_callback(callback("sh:en"))
        self.assertTrue(r._terminal.enabled)
        self.assertTrue(json.loads(cfg.read_text())["terminal"]["enabled"])

    def test_full_session_flow(self):
        r, _ = self._router(enabled=True)
        r._handle_callback(callback("sh:o"))
        self.assertIn("PIN", r.updates[-1][1])
        self._say(r, "0000", mid=901)
        self.assertIsNone(r._terminal.get(100, 7))
        self.assertIn(("delete", 901), r._tg.calls)
        self._say(r, "1234", mid=902)
        self.assertIsNotNone(r._terminal.get(100, 7))
        # komut: mesaj silinir, sonuc ayni mesajda guncellenir, denetim kaydina yazilir
        self._say(r, "echo merhaba", mid=903)
        self.assertIn(("delete", 903), r._tg.calls)
        self.assertIn("merhaba", r.updates[-1][1])
        self.assertIn("sh:run", Path(r._audit._path).read_text())
        # bot komutlari terminale gitmez, yol ile baslayan komutlar gider
        before = len(r.updates)
        self._say(r, "/bin/echo yol", mid=904)
        self.assertIn("yol", r.updates[-1][1])
        self.assertGreater(len(r.updates), before)
        # tehlikeli komut onay ister, calistirilmaz
        self._say(r, "rm -rf ./x", mid=905)
        confirm = r.sent_msgs[-1]
        self.assertIn("rm -rf", confirm[0])
        token_cb = confirm[1]["inline_keyboard"][1][0]["callback_data"]
        self.assertTrue(token_cb.startswith("sh:n:"))
        r._handle_callback(callback(token_cb))
        self.assertIn("rm -rf", r.updates[-1][1])
        # etkilesimli program engellenir ve oneri verilir
        self._say(r, "top", mid=906)
        self.assertIn("-bn1", r.sent_msgs[-1][0])
        # /exit kapatir
        self._say(r, "/exit", mid=907)
        self.assertIsNone(r._terminal.get(100, 7))

    def test_danger_confirm_runs(self):
        r, _ = self._router(enabled=True)
        s = r._terminal.open(100, 7)
        self._say(r, "kill -0 $$", mid=910)
        yes_cb = r.sent_msgs[-1][1]["inline_keyboard"][0][0]["callback_data"]
        r._handle_callback(callback(yes_cb))
        self.assertIn("kill -0", r.updates[-1][1])
        self.assertEqual(s.count, 1)
        r._handle_callback(callback(yes_cb))  # ayni onay ikinci kez kullanilamaz
        self.assertEqual(s.count, 1)

    def test_expired_session_does_not_run(self):
        r, _ = self._router(enabled=True)
        s = r._terminal.open(100, 7)
        s.last -= 10_000
        self._say(r, "touch should_not_exist", mid=920)
        self.assertIsNone(r._terminal.get(100, 7))
        self.assertFalse((Path(r._terminal.home) / "should_not_exist").exists())

    def test_group_chat_never_runs(self):
        r, _ = self._router(enabled=True)
        r._allow_groups = True
        r._terminal.open(100, 7)
        r._handle_callback(callback("sh:o", chat_type="supergroup"))
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls))
        self._say(r, "touch grp", mid=930, chat_type="supergroup")
        self.assertFalse((Path(r._terminal.home) / "grp").exists())

    def test_non_admin_blocked(self):
        r, _ = self._router(enabled=True)
        r._handle_callback(callback("sh:m", user_id=8))
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls))
        self.assertEqual(r.updates, [])

    def test_dashboard_lines(self):
        r, _ = self._router()
        self.assertIn("devre dışı", r._dash_terminal_line())
        r._terminal.enabled = True
        self.assertIn("kapalı", r._dash_terminal_line())
        r._terminal.open(100, 7)
        self.assertIn("açık", r._dash_terminal_line())


class _NoPanels:
    def handle_callback(self, *a, **k):
        return False


if __name__ == "__main__":
    unittest.main()
