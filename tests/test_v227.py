"""v2.27.0: central settings store, live wiring, routing table, UI helpers, client hook, main() split,
add-wizard action table and the seed-target notification regression."""

from __future__ import annotations

import json
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import core.notifier as N
from core.config import DEFAULT_CONFIG, ConfigError
from core.settings_store import SettingsStore, check_setting
from core.state import StateStore
from tests.helpers import FakeTG, bare_router, tmpdir, translator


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


class TelegramHookTests(unittest.TestCase):
    def test_sent_hook_called_and_isolated(self) -> None:
        from telegram.client import TelegramClient

        tg = TelegramClient("1:abc")
        seen: list[tuple[int, int]] = []
        tg.add_sent_hook(lambda c, m: seen.append((c, m)))
        tg.add_sent_hook(lambda c, m: 1 / 0)
        with mock.patch.object(tg, "_call", return_value={"message_id": 7, "chat": {"id": 42}}):
            res = tg.send_message(42, "hi")
        self.assertEqual(res["message_id"], 7)
        self.assertEqual(seen, [(42, 7)])
        self.assertFalse(hasattr(tg.send_message, "__wrapped__"))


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


class SeedTargetRegressionTests(unittest.TestCase):
    """v2.26.0 and earlier only checked the seed target for unfinished torrents, so it never fired."""

    def _notifier(self, torrents: list[dict[str, Any]], state: StateStore):
        tg = FakeTG()
        paused: list[Any] = []
        hits: list[Any] = []

        class Q:
            def get_torrents(self, **k): return [dict(t) for t in torrents]
            def pause_torrents(self, h): paused.append(h)
            def get_connection_info(self): return {"url": "http://127.0.0.1:8080"}

        n = N.CompletionNotifier(Q(), tg, translator(), [1], threading.Event(), notify_on_seed_target=True,
                                 seed_target_hours=2, auto_pause_on_seed_target=True, state=state,
                                 on_seed_target_reached=hits.append)
        n._warmup_until = 0.0   # test steady state, past the v2.33.1 warm-up
        return n, tg, paused, hits

    @staticmethod
    def _torrent(h: str, seeding_hours: float) -> dict[str, Any]:
        return {"hash": h * 40, "name": f"Ubuntu-{h}", "state": "uploading", "progress": 1.0, "size": 100, "amount_left": 0,
                "seeding_time": int(seeding_hours * 3600), "time_active": int(seeding_hours * 3600) + 60, "added_on": 1}

    def test_seed_target_notifies_and_auto_pauses_completed_torrent(self) -> None:
        torrents = [self._torrent("a", 1.5)]
        state = StateStore(tmpdir() / "s.json")
        n, tg, paused, hits = self._notifier(torrents, state)
        n._poll_once()  # below the target: nothing yet
        self.assertEqual((paused, tg.sent), ([], []))
        torrents[0] = self._torrent("a", 3)
        n._poll_once()
        n._poll_once()  # only once
        self.assertEqual(paused, ["a" * 40])
        self.assertEqual(len(hits), 1)
        self.assertEqual(len([m for m in tg.sent if "Ubuntu-a" in m["text"]]), 1)
        self.assertEqual(state.get("seed_target_notified"), ["a" * 40])

    def test_torrents_already_past_the_target_are_baselined_silently(self) -> None:
        torrents = [self._torrent("b", 500), self._torrent("c", 1)]
        state = StateStore(tmpdir() / "s.json")
        n, tg, paused, hits = self._notifier(torrents, state)
        n._poll_once()
        self.assertEqual((paused, hits, tg.sent), ([], [], []))
        self.assertTrue(state.get_bool("seed_target_baselined", False))
        torrents[1] = self._torrent("c", 2.5)
        n._poll_once()
        self.assertEqual(paused, ["c" * 40])
        # a restart keeps the baseline: nothing is repeated
        n2, tg2, paused2, _ = self._notifier(torrents, state)
        n2._poll_once()
        self.assertEqual((paused2, tg2.sent), ([], []))


class PreaddActionTableTests(unittest.TestCase):
    def test_every_action_has_a_handler_and_invalid_indexes_are_ignored(self) -> None:
        import handlers.router as R
        from core.auth import Role

        for act, (name, min_parts) in R.BotRouter._PREADD_ACTIONS.items():
            self.assertTrue(callable(getattr(R.BotRouter, name, None)), act)
            self.assertGreaterEqual(min_parts, 3)
        r = bare_router()
        r._prune_pending = lambda: None
        r._render_preadd_files = lambda pid, page: ("FILES", {"inline_keyboard": []})
        item = {"user_id": 7, "files": [{"index": 0, "name": "a.mkv", "size": 1, "folder": ""}], "selected": {0}}
        r._pending_adds = {"p1": item}
        r._handle_preadd_callback("cb", 100, 5, 7, Role.ADMIN, ["pa", "p1", "ft", "0", "x"])
        r._handle_preadd_callback("cb", 100, 5, 7, Role.ADMIN, ["pa", "p1", "ft", "0", "9"])
        self.assertEqual(item["selected"], {0})
        r._handle_preadd_callback("cb", 100, 5, 7, Role.ADMIN, ["pa", "p1", "ft", "0", "0"])
        self.assertEqual(item["selected"], set())
        n = len(r._tg.calls)
        r._handle_preadd_callback("cb", 100, 5, 7, Role.ADMIN, ["pa", "p1", "zz"])
        self.assertEqual(len(r._tg.calls), n + 1, "unknown action is still answered")


if __name__ == "__main__":
    unittest.main()
