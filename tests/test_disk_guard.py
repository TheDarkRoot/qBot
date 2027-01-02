"""Disk forecast and cleanup offers."""

from __future__ import annotations

import threading
import unittest
from typing import Any
from unittest import mock

from tests.helpers import _MemState, tmpdir


class DiskForecastTests(unittest.TestCase):
    def test_regression_and_sampling(self) -> None:
        from core.disk_forecast import DiskForecaster, fit_slope
        from core.state import StateStore

        self.assertAlmostEqual(fit_slope([(0, 10.0), (1, 8.0), (2, 6.0)]), -2.0)
        self.assertIsNone(fit_slope([(1, 1.0)]))
        state = StateStore(tmpdir() / "s.json")
        fc = DiskForecaster(state)
        gib = 1024**3
        t0 = 1_000_000.0
        self.assertTrue(fc.add_sample("/mnt", 100 * gib, t0))
        self.assertFalse(fc.add_sample("/mnt", 99 * gib, t0 + 60), "at most one sample per 15 minutes")
        for i in range(1, 9):  # 1 GiB less every hour for 8 hours
            fc.add_sample("/mnt", (100 - i) * gib, t0 + i * 3600)
        result = fc.forecast(now=t0 + 8 * 3600)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertAlmostEqual(result["hours"], 92, delta=0.5)
        self.assertAlmostEqual(result["rate_per_day"] / gib, -24, delta=0.1)
        with_reserve = fc.forecast(reserve_bytes=20 * gib, now=t0 + 8 * 3600)
        assert with_reserve is not None
        self.assertAlmostEqual(with_reserve["hours"], 72, delta=0.5)
        again = DiskForecaster(state)  # survives restarts
        self.assertEqual(again.forecast(now=t0 + 8 * 3600)["hours"], result["hours"])
        again.add_sample("/other", 5 * gib, t0 + 9 * 3600)
        self.assertIsNone(again.forecast(now=t0 + 9 * 3600), "a new disk starts over")

    def test_stable_disk_and_too_little_history(self) -> None:
        from core.disk_forecast import DiskForecaster

        fc = DiskForecaster()
        for i in range(4):
            fc.add_sample("/mnt", 50, i * 3600)
        self.assertIsNone(fc.forecast(now=3 * 3600))
        for i in range(4, 10):
            fc.add_sample("/mnt", 50 + i, i * 3600)
        result = fc.forecast(now=9 * 3600)
        assert result is not None
        self.assertIsNone(result["hours"])

    def test_automation_alert_with_cooldown(self) -> None:
        from core.automation import AutomationService
        from core.state import StateStore
        from tests.helpers import FakeTG, translator

        state = StateStore(tmpdir() / "s.json")
        tg = FakeTG()
        auto = AutomationService(mock.Mock(), tg, translator(), [1], threading.Event(), state=state,
                                 disk_forecast_cfg={"enabled": True, "alert_hours": 48})
        free = {"v": 10 * 1024**3}
        auto.disk_guard_free_bytes = lambda: ("/mnt/d", free["v"])
        for i in range(10):
            free["v"] -= 512 * 1024**2  # -0.5 GiB per hour -> about 15 h left at the end
            auto._check_disk_forecast_once(now=1_000_000 + i * 3600)
        alerts = [m for m in tg.sent if "/mnt/d" in m["text"]]
        self.assertEqual(len(alerts), 1, [m["text"][:40] for m in tg.sent])
        auto._check_disk_forecast_once(now=1_000_000 + 11 * 3600)
        self.assertEqual(len([m for m in tg.sent if "/mnt/d" in m["text"]]), 1, "12 h cooldown")


class DiskCleanupTests(unittest.TestCase):
    def T(self, h: str, ratio: float, done_at: int, size: int = 10, progress: float = 1.0, seeding: int = 0) -> dict[str, Any]:
        return {"hash": h, "name": f"t{h}", "ratio": ratio, "completion_on": done_at, "size": size, "progress": progress,
                "seeding_time": seeding}

    def test_candidates_order_and_amount(self) -> None:
        from core.automation_parts.disk import cleanup_candidates
        torrents = [self.T("a", 0.2, 100), self.T("b", 1.5, 300), self.T("c", 0.1, 50, seeding=80 * 3600),
                    self.T("d", 2.0, 10, progress=0.5), self.T("e", 3.0, 0, size=0)]
        picked = cleanup_candidates(torrents, 15)
        self.assertEqual([p["hash"] for p in picked], ["c", "b"], "seeded enough first, oldest first, until enough")
        self.assertEqual([p["hash"] for p in cleanup_candidates(torrents, 10**9)], ["c", "b", "a"])
        self.assertEqual(cleanup_candidates(torrents, 15, lambda t: t["hash"] != "c")[0]["hash"], "b")

    def test_offer_once_and_single_use(self) -> None:
        from core.automation_parts import disk as D
        auto = mock.Mock()
        auto._state = _MemState()
        auto._same_device = lambda a, b: True
        sent: list[Any] = []
        auto._send_cleanup_offer = lambda path, items, offer: sent.append((items, offer))
        torrents = [self.T("b", 1.5, 300)]
        self.assertTrue(D.DiskMixin._offer_cleanup(auto, torrents, "/d", 5, now=1000.0))
        self.assertFalse(D.DiskMixin._offer_cleanup(auto, torrents, "/d", 5, now=2000.0), "at most every 12 hours")
        offer = sent[0][1]
        self.assertIn(D.CLEANUP_KEY, auto._state.durable)
        self.assertIsNone(D.DiskMixin.take_cleanup_offer(auto, "wrong", now=1100.0))
        self.assertEqual(D.DiskMixin.take_cleanup_offer(auto, offer["id"], now=1100.0)["hashes"], ["b"])
        self.assertIsNone(D.DiskMixin.take_cleanup_offer(auto, offer["id"], now=1200.0), "used once")
        auto._state.set(D.CLEANUP_KEY, {**offer, "used": False})
        self.assertIsNone(D.DiskMixin.take_cleanup_offer(auto, offer["id"], now=1000.0 + D.CLEANUP_TTL_SEC + 1), "expired")

    def test_only_the_cleanup_needs_the_pin(self) -> None:
        from core.security import is_critical_callback
        self.assertTrue(is_critical_callback(["dk", "cd", "abcd1234"]))
        self.assertFalse(is_critical_callback(["dk", "ck", "abcd1234"]))
        self.assertFalse(is_critical_callback(["dk", "fc"]), "the forecast switch stays free")


if __name__ == "__main__":
    unittest.main()
