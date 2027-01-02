"""Settings store, live settings, routing table, start-up and old settings."""

from __future__ import annotations

import json
import logging
import os
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import main
from core.config import DEFAULT_CONFIG, ConfigError, load_config
from core.settings_store import SettingsStore, check_setting
from core.state import StateStore
from tests.helpers import ROOT, FakeTG, _cbs, bare_router, full_router, tmpdir, translator


class SettingsStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.d = tmpdir()
        self.path = self.d / "config.json"
        self.path.write_text(json.dumps({"scheduler": {"enabled": False}}))
        self.data: dict[str, Any] = {"scheduler": {"enabled": False}}
        self.store = SettingsStore(self.path, self.data)

    def test_rejects_unknown_and_mistyped_settings_before_changing_anything(self) -> None:
        calls: list[dict[str, Any]] = []
        self.store.subscribe("scheduler", calls.append)
        for bad in ({("nope", "x"): 1}, {("scheduler", "nope"): 1}, {("scheduler", "enabled"): "yes"},
                    {("scheduler", "night_dl_limit_kb"): True}, {("scheduler", "night_start"): 130}):
            with self.assertRaises(ConfigError, msg=str(bad)):
                self.store.save({("scheduler", "notify_on_switch"): True, **bad})
        self.assertEqual(calls, [])
        self.assertEqual(json.loads(self.path.read_text()), {"scheduler": {"enabled": False}})
        self.assertEqual(self.data, {"scheduler": {"enabled": False}})
        check_setting("smart_rules", "ratio_limit", 2)  # int is fine for a float field
        with self.assertRaises(ConfigError):
            self.store.subscribe("nope", lambda ch: None)

    def test_save_applies_live_persists_effective_values_and_mirrors(self) -> None:
        seen: list[dict[str, Any]] = []

        def listener(changes: dict[str, Any]) -> dict[str, Any]:
            seen.append(changes)
            return {"disk_warn_percent": max(50, changes.get("disk_warn_percent", 0)), "extra": "ignored"}

        self.store.subscribe("monitor", listener)
        eff = self.store.save({("monitor", "disk_warn_percent"): 20, ("monitor", "enabled"): True})
        self.assertEqual(seen, [{"disk_warn_percent": 20, "enabled": True}])
        self.assertEqual(eff[("monitor", "disk_warn_percent")], 50)
        on_disk = json.loads(self.path.read_text())
        self.assertEqual(on_disk["monitor"], {"disk_warn_percent": 50, "enabled": True})
        self.assertEqual(on_disk["scheduler"], {"enabled": False})  # other sections untouched
        self.assertEqual(self.data["monitor"]["disk_warn_percent"], 50)
        self.assertEqual(self.store.section("monitor")["temp_warn_celsius"], DEFAULT_CONFIG["monitor"]["temp_warn_celsius"])

    def test_failing_listener_does_not_block_persisting(self) -> None:
        def boom(changes: dict[str, Any]) -> None:
            raise RuntimeError("down")

        self.store.subscribe("digest", boom)
        with self.assertLogs("qbot.settings", "WARNING"):
            self.store.save({("digest", "time"): "07:30"})
        self.assertEqual(json.loads(self.path.read_text())["digest"]["time"], "07:30")

    def test_apply_false_and_no_path(self) -> None:
        calls: list[Any] = []
        self.store.subscribe("traffic", calls.append)
        self.store.save({("traffic", "enabled"): True}, apply=False)
        self.assertEqual(calls, [])
        mem = SettingsStore(None)
        mem.save({("traffic", "enabled"): True})
        self.assertEqual(mem.data, {"traffic": {"enabled": True}})
        self.assertEqual(mem.save({}), {})


class LiveWiringTests(unittest.TestCase):
    """Panels only call self._settings.save(); the components change at once."""

    def _router(self):
        d = tmpdir()
        cfg = d / "config.json"
        cfg.write_text("{}")
        r = bare_router(cfg)
        r._state = StateStore(d / "state.json")
        r._send_panel = lambda chat_id, text, reply_markup=None: r._send_msg(chat_id, text, reply_markup)
        return r, cfg

    def test_scheduler_and_watcher_follow_saved_settings(self) -> None:
        from core.scheduler import SpeedScheduler
        from monitor.health_watcher import HealthWatcher

        r, cfg = self._router()
        qbt = mock.Mock()
        r._scheduler = SpeedScheduler(qbt, FakeTG(), translator(), [1], threading.Event(), {"enabled": False})
        r._watcher = HealthWatcher(FakeTG(), translator(), [1], threading.Event(), {"enabled": False})

        r._handle_schedule_command(100, "on")
        self.assertTrue(r._scheduler.enabled)
        self.assertIsNone(r._state.get("scheduler_enabled"), "config.json is the only place for the switch (v2.30)")
        self.assertTrue(json.loads(cfg.read_text())["scheduler"]["enabled"])
        qbt.set_global_download_limit.assert_called()

        r._settings.save({("scheduler", "night_start"): "2:05", ("scheduler", "day_dl_limit_kb"): 100})
        summary = r._scheduler.get_summary()
        self.assertEqual(summary["night_start"], "02:05")
        self.assertEqual(summary["day_dl_bytes"], 100 * 1024)
        self.assertEqual(json.loads(cfg.read_text())["scheduler"]["night_start"], "02:05")  # normalised on disk

        r._settings.save({("monitor", "disk_warn_percent"): 10, ("monitor", "enabled"): True})
        self.assertTrue(r._watcher.enabled)
        self.assertEqual(r._watcher._disk_warn_pct, 50)
        self.assertEqual(json.loads(cfg.read_text())["monitor"]["disk_warn_percent"], 50)
        self.assertIsNone(r._state.get("alerts_enabled"))

    def test_panel_inputs_apply_live_without_error(self) -> None:
        """v2.26.0: a new night start showed an error and limits/thresholds waited for a restart."""
        from core.scheduler import SpeedScheduler
        from monitor.health_watcher import HealthWatcher
        from tests.helpers import consume

        r, cfg = self._router()
        r._scheduler = SpeedScheduler(mock.Mock(), FakeTG(), translator(), [1], threading.Event(), {"enabled": True})
        r._watcher = HealthWatcher(FakeTG(), translator(), [1], threading.Event(), {"enabled": True})
        for field, val in (("ss:night_start", "02:30"), ("ss:day_dl_limit_kb", "100"),
                           ("ms:disk_warn_percent", "70"), ("ms:temp_warn_celsius", "40")):
            self.assertTrue(consume(r, field, val))
        self.assertEqual(r.sent_msgs, [], "no error message")
        summary = r._scheduler.get_summary()
        self.assertEqual((summary["night_start"], summary["day_dl_bytes"]), ("02:30", 100 * 1024))
        self.assertEqual((r._watcher._disk_warn_pct, r._watcher._temp_warn_c), (70, 40))
        saved = json.loads(cfg.read_text())
        self.assertEqual((saved["scheduler"]["night_start"], saved["monitor"]["temp_warn_celsius"]), ("02:30", 40))

    def test_scheduler_retries_a_change_qbittorrent_refused(self) -> None:
        from api.qbittorrent import QBittorrentError
        from core.scheduler import SpeedScheduler

        qbt = mock.Mock()
        sched = SpeedScheduler(qbt, FakeTG(), translator(), [1], threading.Event(), {"enabled": True})
        sched.apply_now()
        qbt.set_global_download_limit.side_effect = QBittorrentError("down")
        r, _cfg = self._router()
        r._scheduler = sched
        with self.assertLogs("qbot.settings", "WARNING"):
            r._settings.save({("scheduler", "day_dl_limit_kb"): 10, ("scheduler", "night_dl_limit_kb"): 10})
        qbt.set_global_download_limit.side_effect = None
        qbt.set_global_download_limit.reset_mock()
        tick = mock.Mock()
        tick.is_set.side_effect = [False, True]
        sched._stop_event = tick
        sched._run()  # one loop iteration
        qbt.set_global_download_limit.assert_called_once_with(10 * 1024)

    def test_simple_component_setters(self) -> None:
        r, cfg = self._router()
        r._notifier = mock.Mock()
        r._automation = mock.Mock()
        r._terminal = mock.Mock()
        r._terminal.update_config.return_value = {"idle_minutes": 1}
        r._settings.save({("auto_recover", "enabled"): True})
        r._notifier.set_recover_enabled.assert_called_once_with(True)
        r._settings.save({("wan_monitor", "enabled"): False})
        r._automation.wan.set_enabled.assert_called_once_with(False)
        r._settings.save({("traffic", "enabled"): True})
        r._automation.traffic.set_enabled.assert_called_once_with(True)
        r._settings.save({("bot", "seed_target_hours"): 24, ("bot", "auto_pause_on_seed_target"): True})
        r._notifier.set_seed_target_hours.assert_called_once_with(24.0)
        r._notifier.set_global_auto_pause.assert_called_once_with(True)
        self.assertEqual(r._seed_target_hours, 24.0)
        r._settings.save({("qbittorrent", "default_save_path"): "/mnt/d"})
        r._automation.set_default_save_path.assert_called_once_with("/mnt/d")
        self.assertEqual(r._default_save_path, "/mnt/d")
        r._settings.save({("watchdog", "restart_command"): "/opt/etc/init.d/S89qbittorrent restart"})
        r._notifier.set_watchdog_restart_cmd.assert_called_once()
        r._automation.set_watchdog_restart_cmd.assert_called_once()
        r._settings.save({("terminal", "idle_minutes"): 0})
        self.assertEqual(json.loads(cfg.read_text())["terminal"]["idle_minutes"], 1)
        r._settings.save({("security", "pin_hash"): ""})
        self.assertFalse(r._pin.enabled)

    def test_terminal_manager_update_config_clamps(self) -> None:
        from core.terminal import TerminalManager

        t = TerminalManager({"enabled": True, "idle_minutes": 0, "command_timeout": 9999})
        self.assertTrue(t.enabled)
        self.assertEqual((t.idle_sec, t.timeout), (300, 600))
        self.assertEqual(t.update_config(idle_minutes=1, command_timeout=1), {"enabled": True, "idle_minutes": 1, "command_timeout": 5})

    def test_no_handler_writes_config_directly(self) -> None:
        root = Path(__file__).resolve().parent.parent
        offenders = [str(p.relative_to(root)) for p in (root / "handlers").rglob("*.py")
                     if "update_config_values" in p.read_text(encoding="utf-8")]
        self.assertEqual(offenders, [], "config.json is written only by core.settings_store")


class RoutingAndUiTests(unittest.TestCase):
    def test_every_route_has_a_handler_and_input_kinds_exist(self) -> None:
        import handlers.router as R
        from handlers.routing import INPUT_KINDS, ROUTES, CallbackCtx, handler_name

        for kind in ROUTES:
            self.assertTrue(callable(getattr(R.BotRouter, handler_name(kind), None)), kind)
        for kind in INPUT_KINDS:
            self.assertTrue(callable(getattr(R.BotRouter, f"_input_{kind}", None)), kind)
        from core.auth import Role

        ctx = CallbackCtx(cb={"id": "1"}, cb_id="1", chat_id=1, msg_id=2, user_id=3, parts=["tm", "x", "abc", "7"], role=Role.ADMIN)
        self.assertEqual((ctx.kind, ctx.sub, ctx.arg(2), ctx.num(3), ctx.num(2, -1), ctx.arg(9, "d")), ("tm", "x", "abc", 7, -1, "d"))
        self.assertTrue(ctx.is_admin)

    def test_ui_helpers(self) -> None:
        r = bare_router()
        self.assertEqual(r._btn_home()["callback_data"], "mn:home")
        for b in (r._btn_back("x:m"), r._btn_cancel("x:m"), r._btn_refresh("x:r")):
            self.assertTrue(b["text"].strip() and b["callback_data"].startswith("x:"))
        r._deny("cb")
        self.assertEqual(r._tg.calls[-1][2], True)


class MainSplitTests(unittest.TestCase):
    def setUp(self) -> None:
        import core.formatters as F  # build_services binds the formatters to its translator: restore afterwards

        self.addCleanup(F.set_translator, F._CTX["tr"])

    def test_build_services_wires_everything_without_starting_network(self) -> None:
        import main as M
        from core.config import _deep_merge

        d = tmpdir()
        cfg = _deep_merge(DEFAULT_CONFIG, {"telegram": {"bot_token": "1:a", "admin_ids": [7]},
                                           "servers": {"profiles": [{"name": "nas", "password": "pw2"}]}})
        (d / "config.json").write_text(json.dumps(cfg))
        self.assertEqual(M.collect_secrets(cfg), ["1:a", "", "pw2"])
        starts = [mock.patch.object(cls, "start", lambda self: None)
                  for cls in (M.SpeedScheduler, M.HealthWatcher, M.AutomationService, M.CompletionNotifier)]
        with mock.patch.object(M, "_connect_qbt_with_retry", return_value=("v5.0.0", "", "")), \
                mock.patch.object(M, "_connect_tg_with_retry", return_value={"username": "b", "id": 1}):
            for p in starts:
                p.start()
            try:
                svc = M.build_services(cfg, d / "config.json", M.logging.getLogger("t"), threading.Event(), [], d / "q.log")
            finally:
                for p in starts:
                    p.stop()
        self.assertIsNotNone(svc)
        assert svc is not None
        try:
            self.assertEqual(svc.admin_ids, [7])
            svc.router._settings.save({("scheduler", "notify_on_switch"): True})
            self.assertTrue(svc.scheduler.config_values()["notify_on_switch"])
            self.assertTrue(json.loads((d / "config.json").read_text())["scheduler"]["notify_on_switch"])
        finally:
            svc.router.shutdown()

    def test_build_services_stops_when_a_stop_is_requested_while_waiting(self) -> None:
        import main as M

        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        with mock.patch.object(M, "_connect_qbt_with_retry", return_value=("", "stopped", "")):
            self.assertIsNone(M.build_services(cfg, tmpdir() / "c.json", M.logging.getLogger("t"), threading.Event(), [], tmpdir() / "l"))


class MainTests(unittest.TestCase):
    def test_legacy_state_flags_move_to_config_once(self) -> None:
        import main
        from core.state import StateStore
        d = tmpdir()
        cfg_path = d / "config.json"
        cfg = {"telegram": {"bot_token": "1:a", "admin_ids": [1]}, "qbittorrent": {"url": "http://x"},
               "scheduler": {"enabled": False}, "monitor": {"enabled": True}}
        cfg_path.write_text(json.dumps(cfg))
        state = StateStore(d / "state.json")
        state.set("scheduler_enabled", True)
        state.set("alerts_enabled", True)
        main.migrate_legacy_state_flags(cfg, cfg_path, state, logging.getLogger("t"))
        saved = json.loads(cfg_path.read_text())
        self.assertTrue(saved["scheduler"]["enabled"], "the newer state value wins once")
        self.assertTrue(cfg["scheduler"]["enabled"])
        self.assertIsNone(state.get("scheduler_enabled"))
        self.assertIsNone(state.get("alerts_enabled"))
        before = cfg_path.read_text()
        main.migrate_legacy_state_flags(cfg, cfg_path, state, logging.getLogger("t"))
        self.assertEqual(cfg_path.read_text(), before, "nothing left to move")

    def test_only_the_backlog_can_be_stale(self) -> None:
        import main
        old_cmd = {"message": {"text": "/pauseall", "date": 100}}
        press = {"callback_query": {"data": "x"}}
        self.assertTrue(main.is_stale_update(old_cmd, 1000.0, backlog=True))
        self.assertTrue(main.is_stale_update(press, 1000.0, backlog=True))
        self.assertFalse(main.is_stale_update(old_cmd, 1000.0, backlog=False), "a wrong router clock is no reason")
        self.assertFalse(main.is_stale_update(press, 1000.0, backlog=False))

    def test_shutdown_fits_in_the_supervisors_wait(self) -> None:
        import main
        self.assertLessEqual(main.SHUTDOWN_BUDGET_SEC, 15)
        unit = (ROOT / "deploy" / "qbot.service").read_text()
        self.assertIn("TimeoutStopSec=40", unit)
        self.assertIn("UMask=0077", unit)
        self.assertRegex((ROOT / "deploy" / "S99qbot").read_text(), r"STOP_WAIT=40")

    def test_shutdown_spends_the_budget_once(self) -> None:
        import main
        calls: list[tuple[str, float]] = []
        clock = {"t": 100.0}

        class Svc:
            def __init__(self, name: str) -> None:
                self.name = name

            def join(self, timeout: float = 0.0) -> None:   # a service that never stops uses all it gets
                calls.append((self.name, timeout))
                clock["t"] += timeout

        router = mock.Mock()
        state = mock.Mock()
        svc = mock.Mock(router=router, state=state, scheduler=Svc("s"), watcher=Svc("w"), notifier=Svc("n"),
                        automation=Svc("a"), heartbeat=Svc("h"), dispatcher=None)
        with mock.patch.object(main.time, "monotonic", lambda: clock["t"]):
            main.shutdown(svc, budget=8.0)
        self.assertEqual(state.flush.call_count, 2, "written first and again at the end")
        router.shutdown.assert_called_once()
        self.assertEqual(calls[0], ("n", 5.0), "at most 5 s for one service")
        self.assertLessEqual(sum(t for _n, t in calls), 8.0)
        self.assertEqual(calls[-1][1], 0.0, "nothing is left for the last one")

    def test_secrets_include_the_indexer_key(self) -> None:
        import main
        cfg = {"telegram": {"bot_token": "1:tok"}, "qbittorrent": {"password": "pw"},
               "search": {"indexer_key": "abcdef0123456789"}, "media_server": {"token": ""}}
        self.assertIn("abcdef0123456789", main.collect_secrets(cfg))


class RoutingTests(unittest.TestCase):
    def test_routes_commands_and_pin(self) -> None:
        from core.security import is_critical_callback
        from handlers import commands as C
        from handlers.routing import ROUTES
        self.assertFalse(ROUTES["me"].admin, "/me is for everyone the bot knows")
        for kind in ("rq", "nt", "ix", "us"):
            self.assertTrue(ROUTES[kind].admin, kind)
        by_name = {c.name: c for c in C.COMMANDS}
        self.assertFalse(by_name["me"].admin)
        self.assertTrue(by_name["requests"].admin)
        self.assertTrue(is_critical_callback(["qs", "pk"]), "installing packages needs the PIN")
        self.assertFalse(is_critical_callback(["qs", "rt"]))
        self.assertFalse(hasattr(C, "Access"), "unused alias removed")

    def test_router_file_stays_small(self) -> None:
        for rel, limit in (("handlers/router.py", 700), ("core/notifier.py", 800)):
            self.assertLess(len((ROOT / rel).read_text(encoding="utf-8").splitlines()), limit, rel)


OLD = {
    "telegram": {"bot_token": "1:abc", "admin_ids": [7]},
    "qbittorrent": {"url": "http://127.0.0.1:9080", "password": "qb"},
    "torrent": {"backend": "transmission", "backends": ["transmission", "qbittorrent"], "primary": "transmission"},
    "transmission": {"url": "http://127.0.0.1:9091/transmission/rpc", "password": "tr-secret"},
    "watchdog": {"auto_restart_min": 5, "transmission_restart_cmd": "x", "secondary_probe_every": 6},
}


class OldSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = tmpdir() / "config.json"
        self.path.write_text(json.dumps(OLD), encoding="utf-8")
        self.path.chmod(0o600)

    def test_old_config_loads_and_is_cleaned(self) -> None:
        cfg, warnings = load_config(self.path)
        self.assertEqual(warnings, [])
        self.assertEqual((cfg["qbittorrent"]["password"], cfg["watchdog"]["auto_restart_min"]), ("qb", 5))
        for f in self.path.parent.iterdir():   # config.json and its backup: the old password is in neither
            text = f.read_text(encoding="utf-8")
            self.assertNotIn("transmission", text, f.name)
            self.assertNotIn("tr-secret", text, f.name)
            self.assertEqual(f.stat().st_mode & 0o777, 0o600, f.name)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved, {"telegram": OLD["telegram"], "qbittorrent": OLD["qbittorrent"], "watchdog": {"auto_restart_min": 5}})

    def test_a_clean_config_is_not_rewritten(self) -> None:
        load_config(self.path)
        os.utime(self.path, (1000, 1000))
        load_config(self.path)
        self.assertEqual(self.path.stat().st_mtime, 1000)

    def test_old_down_marker_is_removed(self) -> None:
        state = StateStore(self.path.parent / "state.json")
        state.set("secondary_down", {"transmission": 1}, durable=True)
        main.migrate_legacy_state_flags(json.loads(json.dumps(DEFAULT_CONFIG)), self.path, state, logging.getLogger("t"))
        self.assertIsNone(state.get("secondary_down"))


class SingleClientPanelTests(unittest.TestCase):
    def test_security_panel_and_old_buttons(self) -> None:
        r = full_router()
        cbs = _cbs(r._render_settings_security()[1])
        self.assertNotIn("cf:cl", cbs)
        for cb in ("cf:in:url", "cf:in:user", "cf:in:pass", "cf:web"):   # the qBittorrent login stays editable
            self.assertIn(cb, cbs)
        r._cf_input_prompt("tr_url", "1", 7, 2, 7)   # a button in an old message: ignored
        self.assertNotIn(7, r._pending_inputs)


if __name__ == "__main__":
    unittest.main()
