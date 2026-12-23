"""Finish, seeding-target and smart-rule notices; nothing is reported twice after a restart."""

from __future__ import annotations

import json
import logging
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import core.notifier as N
from core.state import StateStore
from tests.helpers import FakeTG, tmpdir, translator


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


class RepeatFilterTests(unittest.TestCase):
    def test_repeats_within_the_window_are_counted(self) -> None:
        import core.logger as L
        records: list[str] = []

        class _Keep(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        handler = _Keep()
        handler.addFilter(L.RepeatFilter(window_sec=300))
        log = logging.getLogger("qbot.test.repeat")
        log.propagate = False
        log.addHandler(handler)
        self.addCleanup(log.removeHandler, handler)
        clock = {"t": 1000.0}
        with mock.patch.object(L.time, "monotonic", lambda: clock["t"]):
            for n in range(5):
                log.warning("network error, retrying in %ss (attempt %d)", 5, n)
            log.warning("something else")
            clock["t"] += 301
            log.warning("network error, retrying in %ss (attempt %d)", 5, 99)
        self.assertEqual(len(records), 3)
        self.assertIn("[repeated 4 more times in the last 5 min]", records[-1])


class NotifierTests(unittest.TestCase):
    def setUp(self) -> None:
        import core.notifier as N
        from core.state import StateStore
        self.N = N
        self.d = tmpdir()
        self.tg = FakeTG()

        class Q:
            def __init__(s) -> None:
                s.t: dict[str, dict[str, Any]] = {}

            def get_torrents(s, **_k: Any) -> list[dict[str, Any]]:
                return [dict(v, hash=h) for h, v in s.t.items()]

            def get_connection_info(s) -> dict[str, str]:
                return {"url": "http://127.0.0.1:8080"}

            def __getattr__(s, name: str) -> Any:
                return lambda *a, **k: None

        self.q = Q()
        self.state = StateStore(self.d / "s.json")
        tr = translator("en")
        tr.load_user_languages({"42": "de"})
        self.n = N.CompletionNotifier(self.q, self.tg, tr, [1], threading.Event(), notify_on_seed_target=False,
                                      state=self.state, notify_adders=True)
        self.n.media = mock.Mock()

    def T(self, state: str, progress: float, name: str = "Ubuntu") -> dict[str, Any]:
        return {"state": state, "progress": progress, "size": 100, "amount_left": int(100 * (1 - progress)), "name": name,
                "added_on": 0, "content_path": str(self.d), "save_path": str(self.d), "seeding_time": 0}

    def test_adder_hears_in_own_language_and_media_server_rescans(self) -> None:
        from core import adders
        h = "c" * 40
        adders.record(self.state, [h], 42)
        self.q.t = {h: self.T("downloading", 0.5)}
        self.n._poll_once()
        self.q.t = {h: self.T("uploading", 1.0)}
        self.n._poll_once()
        to_adder = [m for m in self.tg.sent if m["chat_id"] == 42]
        self.assertEqual(len(to_adder), 1)
        de = json.loads((Path(__file__).resolve().parent.parent / "locales" / "de.json").read_text(encoding="utf-8"))
        self.assertIn(de["adder_done"].split("\n")[0], to_adder[0]["text"], "in the adder's own language")
        self.assertIn("Ubuntu", to_adder[0]["text"])
        self.assertTrue(any(m["chat_id"] == 1 for m in self.tg.sent), "the admins still get their notice")
        self.n.media.request_refresh.assert_called()
        self.assertIsNone(adders.take_notice(self.state, h), "the notice is sent once")

    def test_admin_adder_is_not_notified_twice_and_switch_off(self) -> None:
        from core import adders
        h1, h2 = "d" * 40, "e" * 40
        adders.record(self.state, [h1], 1)                   # an admin added it: the normal notice is enough
        self.n.set_notify_adders(False)
        adders.record(self.state, [h2], 42)
        self.q.t = {h1: self.T("downloading", 0.5), h2: self.T("downloading", 0.5)}
        self.n._poll_once()
        self.q.t = {h1: self.T("uploading", 1.0), h2: self.T("uploading", 1.0)}
        self.n._poll_once()
        self.assertEqual({m["chat_id"] for m in self.tg.sent}, {1})

    def test_missing_torrents_are_remembered_for_a_while(self) -> None:
        h, other = "f" * 40, "1" * 40
        clock = {"t": 5000.0}
        with mock.patch.object(self.N.time, "monotonic", lambda: clock["t"]):
            self.q.t = {h: self.T("uploading", 1.0), other: self.T("downloading", 0.2)}
            self.n._poll_once()
            self.assertIn(h, self.n._notified)
            self.q.t = {other: self.T("downloading", 0.3)}     # qBittorrent restarting: list incomplete
            self.n._poll_once()
            self.assertIn(h, self.n._notified, "not forgotten at once")
            clock["t"] += self.n.FORGET_AFTER_SEC + 1
            self.n._poll_once()
            self.assertNotIn(h, self.n._notified, "forgotten after the grace period")


H = [f"{i:040x}" for i in range(1, 7)]


class _Qbt:
    def __init__(self) -> None:
        self.listing: list[dict[str, Any]] = []
        self.paused: list[str] = []

    def get_torrents(self, **_k: Any) -> list[dict[str, Any]]:
        return [dict(t) for t in self.listing]

    def pause_torrents(self, h: str) -> None:
        self.paused.append(h)


def _notifier(state_data: dict[str, Any] | None = None, **kw: Any) -> tuple[Any, _Qbt, FakeTG, Any]:
    from core.notifier import CompletionNotifier
    from core.state import StateStore
    d = tmpdir()
    if state_data is not None:
        (d / "state.json").write_text(json.dumps(state_data))
    st = StateStore(d / "state.json", flush_delay=0)
    q, tg = _Qbt(), FakeTG()
    n = CompletionNotifier(q, tg, translator("en"), [1], threading.Event(), state=st,
                           seed_target_hours=kw.pop("seed_target_hours", 150), **kw)
    n._warmup_until = 0.0   # these tests check steady-state behavior, past the v2.33.1 warm-up window
    return n, q, tg, st


def _seed_msgs(tg: FakeTG) -> int:
    return sum("Seed Target Reached" in m["text"] for m in tg.sent)


def _torrent(h: str, seed_h: float = 600, **kw: Any) -> dict[str, Any]:
    t = {"hash": h, "name": "T-" + h[-2:], "size": 10, "progress": 1.0, "amount_left": 0, "state": "stalledUP",
         "seeding_time": int(seed_h * 3600), "time_active": int(seed_h * 3600) + 600, "added_on": 1_790_000_000,
         "ratio": 0.5, "uploaded": 5, "category": "", "save_path": "/d"}
    t.update(kw)
    return t


class SeedTargetCrossingTests(unittest.TestCase):
    def test_incomplete_first_list_after_a_restart_repeats_nothing(self) -> None:
        for first in ([], [_torrent(H[0])]):   # qBittorrent still loading: none or some of its torrents
            n, q, tg, st = _notifier({"seed_target_notified": H[:5], "seed_target_baselined": True})
            q.listing = first
            n._poll_once()
            self.assertEqual(sorted(st.get("seed_target_notified")), sorted(H[:5]), "nothing forgotten")
            q.listing = [_torrent(h) for h in H[:5]]
            n._poll_once()
            n._poll_once()
            self.assertEqual((_seed_msgs(tg), tg.sent), (0, []))

    def test_crossing_while_watched_is_reported_once(self) -> None:
        n, q, tg, st = _notifier(auto_pause_on_seed_target=True)
        q.listing = [_torrent(H[0], 149), _torrent(H[1], 600)]
        n._poll_once()
        self.assertEqual(st.get("seed_target_watch"), [H[0]])
        self.assertIn(H[1], st.get("seed_target_notified"), "past the target when first seen: recorded silently")
        q.listing = [_torrent(H[0], 150.1), _torrent(H[1], 601)]
        n._poll_once()
        n._poll_once()
        self.assertEqual((_seed_msgs(tg), q.paused), (1, [H[0]]))
        self.assertEqual(st.get("seed_target_watch"), [])

    def test_downtime_crossing_is_reported_after_the_restart(self) -> None:
        n, q, tg, _st = _notifier({"seed_target_watch": [H[0]], "seed_target_notified": [H[1]]})
        q.listing = [_torrent(H[0], 155), _torrent(H[1], 900)]
        n._poll_once()
        self.assertEqual(_seed_msgs(tg), 1, "it was below the target before the restart")

    def test_another_server_and_back(self) -> None:
        n, q, tg, _st = _notifier()
        server_a = [_torrent(h, 600) for h in H[:3]]
        server_b = [_torrent(h, 700) for h in H[3:]]
        q.listing = server_a
        n._poll_once()
        clock = {"t": time.monotonic()}
        with mock.patch("core.notifier.time.monotonic", lambda: clock["t"]):
            q.listing = server_b
            for _ in range(3):
                n._poll_once()
                clock["t"] += 3600
            q.listing = server_a
            n._poll_once()
        self.assertEqual(tg.sent, [], "torrents seen for the first time are never 'reached' at once")

    def test_re_added_torrent_and_a_raised_target(self) -> None:
        n, q, tg, st = _notifier()
        q.listing = [_torrent(H[0], 149)]
        n._poll_once()
        q.listing = [_torrent(H[0], 151)]
        n._poll_once()
        self.assertEqual(_seed_msgs(tg), 1)
        q.listing = [_torrent(H[0], 0, time_active=0)]            # statistics not loaded: ignored
        n._poll_once()
        self.assertIn(H[0], st.get("seed_target_notified"))
        q.listing = [_torrent(H[0], 1)]                           # deleted and added again
        n._poll_once()
        self.assertEqual(st.get("seed_target_watch"), [H[0]])
        q.listing = [_torrent(H[0], 152)]
        n._poll_once()
        self.assertEqual(_seed_msgs(tg), 2)
        n.set_seed_target_hours(200)                              # raised: reported again at 200 h
        n._poll_once()
        q.listing = [_torrent(H[0], 201)]
        n._poll_once()
        self.assertEqual(_seed_msgs(tg), 3)

    def test_loading_states_are_skipped(self) -> None:
        n, q, tg, st = _notifier({"seed_target_watch": [H[0]]})
        q.listing = [_torrent(H[0], 500, state="checkingResumeData")]
        n._poll_once()
        self.assertEqual((tg.sent, st.get("seed_target_watch")), ([], [H[0]]))
        q.listing = [_torrent(H[0], 500)]
        n._poll_once()
        self.assertEqual(_seed_msgs(tg), 1)

    def test_many_at_once_become_one_summary(self) -> None:
        n, q, tg, _st = _notifier({"seed_target_watch": H[:5]}, auto_pause_on_seed_target=True)
        q.listing = [_torrent(h, 151) for h in H[:5]]
        n._poll_once()
        self.assertEqual(len(tg.sent), 1)
        text = tg.sent[0]["text"]
        self.assertIn(n._tr.t("catchup_paused", count=5), text)
        self.assertEqual(text.count("• "), 5)
        self.assertIn("nw:ls:up:0", json.dumps(tg.sent[0]["markup"]))
        self.assertEqual(len(q.paused), 5)
        n2, q2, tg2, _ = _notifier({"seed_target_watch": H[:3]})
        q2.listing = [_torrent(h, 151) for h in H[:3]]
        n2._poll_once()
        self.assertEqual(_seed_msgs(tg2), 3, "up to three are sent one by one")

    def test_summary_lists_at_most_ten(self) -> None:
        many = [f"{i:040x}" for i in range(100, 114)]
        n, q, tg, _st = _notifier({"seed_target_watch": many})
        q.listing = [_torrent(h, 151) for h in many]
        n._poll_once()
        self.assertEqual(tg.sent[0]["text"].count("• "), 10)
        self.assertIn(n._tr.t("rq_list_more", count=4), tg.sent[0]["text"])


class SmartRulesAndChoicesTests(unittest.TestCase):
    def test_rules_and_choices_survive_an_empty_first_list(self) -> None:
        n, q, tg, st = _notifier(
            {"smart_rule_notified": [f"r:{h}" for h in H[:5]], "seed_autopause_map": {h: False for h in H[:5]},
             "seed_target_notified": H[:5]},
            auto_pause_on_seed_target=True,
            smart_rules_cfg={"enabled": True, "ratio_limit": 2.0, "stalled_days": 0, "action": "pause"})
        q.listing = []
        n._poll_once()
        q.listing = [_torrent(h, ratio=3.0) for h in H[:5]]
        n._poll_once()
        self.assertEqual((tg.sent, q.paused), ([], []))
        self.assertEqual(len(st.get("seed_autopause_map")), 5)

    def test_smart_summary(self) -> None:
        n, q, tg, _st = _notifier(smart_rules_cfg={"enabled": True, "ratio_limit": 2.0, "stalled_days": 0, "action": "notify"},
                                  notify_on_seed_target=False)
        q.listing = [_torrent(h, ratio=2.5) for h in H[:4]]
        n._poll_once()
        self.assertEqual(len(tg.sent), 1)
        from core.formatters import fmt_num
        self.assertIn(n._tr.t("smart_rule_reason_ratio", val=f"{fmt_num(2.5, 2)} ≥ {fmt_num(2.0, 2)}"), tg.sent[0]["text"])

    def test_forgotten_only_after_a_week_of_complete_lists(self) -> None:
        n, q, _tg, st = _notifier({"seed_target_notified": [H[0]], "seed_autopause_map": {H[0]: False}})
        clock = {"t": time.monotonic()}
        with mock.patch("core.notifier.time.monotonic", lambda: clock["t"]):
            clock["t"] += n.REMEMBER_REPORTED_SEC + 10
            q.listing = []                                        # empty list: nothing is forgotten
            n._poll_once()
            self.assertEqual(st.get("seed_target_notified"), [H[0]])
            q.listing = [_torrent(H[1], 1, state="checkingResumeData")]
            n._poll_once()
            self.assertEqual(st.get("seed_target_notified"), [H[0]], "still loading: nothing is forgotten")
            q.listing = [_torrent(H[1], 1)]
            n._poll_once()
        self.assertEqual(st.get("seed_target_notified"), [])
        self.assertEqual(st.get("seed_autopause_map"), {})


DAY = 86400


class CompletionClockTests(unittest.TestCase):
    def test_wrong_start_up_clock_does_not_make_old_torrents_new(self) -> None:
        now = time.time()
        with mock.patch("time.time", lambda: now - 400 * DAY):
            n, q, tg, _st = _notifier()
        old = [_torrent(h, 1, added_on=int(now - 30 * DAY)) for h in H[:5]]
        q.listing = old[:1]
        with mock.patch("core.notifier.time.time", lambda: now - 400 * DAY):
            n._poll_once()
        q.listing = old
        n._poll_once()
        self.assertFalse(any("ompleted" in m["text"] for m in tg.sent))
        fresh = _torrent("f" * 40, 0, added_on=int(now - 20), time_active=20)   # added and finished between two checks
        q.listing = [*old, fresh]
        n._poll_once()
        self.assertEqual(sum("ompleted" in m["text"] for m in tg.sent), 1)


if __name__ == "__main__":
    unittest.main()
