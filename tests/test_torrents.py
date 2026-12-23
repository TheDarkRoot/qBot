"""Torrent parsing, adding, lists, management, category rules and re-announce."""

from __future__ import annotations

import json
import os
import random
import threading
import time
import unittest
from typing import Any
from unittest import mock

import core.bencode as B
from api.qbittorrent import QBittorrentError
from core.notifier import CompletionNotifier
from core.state import StateStore
from core.torrent_sync import TorrentSync
from tests import test_menu as _menu  # its _router has a fake qBittorrent
from tests.helpers import FakeTG, _cbs, bare_router, bencode, full_router, press, tmpdir, translator


class BencodeFuzzTests(unittest.TestCase):
    VALID = bencode({"announce": "udp://t.example:80", "creation date": 1700000000,
                     "info": {"files": [{"length": 5, "path": ["a.iso"]}, {"length": 7, "path": ["sub", "b.mkv"]}],
                              "name": "test", "piece length": 16384, "pieces": b"x" * 20}})

    def test_valid_sample(self):
        res = B.parse_torrent_bytes(self.VALID)
        self.assertEqual(res["total_size"], 12)
        self.assertEqual(res["folders"], ["sub"])

    def test_random_corruption_only_raises_bencode_error(self):
        rng = random.Random(2610)
        for _ in range(3000):
            data = bytearray(self.VALID)
            for _m in range(rng.randint(1, 6)):
                op = rng.random()
                pos = rng.randrange(len(data))
                if op < 0.4:
                    data[pos] = rng.randrange(256)
                elif op < 0.7:
                    del data[pos:pos + rng.randint(1, 8)]
                else:
                    data[pos:pos] = bytes(rng.choice(b"ldie0123456789:-") for _ in range(rng.randint(1, 8)))
                if not data:
                    break
            try:
                B.parse_torrent_bytes(bytes(data))
            except B.BencodeError:
                pass

    def test_hostile_inputs(self):
        for bad in (b"l" * 50000 + b"e" * 50000, b"d4:infod6:lengthi-5e4:name1:xee", b"", b"i" + b"9" * 5000 + b"e",
                    b"99999999999:abc", b"d4:infoli1eee"):
            with self.assertRaises(B.BencodeError):
                B.parse_torrent_bytes(bad)


class PreaddActionTableTests(unittest.TestCase):
    def test_every_action_has_a_handler_and_invalid_indexes_are_ignored(self) -> None:
        import handlers.router as R
        from core.auth import Role

        for act, (name, min_parts) in R.BotRouter._PREADD_ACTIONS.items():
            self.assertTrue(callable(getattr(R.BotRouter, name, None)), act)
            self.assertGreaterEqual(min_parts, 3)
        r = bare_router()
        r._prune_pending = lambda: None
        r._render_preadd_files = lambda pid, page: ("FILES", {"inline_keyboard": []})
        item = {"user_id": 7, "files": [{"index": 0, "name": "a.mkv", "size": 1, "folder": ""}], "selected": {0}}
        r._pending_adds = {"p1": item}
        r._handle_preadd_callback("cb", 100, 5, 7, Role.ADMIN, ["pa", "p1", "ft", "0", "x"])
        r._handle_preadd_callback("cb", 100, 5, 7, Role.ADMIN, ["pa", "p1", "ft", "0", "9"])
        self.assertEqual(item["selected"], {0})
        r._handle_preadd_callback("cb", 100, 5, 7, Role.ADMIN, ["pa", "p1", "ft", "0", "0"])
        self.assertEqual(item["selected"], set())
        n = len(r._tg.calls)
        r._handle_preadd_callback("cb", 100, 5, 7, Role.ADMIN, ["pa", "p1", "zz"])
        self.assertEqual(len(r._tg.calls), n + 1, "unknown action is still answered")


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


class QbtAddAnswerTests(unittest.TestCase):
    def test_old_and_new_answers(self) -> None:
        from api.qbittorrent import add_succeeded
        self.assertTrue(add_succeeded(b"Ok."))
        self.assertTrue(add_succeeded(b"Ok.\n"))
        self.assertFalse(add_succeeded(b"Fails."))
        self.assertFalse(add_succeeded(b""))
        self.assertFalse(add_succeeded(b"<html>Forbidden</html>"))
        self.assertTrue(add_succeeded(b'{"success_count": 1, "failure_count": 0, "pending_count": 0}'))
        self.assertTrue(add_succeeded(b'{"success_count": 0, "failure_count": 0, "pending_count": 2}'), "metadata pending")
        self.assertFalse(add_succeeded(b'{"success_count": 0, "failure_count": 1, "pending_count": 0}'))
        self.assertTrue(add_succeeded(b'{"added_torrent_ids": ["abc"], "failure_count": 0}'))
        self.assertFalse(add_succeeded(b'{"failure_count": 2}'))
        self.assertFalse(add_succeeded(b"[1, 2]"))
        self.assertFalse(add_succeeded(b"{broken"))

    def test_add_methods_use_it(self) -> None:
        from api.qbittorrent import QBittorrentClient
        client = QBittorrentClient.__new__(QBittorrentClient)
        client._build_add_fields = lambda **k: {}  # type: ignore[method-assign]
        for raw, expected in ((b"Ok.", True), (b'{"success_count":1}', True), (b'{"failure_count":1}', False)):
            client._request = mock.Mock(return_value=raw)  # type: ignore[method-assign]
            self.assertEqual(client.add_magnet("magnet:?xt=urn:btih:" + "a" * 40), expected)
            self.assertEqual(client.add_torrent_file("x.torrent", b"d4:infod4:name1:xee"), expected)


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


H0 = "a" * 40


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


class _Base(unittest.TestCase):
    def _router(self):
        return _menu.DashboardTests._router(self)  # type: ignore[arg-type]


class ListLayoutTests(_Base):
    def test_filter_row_single_and_icononly(self) -> None:
        r = self._router()
        _t, mk = r._render_list("all", 0, is_admin=True)
        first = mk["inline_keyboard"][0]
        self.assertEqual(len(first), 7)                       # all 7 filters on one row
        self.assertTrue(all(len(b["text"]) <= 3 for b in first))  # icon-only (• + emoji)

    def test_torrent_buttons_three_per_row(self) -> None:
        r = self._router()
        _t, mk = r._render_list("all", 0, is_admin=True)
        dt_rows = [row for row in mk["inline_keyboard"]
                   if row and all(b.get("callback_data", "").startswith("dt:") for b in row)]
        self.assertTrue(dt_rows)
        self.assertTrue(all(len(row) <= 3 for row in dt_rows))
        # label is "<n>. (<pct>)" — number + percent only, no name
        self.assertRegex(dt_rows[0][0]["text"], r"^\d+\. \(")


class DetailLayoutTests(_Base):
    def test_detail_row_order(self) -> None:
        r = self._router()
        tor = r._qbt.get_torrents()[0]
        _t, mk = r._build_detail_view(tor, "abcdef012345", "all", 0, is_admin=True)
        rows = mk["inline_keyboard"]
        # Row 1 starts with Files; the redundant send-magnet (mx) button is gone.
        self.assertTrue(rows[0][0]["callback_data"].startswith("fl:"))
        flat = [b.get("callback_data", "") for row in rows for b in row]
        self.assertFalse(any(c.startswith("mx:") for c in flat))   # redundant magnet removed
        self.assertEqual(rows[-1][-1]["callback_data"], "mn:home")  # last row ends with home
        # Manage button present (parenthesis-free label handled in l10n)
        self.assertTrue(any(c.startswith("tm:m:") for c in flat))


class ManageMenuTests(unittest.TestCase):
    def _menu(self, progress: float):
        r = full_router()
        torrent = {"hash": "abcdef0123", "name": "X", "progress": progress,
                   "state": "downloading" if progress < 1 else "stalledUP"}
        return r.render_torrent_manage(torrent, "ab", "all", 0)

    def test_no_peers_and_home_present(self) -> None:
        _t, mk = self._menu(1.0)
        cbs = _cbs(mk)
        self.assertFalse(any(c.startswith("pr:ls") for c in cbs), "peers removed from manage")
        self.assertEqual(mk["inline_keyboard"][-1][-1]["callback_data"], "mn:home", "home rightmost")

    def test_queue_hidden_when_complete_shown_when_downloading(self) -> None:
        _t, mk_done = self._menu(1.0)
        self.assertFalse(any(c.startswith("tm:qt") for c in _cbs(mk_done)))
        _t, mk_dl = self._menu(0.5)
        self.assertTrue(any(c.startswith("tm:qt") for c in _cbs(mk_dl)))


if __name__ == "__main__":
    unittest.main()
