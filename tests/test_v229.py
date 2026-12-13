"""v2.29.0: resilience (degraded start, supervisor crash reports, stale backlog, batched and backed-up
state, .bak fallback, notifier grace period, background error reports, quieter logs), security (PIN
escalation, restricted Windows key, schedule PIN), time zone, and the new features (adder notices,
watchlist, file sending, media server rescan, router profile, copy magnet, speed chart, beta channel)."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from tests.helpers import FakeTG, tmpdir, translator


class _MemState:
    """The StateStore interface on a dict (get/set with durable)."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.durable: list[str] = []

    def get(self, key: str, default: Any = None) -> Any:
        return json.loads(json.dumps(self.data[key])) if key in self.data else default

    def set(self, key: str, value: Any, durable: bool = False) -> None:
        self.data[key] = json.loads(json.dumps(value))
        if durable:
            self.durable.append(key)


# ---------------------------------------------------------------------------------------------------
# Crash reports and the supervisor's marker files
# ---------------------------------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------------------------------
# Crash-safe files: config.json / state.json with .bak fallback
# ---------------------------------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------------------------------
# Time zone
# ---------------------------------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------------------------------
# qBittorrent: degraded start and the login pause
# ---------------------------------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------------------------------
# Updates that piled up while qBot was offline
# ---------------------------------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------------------------------
# Logging: repeated lines are collapsed
# ---------------------------------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------------------------------
# PIN: escalation, persistence, 6-12 digits, critical schedule buttons
# ---------------------------------------------------------------------------------------------------
class PinGuardTests(unittest.TestCase):
    def test_lockouts_double_persist_and_reset(self) -> None:
        import core.security as S
        pin_hash = S.hash_pin("482913")
        state = _MemState()
        clock = {"t": 1_000_000.0}
        with mock.patch.object(S.time, "time", lambda: clock["t"]):
            g = S.PinGuard(pin_hash, max_attempts=2, lock_min=15, state=state)
            self.assertEqual(g.check(7, "000000"), ("wrong", 1))
            self.assertEqual(g.check(7, "000000"), ("locked", 15))
            self.assertEqual(g.check(7, "482913")[0], "locked", "even the right PIN waits for the lock-out")
            self.assertIn("pin_locks", state.durable)
            restarted = S.PinGuard(pin_hash, max_attempts=2, lock_min=15, state=state)
            self.assertEqual(restarted.locked_remaining_min(7), 15, "a restart does not reset the lock-out")
            clock["t"] += 16 * 60
            restarted.check(7, "111111")
            self.assertEqual(restarted.check(7, "111111"), ("locked", 30), "the second lock-out is twice as long")
            clock["t"] += 31 * 60
            self.assertEqual(restarted.check(7, "482913"), ("ok", 0))
            self.assertEqual(state.get("pin_locks"), {}, "a correct PIN clears the record")

    def test_lock_time_is_capped(self) -> None:
        import core.security as S
        g = S.PinGuard(S.hash_pin("482913"), max_attempts=1, lock_min=60 * 20)
        self.assertEqual(g.check(1, "1"), ("locked", 1200))
        g._records[1]["until"] = 0
        self.assertEqual(g.check(1, "1"), ("locked", 24 * 60))

    def test_pin_format_and_critical_schedule_buttons(self) -> None:
        import core.security as S
        self.assertFalse(S.is_valid_pin_format("1234"))
        self.assertTrue(S.is_valid_pin_format("123456"))
        self.assertTrue(S.is_valid_pin_format("123456789012"))
        self.assertFalse(S.is_valid_pin_format("1234567890123"))
        self.assertTrue(S.verify_pin("1234", S.hash_pin("1234")), "PINs saved by older versions keep working")
        for parts in (["pc", "sb", "off"], ["pc", "sb", "sl"], ["pc", "st", "0"]):
            self.assertTrue(S.is_critical_callback(parts), parts)
        self.assertFalse(S.is_critical_callback(["pc", "sb", "wake"]))


# ---------------------------------------------------------------------------------------------------
# Windows: the restricted key
# ---------------------------------------------------------------------------------------------------
class WindowsKeyTests(unittest.TestCase):
    def test_key_is_restricted_to_the_wrapper_and_the_router(self) -> None:
        from core import computer as C
        s = C.windows_setup_script("ssh-ed25519 AAAATEST qbot", router_ip="192.168.1.1")
        self.assertIn('restrict,from=`"192.168.1.1`",command=`"powershell.exe', s)
        self.assertIn("qbot-power.ps1", s)
        self.assertIn('-notlike "*$body*"', s, "an older unrestricted line for the same key is replaced")
        self.assertNotIn("from=", C.windows_setup_script("ssh-ed25519 AAAATEST qbot"))
        wrapper = C.windows_power_wrapper()
        for cmd in C.WINDOWS_COMMANDS.values():
            self.assertEqual(wrapper.count(C._ps_quote(cmd)), 1, cmd)
        self.assertIn("SSH_ORIGINAL_COMMAND", wrapper)
        self.assertIn("exit 1", wrapper)
        self.assertNotIn("Invoke-Expression", wrapper, "the requested command is never executed as given")

    def test_local_ip_towards(self) -> None:
        from core import computer as C
        self.assertEqual(C.local_ip_towards("not an ip"), "")
        self.assertIn(C.local_ip_towards("127.0.0.1"), ("127.0.0.1", ""))


# ---------------------------------------------------------------------------------------------------
# Who added a torrent hears when it finishes; grace period; media server rescan
# ---------------------------------------------------------------------------------------------------
class AdderTests(unittest.TestCase):
    def test_hashes(self) -> None:
        from core import adders
        hexhash = "0123456789abcdef0123456789abcdef01234567"
        b32 = __import__("base64").b32encode(bytes.fromhex(hexhash)).decode()
        self.assertEqual(adders.normalize_hash(hexhash.upper()), hexhash)
        self.assertEqual(adders.normalize_hash(b32), hexhash)
        self.assertEqual(adders.normalize_hash("xyz"), "")
        links = [f"magnet:?xt=urn:btih:{hexhash}&dn=a", f"magnet:?xt=urn:btih:{b32}", "https://x/y.torrent"]
        self.assertEqual(adders.hashes_from_links(links), [hexhash])

    def test_record_notice_prune_and_cap(self) -> None:
        from core import adders
        st = _MemState()
        h1, h2 = "a" * 40, "b" * 40
        adders.record(st, [h1], 42, now=1000.0)
        adders.record(st, [h2], 43, now=1000.0)
        self.assertEqual(adders.take_notice(st, h2.upper()), 43)
        self.assertIsNone(adders.take_notice(st, h2), "told once")
        self.assertEqual(adders.owner(st, h2), 43, "kept for My torrents (v2.30)")
        first = 1000.0 + adders.PRUNE_GRACE_SEC + 1
        self.assertEqual(adders.prune(st, [h2], now=first), 0, "v2.31: first only marked as missing")
        self.assertEqual(adders.prune(st, [h2], now=first + adders.GONE_GRACE_SEC + 1), 1)
        self.assertIsNone(adders.owner(st, h1), "deleted from qBittorrent: forgotten")
        with mock.patch.object(adders, "MAX_ENTRIES", 3):
            adders.record(st, [f"{n:040x}" for n in range(5)], 1, now=5000.0)
        self.assertEqual(len(st.get(adders.STATE_KEY)), 3)


class NotifierV229Tests(unittest.TestCase):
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


class MediaServerTests(unittest.TestCase):
    def test_requests_carry_the_token_in_a_header(self) -> None:
        from core import media_server as M
        plex = M.build_request("plex", "http://192.168.1.20:32400/", "tok")
        self.assertEqual(plex.full_url, "http://192.168.1.20:32400/library/sections/all/refresh")
        self.assertEqual(plex.get_header("X-plex-token"), "tok")
        jf = M.build_request("jellyfin", "https://media.lan:8920", "tok")
        self.assertEqual((jf.full_url, jf.get_method()), ("https://media.lan:8920/Library/Refresh", "POST"))
        self.assertEqual(jf.get_header("X-emby-token"), "tok")
        self.assertNotIn("tok", plex.full_url + jf.full_url)
        for bad in ("ftp://x", "media.lan", "http://x/?api_key=1", ""):
            with self.assertRaises(ValueError, msg=bad):
                M.validate_url(bad)

    def test_refresh_results_and_debounce(self) -> None:
        from core import media_server as M

        class _Resp:
            status = 204
            def __enter__(self) -> _Resp: return self
            def __exit__(self, *a: Any) -> None: pass

        class _Opener:
            def __init__(self) -> None:
                self.calls = 0
                self.fail: Exception | None = None
            def open(self, req: Any, timeout: int = 10) -> _Resp:
                self.calls += 1
                if self.fail:
                    raise self.fail
                return _Resp()

        op = _Opener()
        m = M.MediaRefresher({"enabled": True, "kind": "emby", "url": "http://e:8096", "token": "t"}, opener=op)
        self.assertEqual(m.refresh_now(), (True, "HTTP 204"))
        self.assertTrue(m.status()["ok"])
        op.fail = urllib.error.HTTPError("http://e", 401, "no", {}, None)  # type: ignore[arg-type]
        with self.assertLogs("qbot.media", "WARNING"):
            ok, detail = m.refresh_now()
        self.assertFalse(ok)
        self.assertIn("token rejected", detail)
        started: list[Any] = []

        def capture(timer: Any) -> None:
            started.append(timer)

        with mock.patch.object(threading.Timer, "start", capture):
            m.request_refresh({"name": "a"})
            m.request_refresh({"name": "b"})
        self.assertEqual(len(started), 1, "torrents finishing close together cause one rescan")
        m.cancel()
        m.update_config(enabled=False)
        with mock.patch.object(threading.Timer, "start", capture):
            m.request_refresh({"name": "c"})
        self.assertEqual(len(started), 1)
        self.assertEqual(M.MediaRefresher().refresh_now(), (False, "not configured"))


# ---------------------------------------------------------------------------------------------------
# Automation: watchlist, weekly backup catch-up, speed history
# ---------------------------------------------------------------------------------------------------
def _results(*items: tuple[str, int]) -> dict[str, Any]:
    return {"results": [{"title": t, "info_hash": f"{abs(hash(t)) % (1 << 64):040x}", "magnet": f"magnet:?xt=urn:btih:{abs(hash(t)) % (1 << 64):040x}",
                         "size": 1 << 30, "seeders": s, "source": "Test"} for t, s in items]}


class AutomationV229Tests(unittest.TestCase):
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


# ---------------------------------------------------------------------------------------------------
# Router profile, release channels, send files
# ---------------------------------------------------------------------------------------------------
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


class ReleaseChannelTests(unittest.TestCase):
    def test_tags_and_ordering(self) -> None:
        from core.release_check import is_newer, is_release_tag, version_key
        self.assertTrue(is_release_tag("v2.29.0"))
        self.assertFalse(is_release_tag("v2.30.0-beta.1"))
        self.assertTrue(is_release_tag("v2.30.0-beta.1", allow_pre=True))
        self.assertFalse(is_release_tag("v2.30.0-beta.1;rm", allow_pre=True))
        order = ["2.29.0", "2.30.0-alpha.1", "2.30.0-beta.1", "2.30.0-beta.2", "2.30.0-rc.1", "2.30.0", "2.30.1"]
        self.assertEqual(sorted(order, key=version_key), order)
        self.assertFalse(is_newer("v2.30.0-beta.1", "2.29.0"), "the stable channel ignores test releases")
        self.assertTrue(is_newer("v2.30.0-beta.1", "2.29.0", allow_pre=True))
        self.assertTrue(is_newer("v2.30.0", "2.30.0-rc.1"), "a beta user moves on to the final release")

    def test_fetch_uses_the_channel(self) -> None:
        import core.release_check as RC

        def fake_urlopen(req: Any, timeout: int = 10, context: Any = None) -> Any:
            body = (json.dumps({"tag_name": "v2.29.0"}) if req.full_url.endswith("/latest")
                    else json.dumps([{"name": "v2.30.0-beta.1"}, {"name": "v2.29.0"}, {"name": "junk"}]))

            class _R:
                def read(self, n: int = -1) -> bytes: return body.encode()
                def __enter__(self) -> _R: return self
                def __exit__(self, *a: Any) -> None: pass
            return _R()

        with mock.patch.object(RC.urllib.request, "urlopen", fake_urlopen):
            self.assertEqual(RC.fetch_latest_version("o/r", "2.29.0")[0], "v2.29.0")
            self.assertEqual(RC.fetch_latest_version("o/r", "2.29.0", channel="beta")[0], "v2.30.0-beta.1")


class SendFilesPathTests(unittest.TestCase):
    def test_paths_must_stay_inside_the_save_folder(self) -> None:
        from handlers.features.send_files import resolve_file
        d = tmpdir()
        save = d / "save"
        (save / "show").mkdir(parents=True)
        (save / "show" / "ep1.srt").write_text("1")
        (d / "secret.txt").write_text("s")
        self.assertEqual(resolve_file(str(save), "show/ep1.srt"), os.path.realpath(save / "show" / "ep1.srt"))
        self.assertIsNone(resolve_file(str(save), "../secret.txt"))
        self.assertIsNone(resolve_file(str(save), "show"), "folders are not sent")
        self.assertIsNone(resolve_file(str(save), "missing.mkv"))
        self.assertIsNone(resolve_file("", "x"))
        if os.name == "posix":
            os.symlink(d / "secret.txt", save / "link.txt")
            self.assertIsNone(resolve_file(str(save), "link.txt"), "a symlink out of the folder is refused")


# ---------------------------------------------------------------------------------------------------
# Router level: add permission, time zone, send files, start-up notices, background errors, copy magnet
# ---------------------------------------------------------------------------------------------------
class RouterV229Tests(unittest.TestCase):
    def setUp(self) -> None:
        from tests import test_router_crawl as RC
        self.RC = RC
        RC.RouterCrawlTests.setUp(self)  # type: ignore[arg-type]

    def tearDown(self) -> None:
        self.RC.RouterCrawlTests.tearDown(self)  # type: ignore[arg-type]

    def _message(self, text: str, uid: int | None = None) -> dict[str, Any]:
        return self.RC.RouterCrawlTests._message(self, text, uid if uid is not None else self.RC.ADMIN)  # type: ignore[arg-type]

    def _press(self, data: str, uid: int | None = None, mid: int = 5) -> None:
        self.r._handle_callback({"id": "c", "from": {"id": uid if uid is not None else self.RC.ADMIN}, "data": data,
                                 "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}})

    def _texts(self, start: int = 0) -> str:
        return "\n".join(m["text"] for m in self.tg.out[start:])

    def test_read_only_users_may_be_stopped_from_adding(self) -> None:
        link = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=X"
        self.r.handle_update(self._message(link, uid=8))
        self.assertNotIn(self.r._tr.t("users_cannot_add"), self._texts())
        self.r._save_cfg({("telegram", "users_can_add"): False, ("telegram", "user_requests"): False})
        before = len(self.tg.out)
        self.r.handle_update(self._message(link, uid=8))
        self.r.handle_update(self._message("/add " + link, uid=8))
        self.assertEqual(self._texts(before).count(self.r._tr.t("users_cannot_add")), 2)
        before = len(self.tg.out)
        self.r.handle_update(self._message(link))            # admins always can
        self.assertNotIn(self.r._tr.t("users_cannot_add"), self._texts(before))

    def test_time_zone_buttons_and_input(self) -> None:
        from core import clock
        self._press("tz:z:Europe/Istanbul")
        cfg = json.loads((self.d / "config.json").read_text())
        self.assertEqual(cfg["bot"]["timezone"], "Europe/Istanbul")
        if clock.supported():
            self.assertEqual(clock.current(), "Europe/Istanbul")
        self._press("tz:in")
        self.r.handle_update(self._message("+05:30"))
        self.assertEqual(json.loads((self.d / "config.json").read_text())["bot"]["timezone"], "+05:30")
        self._press("tz:in")
        before = len(self.tg.out)
        self.r.handle_update(self._message("Mars/Base"))
        self.assertIn("Europe/Istanbul", self._texts(before), "the invalid-zone hint shows an example")
        self.assertEqual(json.loads((self.d / "config.json").read_text())["bot"]["timezone"], "+05:30")
        self._press("tz:sys")
        self.assertEqual(json.loads((self.d / "config.json").read_text())["bot"]["timezone"], "")

    def test_send_finished_files(self) -> None:
        save = Path(self.qbt.save)
        (save / "ubuntu").mkdir()
        (save / "ubuntu" / "readme.nfo").write_text("nfo")
        sh = self.RC.H1[:12]
        before = len(self.tg.out)
        self._press(f"sf:l:{sh}:0")
        text = self._texts(before)
        self.assertIn("readme.nfo", text)
        self.assertNotIn("ubuntu.iso", text, "unfinished files are not offered")
        sent: list[tuple] = []
        self.tg.send_document_file = lambda chat_id, path, name, caption=None: sent.append((path, name)) or {"message_id": 9}
        self._press(f"sf:s:{sh}:2")
        self.assertEqual(sent, [(os.path.realpath(save / "ubuntu" / "readme.nfo"), "readme.nfo")])
        self._press(f"sf:s:{sh}:1")                           # listed by qBittorrent, missing on disk
        self.assertEqual(len(sent), 1)
        self.assertTrue(any(a[0] == self.r._tr.t("sf_missing") for a in self.tg.answers))
        # qBittorrent before 4.4 reports no file index: the position is used
        self.qbt.get_torrent_files = lambda h: [{"name": "ubuntu/readme.nfo", "size": 3, "progress": 1.0}]
        self._press(f"sf:s:{sh}:0")
        self.assertEqual(len(sent), 2)

    def test_details_offer_copy_magnet_and_send_files(self) -> None:
        sh = self.RC.H2[:12]
        before = len(self.tg.out)
        self._press(f"dt:{sh}:all:0")
        buttons = [b for m in self.tg.out[before:] for row in (m.get("markup") or {}).get("inline_keyboard", []) for b in row]
        copy = [b for b in buttons if "copy_text" in b]
        self.assertTrue(copy and copy[0]["copy_text"]["text"].startswith("magnet:?xt=urn:btih:" + self.RC.H2))
        self.assertTrue(any(str(b.get("callback_data", "")).startswith("sf:l:") for b in buttons))

    def test_start_up_notices(self) -> None:
        import handlers.features.startup as SU
        from api.qbittorrent import QBittorrentAuthError
        admin = self.RC.ADMIN
        before = len(self.tg.out)
        self.r.notify_qbt_problem([admin], "wrong_password", "Login rejected")
        out = self.tg.out[before:]
        self.assertIn("Login rejected", out[0]["text"])
        data = [b["callback_data"] for row in out[0]["markup"]["inline_keyboard"] for b in row]
        self.assertEqual(data, ["qs:rt", "cf:sec"])
        self.qbt.retry_login = mock.Mock(side_effect=QBittorrentAuthError("still wrong"))
        before = len(self.tg.out)
        self._press("qs:rt")
        self.assertIn("still wrong", self._texts(before))
        self.qbt.retry_login = mock.Mock(return_value="v5.0.2")
        before = len(self.tg.out)
        self._press("qs:rt")
        self.assertIn("v5.0.2", self._texts(before))
        # the watcher reports only once
        self.qbt.login_pause = lambda: ("", 0)
        before = len(self.tg.out)
        with mock.patch.object(SU, "RECONNECT_CHECK_SEC", 0):
            self.r.watch_qbt_connection(threading.Event(), [admin])
        self.assertEqual(len(self.tg.out), before, "already restored by the button")
        self.r._qs_restored = False
        with mock.patch.object(SU, "RECONNECT_CHECK_SEC", 0):
            self.r.watch_qbt_connection(threading.Event(), [admin])
        self.assertEqual(len(self.tg.out), before + 1)

    def test_previous_exit_and_restored_files_notices(self) -> None:
        admin = self.RC.ADMIN
        before = len(self.tg.out)
        self.r.notify_previous_exit([admin], {"kind": "crash", "exit_code": 1, "lines": ["token=SECRET <x>"]},
                                    redact=lambda s: s.replace("SECRET", "***"))
        self.r.notify_previous_exit([admin], {"kind": "reboot", "boot": 1_700_000_000})
        self.r.notify_previous_exit([admin], {"kind": "unknown"})
        self.r.notify_restored_files([admin], ["config.json"])
        texts = self._texts(before)
        self.assertIn("<pre>token=*** &lt;x&gt;</pre>", texts)
        self.assertNotIn("SECRET", texts)
        self.assertIn("config.json", texts)
        self.assertEqual(len(self.tg.out) - before, 4)
        from tests.helpers import telegram_html_errors
        for m in self.tg.out[before:]:
            self.assertEqual(telegram_html_errors(m["text"]), [], m["text"])

    def test_background_failures_are_reported(self) -> None:
        import handlers.router as R
        from api.qbittorrent import QBittorrentError
        self.assertEqual(R._report_target((100, 55, True)), (100, 55))
        self.assertEqual(R._report_target((True, 100)), (100, None))
        self.assertIsNone(R._report_target(("x",)))

        class _Sync:
            def submit(self, fn: Any) -> None:
                fn()

            def shutdown(self, wait: bool = True) -> None:
                pass

        self.r._executor.shutdown(wait=False)
        self.r._executor = _Sync()
        del self.r._run_bg                                    # the real one (the crawl replaces it)

        def failing(chat_id: int, msg_id: int) -> None:
            raise QBittorrentError("qBittorrent is down")

        before = len(self.tg.out)
        with self.assertLogs("qbot", "ERROR"):
            self.r._run_bg(failing, 100, 77)
        out = self.tg.out[before:]
        self.assertEqual(out[-1]["message_id"], 77)
        self.assertIn("qBittorrent is down", out[-1]["text"])
        before = len(self.tg.out)
        with self.assertLogs("qbot", "ERROR"):
            self.r._run_bg(failing, 100, 78, quiet=True)
        self.assertEqual(len(self.tg.out), before, "quiet jobs only log")

    def test_router_profile_panel_applies_and_undoes(self) -> None:
        before_calls = len(self.qbt.calls)
        self._press("qp:ap:low")
        self.assertIn("set_preferences", self.qbt.calls[before_calls:])
        self.assertIsNotNone(self.state.get("qbt_profile_backup"))
        self._press("qp:un")
        self.assertIsNone(self.state.get("qbt_profile_backup"))
        self.assertTrue(any("qp:ap" in line for line in (self.d / "audit.log").read_text().splitlines()))

    def test_watchlist_and_media_server_inputs(self) -> None:
        from core.automation import AutomationService
        from core.notifier import CompletionNotifier
        stop = threading.Event()
        self.r._automation = AutomationService(self.qbt, self.tg, self.r._tr, [self.RC.ADMIN], stop, state=self.state)
        self.r._notifier = CompletionNotifier(self.qbt, self.tg, self.r._tr, [self.RC.ADMIN], stop, state=self.state)
        def cfg() -> dict[str, Any]:
            return json.loads((self.d / "config.json").read_text())

        self._press("wl:new")
        self.r.handle_update(self._message("ubuntu 24.04 | 20"))
        self.assertEqual(cfg()["watchlist"]["items"], [{"q": "ubuntu 24.04", "min_seeders": 20}])
        self.assertTrue(cfg()["watchlist"]["enabled"])
        self.assertEqual(self.r._automation.get_watchlist_config()["items"][0]["min_seeders"], 20, "applied live")
        self._press("wl:new")
        before = len(self.tg.out)
        self.r.handle_update(self._message("x"))
        self.assertIn(self.r._tr.t("wl_bad_term"), self._texts(before))
        self._press("wl:rm:0")
        self.assertEqual(cfg()["watchlist"]["items"], [])
        self._press("md:tg")
        self.assertTrue(any(a[0] == self.r._tr.t("md_need_setup") for a in self.tg.answers), "cannot switch on unset")
        self._press("md:url")
        self.r.handle_update(self._message("http://192.168.1.20:8096/"))
        self._press("md:tok")
        token = "0123456789abcdef0123"
        self.r.handle_update(self._message(token))
        self.assertEqual((cfg()["media_server"]["url"], cfg()["media_server"]["token"]), ("http://192.168.1.20:8096", token))
        self.assertEqual(self.r._notifier.media.config()["token"], token, "applied live")
        self.assertIn(token, self.r._secrets, "the token is masked in logs")
        self._press("md:tg")
        self.assertTrue(cfg()["media_server"]["enabled"])
        self._press("md:m")
        self.assertNotIn(token, self._texts(), "the token is never shown")
        self._press("md:cl")
        self.assertEqual((cfg()["media_server"]["token"], cfg()["media_server"]["enabled"]), ("", False))

    def test_update_channel_toggle(self) -> None:
        self._press("up:ch")
        self.assertEqual(json.loads((self.d / "config.json").read_text())["bot"]["update_channel"], "beta")
        self._press("up:ch")
        self.assertEqual(json.loads((self.d / "config.json").read_text())["bot"]["update_channel"], "stable")


if __name__ == "__main__":
    unittest.main()
