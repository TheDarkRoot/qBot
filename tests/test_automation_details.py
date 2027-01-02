"""Automations, speed history and the router profile."""

from __future__ import annotations

import threading
import unittest
from datetime import datetime
from typing import Any
from unittest import mock

from tests.helpers import FakeTG, _MemState, tmpdir, translator


def _results(*items: tuple[str, int]) -> dict[str, Any]:
    return {"results": [{"title": t, "info_hash": f"{abs(hash(t)) % (1 << 64):040x}", "magnet": f"magnet:?xt=urn:btih:{abs(hash(t)) % (1 << 64):040x}",
                         "size": 1 << 30, "seeders": s, "source": "Test"} for t, s in items]}


class AutomationTests(unittest.TestCase):
    def service(self, **cfg: Any) -> Any:
        from core.automation import AutomationService
        from core.state import StateStore
        d = tmpdir()
        (d / "config.json").write_text("{}")
        self.tg = FakeTG()
        return AutomationService(mock.Mock(), self.tg, translator("en"), [1], threading.Event(),
                                 state=StateStore(d / "state.json"), config_path=d / "config.json", **cfg)

    def test_watchlist_baseline_then_new_results_with_add_buttons(self) -> None:
        import core.automation_parts.watchlist as W
        found = {"r": _results(("Ubuntu 24.04", 50), ("Ubuntu 22.04", 30))}
        auto = self.service(watchlist_cfg={"enabled": True, "interval_h": 1,
                                           "items": [{"q": "ubuntu", "min_seeders": 10}, {"q": "Ubuntu"}, {"q": "x"}]})
        self.assertEqual([i["q"] for i in auto.get_watchlist_config()["items"]], ["ubuntu"], "duplicates and short terms dropped")
        with mock.patch.object(W, "search_torrents", lambda *a, **k: found["r"]):
            auto._check_watchlist_once(now=10_000.0)
            self.assertEqual(self.tg.sent, [], "the first check only notes what exists")
            found["r"] = _results(("Ubuntu 24.04", 50), ("Ubuntu 22.04", 30), ("Ubuntu 26.04", 40), ("Ubuntu fake", 2))
            auto._check_watchlist_once(now=10_100.0)
            self.assertEqual(self.tg.sent, [], "not before the interval")
            auto._check_watchlist_once(now=10_000.0 + 3600)
        self.assertEqual(len(self.tg.sent), 1)
        msg = self.tg.sent[0]
        self.assertIn("Ubuntu 26.04", msg["text"])
        self.assertNotIn("Ubuntu fake", msg["text"], "below the minimum number of seeders")
        buttons = [b["callback_data"] for row in msg["markup"]["inline_keyboard"] for b in row]
        add = next(b for b in buttons if b.startswith("wl:add:"))
        self.assertIn("magnet:?xt=urn:btih:", auto.watch_hit(add.split(":")[2])["magnet"])
        self.assertIn("nw:wl:m", buttons)
        auto.update_watchlist_config(items=[])
        auto.check_watchlist_now()
        self.assertEqual(auto._state.get("watchlist_seen"), {}, "removed searches are forgotten")
        self.assertEqual(len(W.clean_watch_items([{"q": f"term {n}"} for n in range(20)])), W.MAX_WATCH_ITEMS)

    def test_weekly_backup_catches_up_after_downtime(self) -> None:
        auto = self.service(auto_backup_cfg={"enabled": True, "key": "k", "weekday": 0, "time": "04:00"})
        sent: list[datetime] = []
        auto.send_auto_backup_now = lambda chat_id=None: sent.append(now) or True  # type: ignore[method-assign]
        now = datetime(2026, 12, 9, 10, 0)                    # a Wednesday, just switched on
        auto._check_auto_backup_once(now)
        self.assertEqual(sent, [], "switching it on does not send at once")
        now = datetime(2026, 12, 14, 3, 0)                    # Monday, before 04:00
        auto._check_auto_backup_once(now)
        self.assertEqual(sent, [])
        now = datetime(2026, 12, 14, 4, 5)
        auto._check_auto_backup_once(now)
        auto._check_auto_backup_once(now)
        self.assertEqual(len(sent), 1)
        now = datetime(2026, 12, 23, 12, 0)                   # the router was off on Monday the 21st
        auto._check_auto_backup_once(now)
        self.assertEqual(len(sent), 2, "a missed backup is sent at the next check")

    def test_speed_samples_feed_the_history(self) -> None:
        auto = self.service()
        auto._qbt.get_transfer_info.return_value = {"dl_info_speed": 2_000_000, "up_info_speed": 100_000}
        auto._sample_speed()
        auto._sample_speed()                                  # within a minute: ignored
        dl, _ul, peak_dl, _peak_ul = auto.speed_history.series()
        self.assertEqual(dl[-1], 2_000_000)
        self.assertEqual(peak_dl, 2_000_000)
        self.assertEqual(auto._qbt.get_transfer_info.call_count, 1)

    def test_update_channel(self) -> None:
        auto = self.service()
        auto.set_update_channel("beta")
        self.assertEqual(auto._update_channel, "beta")
        auto.set_update_channel("nonsense")
        self.assertEqual(auto._update_channel, "stable")


class SpeedHistoryTests(unittest.TestCase):
    def test_hourly_averages_peaks_and_persistence(self) -> None:
        from core.speed_history import HOURS, SpeedHistory, sparkline
        st = _MemState()
        h = SpeedHistory(st)
        base = 1_700_000_000.0 // 3600 * 3600
        self.assertFalse(h.has_data())
        h.add(100, 10, now=base + 10)
        h.add(300, 30, now=base + 20)
        h.add(50, 5, now=base + 3600 + 10)
        dl, _ul, peak_dl, peak_ul = h.series(now=base + 3600 + 20)
        self.assertEqual(len(dl), HOURS)
        self.assertEqual(dl[-2:], [200.0, 50.0])
        self.assertEqual((peak_dl, peak_ul), (300.0, 30.0))
        self.assertTrue(h.has_data())
        again = SpeedHistory(st)                              # written when a new hour starts
        self.assertEqual(again.series(now=base + 3600 + 20)[0][-2], 200.0)
        h.add(1, 1, now=base + 30 * 3600)
        self.assertEqual(sum(1 for v in h.series(now=base + 30 * 3600)[0] if v is not None), 1, "old hours dropped")
        self.assertEqual(sparkline([None, 0, 50, 100]), "·▁▅█")
        self.assertEqual(sparkline([0, 0]), "▁▁")


class QbtProfileTests(unittest.TestCase):
    def test_recommend_apply_undo(self) -> None:
        from core import qbt_profile as P
        MB = 1024 * 1024
        self.assertEqual(P.recommended_profile(256 * MB), "low")
        self.assertEqual(P.recommended_profile(1024 * MB), "medium")
        self.assertEqual(P.recommended_profile(4096 * MB), "high")
        self.assertEqual(P.recommended_profile(0), "medium")
        qbt = mock.Mock()
        qbt.get_preferences.return_value = {"max_connec": 500, "max_active_downloads": 2, "dht": True}
        st = _MemState()
        changes = P.apply_profile(qbt, st, "low")
        self.assertEqual(changes, {"max_connec": 150}, "only known keys that differ are sent")
        qbt.set_preferences.assert_called_once_with({"max_connec": 150})
        self.assertEqual(st.get(P.STATE_KEY)["previous"], {"max_connec": 500})
        self.assertIn(P.STATE_KEY, st.durable)
        self.assertEqual(P.undo(qbt, st), {"max_connec": 500})
        qbt.set_preferences.assert_called_with({"max_connec": 500})
        self.assertEqual(P.undo(qbt, st), {}, "nothing left to undo")
        qbt.get_preferences.return_value = dict(P.PROFILES["low"])
        self.assertEqual(P.apply_profile(qbt, st, "low"), {})


if __name__ == "__main__":
    unittest.main()
