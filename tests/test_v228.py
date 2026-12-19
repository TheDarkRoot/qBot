"""v2.28.0: performance (per-chat dispatcher, early answers, incremental sync), security (backup v2 with
a memory-hard KDF), heartbeat, weekly encrypted backups, disk forecast, several computers with schedules,
category rules, the operator role and the /wake and /pc commands."""

from __future__ import annotations

import json
import threading
import time
import unittest
from typing import Any
from unittest import mock

from api.qbittorrent import QBittorrentError
from core.dispatcher import ChatDispatcher, update_chat_key
from core.torrent_sync import TorrentSync
from tests.helpers import bare_router, encrypt_v1_payload, press, tmpdir


class DispatcherTests(unittest.TestCase):
    def test_chat_key(self) -> None:
        self.assertEqual(update_chat_key({"message": {"chat": {"id": 5}}}), 5)
        self.assertEqual(update_chat_key({"callback_query": {"message": {"chat": {"id": 6}}, "from": {"id": 9}}}), 6)
        self.assertEqual(update_chat_key({"callback_query": {"from": {"id": 9}}}), ("user", 9))
        self.assertEqual(update_chat_key({"update_id": 1}), "-")

    def test_in_order_per_chat_and_parallel_across_chats(self) -> None:
        seen: list[tuple[int, int]] = []
        gate = threading.Event()
        lock = threading.Lock()

        def handler(item: tuple[int, int]) -> None:
            chat, n = item
            if chat == 1 and n == 0:
                gate.wait(5)  # chat 1 is stuck on its first update...
            with lock:
                seen.append(item)

        d = ChatDispatcher(handler, max_workers=3)
        for n in range(3):
            d.submit(1, (1, n))
        for n in range(3):
            d.submit(2, (2, n))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len([s for s in seen if s[0] == 2]) < 3:
            time.sleep(0.01)
        self.assertEqual([s for s in seen if s[0] == 2], [(2, 0), (2, 1), (2, 2)], "...but chat 2 is not held up")
        self.assertEqual([s for s in seen if s[0] == 1], [])
        gate.set()
        self.assertTrue(d.wait_idle(5))
        self.assertEqual([s for s in seen if s[0] == 1], [(1, 0), (1, 1), (1, 2)])
        d.shutdown(1)
        self.assertFalse(d.submit(1, (1, 9)))

    def test_errors_are_isolated_and_backlog_is_bounded(self) -> None:
        done: list[int] = []
        block = threading.Event()

        def handler(n: int) -> None:
            if n == 0:
                block.wait(5)
            if n == 1:
                raise RuntimeError("boom")
            done.append(n)

        d = ChatDispatcher(handler, max_workers=1, max_backlog=3)
        with self.assertLogs("qbot.dispatch", "ERROR"):
            self.assertTrue(d.submit("c", 0))
            for n in (1, 2, 3):
                self.assertTrue(d.submit("c", n))
            with self.assertLogs("qbot.dispatch", "WARNING"):
                self.assertFalse(d.submit("c", 4))
            block.set()
            self.assertTrue(d.wait_idle(5))
        self.assertEqual(done, [0, 2, 3])
        d.shutdown(1)


class PollLoopTests(unittest.TestCase):
    def test_poll_loop_hands_updates_to_workers(self) -> None:
        import main as M

        stop = threading.Event()
        handled: list[tuple[int, str]] = []
        batches = [[{"update_id": 10, "message": {"chat": {"id": 1}}}, {"update_id": 11, "message": {"chat": {"id": 2}}}]]

        def get_updates(offset=None, timeout=0):
            if batches:
                return batches.pop(0)
            stop.set()
            return []

        router = mock.Mock()
        router.handle_update.side_effect = lambda u: handled.append((u["update_id"], threading.current_thread().name))
        svc = mock.Mock(stop_event=stop, cfg={"telegram": {"poll_timeout": 1}}, router=router, logger=M.logging.getLogger("t"))
        svc.tg.get_updates.side_effect = get_updates
        M.poll_updates(svc)
        self.assertEqual(sorted(u for u, _ in handled), [10, 11])
        self.assertTrue(all(name.startswith("qbot-chat") for _, name in handled), handled)

    def test_handler_errors_are_logged(self) -> None:
        import main as M

        svc = mock.Mock(logger=M.logging.getLogger("t"))
        svc.router.handle_update.side_effect = QBittorrentError("down")
        with self.assertLogs("t", "ERROR"):
            M.handle_update_safely(svc, {"update_id": 1})
        svc.router.handle_update.side_effect = RuntimeError("bug")
        with self.assertLogs("t", "ERROR"):
            M.handle_update_safely(svc, {"update_id": 2})


class TorrentSyncTests(unittest.TestCase):
    def test_merges_incremental_updates(self) -> None:
        answers = [
            {"rid": 1, "full_update": True, "torrents": {"a": {"name": "A", "progress": 0.5}, "b": {"name": "B", "progress": 1}}},
            {"rid": 2, "torrents": {"a": {"progress": 1.0}}},
            {"rid": 3, "torrents_removed": ["b"], "torrents": {"c": {"name": "C"}}},
        ]
        rids: list[int] = []
        qbt = mock.Mock()
        qbt.sync_maindata.side_effect = lambda rid: (rids.append(rid), answers.pop(0))[1]
        sync = TorrentSync(qbt)
        self.assertTrue(sync._incremental)
        first = {t["hash"]: t for t in sync.torrents()}
        self.assertEqual(first["a"]["progress"], 0.5)
        second = {t["hash"]: t for t in sync.torrents()}
        self.assertEqual((second["a"]["progress"], second["a"]["name"]), (1.0, "A"))
        third = {t["hash"]: t for t in sync.torrents()}
        self.assertEqual(set(third), {"a", "c"})
        self.assertEqual(rids, [0, 1, 2])
        third["a"]["name"] = "changed"  # callers get copies
        qbt.sync_maindata.side_effect = None
        qbt.sync_maindata.return_value = {"rid": 4}
        self.assertEqual({t["hash"]: t for t in sync.torrents()}["a"]["name"], "A")

    def test_fallbacks_and_resets(self) -> None:
        class Plain:
            def get_torrents(self): return [{"hash": "x"}]

        self.assertFalse(TorrentSync(Plain())._incremental)
        self.assertEqual(TorrentSync(Plain()).torrents(), [{"hash": "x"}])
        qbt = mock.Mock()
        qbt.get_torrents.return_value = [{"hash": "y"}]
        qbt.sync_maindata.return_value = "unexpected"
        sync = TorrentSync(qbt)
        self.assertEqual(sync.torrents(), [{"hash": "y"}])
        qbt.sync_maindata.return_value = {"rid": 7, "torrents": {"z": {}}}
        sync.torrents()
        qbt.sync_maindata.side_effect = QBittorrentError("down")
        with self.assertRaises(QBittorrentError):
            sync.torrents()
        qbt.sync_maindata.side_effect = None
        qbt.sync_maindata.return_value = {"rid": 8}
        sync.torrents()
        self.assertEqual(qbt.sync_maindata.call_args[0][0], 0, "an error forces a full resync")

    def test_periodic_full_resync(self) -> None:
        qbt = mock.Mock()
        qbt.sync_maindata.return_value = {"rid": 5}
        sync = TorrentSync(qbt, full_refresh_every=3)
        for _ in range(3):
            sync.torrents()
        self.assertEqual([c[0][0] for c in qbt.sync_maindata.call_args_list], [0, 5, 0])


class EarlyAnswerTests(unittest.TestCase):
    """Buttons that wait for qBittorrent answer Telegram first, so the spinner stops immediately."""

    def test_pause_all_answers_before_waiting(self) -> None:
        r = bare_router()
        order: list[str] = []
        r._tg.answer_callback_query = lambda *a, **k: order.append("answer")
        r._qbt = mock.Mock()
        r._render_torrents_hub = lambda *a, **k: ("HUB", {"inline_keyboard": []})
        with mock.patch("time.sleep", lambda s: order.append(f"sleep {s}")):
            press(r, "gl:pa")
        self.assertEqual(order[:2], ["answer", "sleep 0.4"])
        self.assertEqual(order.count("answer"), 1)
        r._qbt.pause_torrents.assert_called_once_with("all")

    def test_empty_callback_id_is_not_answered(self) -> None:
        r = bare_router()
        r._ack("")
        self.assertEqual(r._tg.calls, [])


if __name__ == "__main__":
    unittest.main()


class BackupCryptoTests(unittest.TestCase):
    META = {"app_version": "2.28.0", "exported_at": "2026-12-12 03:00:00"}

    def setUp(self) -> None:
        import core.backup_crypto as BC

        self.BC = BC
        # keep the tests fast: the weakest ladder step (8 MiB) still exercises the real scrypt path
        self._p = mock.patch.object(BC, "choose_kdf", lambda available=None, use_scrypt=None: {"name": "scrypt", "log2n": 13, "r": 8, "p": 10})
        self._p.start()
        self.addCleanup(self._p.stop)

    def test_roundtrip_wrong_password_and_tampering(self) -> None:
        BC = self.BC
        doc = BC.encrypt_document(b"secret config", self.META, password="correct horse")
        self.assertEqual(doc["format"], BC.FORMAT_V2)
        self.assertEqual(len(BC._unb64(doc["kdf"]["salt"])), 32)
        self.assertEqual(len(BC._unb64(doc["nonce"])), 32)
        self.assertEqual(len(doc["mac"]), 128)
        self.assertEqual(BC.decrypt_document(doc, "correct horse"), b"secret config")
        with self.assertRaises(BC.BackupCryptoError):
            BC.decrypt_document(doc, "wrong horse!")
        for field, value in (("app_version", "9.9.9"), ("exported_at", "x"), ("nonce", BC._b64(b"\x00" * 32)),
                             ("ciphertext", BC._b64(b"Xecret config"))):
            with self.assertRaises(BC.BackupCryptoError, msg=field):
                BC.decrypt_document(dict(doc, **{field: value}), "correct horse")
        with self.assertRaises(BC.BackupCryptoError):
            BC.decrypt_document(dict(doc, kdf=dict(doc["kdf"], p=9)), "correct horse")
        with self.assertRaises(BC.BackupCryptoError):
            BC.decrypt_document(dict(doc, mac="zz"), "correct horse")
        with self.assertRaises(BC.BackupCryptoError):
            BC.encrypt_document(b"x", self.META, password="short")

    def test_parameters_are_bounded_before_any_work(self) -> None:
        BC = self.BC
        doc = BC.encrypt_document(b"x", self.META, password="correct horse")
        for kdf in ({"name": "scrypt", "log2n": 25, "r": 8, "p": 1}, {"name": "scrypt", "log2n": 20, "r": 32, "p": 16},
                    {"name": "pbkdf2_sha512", "iterations": 10**9}, {"name": "argon9"}, {"name": "scrypt"}):
            bad = dict(doc, kdf=dict(kdf, salt=doc["kdf"]["salt"]))
            with mock.patch("hashlib.scrypt", side_effect=AssertionError("must not run")), \
                    mock.patch("hashlib.pbkdf2_hmac", side_effect=AssertionError("must not run")):
                with self.assertRaises(BC.BackupCryptoError, msg=str(kdf)):
                    BC.decrypt_document(bad, "correct horse")

    def test_memory_aware_ladder_and_insufficient_memory(self) -> None:
        BC = self.BC
        self._p.stop()
        self.assertEqual(BC.choose_kdf(available=8 << 30, use_scrypt=True)["log2n"], 17)
        self.assertEqual(BC.choose_kdf(available=150 << 20, use_scrypt=True), {"name": "scrypt", "log2n": 16, "r": 8, "p": 2})
        self.assertEqual(BC.choose_kdf(available=70 << 20, use_scrypt=True)["log2n"], 15)
        self.assertEqual(BC.choose_kdf(available=10 << 20, use_scrypt=True)["name"], "pbkdf2_sha512")
        self.assertEqual(BC.choose_kdf(use_scrypt=False), {"name": "pbkdf2_sha512", "iterations": 600_000})
        self._p.start()
        doc = BC.encrypt_document(b"x", self.META, password="correct horse")
        with mock.patch.object(BC, "mem_available", return_value=1 << 20):
            with self.assertRaises(BC.InsufficientMemoryError):
                BC.decrypt_document(doc, "correct horse")
        self.assertIn("MiB", BC.describe_kdf({"name": "scrypt", "log2n": 17, "r": 8, "p": 1}))
        self.assertIn("600,000", BC.describe_kdf({"name": "pbkdf2_sha512", "iterations": 600_000}))

    def test_pbkdf2_fallback_and_unicode_passwords(self) -> None:
        BC = self.BC
        with mock.patch.object(BC, "choose_kdf", lambda *a, **k: {"name": "pbkdf2_sha512", "iterations": 100_000}):
            doc = BC.encrypt_document(b"data", self.META, password="Şifre-güçlü")
        decomposed = "Şifre-güçlü"  # the same password typed with combining marks
        self.assertEqual(BC.decrypt_document(doc, decomposed), b"data")

    def test_key_record_for_automatic_backups(self) -> None:
        BC = self.BC
        record = BC.make_key_record("correct horse")
        self.assertTrue(record.startswith("v2$"))
        self.assertNotIn("correct", record)
        docs = [BC.encrypt_document(b"weekly", self.META, key_record=record) for _ in range(2)]
        self.assertNotEqual(docs[0]["nonce"], docs[1]["nonce"])
        self.assertEqual(docs[0]["kdf"], docs[1]["kdf"])
        for doc in docs:
            self.assertEqual(BC.decrypt_document(doc, "correct horse"), b"weekly")
        with self.assertRaises(BC.BackupCryptoError):
            BC.parse_key_record("v1$x$y$z")
        with self.assertRaises(BC.BackupCryptoError):
            BC.make_key_record("short")

    def test_backup_files_v2_and_v1_compatibility(self) -> None:
        import monitor.backup_ops as B

        d = tmpdir()
        cfg = d / "config.json"
        cfg.write_text(json.dumps({"telegram": {"bot_token": "1:SECRET", "admin_ids": [7]}, "qbittorrent": {"url": "http://x", "password": "pw"},
                                   "auto_backup": {"key": "v2$abc"}, "heartbeat": {"url": "https://hc.example/ping/uuid"}}))
        state = d / "state.json"
        state.write_text("{}")
        _fn, content = B.build_encrypted_backup(cfg, state, "correct horse", app_version="2.28.0")
        self.assertNotIn(b"SECRET", content)
        parsed = B.parse_backup_document(content)
        self.assertEqual(parsed["kind"], "bot_encrypted")
        self.assertEqual(json.loads(content)["format"], "qbot_encrypted_backup_v2")
        inner = B.decrypt_backup_document(parsed, "correct horse")
        self.assertEqual(inner["config"]["telegram"]["bot_token"], "1:SECRET")
        v1 = {"format": B.ENCRYPTED_BACKUP_FORMAT, "app_version": "2.20.0", "exported_at": "-"}
        v1.update(encrypt_v1_payload(json.dumps({"format": B.FULL_BACKUP_FORMAT, "config": inner["config"], "state": {}}).encode(), "old password", iterations=20_000))
        old = B.parse_backup_document(json.dumps(v1).encode())
        self.assertEqual(B.decrypt_backup_document(old, "old password")["kind"], "bot_full")
        masked, count = B.mask_secrets(json.loads(cfg.read_text()))
        self.assertEqual((masked["auto_backup"]["key"], masked["heartbeat"]["url"]), (B.MASK, B.MASK))
        self.assertGreaterEqual(count, 4)


class HeartbeatTests(unittest.TestCase):
    def _hb(self, healthy=lambda: True, cfg=None):
        import core.heartbeat as H

        calls: list[str] = []

        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def opener(req, timeout=0):
            calls.append(req.full_url)
            return Resp()

        hb = H.Heartbeat(cfg if cfg is not None else {"enabled": True, "url": "https://hc-ping.com/abc", "interval_min": 5},
                         threading.Event(), healthy, opener=opener)
        return hb, calls

    def test_url_validation(self) -> None:
        from core.heartbeat import url_host, validate_ping_url

        self.assertEqual(validate_ping_url(" https://hc-ping.com/x "), "https://hc-ping.com/x")
        for bad in ("ftp://x", "https://", "hc-ping.com/x", "https://a b", "https://x/" + "a" * 500):
            with self.assertRaises(ValueError, msg=bad):
                validate_ping_url(bad)
        self.assertEqual(url_host("https://hc-ping.com/secret-uuid"), "hc-ping.com")

    def test_pings_only_when_enabled_and_healthy(self) -> None:
        state = {"ok": True}
        hb, calls = self._hb(healthy=lambda: state["ok"])
        self.assertTrue(hb.tick())
        state["ok"] = False
        self.assertFalse(hb.tick())
        hb2, _calls2 = self._hb(healthy=lambda: 1 / 0)
        self.assertFalse(hb2.tick(), "a crashing health probe counts as unhealthy")
        hb.update_config(enabled=False)
        state["ok"] = True
        self.assertFalse(hb.tick())
        self.assertEqual(calls, ["https://hc-ping.com/abc"])
        self.assertTrue(hb.status()["ok"])
        self.assertEqual(hb.update_config(interval_min=999999)["interval_min"], 1440)

    def test_failures_and_invalid_start_config(self) -> None:
        import urllib.error

        import core.heartbeat as H

        def opener(req, timeout=0):
            raise urllib.error.URLError("no route")

        hb = H.Heartbeat({"enabled": True, "url": "https://x.example/p"}, threading.Event(), lambda: True, opener=opener)
        with self.assertLogs("qbot.heartbeat", "WARNING"):
            ok, detail = hb.ping_now()
        self.assertFalse(ok)
        self.assertIn("no route", detail)
        broken = H.Heartbeat({"enabled": True, "url": "not a url"}, threading.Event(), lambda: True)
        self.assertEqual((broken.status()["enabled"], broken.status()["url"]), (False, ""))

    def test_panel_flow(self) -> None:
        from tests.helpers import consume

        r = bare_router(tmpdir() / "config.json")
        (tmpdir()).mkdir(exist_ok=True)
        r._config_path.write_text("{}")
        hb, calls = self._hb(cfg={})
        r._heartbeat = hb
        press(r, "hk:tg")
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls), "needs a URL first")
        press(r, "hk:url")
        self.assertTrue(consume(r, "hk:url", "https://hc-ping.com/uuid-1"))
        self.assertEqual(hb.status()["url"], "https://hc-ping.com/uuid-1")
        self.assertTrue(hb.status()["enabled"])
        self.assertNotIn("uuid-1", r.updates[-1][1], "the secret path is never shown")
        self.assertTrue(consume(r, "hk:url", "bogus"))
        self.assertIn("http(s)", r.sent_msgs[-1][0])
        press(r, "hk:iv")
        self.assertEqual(hb.status()["interval_min"], 10)
        r._run_bg = lambda fn, *a, **k: fn(*a)
        press(r, "hk:ts")
        self.assertEqual(calls, ["https://hc-ping.com/uuid-1"])
        press(r, "hk:cl")
        self.assertEqual((hb.status()["url"], hb.status()["enabled"]), ("", False))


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


class WeeklyBackupTests(unittest.TestCase):
    def setUp(self) -> None:
        import core.backup_crypto as BC

        p = mock.patch.object(BC, "choose_kdf", lambda available=None, use_scrypt=None: {"name": "scrypt", "log2n": 13, "r": 8, "p": 10})
        p.start()
        self.addCleanup(p.stop)

    def test_due_once_on_the_weekday_and_decryptable(self) -> None:
        from datetime import datetime

        import monitor.backup_ops as B
        from core.automation import AutomationService
        from core.backup_crypto import make_key_record
        from core.state import StateStore
        from tests.helpers import FakeTG, translator

        d = tmpdir()
        (d / "config.json").write_text(json.dumps({"telegram": {"bot_token": "1:TOKEN", "admin_ids": [1]}, "qbittorrent": {"url": "http://x"}}))
        (d / "state.json").write_text("{}")
        state = StateStore(d / "state.json")
        tg = FakeTG()
        record = make_key_record("weekly password")
        auto = AutomationService(mock.Mock(), tg, translator(), [1], threading.Event(), state=state, config_path=d / "config.json",
                                 auto_backup_cfg={"enabled": True, "weekday": 6, "time": "04:30", "key": record})
        auto._check_auto_backup_once(datetime(2026, 12, 13, 4, 0))   # Sunday, too early
        auto._check_auto_backup_once(datetime(2026, 12, 12, 5, 0))   # Saturday
        self.assertEqual(tg.docs, [])
        auto._check_auto_backup_once(datetime(2026, 12, 13, 4, 31))
        auto._check_auto_backup_once(datetime(2026, 12, 13, 9, 0))   # once a day
        self.assertEqual(len(tg.docs), 1)
        doc = tg.docs[0]
        self.assertTrue(doc["filename"].startswith("qbot_weekly_backup_"))
        self.assertNotIn(b"TOKEN", doc["content"])
        inner = B.decrypt_backup_document(B.parse_backup_document(doc["content"]), "weekly password")
        self.assertEqual(inner["config"]["telegram"]["bot_token"], "1:TOKEN")

    def test_panel_sets_key_without_storing_the_password(self) -> None:
        from tests.helpers import consume

        cfg = tmpdir() / "config.json"
        cfg.write_text("{}")
        r = bare_router(cfg)
        r._run_bg = lambda fn, *a, **k: fn(*a)
        press(r, "ab:tg")
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls), "needs a password first")
        press(r, "ab:pw")
        self.assertTrue(consume(r, "ab:pw", "short"))
        self.assertTrue(consume(r, "ab:pw", "a long backup password"))
        saved = json.loads(cfg.read_text())["auto_backup"]
        self.assertTrue(saved["enabled"])
        self.assertTrue(saved["key"].startswith("v2$"))
        self.assertNotIn("long backup", cfg.read_text())
        self.assertTrue(consume(r, "ab:tm", "5:05"))
        self.assertEqual(json.loads(cfg.read_text())["auto_backup"]["time"], "05:05")
        press(r, "ab:dy")
        self.assertEqual(json.loads(cfg.read_text())["auto_backup"]["weekday"], 0)


class CategoryRuleTests(unittest.TestCase):
    def _notifier(self, torrents: list[dict[str, Any]], rules: list[dict[str, Any]]):
        import core.notifier as N
        from core.state import StateStore
        from tests.helpers import FakeTG, translator

        tg = FakeTG()
        qbt = mock.Mock()
        qbt.get_torrents.side_effect = lambda **k: [dict(t) for t in torrents]
        del qbt.sync_maindata
        n = N.CompletionNotifier(qbt, tg, translator(), [1], threading.Event(), notify_on_seed_target=True, seed_target_hours=1,
                                 state=StateStore(tmpdir() / "s.json"), category_rules_cfg={"enabled": True, "rules": rules})
        n._warmup_until = 0.0   # test steady state, past the v2.33.1 warm-up
        return n, tg, qbt

    def test_clean_rules(self) -> None:
        from core.notifier import clean_category_rules

        rules = clean_category_rules([{"category": "tv", "move_to": "/m/tv\x07"}, {"category": "tv"}, {"category": ""}, "x",
                                      {"category": "movies", "move_to": " /m/mov ", "delete_after_seed": 1}])
        self.assertEqual(rules, [{"category": "tv", "move_to": "", "delete_after_seed": False, "delete_files": False},
                                 {"category": "movies", "move_to": "/m/mov", "delete_after_seed": True, "delete_files": False}])

    def test_move_on_completion_and_delete_offer(self) -> None:
        base = {"hash": "a" * 40, "name": "Film", "category": "movies", "save_path": "/dl", "size": 100, "added_on": 1}
        torrents = [dict(base, state="downloading", progress=0.5, amount_left=50, seeding_time=0)]
        n, tg, qbt = self._notifier(torrents, [{"category": "movies", "move_to": "/media/movies", "delete_after_seed": True, "delete_files": True}])
        n._poll_once()
        torrents[0] = dict(base, state="uploading", progress=1.0, amount_left=0, seeding_time=0)
        n._poll_once()
        qbt.set_location.assert_called_once_with("a" * 40, "/media/movies")
        self.assertTrue(any("/media/movies" in m["text"] for m in tg.sent))
        torrents[0] = dict(base, state="uploading", progress=1.0, amount_left=0, seeding_time=7200)
        n._poll_once()
        offers = [m for m in tg.sent if "cg:dl:" in json.dumps(m["markup"] or {})]
        self.assertEqual(len(offers), 1)
        self.assertIn("cg:dl:aaaaaaaaaaaa:1", json.dumps(offers[0]["markup"]))
        qbt.delete_torrents.assert_not_called()

    def test_rules_off_or_other_category_do_nothing(self) -> None:
        base = {"hash": "b" * 40, "name": "X", "category": "tv", "save_path": "/dl", "size": 100, "added_on": 1}
        torrents = [dict(base, state="downloading", progress=0.5, amount_left=50, seeding_time=0)]
        n, _tg, qbt = self._notifier(torrents, [{"category": "movies", "move_to": "/m"}])
        n._poll_once()
        torrents[0] = dict(base, state="uploading", progress=1.0, amount_left=0, seeding_time=0)
        n._poll_once()
        qbt.set_location.assert_not_called()
        n.update_category_rules_config(enabled=False, rules=[{"category": "tv", "move_to": "/m"}])
        self.assertIsNone(n.category_rule("tv"))

    def test_panel_and_delete_answers(self) -> None:
        from tests.helpers import consume

        cfg = tmpdir() / "config.json"
        cfg.write_text("{}")
        r = bare_router(cfg)
        r._qbt = mock.Mock()
        r._qbt.get_categories.return_value = {"movies": {}, "tv": {}}
        press(r, "cg:new")
        press(r, "cg:pk:0")
        self.assertEqual(json.loads(cfg.read_text())["category_rules"]["rules"][0]["category"], "movies")
        press(r, "cg:dt:0")
        press(r, "cg:df:0")
        press(r, "cg:mv:0")
        self.assertTrue(consume(r, "cg:path", "/media/movies", {"idx": 0}))
        rule = json.loads(cfg.read_text())["category_rules"]["rules"][0]
        self.assertEqual((rule["move_to"], rule["delete_after_seed"], rule["delete_files"]), ("/media/movies", True, True))
        press(r, "cg:tg")
        self.assertTrue(json.loads(cfg.read_text())["category_rules"]["enabled"])
        r._find_by_short_hash = lambda sh: {"hash": "c" * 40, "name": "Film"}
        press(r, "cg:kp:cccccccccccc")
        r._qbt.delete_torrents.assert_not_called()
        press(r, "cg:dl:cccccccccccc:1")
        r._qbt.delete_torrents.assert_called_once_with("c" * 40, delete_files=True)
        press(r, "cg:rm:0")
        self.assertEqual(json.loads(cfg.read_text())["category_rules"]["rules"], [])


class ComputersAndSchedulesTests(unittest.TestCase):
    def _router(self):
        import core.computer as C
        from tests.helpers import consume

        d = tmpdir()
        cfg = d / "config.json"
        cfg.write_text(json.dumps({"computer": {"name": "Main", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.1.10"}}))
        r = bare_router(cfg)
        r._cfg.update(json.loads(cfg.read_text()))
        r._computer = C.ComputerManager(r._cfg["computer"], d)
        from core.auth import AuthManager
        r._auth = AuthManager([7], [])
        r._run_bg = lambda fn, *a, **k: fn(*a)
        r._pc_thread = lambda fn, *a: fn(*a)
        r._shutdown_event = threading.Event()
        return r, cfg, consume

    def test_add_select_edit_remove(self) -> None:
        r, cfg, _consume = self._router()
        with mock.patch("core.computer.ComputerManager.is_online", return_value=False):
            press(r, "pc:new")
            self.assertEqual(r._pc_sel(), 1)
            press(r, "pc:in:mac")
            self.assertTrue(r._consume_pending_input(100, 7, 0, "aa-bb-cc-dd-ee-02"))
            r._consume_pending_input(100, 7, 0, "x")
            press(r, "pc:in:name")
            r._consume_pending_input(100, 7, 0, "Office")
            saved = json.loads(cfg.read_text())
            self.assertEqual(saved["computers"]["extra"][0]["mac"], "AA:BB:CC:DD:EE:02")
            self.assertEqual(saved["computers"]["extra"][0]["name"], "Office")
            self.assertEqual(saved["computer"]["mac"], "AA:BB:CC:DD:EE:01", "the first computer is untouched")
            self.assertEqual([r._pc_name(i) for i in range(2)], ["Main", "Office"])
            press(r, "pc:m")
            kb = json.dumps(r.updates[-1][2])
            self.assertIn("pc:sel:0", kb)
            self.assertIn("pc:sel:1", kb)
            press(r, "pc:sel:0")
            self.assertEqual(r._pc_sel(), 0)
            r._settings.save({("computers", "schedules"): [{"pc": 1, "action": "wake", "time": "07:00", "days": "daily"},
                                                            {"pc": 0, "action": "off", "time": "23:00", "days": "daily"}]})
            press(r, "pc:sel:1")
            press(r, "pc:rmask")
            press(r, "pc:del:1")
        saved = json.loads(cfg.read_text())
        self.assertEqual(saved["computers"]["extra"], [])
        self.assertEqual([s["pc"] for s in saved["computers"]["schedules"]], [0])
        self.assertEqual(len(r._pc_list()), 1)

    def test_schedule_flow_and_tick(self) -> None:
        from datetime import datetime

        from handlers.router_parts.computer import clean_schedules, schedule_matches_day

        r, cfg, _consume = self._router()
        press(r, "pc:sch")
        press(r, "pc:sa")
        press(r, "pc:sb:wake")
        press(r, "pc:sc:wake:weekdays")
        self.assertTrue(r._consume_pending_input(100, 7, 0, "25:00"))
        self.assertTrue(r._consume_pending_input(100, 7, 0, "7:05"))
        scheds = json.loads(cfg.read_text())["computers"]["schedules"]
        self.assertEqual(scheds, [{"pc": 0, "action": "wake", "time": "07:05", "days": "weekdays", "enabled": True}])
        self.assertTrue(schedule_matches_day("weekend", 6) and not schedule_matches_day("weekend", 2))
        self.assertEqual(clean_schedules([{"pc": 5, "action": "wake", "time": "07:00"}, {"pc": 0, "action": "dance", "time": "07:00"}], 1), [])
        with mock.patch("core.computer.ComputerManager.wake", return_value=1) as wake:
            self.assertEqual(r._power_schedule_tick(datetime(2026, 12, 12, 7, 6)), [], "Saturday is not a weekday")
            self.assertEqual(len(r._power_schedule_tick(datetime(2026, 12, 14, 7, 6))), 1)
            self.assertEqual(r._power_schedule_tick(datetime(2026, 12, 14, 7, 7)), [], "once a day")
            self.assertEqual(r._power_schedule_tick(datetime(2026, 12, 15, 7, 30)), [], "too late: outside the window")
        wake.assert_called_once()
        self.assertTrue(any("Main" in t for t, _ in r.sent_msgs))
        press(r, "pc:st:0")
        self.assertFalse(json.loads(cfg.read_text())["computers"]["schedules"][0]["enabled"])
        press(r, "pc:sx:0")
        self.assertEqual(json.loads(cfg.read_text())["computers"]["schedules"], [])

    def test_wake_command(self) -> None:
        r, _cfg, _consume = self._router()
        r._settings.save({("computers", "extra"): [{"name": "Office PC", "mac": "AA:BB:CC:DD:EE:02", "ip": ""}]})
        with mock.patch("core.computer.ComputerManager.wake", return_value=1) as wake:
            r._dispatch_command(100, 7, __import__("core.auth", fromlist=["Role"]).Role.ADMIN, "/wake", "office")
        wake.assert_called_once()
        self.assertIn("Office PC", r.updates[-1][1])
        r._dispatch_command(100, 7, __import__("core.auth", fromlist=["Role"]).Role.ADMIN, "/wake", "nope")
        self.assertIn("/wake", r.sent_msgs[-1][0])


class OperatorRoleTests(unittest.TestCase):
    def test_auth_promotion(self) -> None:
        from core.auth import AuthManager, Role

        auth = AuthManager([1], [2, 3], operator_ids=[3, 1])
        self.assertEqual((auth.get_role(1), auth.get_role(2), auth.get_role(3)), (Role.ADMIN, Role.USER, Role.OPERATOR))
        self.assertTrue(auth.set_operator(2, True))
        self.assertFalse(auth.set_operator(2, True))
        self.assertFalse(auth.set_operator(1, True))
        self.assertTrue(auth.set_operator(3, False))
        self.assertEqual((auth.list_operators(), auth.list_users()), ([2], [3]))
        self.assertTrue(auth.remove_user(2))
        self.assertFalse(auth.add_user(1))
        self.assertTrue(Role.OPERATOR.can_control and not Role.USER.can_control)

    def test_routes_commands_and_menus(self) -> None:
        from core.auth import Role
        from handlers import commands as C
        from handlers.routing import ROUTES
        from tests.helpers import translator

        for kind in ("ac", "dc", "ba", "gl", "sp", "ft", "tl", "tm", "pr", "sr"):
            self.assertTrue(ROUTES[kind].allows(Role.OPERATOR), kind)
        for kind in ("cf", "sh", "pc", "up", "sv", "us", "bk", "hk", "ab", "cg", "sy"):
            self.assertFalse(ROUTES[kind].allows(Role.OPERATOR), kind)
            self.assertTrue(ROUTES[kind].allows(Role.ADMIN), kind)
        self.assertFalse(ROUTES["ac"].allows(Role.USER))
        def names(access: Any) -> set[str]:
            return {c.name for c in C.visible_commands(access)}

        self.assertTrue({"pauseall", "search", "speed"} <= names("operator") <= names(True))
        self.assertFalse({"settings", "update", "pc", "wake"} & names(Role.OPERATOR))
        self.assertFalse({"pauseall", "search"} & names(False))
        self.assertIn("/pauseall", C.build_help(translator("en"), Role.OPERATOR, "1"))
        plan = C.plan_menu_registration(translator("en"), ["en"], [1], {}, operator_ids=[5, 1])
        scopes = {json.dumps(scope.get("scope")): cmds for scope, cmds in plan}
        op_cmds = {c["command"] for c in scopes[json.dumps({"type": "chat", "chat_id": 5})]}
        self.assertIn("pauseall", op_cmds)
        self.assertNotIn("settings", op_cmds)
        self.assertNotIn(json.dumps({"type": "chat", "chat_id": 1}) + "x", scopes)

    def test_operator_can_control_torrents_but_not_settings(self) -> None:
        from core.auth import AuthManager
        from tests.helpers import callback

        r = bare_router()
        r._auth = AuthManager([7], [], operator_ids=[9])
        r._chat_allowed = lambda chat: True
        r._run_torrent_action = mock.Mock()
        r._handle_settings_callback = mock.Mock()
        r._handle_callback(callback("ac:ps:abcdef123456:all:0", user_id=9))
        r._run_torrent_action.assert_called_once()
        r._handle_callback(callback("cf:m", user_id=9))
        r._handle_settings_callback.assert_not_called()
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls))

    def test_users_panel_promotes_and_saves(self) -> None:
        from core.auth import AuthManager

        cfg = tmpdir() / "config.json"
        cfg.write_text("{}")
        r = bare_router(cfg)
        r._auth = AuthManager([7], [8])
        refreshed: list[int] = []
        r._on_language_change = lambda: refreshed.append(1)
        press(r, "us:op:8")
        saved = json.loads(cfg.read_text())["telegram"]
        self.assertEqual((saved["operator_ids"], saved["user_ids"]), ([8], []))
        self.assertEqual(refreshed, [1])
        self.assertIn("8", r.updates[-1][1])
        press(r, "us:op:8")
        self.assertEqual(json.loads(cfg.read_text())["telegram"]["operator_ids"], [])
