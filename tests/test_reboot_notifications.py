"""No false seeding or stalled notices while qBittorrent warms up after a reboot."""

from __future__ import annotations

import threading
import time
import unittest
from typing import Any

from core.notifier import CompletionNotifier
from core.state import StateStore
from tests.helpers import FakeTG, tmpdir, translator

H = [f"{i:040x}" for i in range(1, 5)]


def _notifier(state_data: dict[str, Any] | None = None, **kw: Any):
    import json
    d = tmpdir()
    if state_data is not None:
        (d / "state.json").write_text(json.dumps(state_data))
    st = StateStore(d / "state.json", flush_delay=0)
    q = type("Q", (), {})()
    q.listing = []
    q.get_torrents = lambda **k: [dict(t) for t in q.listing]
    q.paused = []
    q.pause_torrents = q.paused.append
    tg = FakeTG()
    n = CompletionNotifier(q, tg, translator("en"), [1], threading.Event(), state=st,
                           seed_target_hours=kw.pop("seed_target_hours", 140), notify_on_seed_target=True,
                           smart_rules_cfg=kw.pop("smart_rules_cfg", {"enabled": True, "stalled_days": 7, "action": "notify"}),
                           **kw)
    return n, q, tg, st


def _seed(tg: FakeTG) -> int:
    return sum("Seed Target Reached" in m["text"] for m in tg.sent)


def _smart(tg: FakeTG) -> int:
    return sum("Smart Rule" in m["text"] for m in tg.sent)


def _t(h: str, seed_h: float = 50.0, progress: float = 1.0, uploaded: int = 5, **kw: Any) -> dict[str, Any]:
    t = {"hash": h, "name": "T-" + h[-2:], "size": 10, "progress": progress, "amount_left": 0 if progress >= 1 else 5,
         "state": "stalledUP", "seeding_time": int(seed_h * 3600), "time_active": int(seed_h * 3600) + 600,
         "added_on": 1_780_000_000, "last_activity": 0, "ratio": 0.5, "uploaded": uploaded,
         "dlspeed": 0, "upspeed": 0, "category": ""}
    t.update(kw)
    return t


class WarmupTests(unittest.TestCase):
    def test_inflated_seed_time_during_warmup_is_not_reported(self) -> None:
        # Watched below the target before a reboot; the first poll after it reports a bad, inflated value.
        n, q, _tg, _st = _notifier({"seed_target_watch": [H[0]], "seed_target_baselined": True})
        self.assertTrue(n._in_warmup())
        q.listing = [_t(H[0], 140)]          # bad reading, >= 140 h target
        n._poll_once()
        self.assertEqual(_seed(_tg), 0)      # suppressed during warm-up
        n._warmup_until = 0.0                # warm-up ends; qBittorrent now reports the truth
        q.listing = [_t(H[0], 103)]          # real value, below the target
        n._poll_once()
        n._poll_once()
        self.assertEqual(_seed(_tg), 0)      # never falsely reported

    def test_real_crossing_is_reported_after_warmup(self) -> None:
        n, q, tg, _st = _notifier()
        n._warmup_until = 0.0
        q.listing = [_t(H[0], 100)]          # watched below target
        n._poll_once()
        q.listing = [_t(H[0], 141)]          # genuine crossing
        n._poll_once()
        self.assertEqual(_seed(tg), 1)

    def test_dead_rule_suppressed_during_warmup(self) -> None:
        n, q, tg, _st = _notifier()
        q.listing = [_t(H[0], 50, progress=0.64, state="stalledDL")]
        n._poll_once()
        self.assertTrue(n._in_warmup())
        self.assertEqual(_smart(tg), 0)

    def test_reconnect_rearms_warmup(self) -> None:
        n, _q, _tg, _st = _notifier()
        n._warmup_until = 0.0
        n._wd_is_down = True            # qBittorrent was down
        n._handle_poll_success()        # ... and just came back
        self.assertTrue(n._in_warmup())


class DeadTorrentObservationTests(unittest.TestCase):
    def test_reset_last_activity_does_not_flag_a_recently_active_torrent(self) -> None:
        n, q, tg, _st = _notifier()
        n._warmup_until = 0.0
        # last_activity=0 and added_on far in the past (as qBittorrent reports right after a reboot),
        # but qBot has only just started observing this torrent: it must not be called dead.
        q.listing = [_t(H[0], 50, progress=0.64, state="stalledDL", last_activity=0)]
        for _ in range(3):
            n._poll_once()
        self.assertEqual(_smart(tg), 0)

    def test_truly_idle_torrent_is_flagged(self) -> None:
        n, q, tg, _st = _notifier()
        n._warmup_until = 0.0
        q.listing = [_t(H[0], 50)]
        n._poll_once()                                   # first observation
        n._activity_obs[H[0]]["since"] -= 8 * 86400      # qBot has now seen it idle for 8 days
        n._poll_once()
        self.assertEqual(_smart(tg), 1)
        self.assertIn("Smart Rule", tg.sent[-1]["text"])

    def test_progress_resets_the_idle_timer(self) -> None:
        n, q, tg, _st = _notifier()
        n._warmup_until = 0.0
        q.listing = [_t(H[0], 50, progress=0.40, state="stalledDL")]
        n._poll_once()
        n._activity_obs[H[0]]["since"] -= 8 * 86400
        q.listing = [_t(H[0], 50, progress=0.55, state="downloading")]  # it progressed
        n._poll_once()
        self.assertEqual(_smart(tg), 0)                  # not dead: the timer reset
        self.assertLess(time.monotonic() - n._activity_obs[H[0]]["since"], 60)

    def test_upload_resets_the_idle_timer(self) -> None:
        n, q, tg, _st = _notifier()
        n._warmup_until = 0.0
        q.listing = [_t(H[0], 50, uploaded=1000)]
        n._poll_once()
        n._activity_obs[H[0]]["since"] -= 8 * 86400
        q.listing = [_t(H[0], 50, uploaded=2000)]        # it uploaded since
        n._poll_once()
        self.assertEqual(_smart(tg), 0)

    def test_activity_obs_is_pruned_when_a_torrent_is_removed(self) -> None:
        n, q, _tg, _st = _notifier()
        n._warmup_until = 0.0
        q.listing = [_t(H[0], 50), _t(H[1], 50)]
        n._poll_once()
        self.assertIn(H[0], n._activity_obs)
        q.listing = [_t(H[1], 50)]
        for _ in range(3):
            n._poll_once()
        n._missing_since[H[0]] = time.monotonic() - 10 * 86400  # long gone
        n._poll_once()
        self.assertNotIn(H[0], n._activity_obs)


if __name__ == "__main__":
    unittest.main()
