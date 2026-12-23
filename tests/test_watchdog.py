"""qBittorrent watchdog: down / up notices and automatic restart."""

from __future__ import annotations

import json
import subprocess
import threading
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests import test_router_crawl as _RC
from tests.helpers import FakeTG, tmpdir, translator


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


class WatchdogTests(unittest.TestCase):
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


class ServiceStatusTests(unittest.TestCase):
    def test_custom_status_near_end_of_script_is_detected(self) -> None:
        from monitor.entware_ops import _detect_status_subcmd
        d = tmpdir()
        script = d / "S99qbot"
        body = "#!/bin/sh\n" + ("# padding line to push the case past 4 KB\n" * 200)
        body += 'case "$1" in\n    start) start ;;\n    status) status ;;\nesac\n'
        script.write_text(body)
        self.assertGreater(len(body), 4096)
        self.assertEqual(_detect_status_subcmd(script), "status")

    def test_rc_func_service_uses_check(self) -> None:
        from monitor.entware_ops import _detect_status_subcmd
        d = tmpdir()
        script = d / "S80dropbear"
        script.write_text("#!/bin/sh\nENABLED=yes\nPROCS=dropbear\n. /opt/etc/init.d/rc.func\n")
        self.assertEqual(_detect_status_subcmd(script), "check")


class ReconnectNotificationTests(unittest.TestCase):
    def test_back_online_offers_all_not_errored(self) -> None:
        from core import notify_buttons as nb
        tr = translator("tr")
        markup = nb.with_nav(tr, [nb.STATUS, nb.LIST_ALL])
        cbs = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        self.assertIn("nw:ls:all:0", cbs)   # notification buttons carry the nw: prefix
        self.assertNotIn("nw:ls:er:0", cbs)

    def test_watchdog_recovered_source_uses_list_all(self) -> None:
        src = (Path(__file__).resolve().parent.parent / "core" / "notifier_parts" / "watchdog.py").read_text()
        block = src.split("def _send_watchdog_recovered", 1)[1].split("\n    def ", 1)[0]
        self.assertIn("nb.LIST_ALL", block)
        self.assertNotIn("nb.LIST_ERR", block)


if __name__ == "__main__":
    unittest.main()
