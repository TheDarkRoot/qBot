"""The first visit in the browser: the code, the first account, the plan, and starting without Telegram."""

from __future__ import annotations

import json
import subprocess
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import setup
from core import first_run, localize
from core.config import ConfigError, load_config
from handlers.features.setup_wizard import SetupError
from handlers.webui import first as F
from handlers.webui.app import Visit, WebUi
from monitor.backup_ops import restore_full_bot_backup
from telegram.client import TelegramClient, TelegramNetworkError
from tests.helpers import tmpdir
from tests.test_webui import WebUiBase

DISK = "/tmp/mnt/A"


class CodeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = tmpdir() / "config.json"

    def test_the_code_ends_after_wrong_tries_time_or_use(self) -> None:
        code = first_run.begin(self.cfg)
        run = first_run.FirstRun(self.cfg)
        self.assertNotIn(code, run.path.read_text())
        self.assertEqual(run.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(run.check(code.lower().replace("-", " ")))
        for _ in range(first_run.TRIES):
            self.assertFalse(run.check("AAAA-AAAA"))
        self.assertFalse(run.open)
        self.assertFalse(run.check(code))
        code = first_run.begin(self.cfg)
        self.assertTrue(run.open)
        with mock.patch("core.first_run.time.time", return_value=time.time() + first_run.VALID_SEC + 1):
            self.assertFalse(run.check(code))
        run.close()
        run.close()
        self.assertFalse(run.check(code))

    def test_who_is_at_home(self) -> None:
        for addr, good in (("192.168.1.7", True), ("10.0.0.2", True), ("::ffff:192.168.1.7", True), ("fd00::1", True), ("203.0.113.9", False), ("", False), ("x", False)):
            self.assertEqual(first_run.at_home(addr), good, addr)

    def test_the_address_shown(self) -> None:
        nets = [{"name": "eth3", "ip": "100.64.0.3"}, {"name": "br1", "ip": "10.1.30.1"}, {"name": "br0", "ip": "192.168.1.1"}, {"name": "nwg0", "ip": "10.8.0.2"}]
        self.assertEqual(first_run.home_address(nets), "192.168.1.1")
        self.assertEqual(first_run.home_address(nets, "10.1.30.40 50000 10.1.30.1 222"), "10.1.30.1")
        self.assertEqual(first_run.home_address([], "a b c d"), "")

    def test_the_installer_prepares_the_first_visit(self) -> None:
        with mock.patch.dict("os.environ", {"QBOT_LAN_IP": "192.168.1.1", "QBOT_LANG": "tr"}), mock.patch.object(setup, "discover_watchdog_command", return_value=""), \
                mock.patch.object(setup, "quiet_qbt"), mock.patch("builtins.print") as said:
            self.assertEqual(setup.run_web(self.cfg, no_start=True), 0)
        text = "\n".join(str(c.args[0]) for c in said.call_args_list if c.args)
        self.assertRegex(text, r"http://192\.168\.1\.1:7268/#k=[A-Z2-9]{4}-[A-Z2-9]{4}")
        cfg, _warnings = load_config(self.cfg)   # valid without a bot token while the code waits
        self.assertEqual((cfg["telegram"]["bot_token"], cfg["telegram"]["admin_ids"], cfg["web"]["lan_url"]), ("", [], "http://192.168.1.1:7268"))
        first_run.FirstRun(self.cfg).close()
        with self.assertRaises(ConfigError):
            load_config(self.cfg)
        self.cfg.with_name("webui.json").write_text('{"users": [{"id": -1, "name": "a", "hash": "x"}]}')
        load_config(self.cfg)


class RestoreTests(unittest.TestCase):
    def test_an_older_backup_keeps_the_way_in(self) -> None:
        top = tmpdir()
        cfg, state = top / "config.json", top / "state.json"
        old = {"telegram": {"bot_token": "123456789:" + "A" * 35, "admin_ids": [7]}, "qbittorrent": {"url": "http://127.0.0.1:9080"}}
        for web, want in ({}, "http://192.168.1.1:7268"), ({"lan_url": "http://192.168.0.1:7268"}, "http://192.168.0.1:7268"):
            done = restore_full_bot_backup({"config": {**old, "web": web}, "state": {}}, cfg, state, home_url="http://192.168.1.1:7268")
            self.assertEqual((done["ok"], json.loads(cfg.read_text())["web"]["lan_url"]), (True, want))
        alone = {"config": {"telegram": {"bot_token": "", "admin_ids": []}}, "state": {}}
        self.assertFalse(restore_full_bot_backup(alone, cfg, state)["ok"])
        (top / "webui.json").write_text("{}")
        self.assertTrue(restore_full_bot_backup(alone, cfg, state)["ok"])


class WithoutTelegramTests(unittest.TestCase):
    def test_the_client_says_so_at_once(self) -> None:
        tg = TelegramClient(bot_token="")
        self.assertFalse(tg.set_up)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("asked the network")):
            for call in (tg.get_me, lambda: tg.send_message(1, "x"), tg.get_updates, lambda: tg.send_document(1, b"x", "a.txt")):
                with self.assertRaises(TelegramNetworkError):
                    call()

    def test_alerts_are_still_made_once(self) -> None:
        seen: list[Any] = []

        class Service:
            _tr = mock.MagicMock(language="tr")
            _chat_ids: list[int] = []

            @localize.per_recipient_language
            def alert(self) -> None:
                seen.append((localize.recipients(self), localize.first_group()))
        Service().alert()
        self.assertEqual(seen, [([], True)])


class FirstVisitTests(WebUiBase):
    ACCOUNT = False

    def setUp(self) -> None:
        super().setUp()
        self.code = first_run.begin(self.host.base / "config.json")
        self.ui = self.web.ui = WebUi(self.router, self.store, first_run.FirstRun(self.host.base / "config.json"))
        for name, value in (("_keenetic", {"description": "Keenetic Test (KN-0000)", "name": "ornek", "domain": "keenetic.pro"}), ("opkg_available", True)):
            patch = mock.patch.object(F, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        for name, given in (("_setup_folders", [{"path": f"{DISK}/Downloads", "free": 9 << 30}]), ("_setup_qbt_state", "missing"), ("_setup_free", 1 << 30),
                            ("_fm_storages", [{"path": DISK, "vol_label": "Depo", "total": 1, "used": 0, "free": 1}])):
            patch = mock.patch.object(type(self.router), name, return_value=given)
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, name: str, body: dict[str, Any], addr: str = "192.168.1.7") -> tuple[int, dict[str, Any], dict[str, Any]]:
        return self.ui.answer("POST", name, {}, Visit(addr=addr, agent="Test"), json.dumps(body).encode())

    def begin(self) -> dict[str, str]:
        code, out, jar = self.ask("first", {"code": self.code, "name": "Usta", "password": "cok-gizli-9", "lang": "de", "zone": "Europe/Berlin"})
        self.assertEqual((code, out), (200, {"ok": True}))
        return {"token": jar["session"][0]}

    def go(self, method: str, body: Any, who: dict[str, str], **query: str) -> tuple[int, dict[str, Any]]:
        return self.ui.answer(method, "firstrun", query, Visit(addr="192.168.1.7", agent="Test", **who), json.dumps(body).encode() if body is not None else b"")[:2]

    def test_the_code_makes_the_first_account_from_home_only(self) -> None:
        self.assertEqual(self.ui.answer("GET", "session", {}, Visit(addr="192.168.1.7"), b"")[1], {"error": "auth", "setup": "code"})
        for addr in ("", "203.0.113.5"):
            self.assertEqual(self.ask("first", {"code": self.code, "try": True}, addr)[1]["error"], "far")
        self.assertEqual(self.ask("first", {"code": "AAAA-AAAA", "try": True})[1]["error"], "wrong")
        self.assertEqual(self.ask("first", {"code": self.code, "try": True})[:2], (200, {"ok": True}))
        self.assertTrue(self.store.empty)
        self.assertEqual(self.ask("first", {"code": self.code, "name": "x", "password": "cok-gizli-9"})[1], {"error": "field", "field": "name"})
        who = self.begin()
        self.assertEqual(self.ask("first", {"code": self.code, "name": "Baska", "password": "cok-gizli-9"})[0], 409)   # used up
        out = self.ui.answer("GET", "session", {}, Visit(**who), b"")[1]
        self.assertEqual((out["first"], out["owner"], out["lang"]), (1, True, "de"))
        self.assertEqual(self.cfg.get("bot", {}).get("timezone") or self.router._tz_setting(), "Europe/Berlin")

    def test_the_plan_is_carried_out_and_goes_on_after_a_failure(self) -> None:
        who = self.begin()
        out = self.go("GET", None, who)[1]
        self.assertEqual(out["seen"]["disks"], [{"n": "Depo", "p": f"{DISK}/Downloads", "free": 9 << 30, "s": "Depo › Downloads"}])
        self.assertEqual((out["seen"]["model"], out["seen"]["dns"]), ("Keenetic Test (KN-0000)", "ornek.keenetic.pro"))
        self.assertIn("qbt", [p["k"] for p in out["plan"]])
        self.assertEqual(self.go("POST", {"a": "go", "picks": ["rm"]}, who)[0], 400)
        self.assertEqual(self.go("POST", {"a": "go", "picks": ["qbt"], "path": "/etc"}, who)[1]["field"], "path")
        done: list[str] = []
        with mock.patch.object(WebUi, "_do_qbt", side_effect=SetupError("no line")), mock.patch.object(WebUi, "_do_path", side_effect=lambda s: done.append(s["path"]) or s["path"]), \
                mock.patch.object(WebUi, "_do_prot", return_value=""), mock.patch.object(WebUi, "_thread", lambda _self, fn, *a: fn(*a)):
            self.assertEqual(self.go("POST", {"a": "go", "picks": ["prot", "qbt", "path"], "path": f"{DISK}/Downloads"}, who)[0], 200)
        steps = self.go("GET", None, who, live="1")[1]["steps"]
        self.assertEqual([(s["k"], s["s"]) for s in steps][:3], [("qbt", "bad"), ("path", "ok"), ("prot", "ok")])
        self.assertEqual((steps[0]["m"], done), ("no line", [f"{DISK}/Downloads"]))
        self.assertEqual(self.go("POST", {"a": "end"}, who)[1], {"ok": True})
        self.assertFalse(self.ui.first_open)

    def test_taken_up_again_after_a_power_cut(self) -> None:
        self.begin()
        self.ui._first_save(steps=[{"k": "prot", "s": "ok", "m": ""}, {"k": "report", "s": "run", "m": ""}, {"k": "check", "s": "wait", "m": ""}])
        with mock.patch.object(F.threading, "Timer") as timer:
            again = WebUi(self.router, self.store)
        timer.assert_called_once()
        with mock.patch.object(WebUi, "_do_report", return_value="") as report, mock.patch.object(WebUi, "_do_prot") as prot, mock.patch.object(WebUi, "_do_check", return_value="ok"):
            timer.call_args.args[1]()
        report.assert_called_once()
        prot.assert_not_called()
        self.assertEqual([s["s"] for s in again._first_state()["steps"]], ["ok", "ok", "ok"])

    def test_the_address_for_everywhere_must_lead_here(self) -> None:
        who = self.begin()
        for bad in ("http://a.b", "https://qbot", "https://u:p@a.b", "https://a.b/x", ""):
            self.assertEqual(self.go("POST", {"a": "url", "url": bad}, who)[1].get("field"), "url", bad)
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.headers, resp.read.return_value = {"X-Run": self.ui.boot}, b'{"lang": "tr"}'
        with mock.patch.object(F.urllib.request, "urlopen", return_value=resp):
            self.assertEqual(self.go("POST", {"a": "url", "url": "qbot.ornek.keenetic.pro/"}, who)[1], {"url": "https://qbot.ornek.keenetic.pro"})
            resp.headers = {"X-Run": "another"}
            self.assertEqual(self.go("POST", {"a": "url", "url": "qbot.ornek.keenetic.pro"}, who)[1]["error"], "url_other")

    def test_telegram_belongs_to_whoever_opens_the_link(self) -> None:
        who, token = self.begin(), "123456789:" + "A" * 35
        saved: list[Any] = []

        def update(n: int, uid: int, text: str) -> dict[str, Any]:
            return {"update_id": n, "message": {"text": text, "chat": {"type": "private"}, "from": {"id": uid, "first_name": "Ayşe"}}}
        tg = mock.Mock()
        tg.get_me.return_value = {"username": "ornek_bot"}
        with mock.patch.object(F, "TelegramClient", return_value=tg), mock.patch.object(WebUi, "_thread") as thread, mock.patch.object(WebUi, "_store", lambda _s, v: saved.append(v)):
            out = self.go("POST", {"a": "tg", "token": token}, who)[1]
            code = out["url"].rsplit("=", 1)[1]
            tg.get_updates.side_effect = [[update(1, 5, "/start"), update(2, 6, "/start yanlis")], [update(3, 7, f"/start {code}")], []]
            thread.call_args.args[0](*thread.call_args.args[1:])
        self.assertEqual(saved, [{("telegram", "bot_token"): token, ("telegram", "admin_ids"): [7]}])
        self.assertEqual(self.go("GET", None, who, live="1")[1]["tg"]["got"], "Ayşe")

    def test_a_swap_file_leaves_nothing_behind_when_it_fails(self) -> None:
        top = tmpdir()
        with mock.patch.object(F, "SWAP_MB", 1), mock.patch.object(F, "SWAP_SCRIPT", top / "S01"), mock.patch.object(WebUi, "_swap_place", return_value=str(top)), \
                mock.patch.object(WebUi, "_first_look", return_value={}):
            with mock.patch.object(F.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "no swap here")), self.assertRaises(SetupError):
                self.ui._do_swap({})
            self.assertEqual(list(top.iterdir()), [])
            with mock.patch.object(F.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as ran:
                self.assertEqual(self.ui._do_swap({}), "1 MB")
        self.assertEqual([c.args[0][0] for c in ran.call_args_list], ["mkswap", "swapon"])
        self.assertEqual((top / ".qbot.swap").stat().st_mode & 0o777, 0o600)
        self.assertEqual(subprocess.run(["sh", "-n", str(top / "S01")], check=False).returncode, 0)
        self.assertIn(str(Path(top) / ".qbot.swap"), (top / "S01").read_text())


if __name__ == "__main__":
    unittest.main()
