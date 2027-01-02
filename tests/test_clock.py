"""Time zones and a router clock that is not set yet."""

from __future__ import annotations

import os
import threading
import time
import types
import unittest
from unittest import mock


class ClockTests(unittest.TestCase):
    def setUp(self) -> None:
        from core import clock
        self.c = clock
        self.addCleanup(clock.apply, "")

    def test_parse_and_normalize(self) -> None:
        c = self.c
        self.assertEqual(c.parse_offset("+03:00"), 180)
        self.assertEqual(c.parse_offset("UTC-5"), -300)
        self.assertEqual(c.parse_offset("+0545"), 345)
        self.assertIsNone(c.parse_offset("+15"))
        self.assertIsNone(c.parse_offset("+03:75"))
        self.assertEqual(c.normalize(""), "")
        self.assertEqual(c.normalize("system"), "")
        self.assertEqual(c.normalize("utc"), "UTC")
        self.assertEqual(c.normalize("+5:30"), "+05:30")
        self.assertEqual(c.normalize("europe/istanbul"), "Europe/Istanbul")
        for bad in ("../../etc/passwd", "Mars/Olympus_Mons", "a b"):
            with self.assertRaises(ValueError, msg=bad):
                c.normalize(bad)
        self.assertEqual(c.posix_rule("+03:00"), "<+0300>-3")
        self.assertEqual(c.posix_rule("-05:30"), "<-0530>5:30")
        self.assertEqual(c.posix_rule("Asia/Tokyo"), "JST-9")
        self.assertIsNone(c.posix_rule(""))
        self.assertEqual(c.suggestions("ja"), ("Asia/Tokyo",))
        self.assertEqual(c.suggestions("pt-BR"), ("Europe/Lisbon", "America/Sao_Paulo"))

    @unittest.skipUnless(os.name == "posix" and hasattr(time, "tzset"), "POSIX time zones")
    def test_apply_changes_local_time_and_can_be_undone(self) -> None:
        c = self.c
        self.assertTrue(c.apply("+05:30"))
        self.assertEqual(c.current(), "+05:30")
        self.assertEqual(c.utc_offset_minutes(), 330)
        self.assertIn("(UTC+05:30)", c.now_label())
        self.assertFalse(c.system_clock_is_utc())
        self.assertTrue(c.apply("Europe/Istanbul"))
        self.assertEqual(c.utc_offset_minutes(), 180)
        self.assertFalse(c.apply("Mars/Base"), "an invalid name is not applied")
        self.assertEqual(c.current(), "Europe/Istanbul")
        self.assertTrue(c.apply(""))
        self.assertEqual(c.current(), "")


class ClockGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        from core import clock
        self.clock = clock
        clock.reset_trust()
        self.addCleanup(clock.reset_trust)

    def test_plausible_and_trusted(self) -> None:
        c = self.clock
        self.assertTrue(c.plausible(c.EARLIEST_PLAUSIBLE_TS + 1))
        self.assertFalse(c.plausible(1_600_000_000))
        self.assertFalse(c.time_trusted(now=1_600_000_000, uptime=60))
        self.assertTrue(c.time_trusted(now=1_600_000_000, uptime=c.CLOCK_WAIT_SEC + 1), "no time server: run anyway")
        c.reset_trust()
        self.assertTrue(c.time_trusted(now=c.EARLIEST_PLAUSIBLE_TS + 5, uptime=1))
        self.assertTrue(c.time_trusted(now=1, uptime=1), "once trusted it stays trusted")

    def test_timed_steps_wait(self) -> None:
        from core.automation import AutomationService
        auto = AutomationService.__new__(AutomationService)
        ran: list[str] = []
        names = ["_check_oom_once", "_check_disk_guard_once", "_check_disk_forecast_once", "_check_auto_backup_once",
                 "_check_digest_once", "_check_auto_opkg_once", "_check_qbot_update_once", "_check_auto_smart_once",
                 "_check_wan_ip_once", "_check_traffic_cap_once", "_check_wan_monitor_once", "_sample_speed",
                 "_check_watchlist_once", "_run_periodic"]
        for name in names:
            setattr(auto, name, (lambda n: lambda: ran.append(n))(name))
        auto.traffic = types.SimpleNamespace(sample=lambda: ran.append("traffic"), flush=lambda force=False: None)
        stop = threading.Event()
        auto._stop_event = types.SimpleNamespace(is_set=stop.is_set, wait=lambda s: stop.set())
        auto._logger = mock.Mock()
        with mock.patch.object(self.clock, "time_trusted", lambda: False):
            AutomationService._run(auto)
        self.assertNotIn("_check_digest_once", ran)
        self.assertNotIn("traffic", ran)
        self.assertIn("_check_oom_once", ran, "protection keeps running")
        self.assertIn("_check_disk_guard_once", ran)


if __name__ == "__main__":
    unittest.main()
