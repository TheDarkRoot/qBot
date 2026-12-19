"""v2.33.3: auto re-announce (enh N) and the Active Tasks screen (enh I)."""

from __future__ import annotations

import json
import threading
import time
import unittest
from typing import Any

from core.notifier import CompletionNotifier
from core.state import StateStore
from tests.helpers import FakeTG, bare_router, tmpdir, translator

H0 = "a" * 40
H1 = "b" * 40


def _notifier(state_data: dict[str, Any] | None = None):
    d = tmpdir()
    if state_data is not None:
        (d / "state.json").write_text(json.dumps(state_data))
    st = StateStore(d / "state.json", flush_delay=0)
    q = type("Q", (), {})()
    q.listing = []
    q.announced: list[str] = []
    q.get_torrents = lambda **k: [dict(t) for t in q.listing]
    q.reannounce_torrents = q.announced.append
    n = CompletionNotifier(q, FakeTG(), translator("en"), [1], threading.Event(), state=st,
                           seed_target_hours=0, notify_on_seed_target=False,
                           smart_rules_cfg={"enabled": False, "stalled_days": 0, "action": "notify"})
    n._warmup_until = 0.0
    return n, q, st


def _torrent(h: str) -> dict[str, Any]:
    return {"hash": h, "name": "T", "size": 1, "progress": 1.0, "amount_left": 0, "state": "stalledUP",
            "seeding_time": 1, "added_on": 1, "ratio": 0.1, "uploaded": 1, "dlspeed": 0, "upspeed": 0, "category": ""}


class AutoReannounceTests(unittest.TestCase):
    def test_set_get_cancel_and_persist(self) -> None:
        n, _q, st = _notifier()
        n.set_auto_reannounce(H0, 1800, 86400)
        e = n.get_auto_reannounce(H0)
        self.assertIsNotNone(e)
        self.assertEqual(e["interval_sec"], 1800)
        self.assertIsNotNone(e["until_ts"])
        self.assertEqual(st.get("auto_reannounce", {}).get(H0, {}).get("interval_sec"), 1800)
        n.cancel_auto_reannounce(H0)
        self.assertIsNone(n.get_auto_reannounce(H0))
        self.assertEqual(st.get("auto_reannounce", {}), {})

    def test_minimum_interval_is_enforced(self) -> None:
        n, _q, _st = _notifier()
        n.set_auto_reannounce(H0, 60, None)   # ask for 1 min
        self.assertEqual(n.get_auto_reannounce(H0)["interval_sec"], 600)  # clamped to 10 min

    def test_due_torrent_is_reannounced_on_poll(self) -> None:
        n, q, _st = _notifier()
        q.listing = [_torrent(H0)]
        n.set_auto_reannounce(H0, 600, None)
        n._auto_reannounce[H0]["next_ts"] = time.time() - 1   # make it due
        n._poll_once()
        self.assertEqual(q.announced, [H0])
        self.assertGreater(n._auto_reannounce[H0]["next_ts"], time.time())  # rescheduled

    def test_not_due_is_left_alone(self) -> None:
        n, q, _st = _notifier()
        q.listing = [_torrent(H0)]
        n.set_auto_reannounce(H0, 600, None)   # next_ts ~ now + 600
        n._poll_once()
        self.assertEqual(q.announced, [])

    def test_expired_duration_removes_the_entry(self) -> None:
        n, q, _st = _notifier()
        q.listing = [_torrent(H0)]
        n.set_auto_reannounce(H0, 600, 3600)
        n._auto_reannounce[H0]["until_ts"] = time.time() - 1   # already over
        n._auto_reannounce[H0]["next_ts"] = time.time() - 1
        n._poll_once()
        self.assertEqual(q.announced, [])              # not re-announced after it is over
        self.assertIsNone(n.get_auto_reannounce(H0))   # and the entry is gone

    def test_untrusted_clock_skips_reannounce(self) -> None:
        from unittest import mock
        n, q, _st = _notifier()
        q.listing = [_torrent(H0)]
        n.set_auto_reannounce(H0, 600, None)
        n._auto_reannounce[H0]["next_ts"] = time.time() - 1
        with mock.patch("core.notifier.clock.time_trusted", return_value=False):
            n._poll_once()
        self.assertEqual(q.announced, [])   # nothing fired while the clock is not trusted

    def test_entry_survives_a_restart(self) -> None:
        n, _q, st = _notifier()
        n.set_auto_reannounce(H0, 1800, None)
        # A fresh notifier loading the same saved state keeps the entry.
        n2, _q2, _st2 = _notifier(st.get("auto_reannounce") and {"auto_reannounce": st.get("auto_reannounce")})
        self.assertIsNotNone(n2.get_auto_reannounce(H0))


class ReannounceMenuTests(unittest.TestCase):
    def _router(self):
        r = bare_router()
        from unittest import mock
        r._notifier = mock.Mock()
        r._notifier.get_auto_reannounce.return_value = None
        r._find_by_short_hash = lambda sh: {"hash": H0, "name": "T"}
        return r

    def test_manage_menu_has_reannounce_button(self) -> None:
        r = self._router()
        _t, mk = r.render_torrent_manage({"hash": H0, "name": "T"}, H0[:12], "all", 0)
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertTrue(any(c.startswith("tm:ra:") for c in cbs))

    def test_submenu_presets_and_cancel(self) -> None:
        from handlers.routing import CallbackCtx
        r = self._router()
        acks: list = []
        r._ack = lambda *a, **k: acks.append(a)
        r._update_msg = lambda *a, **k: 1
        # pick preset 0 -> 30 min for 24 h
        ctx = CallbackCtx(cb={}, cb_id="c", chat_id=1, msg_id=2, user_id=1, parts=["tm", "ras", "0", H0[:12], "all", "0"], role="admin")
        r._cb_tm(ctx)
        r._notifier.set_auto_reannounce.assert_called_once()
        args = r._notifier.set_auto_reannounce.call_args[0]
        self.assertEqual(args[1], 1800)
        self.assertEqual(args[2], 86400)
        # cancel
        ctx2 = CallbackCtx(cb={}, cb_id="c", chat_id=1, msg_id=2, user_id=1, parts=["tm", "rax", H0[:12], "all", "0"], role="admin")
        r._cb_tm(ctx2)
        r._notifier.cancel_auto_reannounce.assert_called_once()


if __name__ == "__main__":
    unittest.main()
