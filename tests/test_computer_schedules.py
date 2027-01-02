"""My Computer: several PCs, SSH key script, schedules and on/off notices."""

from __future__ import annotations

import json
import threading
import unittest
from datetime import datetime, timedelta
from unittest import mock

from core.state import StateStore
from handlers.router_parts.computer import clean_schedules, schedule_matches_day
from tests.helpers import bare_router, press, tmpdir


class ComputersAndSchedulesTests(unittest.TestCase):
    def _router(self):
        import core.computer as C
        from tests.helpers import consume

        d = tmpdir()
        cfg = d / "config.json"
        cfg.write_text(json.dumps({"computer": {"name": "Main", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.1.10"}}))
        r = bare_router(cfg)
        r._cfg.update(json.loads(cfg.read_text()))
        r._computer = C.ComputerManager(r._cfg["computer"], d)
        from core.auth import AuthManager
        r._auth = AuthManager([7], [])
        r._run_bg = lambda fn, *a, **k: fn(*a)
        r._pc_thread = lambda fn, *a: fn(*a)
        r._shutdown_event = threading.Event()
        return r, cfg, consume

    def test_add_select_edit_remove(self) -> None:
        r, cfg, _consume = self._router()
        with mock.patch("core.computer.ComputerManager.is_online", return_value=False):
            press(r, "pc:new")
            self.assertEqual(r._pc_sel(), 1)
            press(r, "pc:in:mac")
            self.assertTrue(r._consume_pending_input(100, 7, 0, "aa-bb-cc-dd-ee-02"))
            r._consume_pending_input(100, 7, 0, "x")
            press(r, "pc:in:name")
            r._consume_pending_input(100, 7, 0, "Office")
            saved = json.loads(cfg.read_text())
            self.assertEqual(saved["computers"]["extra"][0]["mac"], "AA:BB:CC:DD:EE:02")
            self.assertEqual(saved["computers"]["extra"][0]["name"], "Office")
            self.assertEqual(saved["computer"]["mac"], "AA:BB:CC:DD:EE:01", "the first computer is untouched")
            self.assertEqual([r._pc_name(i) for i in range(2)], ["Main", "Office"])
            press(r, "pc:m")
            kb = json.dumps(r.updates[-1][2])
            self.assertIn("pc:sel:0", kb)
            self.assertIn("pc:sel:1", kb)
            press(r, "pc:sel:0")
            self.assertEqual(r._pc_sel(), 0)
            r._settings.save({("computers", "schedules"): [{"pc": 1, "action": "wake", "time": "07:00", "days": "daily"},
                                                            {"pc": 0, "action": "off", "time": "23:00", "days": "daily"}]})
            press(r, "pc:sel:1")
            press(r, "pc:rmask")
            press(r, "pc:del:1")
        saved = json.loads(cfg.read_text())
        self.assertEqual(saved["computers"]["extra"], [])
        self.assertEqual([s["pc"] for s in saved["computers"]["schedules"]], [0])
        self.assertEqual(len(r._pc_list()), 1)

    def test_schedule_flow_and_tick(self) -> None:
        from datetime import datetime

        from handlers.router_parts.computer import clean_schedules, schedule_matches_day

        r, cfg, _consume = self._router()
        press(r, "pc:sch")
        press(r, "pc:sa")
        press(r, "pc:sb:wake")
        press(r, "pc:sr:wake:weekdays")
        self.assertTrue(r._consume_pending_input(100, 7, 0, "25:00"))
        self.assertTrue(r._consume_pending_input(100, 7, 0, "7:05"))
        self.assertTrue(r._consume_pending_input(100, 7, 0, "0"))  # repeat prompt: 0 = indefinite
        scheds = json.loads(cfg.read_text())["computers"]["schedules"]
        self.assertEqual(scheds, [{"pc": 0, "action": "wake", "time": "07:05", "recur": "weekdays", "enabled": True, "repeat": 0}])
        self.assertTrue(schedule_matches_day("weekend", 6) and not schedule_matches_day("weekend", 2))
        self.assertEqual(clean_schedules([{"pc": 5, "action": "wake", "time": "07:00"}, {"pc": 0, "action": "dance", "time": "07:00"}], 1), [])
        with mock.patch("core.computer.ComputerManager.wake", return_value=1) as wake:
            self.assertEqual(r._power_schedule_tick(datetime(2026, 12, 12, 7, 6)), [], "Saturday is not a weekday")
            self.assertEqual(len(r._power_schedule_tick(datetime(2026, 12, 14, 7, 6))), 1)
            self.assertEqual(r._power_schedule_tick(datetime(2026, 12, 14, 7, 7)), [], "once a day")
            self.assertEqual(r._power_schedule_tick(datetime(2026, 12, 15, 7, 30)), [], "too late: outside the window")
        wake.assert_called_once()
        self.assertTrue(any("Main" in t for t, _ in r.sent_msgs))
        press(r, "pc:st:0")
        self.assertFalse(json.loads(cfg.read_text())["computers"]["schedules"][0]["enabled"])
        press(r, "pc:sx:0")
        self.assertEqual(json.loads(cfg.read_text())["computers"]["schedules"], [])

    def test_wake_command(self) -> None:
        r, _cfg, _consume = self._router()
        r._settings.save({("computers", "extra"): [{"name": "Office PC", "mac": "AA:BB:CC:DD:EE:02", "ip": ""}]})
        with mock.patch("core.computer.ComputerManager.wake", return_value=1) as wake:
            r._dispatch_command(100, 7, __import__("core.auth", fromlist=["Role"]).Role.ADMIN, "/wake", "office")
        wake.assert_called_once()
        self.assertIn("Office PC", r.updates[-1][1])
        r._dispatch_command(100, 7, __import__("core.auth", fromlist=["Role"]).Role.ADMIN, "/wake", "nope")
        self.assertIn("/wake", r.sent_msgs[-1][0])


class WindowsKeyTests(unittest.TestCase):
    def test_key_is_restricted_to_the_wrapper_and_the_router(self) -> None:
        from core import computer as C
        s = C.windows_setup_script("ssh-ed25519 AAAATEST qbot", router_ip="192.168.1.1")
        self.assertIn('restrict,from=`"192.168.1.1`",command=`"powershell.exe', s)
        self.assertIn("qbot-power.ps1", s)
        self.assertIn('-notlike "*$body*"', s, "an older unrestricted line for the same key is replaced")
        self.assertNotIn("from=", C.windows_setup_script("ssh-ed25519 AAAATEST qbot"))
        wrapper = C.windows_power_wrapper()
        for cmd in C.WINDOWS_COMMANDS.values():
            self.assertEqual(wrapper.count(C._ps_quote(cmd)), 1, cmd)
        self.assertIn("SSH_ORIGINAL_COMMAND", wrapper)
        self.assertIn("exit 1", wrapper)
        self.assertNotIn("Invoke-Expression", wrapper, "the requested command is never executed as given")

    def test_local_ip_towards(self) -> None:
        from core import computer as C
        self.assertEqual(C.local_ip_towards("not an ip"), "")
        self.assertIn(C.local_ip_towards("127.0.0.1"), ("127.0.0.1", ""))


class ComputerNotifyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = bare_router()
        self.r._state = StateStore(tmpdir() / "state.json")

    def test_notify_default_on_and_toggles(self) -> None:
        self.assertTrue(self.r._pc_notify_on())
        self.r._state.set("pc_notify", False, durable=True)
        self.assertFalse(self.r._pc_notify_on())


class RecurrenceMatchTests(unittest.TestCase):
    def test_once_matches_only_its_date(self) -> None:
        sc = {"recur": "once", "date": "2026-12-25"}
        self.assertTrue(schedule_matches_day("once", 4, sc, datetime(2026, 12, 25, 9, 0)))
        self.assertFalse(schedule_matches_day("once", 5, sc, datetime(2026, 12, 26, 9, 0)))

    def test_weekly_matches_chosen_days(self) -> None:
        sc = {"recur": "weekly", "dow": [0, 2, 4]}  # Mon/Wed/Fri
        self.assertTrue(schedule_matches_day("weekly", 2, sc, datetime(2026, 12, 23)))
        self.assertFalse(schedule_matches_day("weekly", 1, sc, datetime(2026, 12, 22)))

    def test_monthly_matches_day_of_month(self) -> None:
        sc = {"recur": "monthly", "dom": 15}
        self.assertTrue(schedule_matches_day("monthly", 1, sc, datetime(2026, 12, 15)))
        self.assertFalse(schedule_matches_day("monthly", 2, sc, datetime(2026, 12, 16)))

    def test_clean_maps_legacy_days_and_drops_bad(self) -> None:
        out = clean_schedules([{"pc": 0, "action": "wake", "time": "07:00", "days": "weekdays"}], 1)
        self.assertEqual(out[0]["recur"], "weekdays")
        # weekly without any day is dropped; monthly out of range is dropped; once without a date is dropped
        self.assertEqual(clean_schedules([{"pc": 0, "action": "wake", "time": "07:00", "recur": "weekly", "dow": []}], 1), [])
        self.assertEqual(clean_schedules([{"pc": 0, "action": "wake", "time": "07:00", "recur": "monthly", "dom": 31}], 1), [])
        self.assertEqual(clean_schedules([{"pc": 0, "action": "wake", "time": "07:00", "recur": "once"}], 1), [])


class _Base(unittest.TestCase):
    def _router(self):
        return ComputersAndSchedulesTests._router(self)  # type: ignore[arg-type]


class OneTimeFlowTests(_Base):
    def test_once_runs_then_disables(self) -> None:
        r, cfg, _consume = self._router()
        press(r, "pc:sa")
        press(r, "pc:sb:wake")
        press(r, "pc:sr:wake:once")
        day = datetime.now() + timedelta(days=30)   # a fixed date would lie in the past one day and be refused
        self.assertTrue(r._consume_pending_input(100, 7, 0, f"{day:%d.%m.%Y}"))   # date
        self.assertTrue(r._consume_pending_input(100, 7, 0, "09:00"))         # time (no repeat prompt for once)
        sc = json.loads(cfg.read_text())["computers"]["schedules"][0]
        self.assertEqual((sc["recur"], sc["date"], sc["time"]), ("once", f"{day:%Y-%m-%d}", "09:00"))
        with mock.patch("core.computer.ComputerManager.wake", return_value=1):
            self.assertEqual(len(r._power_schedule_tick(day.replace(hour=9, minute=1))), 1)
        self.assertFalse(json.loads(cfg.read_text())["computers"]["schedules"][0]["enabled"], "one-time spent")

    def test_repeat_counts_down(self) -> None:
        r, cfg, _consume = self._router()
        press(r, "pc:sa")
        press(r, "pc:sb:wake")
        press(r, "pc:sr:wake:daily")
        self.assertTrue(r._consume_pending_input(100, 7, 0, "08:00"))   # time
        self.assertTrue(r._consume_pending_input(100, 7, 0, "2"))        # repeat twice
        self.assertEqual(json.loads(cfg.read_text())["computers"]["schedules"][0]["repeat"], 2)
        with mock.patch("core.computer.ComputerManager.wake", return_value=1):
            r._power_schedule_tick(datetime(2026, 12, 20, 8, 1))
            self.assertEqual(json.loads(cfg.read_text())["computers"]["schedules"][0]["repeat"], 1)
            r._power_schedule_tick(datetime(2026, 12, 21, 8, 1))
        sc = json.loads(cfg.read_text())["computers"]["schedules"][0]
        self.assertEqual(sc["repeat"], 0)
        self.assertFalse(sc["enabled"], "exhausted repeat disables the schedule")


class WeeklyFlowTests(_Base):
    def test_weekly_toggle_and_save(self) -> None:
        r, cfg, _consume = self._router()
        press(r, "pc:sa")
        press(r, "pc:sb:wake")
        press(r, "pc:sr:wake:weekly")       # opens the day toggles (mask 0)
        press(r, "pc:sw:wake:0:0")           # +Mon -> mask 1
        press(r, "pc:sw:wake:1:2")           # +Wed -> mask 5
        press(r, "pc:sd:wake:5")             # continue with Mon+Wed
        self.assertTrue(r._consume_pending_input(100, 7, 0, "06:30"))  # time
        self.assertTrue(r._consume_pending_input(100, 7, 0, "0"))       # repeat indefinite
        sc = json.loads(cfg.read_text())["computers"]["schedules"][0]
        self.assertEqual((sc["recur"], sc["dow"]), ("weekly", [0, 2]))


if __name__ == "__main__":
    unittest.main()
