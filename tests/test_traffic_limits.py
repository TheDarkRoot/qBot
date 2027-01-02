"""Traffic limit, reset day and weekday speed modes."""

from __future__ import annotations

import unittest
from datetime import date, datetime
from unittest import mock

from tests.helpers import _MemState, translator


class TrafficCapTests(unittest.TestCase):
    def test_levels_once_per_month(self) -> None:
        from core.traffic import TrafficMeter, clamp_cap
        st = _MemState()
        m = TrafficMeter(st, None, enabled=True, cap_gb=10)
        gib = 1024 ** 3
        dec = date(2026, 12, 15)
        self.assertIsNone(m.take_cap_alert(dec))
        m._data["months"]["2026-12"] = [7 * gib, int(1.5 * gib), 0, 0]
        self.assertEqual(m.cap_status(dec)["pct"], 85)
        self.assertEqual(m.take_cap_alert(dec), 80)
        self.assertIsNone(m.take_cap_alert(dec), "told once")
        m._data["months"]["2026-12"] = [9 * gib, 2 * gib, 0, 0]
        self.assertEqual(m.take_cap_alert(dec), 100)
        self.assertIsNone(m.take_cap_alert(dec))
        m._data["months"]["2027-01"] = [int(9.5 * gib), 0, 0, 0]
        self.assertEqual(m.take_cap_alert(date(2027, 1, 20)), 80, "a new month starts over")
        m.set_cap(0)
        self.assertIsNone(m.cap_status(dec))
        self.assertEqual((clamp_cap("x"), clamp_cap(-5), clamp_cap(float("nan")), clamp_cap(10**9)), (0.0, 0.0, 0.0, 100_000.0))


class WeekdayModeTests(unittest.TestCase):
    def test_modes_override_the_night_window(self) -> None:
        import threading

        from core.scheduler import SpeedScheduler, normalize_day_modes
        self.assertEqual(normalize_day_modes(["day", "bogus"]), ["day"] + ["window"] * 6)
        s = SpeedScheduler(mock.Mock(), mock.Mock(), translator("en"), [], threading.Event(),
                           {"night_start": "01:00", "night_end": "07:00",
                            "day_modes": ["window", "window", "window", "window", "window", "night", "day"]})
        self.assertEqual(s.current_window_profile(datetime(2026, 12, 14, 3, 0)), "night")   # Monday 03:00
        self.assertEqual(s.current_window_profile(datetime(2026, 12, 14, 12, 0)), "day")
        self.assertEqual(s.current_window_profile(datetime(2026, 12, 19, 12, 0)), "night")  # Saturday: night all day
        self.assertEqual(s.current_window_profile(datetime(2026, 12, 20, 3, 0)), "day")     # Sunday: day all day
        s.update_config(day_modes=["day"] * 7)
        self.assertEqual(s.config_values()["day_modes"], ["day"] * 7)


GIB = 1024 ** 3


class TrafficPeriodTests(unittest.TestCase):
    def test_billing_period(self) -> None:
        from core.traffic import billing_period, clamp_reset_day
        self.assertEqual(billing_period(date(2026, 12, 20), 15), (date(2026, 12, 15), date(2027, 1, 14)))
        self.assertEqual(billing_period(date(2026, 12, 10), 15), (date(2026, 11, 15), date(2026, 12, 14)))
        self.assertEqual(billing_period(date(2027, 1, 5), 28), (date(2026, 12, 28), date(2027, 1, 27)))
        self.assertEqual(billing_period(date(2027, 3, 1), 1), (date(2027, 3, 1), date(2027, 3, 31)))
        self.assertEqual([clamp_reset_day(v) for v in (0, "15", 31, "x", None, -3)], [1, 15, 28, 1, 1, 1])

    def test_status_and_alerts_follow_the_plan_period(self) -> None:
        from core.traffic import TrafficMeter
        st = _MemState()
        m = TrafficMeter(st, None, enabled=True, cap_gb=10, reset_day=15)
        m._data["days"]["2026-12-14"] = [50 * GIB, 0, 0, 0]          # previous period
        m._data["days"]["2026-12-15"] = [4 * GIB, 1 * GIB, 0, 0]
        m._data["days"]["2026-12-20"] = [4 * GIB, 0, 0, 0]
        m._data["months"]["2026-12"] = [58 * GIB, 1 * GIB, 0, 0]
        status = m.cap_status(date(2026, 12, 20))
        self.assertEqual((status["used"], status["pct"], status["period"]), (9 * GIB, 90, "2026-12-15"))
        self.assertEqual(status["month"], "15.12–14.01.2027")
        self.assertEqual(m.take_cap_alert(date(2026, 12, 20)), 80)
        self.assertIsNone(m.take_cap_alert(date(2026, 12, 21)))
        m._data["days"]["2027-01-15"] = [9 * GIB, 0, 0, 0]
        self.assertEqual(m.take_cap_alert(date(2027, 1, 15)), 80, "a new plan period starts over")
        m.set_reset_day(1)
        self.assertEqual(m.cap_status(date(2026, 12, 20))["used"], 59 * GIB, "reset day 1: the calendar month")


if __name__ == "__main__":
    unittest.main()
