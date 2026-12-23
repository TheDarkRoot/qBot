"""Crashes, power cuts, state files, degraded start and stopping."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import types
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from tests.helpers import FakeTG, bare_router, tmpdir, translator


class CrashTests(unittest.TestCase):
    def setUp(self) -> None:
        from core import crash
        self.C = crash
        self.d = tmpdir()
        self.stat = self.d / "stat"

    def _boot(self, when: float) -> None:
        self.stat.write_text(f"cpu  1 2 3\nbtime {int(when)}\nprocesses 5\n")

    def test_clean_stop_and_first_run_report_nothing(self) -> None:
        self.assertIsNone(self.C.previous_exit(self.d, str(self.stat)))
        self.C.mark_running(self.d)
        self.assertTrue((self.d / self.C.RUN_MARKER).exists())
        self.C.mark_stopped(self.d)
        self.assertIsNone(self.C.previous_exit(self.d, str(self.stat)))

    def test_supervisor_report_gives_exit_code_and_log_lines(self) -> None:
        self.C.mark_running(self.d)
        (self.d / self.C.CRASH_REPORT).write_text("exit_code=137\nran_seconds=40\n---\nline one\nTraceback: boom\n")
        info = self.C.previous_exit(self.d, str(self.stat))
        assert info is not None
        self.assertEqual((info["kind"], info["exit_code"]), ("crash", 137))
        self.assertEqual(info["lines"], ["line one", "Traceback: boom"])
        self.assertFalse((self.d / self.C.CRASH_REPORT).exists(), "the report is shown once")

    def test_crash_log_reboot_and_unknown(self) -> None:
        no_id = str(self.d / "no-boot-id")                 # a marker of v2.31 and older: no boot id
        self.C.mark_running(self.d, boot_id_file=no_id)
        marker = self.d / self.C.RUN_MARKER
        old = time.time() - 600
        os.utime(marker, (old, old))
        self._boot(time.time() - 60)                       # booted after qBot started: a power cut / reboot
        info = self.C.previous_exit(self.d, str(self.stat), boot_id_file=no_id)
        assert info is not None
        self.assertEqual(info["kind"], "reboot")
        self._boot(old - 3600)                             # booted long before: killed without a trace
        self.assertEqual(self.C.previous_exit(self.d, str(self.stat), boot_id_file=no_id)["kind"], "unknown")
        log = self.d / self.C.CRASH_LOG
        log.parent.mkdir(parents=True)
        log.write_text("2026-12-01 Uncaught exception\nValueError: bad\n")
        info = self.C.previous_exit(self.d, str(self.stat))
        self.assertEqual((info["kind"], info["lines"][-1]), ("crash", "ValueError: bad"))

    def test_excepthooks_write_the_crash_log(self) -> None:
        old_sys, old_thread = __import__("sys").excepthook, threading.excepthook
        self.addCleanup(setattr, __import__("sys"), "excepthook", old_sys)
        self.addCleanup(setattr, threading, "excepthook", old_thread)
        logger = logging.getLogger("qbot.test.crash")
        self.C.install_excepthooks(self.d, logger)

        def boom() -> None:
            raise RuntimeError("thread exploded")

        with self.assertLogs(logger, "ERROR"):
            t = threading.Thread(target=boom, name="qbot-test-boom")
            t.start()
            t.join(5)
        text = (self.d / self.C.CRASH_LOG).read_text()
        self.assertIn("qbot-test-boom", text)
        self.assertIn("RuntimeError: thread exploded", text)

    def test_crash_log_is_capped(self) -> None:
        log = self.d / self.C.CRASH_LOG
        log.parent.mkdir(parents=True)
        log.write_bytes(b"x" * 70_000)
        try:
            raise ValueError("again")
        except ValueError as exc:
            self.C._append_crash(self.d, "t", ValueError, exc, exc.__traceback__)
        self.assertLess(log.stat().st_size, 40_000)
        self.assertIn("ValueError: again", log.read_text())


class FileIOTests(unittest.TestCase):
    def test_atomic_write_is_private_and_replaces(self) -> None:
        from core.fileio import atomic_write_text
        d = tmpdir()
        target = d / "x.json"
        leftover = d / "x.json.tmp"
        leftover.write_text("old")
        os.chmod(leftover, 0o644)
        atomic_write_text(target, '{"a": 1}')
        self.assertEqual(json.loads(target.read_text()), {"a": 1})
        self.assertFalse(leftover.exists())
        if os.name == "posix":
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_backup_only_of_valid_json_and_fallback(self) -> None:
        from core.fileio import backup_path, load_json_with_backup, refresh_backup
        d = tmpdir()
        p = d / "s.json"
        self.assertEqual(load_json_with_backup(p), (None, "missing"))
        p.write_text('{"good": true}')
        refresh_backup(p)
        p.write_text("{broken")
        refresh_backup(p)                                   # damage is never copied over the good backup
        self.assertEqual(json.loads(backup_path(p).read_text()), {"good": True})
        with self.assertLogs("qbot.fileio", "WARNING"):
            data, source = load_json_with_backup(p)
        self.assertEqual((data, source), ({"good": True}, "backup"))
        self.assertTrue((d / "s.json.corrupt").exists())
        p.unlink(missing_ok=True)
        self.assertEqual(load_json_with_backup(p)[1], "backup")
        backup_path(p).write_text("also broken")
        p.write_text("{broken")
        with self.assertRaises(ValueError):
            load_json_with_backup(p)

    def test_config_is_restored_from_its_backup(self) -> None:
        from core.config import CONFIG_RESTORED_WARNING, load_config
        d = tmpdir()
        cfg = d / "config.json"
        good = {"telegram": {"bot_token": "1:a", "admin_ids": [7]}, "qbittorrent": {"url": "http://127.0.0.1:8080"}}
        (d / "config.json.bak").write_text(json.dumps(good))
        cfg.write_text('{"telegram": {"bot_tok')            # cut off by a power failure
        os.chmod(cfg, 0o600)
        with self.assertLogs("qbot.fileio", "WARNING"):
            loaded, warnings = load_config(cfg)
        self.assertEqual(loaded["telegram"]["admin_ids"], [7])
        self.assertTrue(any(w.startswith(CONFIG_RESTORED_WARNING) for w in warnings), warnings)
        self.assertEqual(json.loads(cfg.read_text())["telegram"]["bot_token"], "1:a")


class StateStoreTests(unittest.TestCase):
    def test_writes_are_batched_until_flush_or_durable(self) -> None:
        from core.state import StateStore
        d = tmpdir()
        p = d / "state.json"
        st = StateStore(p, flush_delay=60)
        st.set("a", 1)
        self.assertFalse(p.exists(), "a normal change waits for the batch")
        st.flush()
        self.assertEqual(json.loads(p.read_text()), {"a": 1})
        st.set("b", 2, durable=True)
        self.assertEqual(json.loads(p.read_text()), {"a": 1, "b": 2})
        self.assertTrue((d / "state.json.bak").exists())

    def test_values_are_copied_in_and_out(self) -> None:
        from core.state import StateStore
        st = StateStore(tmpdir() / "state.json", flush_delay=0)
        value = {"list": [1]}
        st.set("k", value)
        value["list"].append(2)
        got = st.get("k")
        got["list"].append(3)
        self.assertEqual(st.get("k"), {"list": [1]})

    def test_damaged_state_comes_back_from_the_backup(self) -> None:
        from core.state import StateStore
        d = tmpdir()
        (d / "state.json.bak").write_text('{"language": "de"}')
        (d / "state.json").write_text('{"lang')
        with self.assertLogs("qbot.fileio", "WARNING"):
            st = StateStore(d / "state.json", flush_delay=0)
        self.assertTrue(st.restored_from_backup)
        self.assertEqual(st.get("language"), "de")
        self.assertEqual(json.loads((d / "state.json").read_text()), {"language": "de"})


class LoginPauseTests(unittest.TestCase):
    def _client(self, login_answer: Any) -> tuple[Any, list[str]]:
        from api.qbittorrent import QBittorrentClient
        q = QBittorrentClient("http://127.0.0.1:9", "admin", "secret")
        calls: list[str] = []
        answers = {"/api/v2/auth/login": login_answer, "/api/v2/app/webapiVersion": b"2.11.2", "/api/v2/app/version": b"v5.0.2"}

        def fake_request(method: str, path: str, **_kw: Any) -> bytes:
            calls.append(path)
            answer = answers[path]
            if isinstance(answer, Exception):
                raise answer
            return answer

        q._request = fake_request  # type: ignore[method-assign]
        q._answers = answers  # type: ignore[attr-defined]
        return q, calls

    def test_wrong_password_pauses_logins_until_retry(self) -> None:
        from api.qbittorrent import QBittorrentAuthError, QBittorrentBannedError
        q, calls = self._client(b"Fails.")
        with self.assertLogs("qbot.api", "WARNING"):
            with self.assertRaises(QBittorrentAuthError) as ctx:
                q.login()
        self.assertNotIsInstance(ctx.exception, QBittorrentBannedError)
        reason, left = q.login_pause()
        self.assertEqual(reason, "wrong_password")
        self.assertGreater(left, 3000)
        with self.assertRaises(QBittorrentAuthError):
            q.login()                                         # paused: qBittorrent is not asked again
        self.assertEqual(calls.count("/api/v2/auth/login"), 1)
        q._answers["/api/v2/auth/login"] = b"Ok."  # type: ignore[attr-defined]
        self.assertEqual(q.retry_login(), "v5.0.2")
        self.assertEqual(q.login_pause(), ("", 0))

    def test_ip_ban_is_reported_as_banned(self) -> None:
        from api.qbittorrent import QBittorrentAuthError, QBittorrentBannedError
        q, _calls = self._client(QBittorrentAuthError("HTTP 403"))
        with self.assertLogs("qbot.api", "WARNING"):
            with self.assertRaises(QBittorrentBannedError):
                q.login()
        self.assertEqual(q.login_pause()[0], "banned")
        with self.assertRaises(QBittorrentBannedError):
            q.login()

    def test_start_up_connect_outcomes(self) -> None:
        import main
        from api.qbittorrent import QBittorrentAuthError, QBittorrentBannedError, QBittorrentError
        log = logging.getLogger("qbot.test.connect")

        def qbt(exc: Exception | None) -> Any:
            m = mock.Mock()
            if exc is not None:
                m.login.side_effect = exc
            m.get_app_version.return_value = "v5.0.2"
            return m

        stop = threading.Event()
        self.assertEqual(main._connect_qbt_with_retry(qbt(None), stop, log), ("v5.0.2", "", ""))
        with self.assertLogs(log, "ERROR"):
            self.assertEqual(main._connect_qbt_with_retry(qbt(QBittorrentBannedError("ban")), stop, log)[1], "banned")
            self.assertEqual(main._connect_qbt_with_retry(qbt(QBittorrentAuthError("pw")), stop, log)[1], "wrong_password")
            self.assertEqual(main._connect_qbt_with_retry(qbt(QBittorrentError("down")), stop, log, max_wait=0)[1], "down")
        stop.set()
        self.assertEqual(main._connect_qbt_with_retry(qbt(QBittorrentError("down")), stop, log)[1], "stopped")


class StaleBacklogTests(unittest.TestCase):
    def test_what_counts_as_stale(self) -> None:
        from main import is_stale_update
        start = 1_800_000_000.0                             # a set clock (2027)
        cb = {"callback_query": {"id": "1", "data": "dl:x"}}
        self.assertTrue(is_stale_update(cb, start, backlog=True))
        self.assertFalse(is_stale_update(cb, start, backlog=False))
        old_cmd = {"message": {"text": "/pauseall", "date": start - 3600}}
        new_cmd = {"message": {"text": "/pauseall", "date": start - 10}}
        old_link = {"message": {"text": "magnet:?xt=urn:btih:" + "a" * 40, "date": start - 3600}}
        self.assertTrue(is_stale_update(old_cmd, start, backlog=True))
        self.assertFalse(is_stale_update(old_cmd, start, backlog=False), "after the backlog everything is live (v2.30)")
        self.assertFalse(is_stale_update(new_cmd, start, backlog=True))
        self.assertFalse(is_stale_update(old_link, start, backlog=True), "a link only opens a dialog")
        self.assertFalse(is_stale_update({"edited_message": {}}, start, backlog=True))
        unset = 1_000_000.0                                 # the router's clock is not set yet (v2.32.0)
        self.assertTrue(is_stale_update({"message": {"text": "/pauseall", "date": start}}, unset, backlog=True),
                        "the age of a backlog command is unknown: not run")
        self.assertFalse(is_stale_update({"message": {"text": "/pauseall", "date": start}}, unset, backlog=False))

    def test_sender_is_told_once_per_chat(self) -> None:
        from core.auth import AuthManager
        from main import answer_stale_update
        tg = FakeTG()
        svc = SimpleNamespace(tr=translator("en"), tg=tg, router=SimpleNamespace(_auth=AuthManager([7], [])),
                              logger=logging.getLogger("qbot.test"))
        notified: set[int] = set()
        cmd = {"message": {"text": "/list", "date": 1000, "from": {"id": 7}, "chat": {"id": 100}}}
        answer_stale_update(svc, cmd, notified)  # type: ignore[arg-type]
        answer_stale_update(svc, cmd, notified)  # type: ignore[arg-type]
        self.assertEqual(len(tg.sent), 1)
        self.assertIn("was not run", tg.sent[0]["text"])
        stranger = {"message": {"text": "/list", "date": 1000, "from": {"id": 666}, "chat": {"id": 666}}}
        answer_stale_update(svc, stranger, notified)  # type: ignore[arg-type]
        self.assertEqual(len(tg.sent), 1, "strangers get no answer")
        answer_stale_update(svc, {"callback_query": {"id": "c9", "from": {"id": 7}}}, notified)  # type: ignore[arg-type]
        self.assertEqual(tg.calls[-1][0], "answer")


class CrashRedactionTests(unittest.TestCase):
    def test_crash_log_is_masked_and_private(self) -> None:
        from core import crash
        d = tmpdir()
        try:
            raise RuntimeError("token 123:SECRET failed")
        except RuntimeError as exc:
            text = crash._append_crash(d, "MainThread", type(exc), exc, exc.__traceback__,
                                       redact=lambda s: s.replace("123:SECRET", "***"))
        log = (d / crash.CRASH_LOG).read_text()
        self.assertNotIn("SECRET", log)
        self.assertIn("***", text)
        if os.name == "posix":
            self.assertEqual((d / crash.CRASH_LOG).stat().st_mode & 0o777, 0o600)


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


if __name__ == "__main__":
    unittest.main()
