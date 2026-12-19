"""v2.32.0: restarts, power cuts, wrong clocks, updates and hangs.

- Seeding target: reported only when a torrent crosses it while qBot watches; an incomplete list after
  a restart, another server or a lost record never repeats old notifications (the ~600 h burst).
- Smart rules and per-torrent auto-pause choices survive an incomplete first list.
- Many events at once become one summary; "download finished" no longer depends on the start-up clock.
- Update: one at a time (a second tap is "busy", not "failed"), rollback report, report retry,
  update journal + recovery at boot, stale locks.
- Stop: the long poll ends at once; reboots are told by the boot id; a stuck bot restarts itself.
- Timed work waits for a set clock; qBittorrent can be restarted automatically.
"""

from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests import test_router_crawl as _RC
from tests.helpers import ROOT, FakeTG, bare_router, tmpdir, translator

DAY = 86400
H = [f"{i:040x}" for i in range(1, 7)]


def _torrent(h: str, seed_h: float = 600, **kw: Any) -> dict[str, Any]:
    t = {"hash": h, "name": "T-" + h[-2:], "size": 10, "progress": 1.0, "amount_left": 0, "state": "stalledUP",
         "seeding_time": int(seed_h * 3600), "time_active": int(seed_h * 3600) + 600, "added_on": 1_790_000_000,
         "ratio": 0.5, "uploaded": 5, "category": "", "save_path": "/d"}
    t.update(kw)
    return t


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


# ---------------------------------------------------------------------------------------------------
# Seeding target and smart rules after restarts
# ---------------------------------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------------------------------
# qBittorrent watchdog: held at start-up, automatic restart
# ---------------------------------------------------------------------------------------------------
class WatchdogV232Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.n, self.q, self.tg, _st = _notifier(watchdog_cfg={"enabled": True, "fail_threshold": 2, "auto_restart_min": 5})
        self.n._wd_restart_cmd = "/opt/etc/init.d/S89qbittorrent restart"

    def test_held_during_a_degraded_start(self) -> None:
        self.n.hold_watchdog()
        for _ in range(4):
            self.n._handle_poll_error(ConnectionError("refused"))
        self.n._handle_poll_success()
        self.assertEqual(self.tg.sent, [], "the start-up notice already said it; no 'back' either")
        for _ in range(2):
            self.n._handle_poll_error(ConnectionError("refused"))
        self.assertEqual(len(self.tg.sent), 1, "after it answered once, alerts work again")

    def test_auto_restart_once_an_hour(self) -> None:
        from core.notifier_parts import watchdog as W
        runs: list[list[str]] = []
        clock = {"t": 10_000.0}
        self.n._wd_born = clock["t"] - 3600
        self.n._wd_seen_ok = True
        with mock.patch.object(W.time, "monotonic", lambda: clock["t"]), \
             mock.patch.object(W.threading, "Thread", lambda target, args, **k: types.SimpleNamespace(start=lambda: target(*args))), \
             mock.patch.object(W.subprocess, "run", lambda argv, **k: runs.append(argv) or subprocess.CompletedProcess(argv, 0, "", "")), \
             mock.patch.object(W, "safe_command_argv", lambda cmd: cmd.split()):
            self.n._handle_poll_error(ConnectionError("x"))
            clock["t"] += 4 * 60
            self.n._handle_poll_error(ConnectionError("x"))
            self.assertEqual(runs, [], "not before 5 minutes")
            clock["t"] += 70
            self.n._handle_poll_error(ConnectionError("x"))
            self.assertEqual(len(runs), 1)
            clock["t"] += 600
            self.n._handle_poll_error(ConnectionError("x"))
            self.assertEqual(len(runs), 1, "at most once an hour")
        self.assertTrue(any(self.n._tr.t("watchdog_auto_restarted", minutes=5) in m["text"] for m in self.tg.sent))

    def test_auto_restart_waits_for_a_qbittorrent_that_never_answered(self) -> None:
        from core.notifier_parts import watchdog as W
        clock = {"t": 50_000.0}
        self.n._wd_born = clock["t"]
        with mock.patch.object(W.time, "monotonic", lambda: clock["t"]), \
             mock.patch.object(W.threading, "Thread") as thread:
            self.n._handle_poll_error(ConnectionError("x"))
            clock["t"] += 6 * 60
            self.n._handle_poll_error(ConnectionError("x"))
            thread.assert_not_called()
            clock["t"] += W.AUTO_RESTART_START_GRACE_SEC
            self.n._handle_poll_error(ConnectionError("x"))
            thread.assert_called_once()

    def test_failure_message_and_settings(self) -> None:
        self.n._auto_restart("/bin/false-cmd-that-does-not-exist", 7)
        self.assertIn("❌", self.tg.sent[-1]["text"])
        self.assertEqual([self.n.set_watchdog_auto_restart(v) for v in (5, "10", 7, None, "x")], [5, 10, 0, 0, 0])


# ---------------------------------------------------------------------------------------------------
# Updates
# ---------------------------------------------------------------------------------------------------
class UpdateFlowV232Tests(unittest.TestCase):
    def setUp(self) -> None:
        import handlers.router_parts.updates as U
        from core.state import StateStore
        self.U = U
        self.d = tmpdir()
        init = self.d / "S99qbot"
        init.write_text("#!/bin/sh\n")
        self.popen: list[list[str]] = []
        for p in (mock.patch.object(U, "_ENTWARE_INIT_SCRIPT", init),
                  mock.patch.object(U, "_UPDATE_RESULT_FILE", self.d / ".update_result.json"),
                  mock.patch.object(U, "_UPDATER_LOCK_DIR", self.d / "lock"),
                  mock.patch.object(U, "_git_update_supported", lambda: True),
                  mock.patch.object(U.subprocess, "Popen", lambda cmd, **k: self.popen.append(cmd)),
                  mock.patch.object(U.threading, "Thread", mock.Mock())):
            p.start()
            self.addCleanup(p.stop)
        r = bare_router(lang="en")
        r._state = StateStore(self.d / "state.json")
        r._app_version = "2.31.0"
        r._github_repo = "TheDarkRoot/qBot"
        r._latest_tag = "v2.32.0"
        self.r = r

    def test_a_second_tap_is_busy_not_failed(self) -> None:
        r = self.r
        press = {"callback_query": {"id": "c", "from": {"id": 7}, "data": "up:go",
                                    "message": {"message_id": 5, "chat": {"id": 100, "type": "private"}}}}
        ctx = types.SimpleNamespace(cb_id="c", chat_id=100, msg_id=5, parts=["up", "go"])
        r._run_bg = lambda fn, *a: fn(*a)
        r._cb_up(ctx)
        self.assertEqual(len(self.popen), 1)
        r._cb_up(ctx)
        self.assertEqual(len(self.popen), 1)
        self.assertEqual(r._tg.calls[-1], ("answer", r._tr.t("update_busy_short"), True))
        self.assertTrue(press)

    def test_updater_lock_with_pid(self) -> None:
        lock = self.d / "lock"
        self.assertFalse(self.U._updater_running(lock))
        lock.mkdir()
        self.assertTrue(self.U._updater_running(lock), "an older updater without a PID file")
        (lock / "pid").write_text(str(os.getpid()))
        self.assertTrue(self.U._updater_running(lock))
        dead = os.posix_spawnp("true", ["true"], dict(os.environ))
        os.waitpid(dead, 0)
        (lock / "pid").write_text(str(dead))
        self.assertFalse(self.U._updater_running(lock), "the PID is gone: stale")
        (lock / "pid").write_text(str(os.getpid()))
        self.assertFalse(self.r._claim_update(), "a running updater blocks a new one")

    def test_busy_result_keeps_the_pending_report(self) -> None:
        r = self.r
        r._state.set("pending_update_report", {"chat_id": 100}, durable=True)
        (self.d / ".update_result.json").write_text(json.dumps({"status": "busy", "error": "Another update is already running",
                                                                  "time": time.time()}))
        with mock.patch.object(self.U.time, "sleep"):
            r._watch_update_result(100)
        self.assertIn(r._tr.t("update_busy").split("\n")[0], r.sent_msgs[-1][0])
        self.assertEqual(r._state.get("pending_update_report"), {"chat_id": 100})

    def test_old_results_are_ignored(self) -> None:
        r = self.r
        (self.d / ".update_result.json").write_text(json.dumps({"status": "failed", "error": "old", "time": time.time() - 3600}))
        with mock.patch.object(self.U.time, "sleep"), mock.patch.object(self.U, "range", lambda n: iter([0, 1]), create=True):
            r._watch_update_result(100, started=time.time())
        self.assertEqual(r.sent_msgs, [])

    def test_manual_rollback_report(self) -> None:
        r = self.r
        r._state.set("pending_update_report", {"chat_id": 100, "from_version": "2.32.0"}, durable=True)
        (self.d / ".update_result.json").write_text(json.dumps({"status": "manual_rollback", "error": "", "time": time.time()}))
        r.send_pending_update_report(qbt_ver="5.0.2")
        text = r.sent_msgs[-1][0]
        self.assertIn(r._tr.t("update_rollback_report", old_ver="v2.32.0", new_ver="v2.31.0", qbt_ver="5.0.2"), text)
        self.assertNotIn("Update Completed", text)

    def test_report_is_retried_until_telegram_answers(self) -> None:
        from telegram.client import TelegramNetworkError
        r = self.r
        r._state.set("pending_update_report", {"chat_id": 100, "from_version": "2.31.0", "started_at": time.time()}, durable=True)
        calls = {"n": 0}
        real_send = r._send_msg

        def flaky(chat_id: int, text: str, reply_markup: Any = None) -> Any:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise TelegramNetworkError("offline")
            return real_send(chat_id, text, reply_markup=reply_markup)
        r._send_msg = flaky
        with mock.patch.object(self.U, "REPORT_RETRY_SEC", 0), \
             mock.patch.object(self.U.threading, "Thread", lambda target, args, **k: types.SimpleNamespace(start=lambda: target(*args))):
            r.send_pending_update_report(qbt_ver="5.0")
        self.assertEqual(calls["n"], 3)
        self.assertIsNone(r._state.get("pending_update_report"), "removed once sent")


@unittest.skipUnless(os.name == "posix" and shutil.which("git") and shutil.which("sh"), "needs git and a POSIX sh")
class UpdaterShellV232Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = tmpdir()
        self.lock = self.base / "lock"
        self.env = dict(os.environ, QBOT_UPDATE_LOCK=str(self.lock), QBOT_INIT_SCRIPT="/bin/true", QBOT_SKIP_INIT_COPY="1",
                        HOME=str(self.base), GIT_CONFIG_NOSYSTEM="1")

    def _run_updater(self, inst: Path) -> dict[str, Any]:
        inst.mkdir(exist_ok=True)
        subprocess.run(["sh", str(ROOT / "deploy" / "qbot_update.sh"), "update", "v9.9.9", str(inst)], env=self.env, timeout=60)
        return json.loads((inst / ".update_result.json").read_text())

    def test_busy_and_stale_locks(self) -> None:
        self.lock.mkdir()
        (self.lock / "pid").write_text(str(os.getpid()))           # a live updater
        res = self._run_updater(self.base / "i1")
        self.assertEqual((res["status"], res["error"]), ("busy", "Another update is already running"))
        self.assertTrue(self.lock.is_dir(), "the other updater's lock is left alone")
        dead = subprocess.Popen(["true"])
        dead.wait()
        (self.lock / "pid").write_text(str(dead.pid))               # an updater that was killed
        res = self._run_updater(self.base / "i2")
        self.assertEqual(res["status"], "failed", "the stale lock was taken over (then: not a git install)")
        self.assertFalse(self.lock.exists(), "and released at the end")

    def _repo(self) -> tuple[Path, str, str]:
        repo = self.base / "qbot"
        repo.mkdir()
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=self.env, check=True, capture_output=True, text=True)
        git("init", "-q")
        git("config", "user.email", "t@t")
        git("config", "user.name", "t")
        (repo / "main.py").write_text('APP_VERSION = "1"\n')
        git("add", "-A")
        git("commit", "-qm", "old")
        old = git("rev-parse", "HEAD").stdout.strip()
        (repo / "main.py").write_text('APP_VERSION = "2"\n')
        git("commit", "-qam", "new")
        new = git("rev-parse", "HEAD").stdout.strip()
        return repo, old, new

    def _recover(self, repo: Path) -> None:
        env = dict(self.env, QBOT_DIR=str(repo), QBOT_RUN_DIR=str(self.base / "run"), QBOT_LOG_FILE=str(self.base / "qbot.log"))
        subprocess.run(["sh", str(ROOT / "deploy" / "S99qbot"), "recover"], env=env, check=True, timeout=60)

    def _head(self, repo: Path) -> str:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], env=self.env, capture_output=True, text=True).stdout.strip()

    def test_power_cut_during_an_update_is_undone_at_boot(self) -> None:
        repo, old, new = self._repo()
        (repo / ".update_journal").write_text(f"{old} {new} update\n")
        (repo / ".git" / "index.lock").write_text("")              # left by the interrupted checkout
        (repo / "main.py").write_text("half written")
        self._recover(repo)
        self.assertEqual(self._head(repo), old)
        self.assertEqual((repo / "main.py").read_text(), 'APP_VERSION = "1"\n')
        self.assertFalse((repo / ".update_journal").exists())
        self.assertEqual(json.loads((repo / ".update_result.json").read_text())["status"], "rolled_back")

    def test_an_update_that_already_started_fine_is_kept(self) -> None:
        repo, old, new = self._repo()
        (repo / ".update_journal").write_text(f"{old} {new} update\n")
        past = time.time() - 60
        os.utime(repo / ".update_journal", (past, past))
        (repo / ".qbot_ready").write_text("2\n")                    # the new version wrote its ready marker
        self._recover(repo)
        self.assertEqual(self._head(repo), new)
        self.assertFalse((repo / ".update_journal").exists())

    def test_not_while_the_updater_restarts_the_bot(self) -> None:
        repo, old, new = self._repo()
        (repo / ".update_journal").write_text(f"{old} {new} update\n")
        self.lock.mkdir()
        (self.lock / "pid").write_text(str(os.getpid()))
        self._recover(repo)
        self.assertEqual(self._head(repo), new)
        self.assertTrue((repo / ".update_journal").exists())

    def test_init_script_knows_its_install_dir(self) -> None:
        text = (ROOT / "deploy" / "S99qbot").read_text()
        self.assertEqual(text.count(":-/opt/share/qbot}"), 1, "install.sh and the updater put the real directory there")
        self.assertIn('sed "s|:-/opt/share/qbot}|:-$INSTALL_DIR}|"', (ROOT / "install.sh").read_text())
        self.assertNotIn("init.d/S99qbot.tmp", (ROOT / "deploy" / "qbot_update.sh").read_text() + (ROOT / "install.sh").read_text())
        self.assertIn('sed "s|:-/opt/share/qbot}|:-$DIR}|"', (ROOT / "deploy" / "qbot_update.sh").read_text())


# ---------------------------------------------------------------------------------------------------
# Stopping, hangs, reboots and the clock
# ---------------------------------------------------------------------------------------------------
class StopAndHangTests(unittest.TestCase):
    def test_stop_ends_the_long_poll_at_once(self) -> None:
        import main

        class _Tg:
            def __init__(self) -> None:
                self.stopped = threading.Event()

            def get_updates(self, offset: Any = None, timeout: int = 30) -> list[Any]:
                if not self.stopped.wait(timeout):
                    return []
                from telegram.client import TelegramNetworkError
                raise TelegramNetworkError("closed")

            def stop_polling(self) -> None:
                self.stopped.set()
        tg, stop = _Tg(), threading.Event()
        svc = types.SimpleNamespace(logger=main.logging.getLogger("t"), tg=tg, stop_event=stop,
                                    cfg={"telegram": {"poll_timeout": 30}}, liveness=main.Liveness())
        main.add_stop_hook(tg.stop_polling)
        self.addCleanup(main._STOP_HOOKS.remove, tg.stop_polling)
        disp = mock.Mock()
        t = threading.Thread(target=main.poll_updates, args=(svc, disp))
        t.start()
        time.sleep(0.3)
        t0 = time.monotonic()
        main.request_stop(stop)
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_hang_watchdog(self) -> None:
        import main
        from core import crash
        from core.dispatcher import ChatDispatcher
        svc = types.SimpleNamespace(liveness=main.Liveness(), stop_event=threading.Event(), logger=main.logging.getLogger("t"),
                                    state=mock.Mock(), notifier=types.SimpleNamespace(stuck_for=lambda: 0.0), automation=None)
        self.assertEqual(main.find_hang(svc, None, 300), "")
        svc.liveness._at -= 400
        self.assertIn("Telegram loop", main.find_hang(svc, None, 300))
        svc.liveness.beat()
        svc.notifier.stuck_for = lambda: main.HANG_SERVICE_SEC + 1
        self.assertIn("notifier", main.find_hang(svc, None, 300))
        svc.notifier.stuck_for = lambda: 0.0
        disp = ChatDispatcher(lambda u: time.sleep(0.2))
        disp.submit(1, {})
        time.sleep(0.05)
        self.assertGreater(disp.longest_running(), 0)
        disp.wait_idle(2)
        self.assertEqual(disp.longest_running(), 0.0)
        disp.shutdown(1)
        exits: list[int] = []
        d = tmpdir()
        svc.liveness._at -= 400
        with mock.patch.object(main, "HANG_CHECK_SEC", 0.01), mock.patch.object(main, "BASE_DIR", d):
            main.watch_for_hangs(svc, None, 300, exit_fn=exits.append)
        self.assertEqual(exits, [crash.HANG_EXIT_CODE])
        self.assertIn("qBot stopped responding", (d / crash.CRASH_LOG).read_text())
        self.assertIn("most recent call first", (d / crash.CRASH_LOG).read_text(), "the threads' stacks are written")

    def test_reboot_by_boot_id_and_hang_report(self) -> None:
        from core import crash
        d = tmpdir()
        boot = d / "boot_id"
        boot.write_text("aaaa\n")
        crash.mark_running(d, boot_id_file=str(boot))
        boot.write_text("bbbb\n")                                  # a power cut: a new boot
        info = crash.previous_exit(d, str(d / "nostat"), boot_id_file=str(boot))
        self.assertEqual(info["kind"], "reboot")
        crash.mark_running(d, boot_id_file=str(boot))
        self.assertEqual(crash.previous_exit(d, str(d / "nostat"), boot_id_file=str(boot))["kind"], "unknown", "same boot")
        (d / crash.CRASH_REPORT).write_text(f"exit_code={crash.HANG_EXIT_CODE}\n---\nstuck\n")
        self.assertEqual(crash.previous_exit(d, str(d / "nostat"), boot_id_file=str(boot))["kind"], "hang")

    def test_one_start_up_message(self) -> None:
        r = bare_router(lang="en")
        r.notify_startup([7], previous_exit={"kind": "reboot", "boot": 1_000_000}, restored_files=["state.json"], clock_unset=True)
        self.assertEqual(len(r.sent_msgs), 1)
        text = r.sent_msgs[0][0]
        self.assertIn(r._tr.t("crash_rebooted_now"), text, "a boot time from an unset clock is not shown")
        self.assertIn("state.json", text)
        self.assertIn(r._tr.t("clock_not_set", now="X", minutes=15).split("(")[0], text)
        r.notify_startup([7], previous_exit={"kind": "hang"})
        self.assertIn(r._tr.t("crash_hung"), r.sent_msgs[-1][0])
        r.notify_startup([7])
        self.assertEqual(len(r.sent_msgs), 2, "nothing to say: nothing sent")


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a test certificate")
class PollAbortTlsTests(unittest.TestCase):
    def test_stop_polling_closes_a_waiting_https_request(self) -> None:
        import socket

        from telegram import client as C
        d = tmpdir()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(d / "k.pem"),
                        "-out", str(d / "c.pem"), "-days", "1", "-subj", "/CN=localhost"], check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(d / "c.pem"), str(d / "k.pem"))
        ls = socket.socket()
        ls.bind(("127.0.0.1", 0))
        ls.listen(2)
        self.addCleanup(ls.close)
        held: list[Any] = []

        def serve() -> None:
            try:
                conn, _ = ls.accept()
                tls = ctx.wrap_socket(conn, server_side=True)
                tls.recv(65536)
                held.append(tls)          # never answers, like a long poll
            except OSError:
                pass
        threading.Thread(target=serve, daemon=True).start()
        tg = C.TelegramClient("1:A")
        tg._API_BASE = f"https://localhost:{ls.getsockname()[1]}"
        tg._ssl_context.load_verify_locations(str(d / "c.pem"))
        with mock.patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}):
            threading.Timer(0.5, tg.stop_polling).start()
            t0 = time.monotonic()
            self.assertEqual(tg.get_updates(timeout=20), [])
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(tg.get_updates(timeout=20), [], "after a stop no new poll starts")
        for s in held:
            s.close()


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


# ---------------------------------------------------------------------------------------------------
# Settings: automatic qBittorrent restart (router level)
# ---------------------------------------------------------------------------------------------------
class AutoRestartSettingTests(_RC.FullServicesCrawlTests):
    RC = _RC

    def _press(self, data: str) -> None:
        self.r.handle_update({"callback_query": {"id": "c", "from": {"id": self.RC.ADMIN}, "data": data,
                                                 "message": {"message_id": 5, "chat": {"id": 100, "type": "private"}}}})

    def test_cycle_and_live(self) -> None:
        self.r._watchdog_restart_cmd = ""
        self._press("cf:wda")
        self.assertEqual(self.tg.answers[-1], (self.r._tr.t("wd_auto_needs_cmd"), True))
        self.r._watchdog_restart_cmd = "/opt/etc/init.d/S89qbittorrent restart"
        seen = []
        for _ in range(4):
            self._press("cf:wda")
            seen.append(json.loads((self.d / "config.json").read_text())["watchdog"]["auto_restart_min"])
        self.assertEqual(seen, [5, 10, 30, 0])
        self._press("cf:wda")
        self.assertEqual(self.r._notifier._wd_auto_min, 5, "applied live")
        before = len(self.tg.out)
        self._press("cf:sec")
        self.assertIn(self.r._tr.t("wd_auto_line", value=self.r._tr.t("wd_auto_after", minutes=5)), self.tg.out[-1]["text"])
        self.assertGreater(len(self.tg.out), before - 1)


for _name in [n for n in dir(_RC.FullServicesCrawlTests) if n.startswith("test_")]:
    if _name not in AutoRestartSettingTests.__dict__:
        setattr(AutoRestartSettingTests, _name, None)


if __name__ == "__main__":
    unittest.main()
