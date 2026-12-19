"""v2.33.1: false seeding/dead notifications after a reboot (bug L).

After qBot or qBittorrent restarts, qBittorrent can briefly report wrong statistics. A warm-up window
suppresses the seeding-target and smart-rule notifications while recording baselines, and "dead torrent"
is decided from qBot's own observation of progress/upload rather than qBittorrent's added_on/last_activity.
"""

from __future__ import annotations

import threading
import time
import unittest
from typing import Any

from core.notifier import CompletionNotifier
from core.state import StateStore
from tests.helpers import FakeTG, tmpdir, translator

H = [f"{i:040x}" for i in range(1, 5)]


def _t(h: str, seed_h: float = 50.0, progress: float = 1.0, uploaded: int = 5, **kw: Any) -> dict[str, Any]:
    t = {"hash": h, "name": "T-" + h[-2:], "size": 10, "progress": progress, "amount_left": 0 if progress >= 1 else 5,
         "state": "stalledUP", "seeding_time": int(seed_h * 3600), "time_active": int(seed_h * 3600) + 600,
         "added_on": 1_780_000_000, "last_activity": 0, "ratio": 0.5, "uploaded": uploaded,
         "dlspeed": 0, "upspeed": 0, "category": ""}
    t.update(kw)
    return t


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


class DeleteRefillTests(unittest.TestCase):
    """Bug D: the list is refreshed only after qBittorrent has actually dropped the torrent."""

    def _router(self):
        from tests.helpers import bare_router
        r = bare_router()
        r._hash_cache = {}
        r._may_see = lambda h: True
        r._get_sort = lambda chat_id: "ad"
        full = "a" * 40
        torrents = [{"hash": full, "name": "x"}, {"hash": "b" * 40, "name": "y"}]
        q = type("Q", (), {})()
        q.torrents = torrents
        q.get_torrents = lambda **k: [dict(t) for t in q.torrents]
        q.get_torrent = lambda h: next((dict(t) for t in q.torrents if t["hash"] == h), None)
        q.delete_torrents = lambda h, delete_files=False: q.torrents.__setitem__(slice(None), [t for t in q.torrents if t["hash"] != h])
        r._qbt = q
        r._remember_hash(full)
        seen_counts: list[int] = []
        r._render_list = lambda flt, page, **kw: (seen_counts.append(len(q.torrents)) or ("L", {"inline_keyboard": []}))
        return r, q, full, seen_counts

    def test_list_is_rendered_after_the_torrent_is_gone(self) -> None:
        r, q, full, seen = self._router()
        r._run_delete_confirmed("c", 1, 2, "f", full[:12], "all", 0)
        self.assertNotIn(full, [t["hash"] for t in q.torrents])
        self.assertEqual(seen, [1])   # the list was rendered once, with the remaining torrent only


class LogDownloadTests(unittest.TestCase):
    """Enh K: logs download as a file named by app and time."""

    def _router(self):
        from tests.helpers import bare_router
        r = bare_router()
        d = tmpdir()
        (d / "qbot.log").write_text("line one\nsecret-token hidden\nline three\n")
        r._log_file = d / "qbot.log"
        r._secrets = ["secret-token"]
        q = type("Q", (), {})()
        q.get_main_log = lambda last_known_id=-1: [{"timestamp": 1_790_000_000, "message": "qbt started"}]
        r._qbt = q
        return r

    def test_qbot_log_filename_and_content(self) -> None:
        r = self._router()
        r._send_log_file(7, "qbot")
        doc = r._tg.docs[-1]
        self.assertRegex(doc["filename"], r"^qBot_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}\.log$")
        self.assertIn(b"line one", doc["content"])
        self.assertNotIn(b"secret-token", doc["content"])   # secrets are redacted

    def test_qbt_log_filename(self) -> None:
        r = self._router()
        r._send_log_file(7, "qbt")
        doc = r._tg.docs[-1]
        self.assertTrue(doc["filename"].startswith("qBittorrent_"))
        self.assertIn(b"qbt started", doc["content"])

    def test_logs_markup_has_download_button(self) -> None:
        from tests.helpers import bare_router
        r = bare_router()
        q = type("Q", (), {})()
        q.get_main_log = lambda **k: []
        r._qbt = q
        r._log_file = None
        r._secrets = []
        _t, mk = r._render_logs("qbot")
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertIn("lg:dl:qbot", cbs)


class DownloadFoldersTests(unittest.TestCase):
    """Bug F: the real qBittorrent folders are shown; the 'default' keyword was dropped."""

    def test_folder_lines_from_preferences(self) -> None:
        from tests.helpers import bare_router
        r = bare_router()
        q = type("Q", (), {})()
        q.get_preferences = lambda: {
            "save_path": "/data/done", "temp_path_enabled": True, "temp_path": "/data/incomplete",
            "export_dir": "/data/torrents", "export_dir_fin": "", "scan_dirs": {"/data/watch": 0},
        }
        r._qbt = q
        lines = r._qbt_folder_lines()
        joined = "\n".join(lines)
        self.assertIn("/data/done", joined)
        self.assertIn("/data/incomplete", joined)
        self.assertIn("/data/torrents", joined)
        self.assertIn("/data/watch", joined)
        self.assertNotIn("export_dir_fin", joined)   # empty folder is skipped

    def test_incomplete_folder_hidden_when_disabled(self) -> None:
        from tests.helpers import bare_router
        r = bare_router()
        q = type("Q", (), {})()
        q.get_preferences = lambda: {"save_path": "/data/done", "temp_path_enabled": False, "temp_path": "/x"}
        r._qbt = q
        self.assertNotIn("/x", "\n".join(r._qbt_folder_lines()))

    def test_default_keyword_is_literal_now(self) -> None:
        from tests.helpers import bare_router
        r = bare_router()
        saved: dict = {}
        r._settings.save = saved.update
        r._input_default_save_path(1, 1, "default")
        self.assertEqual(saved[("qbittorrent", "default_save_path")], "default")  # no longer special
        r._input_default_save_path(1, 1, "-")
        self.assertEqual(saved[("qbittorrent", "default_save_path")], "")          # "-" still clears


class DiskPanelTests(unittest.TestCase):
    """Bug/enh G & H: a disk panel with a colored capacity bar and the extra S.M.A.R.T. tests."""

    def _snap(self):
        return {"os_name": "Linux", "uptime_sec": 1, "load": "0", "mem_total": 0, "swap_total": 0,
                "bot_rss": 0, "qbt_rss": 0, "thermals": [],
                "disks": [{"device": "/dev/sdb1", "exists": True, "used_pct": 82.0, "free_pct": 18.0,
                           "used": 820, "free": 180, "total": 1000}],
                "smart": [{"device": "/dev/sdb", "smart_supported": True, "passed": True,
                           "model": "WD Red", "media_type": "HDD"}]}

    def _router(self):
        from unittest import mock

        from tests.helpers import bare_router
        r = bare_router()
        r._disk_paths = []
        r._smart_devices = []
        r._default_save_path = "/tmp"
        r._smart_devs_cache = {}
        return r, mock.patch("handlers.router_parts.system.collect_system_snapshot", return_value=self._snap())

    def test_panel_has_capacity_bar_and_all_tests(self) -> None:
        r, patch = self._router()
        with patch:
            text, mk = r.render_disk_panel(5, 0)
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertIn("sm:st:0", cbs)   # short
        self.assertIn("sm:lt:0", cbs)   # long
        self.assertIn("sm:ct:0", cbs)   # conveyance
        self.assertIn("sm:sp:0", cbs)   # standby
        self.assertIn("sy:dsk", cbs)    # back
        self.assertIn("🟧", text)       # 82% -> orange bar step (enh H)
        self.assertIn("WD Red", text)

    def test_colored_bar_four_steps(self) -> None:
        from handlers.router_parts.system import _storage_usage_bar
        self.assertIn("🟩", _storage_usage_bar(30))
        self.assertIn("🟨", _storage_usage_bar(70))
        self.assertIn("🟧", _storage_usage_bar(85))
        self.assertIn("🟥", _storage_usage_bar(95))

    def test_test_kind_mapping(self) -> None:
        from handlers.routing import CallbackCtx
        from tests.helpers import bare_router
        r = bare_router()
        r._smart_devs_cache = {5: ["/dev/sdb"]}
        calls = []
        r._run_bg = lambda fn, *a: calls.append(a)
        r._ack = lambda *a, **k: None
        for sub, kind in (("st", "short"), ("lt", "long"), ("ct", "conveyance")):
            calls.clear()
            ctx = CallbackCtx(cb={}, cb_id="c", chat_id=5, msg_id=1, user_id=1, parts=["sm", sub, "0"], role="admin")
            r._cb_sm(ctx)
            self.assertEqual(calls[0], (5, "/dev/sdb", kind))


class SmartReportLocalizationTests(unittest.TestCase):
    """Bug C: the S.M.A.R.T. report values are translated, not raw English from smartctl."""

    def _router(self, lang="tr"):
        from tests.helpers import bare_router
        return bare_router(lang=lang)

    def test_health_type_status_are_localized(self) -> None:
        r = self._router("tr")
        self.assertIn("GEÇTİ", r._smart_health_label("PASSED"))
        self.assertIn("KALDI", r._smart_health_label("FAILED"))
        self.assertEqual(r._smart_test_type_label("Short offline"), "Kısa test")
        self.assertEqual(r._smart_test_type_label("Extended offline"), "Uzun (kapsamlı) test")
        self.assertEqual(r._smart_test_type_label("Conveyance offline"), "Taşıma testi")
        self.assertEqual(r._smart_status_label("Completed without error"), "Hatasız tamamlandı")
        self.assertEqual(r._smart_status_label("Self-test routine in progress"), "Sürüyor")
        self.assertEqual(r._smart_status_label("Interrupted (host reset)"), "Kesildi")

    def test_unknown_values_fall_back_to_raw(self) -> None:
        r = self._router("tr")
        self.assertEqual(r._smart_test_type_label("Weird vendor test"), "Weird vendor test")


if __name__ == "__main__":
    unittest.main()
