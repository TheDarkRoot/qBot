"""Longer scenarios through the whole router: users, requests, limits, alerts and panels."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from typing import Any
from unittest import mock

from tests import test_router_crawl as _RC


class PanelScenarioTests(unittest.TestCase):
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
        self.r.notify_startup([admin], previous_exit={"kind": "crash", "exit_code": 1, "lines": ["token=SECRET <x>"]},
                              redact=lambda s: s.replace("SECRET", "***"))
        self.r.notify_startup([admin], previous_exit={"kind": "reboot", "boot": 1_700_000_000})
        self.r.notify_startup([admin], previous_exit={"kind": "unknown"})
        self.r.notify_startup([admin], restored_files=["config.json"])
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


class RequestAndLimitScenarioTests(_RC.FullServicesCrawlTests):
    RC = _RC

    def _message(self, text: str, uid: int | None = None, lang: str = "tr") -> dict[str, Any]:  # type: ignore[override]
        msg = super()._message(text, uid if uid is not None else self.RC.ADMIN)
        msg["message"]["from"]["language_code"] = lang
        return msg

    def _press(self, data: str, uid: int | None = None, mid: int = 5) -> None:
        self.r.handle_update({"callback_query": {"id": "c", "from": {"id": uid if uid is not None else self.RC.ADMIN}, "data": data,
                                                 "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}}})

    def _texts(self, start: int = 0) -> str:
        return "\n".join(m["text"] for m in self.tg.out[start:])

    def _data(self, start: int = 0) -> list[str]:
        return [d for d, _mid in self._buttons(start)]

    def _cfg(self) -> dict[str, Any]:
        return json.loads((self.d / "config.json").read_text())

    def test_request_is_approved_by_an_admin(self) -> None:
        self.r._save_cfg({("telegram", "users_can_add"): False})
        link = "magnet:?xt=urn:btih:" + "b" * 40 + "&dn=Wanted"
        before = len(self.tg.out)
        self.r.handle_update(self._message(link, uid=8))
        to_admin = [m for m in self.tg.out[before:] if m["chat_id"] == self.RC.ADMIN and "rq:ok:" in json.dumps(m["markup"])]
        self.assertEqual(len(to_admin), 1)
        rid = next(d for d in self._data(before) if d.startswith("rq:ok:")).split(":")[2]
        before = len(self.tg.out)
        self._press(f"rq:ok:{rid}")
        self.assertFalse(any(m["chat_id"] == 8 for m in self.tg.out[before:]), "v2.31: told only once it was added")
        self.assertTrue(any(d.startswith("pa:") for d in self._data(before)), "the admin gets the add dialog")
        before = len(self.tg.out)
        self._press(f"rq:no:{rid}")
        self.assertIn(self.r._tr.t("rq_gone"), [a[0] for a in self.tg.answers])

    def test_request_rejected_and_per_user_cap(self) -> None:
        from core import add_requests
        self.r._save_cfg({("telegram", "users_can_add"): False})
        for n in range(add_requests.MAX_PER_USER + 1):
            self.r.handle_update(self._message("magnet:?xt=urn:btih:" + f"{n + 1:040x}", uid=8))
        self.assertIn(self.r._tr.t("rq_too_many", count=add_requests.MAX_PER_USER).split("{")[0][:20], self._texts())
        rid = next(d for d in self._data() if d.startswith("rq:no:")).split(":")[2]
        before = len(self.tg.out)
        self._press(f"rq:no:{rid}")
        self.assertTrue(any(m["chat_id"] == 8 for m in self.tg.out[before:]))
        self.assertFalse(any(d.startswith("pa:") for d in self._data(before)))

    def test_mine_filter_and_own_only(self) -> None:
        from core import adders
        adders.record(self.r._state, [self.RC.H2], 8)
        self.r._save_cfg({("telegram", "users_see_own_only"): True})
        before = len(self.tg.out)
        self.r.handle_update(self._message("/list", uid=8))
        text = self._texts(before)
        self.assertIn("Debian", text)
        self.assertNotIn("Ubuntu", text, "someone else's torrent is hidden")
        with mock.patch.object(type(self.r), "_viewer_uid", lambda _self: 8):
            self.assertIsNone(self.r._find_by_short_hash(self.RC.H1[:8]), "not reachable by its hash either")
            self.assertIsNotNone(self.r._find_by_short_hash(self.RC.H2[:8]))
        before = len(self.tg.out)
        self.r.handle_update(self._message("/list"))
        self.assertIn("Ubuntu", self._texts(before), "admins see everything")
        self.assertIn("ls:my:0", self._data(before))
        adders.record(self.r._state, [self.RC.H1], self.RC.ADMIN)
        before = len(self.tg.out)
        self._press("ls:my:0")
        self.assertIn("Ubuntu", self._texts(before))
        self.assertNotIn("Debian", self._texts(before), "Mine: only the torrents I added through the bot")

    def test_daily_limit(self) -> None:
        from core import adders
        self.r._save_cfg({("telegram", "user_daily_limit"): 3})
        adders.count_add(self.r._state, 8, 3)
        before = len(self.tg.out)
        self.r.handle_update(self._message("magnet:?xt=urn:btih:" + "c" * 40, uid=8))
        self.assertIn(self.r._tr.t("quota_reached", limit=3), self._texts(before))
        before = len(self.tg.out)
        self.r.handle_update(self._message("magnet:?xt=urn:btih:" + "c" * 40))
        self.assertNotIn(self.r._tr.t("quota_reached", limit=3), self._texts(before), "admins have no limit")
        self.assertEqual(adders.added_today(self.r._state, 8), 3)

    def test_language_comes_from_telegram_once(self) -> None:
        self.r.handle_update(self._message("/start", uid=8, lang="de-DE"))
        self.assertEqual((self.r._state.get("user_languages") or {}).get("8"), "de")
        self.r.handle_update(self._message("/start", uid=8, lang="fr"))
        self.assertEqual(self.r._state.get("user_languages")["8"], "de", "a chosen language is kept")
        self.r.handle_update(self._message("/start", uid=self.RC.ADMIN, lang="ja"))
        self.assertNotIn(str(self.RC.ADMIN), self.r._state.get("user_languages"), "admins use the bot language")

    def test_indexer_panel_and_key_is_masked(self) -> None:
        self._press("sr:eg")
        self.assertIn("ix:m", self._data())
        self._press("ix:url")
        self.r.handle_update(self._message("http://192.168.1.20:9696/"))
        self._press("ix:key")
        self.r.handle_update(self._message("abcdef0123456789abcdef"))
        search = self._cfg()["search"]
        self.assertEqual((search["indexer_url"], search["indexer_key"]), ("http://192.168.1.20:9696", "abcdef0123456789abcdef"))
        self.assertIn("indexer", search["engines"], "switched on once set up")
        self.assertIn("abcdef0123456789abcdef", self.r._secrets)
        self.assertNotIn("abcdef0123456789abcdef", self._texts())
        self._press("ix:kd")
        self.assertEqual(self._cfg()["search"]["indexer_kind"], "jackett")
        self._press("ix:ts")
        self.assertIn(self.r._tr.t("ix_test_fail", detail="").split(":")[0], self._texts())
        self._press("ix:cl")
        search = self._cfg()["search"]
        self.assertEqual(search["indexer_key"], "")
        self.assertNotIn("indexer", search["engines"])

    def test_search_result_link_is_never_shown(self) -> None:
        def fake(query: str, engines: Any = None, qbt: Any = None, max_results: int = 25, **kw: Any) -> dict[str, Any]:
            return {"results": [{"title": "Private Thing", "info_hash": "", "magnet": "", "size": 1, "seeders": 9, "leechers": 0,
                                 "link": "http://p:9696/dl?apikey=TOPSECRET", "source": "Prowlarr: X"}],
                    "stats": {"indexer": {"ok": True, "count": 1, "error": ""}}, "elapsed_sec": 0.1}
        with mock.patch("handlers.features.search.search_torrents", fake):
            self.r.handle_update(self._message("/search private"))
            add = next(d for d in self._data() if d.startswith("sr:ad:"))
            self._press(add)
        self.assertNotIn("TOPSECRET", self._texts())
        self.assertIn("Private Thing", self._texts())

    def test_traffic_limit_input_and_alert(self) -> None:
        self._press("tf:cap")
        self.r.handle_update(self._message("abc"))
        self.assertIn(self.r._tr.t("tf_cap_invalid"), self._texts())
        self.r.handle_update(self._message("12,5"))
        self.assertEqual(self._cfg()["traffic"]["monthly_cap_gb"], 12.5)
        self.assertEqual(self.auto.traffic.cap_gb, 12.5, "applied live")
        gib = 1024 ** 3
        self.auto.traffic._data["months"][date.today().strftime("%Y-%m")] = [13 * gib, 0, 0, 0]
        before = len(self.tg.out)
        self.auto._check_traffic_cap_once()
        self.auto._check_traffic_cap_once()
        alerts = [m for m in self.tg.out[before:] if "tf:m" in json.dumps(m["markup"])]
        self.assertEqual(len(alerts), 1)
        self._press("tf:m")
        self.assertIn("12.5 GB", json.dumps(self.tg.out[-1]["markup"], ensure_ascii=False))

    def test_weekday_panel(self) -> None:
        self._press("ss:dw")
        self.assertEqual(sum(1 for d in self._data() if d.startswith("ss:dw:")), 7)
        self._press("ss:dw:5")
        self._press("ss:dw:5")
        self.assertEqual(self._cfg()["scheduler"]["day_modes"][5], "night")
        self.assertEqual(self.r._scheduler.config_values()["day_modes"][5], "night")

    def test_disk_cleanup_offer_is_confirmed(self) -> None:
        from core.automation_parts.disk import CLEANUP_KEY
        torrents = self.qbt.get_torrents()
        self.assertTrue(self.auto._offer_cleanup(torrents, str(self.d / "downloads"), 1 << 30))
        offer = self.r._state.get(CLEANUP_KEY)
        self.assertEqual(offer["hashes"], [self.RC.H2], "only the finished torrent")
        self.assertIn(f"dk:cd:{offer['id']}", self._data())
        self._press(f"dk:cd:{offer['id']}")
        self.assertIn("delete_torrents", self.qbt.calls)
        self._press(f"dk:cd:{offer['id']}")
        self.assertIn(self.r._tr.t("dg_cleanup_gone"), [a[0] for a in self.tg.answers])
        self.assertIn("dk:cleanup", (self.d / "audit.log").read_text())
        self._press("dk:sc")
        self.assertFalse(self._cfg()["disk_guard"]["suggest_cleanup"])
        self.assertFalse(self.auto.get_disk_guard_config()["suggest_cleanup"])

    def test_update_panel_shows_whats_new(self) -> None:
        import handlers.router_parts.updates as U
        with mock.patch.object(U, "fetch_latest_version", return_value=("v2.30.0", "")), \
             mock.patch.object(U, "fetch_whats_new", return_value=[("2.30.0", ["Requests"])]):
            text, _mk = self.r._render_update_panel()
        self.assertIn("• Requests", text)


# The crawls themselves run in tests/test_router_crawl.py; only the tests above run here.
for _name in [n for n in dir(_RC.FullServicesCrawlTests) if n.startswith("test_")]:
    if _name not in RequestAndLimitScenarioTests.__dict__:
        setattr(RequestAndLimitScenarioTests, _name, None)


GIB = 1024 ** 3


class _SyncThread:
    """Stands in for threading.Thread: runs the target at start()."""

    def __init__(self, target: Any = None, name: str = "", daemon: bool = False, args: tuple = ()) -> None:
        self._target, self._args = target, args

    def start(self) -> None:
        self._target(*self._args)


class PeopleAndAlertScenarioTests(_RC.FullServicesCrawlTests):
    RC = _RC
    MAG = "magnet:?xt=urn:btih:"

    def setUp(self) -> None:
        super().setUp()
        from core import push
        self.addCleanup(push.CHANNEL.configure, {})

    def _message(self, text: str, uid: int | None = None, lang: str = "tr") -> dict[str, Any]:  # type: ignore[override]
        msg = super()._message(text, uid if uid is not None else self.RC.ADMIN)
        msg["message"]["from"]["language_code"] = lang
        return msg

    def _send(self, text: str, uid: int | None = None) -> None:
        self.r.handle_update(self._message(text, uid))

    def _press(self, data: str, uid: int | None = None, mid: int = 5) -> None:
        self.r.handle_update({"callback_query": {"id": "c", "from": {"id": uid if uid is not None else self.RC.ADMIN}, "data": data,
                                                 "message": {"message_id": mid, "chat": {"id": 100, "type": "private"}}}})

    def _texts(self, start: int = 0, chat: int | None = None) -> str:
        return "\n".join(m["text"] for m in self.tg.out[start:] if chat is None or m["chat_id"] == chat)

    def _data(self, start: int = 0) -> list[str]:
        return [d for d, _mid in self._buttons(start)]

    def _cfg(self) -> dict[str, Any]:
        return json.loads((self.d / "config.json").read_text())

    def _pid(self, start: int = 0) -> str:
        return next(d for d in reversed(self._data(start)) if d.startswith("pa:") and d.endswith(":ok")).split(":")[1]

    def t(self, key: str, **kw: Any) -> str:
        return self.r._tr.t(key, **kw)

    # ---- daily limits ----

    def test_every_link_counts_against_the_limit(self) -> None:
        from core import adders
        self.r._save_cfg({("telegram", "user_daily_limit"): 3})
        adders.count_add(self.r._state, 8, 2)
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'1' * 40}\n{self.MAG}{'2' * 40}", uid=8)
        self.assertIn(self.t("quota_left", limit=3, count=1), self._texts(before))
        self.assertFalse(any(d.startswith("pa:") for d in self._data(before)))
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'1' * 40}", uid=8)
        self.assertTrue(any(d.startswith("pa:") for d in self._data(before)), "one more fits")

    def test_limit_is_checked_again_when_adding(self) -> None:
        from core import adders
        self.r._save_cfg({("telegram", "user_daily_limit"): 1})
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'1' * 40}", uid=8)
        first = self._pid(before)
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'2' * 40}", uid=8)
        second = self._pid(before)
        self._press(f"pa:{first}:ok", uid=8)
        self.assertEqual(adders.added_today(self.r._state, 8), 1)
        self._press(f"pa:{second}:ok", uid=8)
        text, alert = self.tg.answers[-1]
        self.assertTrue(alert)
        self.assertEqual(text, re.sub(r"<[^>]+>", "", self.t("quota_reached", limit=1)))
        self.assertEqual(self.qbt.add_magnet.call_count, 1, "the second dialog adds nothing")
        self.assertIn(second, self.r._pending_adds, "the dialog stays open")

    def test_daily_gigabytes_and_personal_limits(self) -> None:
        from core import adders, user_prefs
        torrents = self.qbt.torrents

        def only(hashes: Any = None, **_k: Any) -> list[dict[str, Any]]:
            wanted = set(hashes or [])
            return [dict(t) for t in torrents if not wanted or t["hash"] in wanted]
        self.qbt.get_torrents = only  # type: ignore[method-assign]
        self.r._save_cfg({("telegram", "user_daily_gb"): 5})
        adders.record(self.r._state, [self.RC.H1], 8)              # 3 GiB today
        self.assertEqual(self.r._quota_problem(8, self.r._auth.get_role(8)), "")
        adders.record(self.r._state, [self.RC.H2], 8)              # 6 GiB today
        from core.formatters import format_size
        self.assertEqual(self.r._quota_problem(8, self.r._auth.get_role(8)),
                         self.t("quota_gb_reached", limit="5 GB", used=format_size(6 * GIB)))
        user_prefs.update(self.r._state, 8, daily_gb=0)          # this person: no GB limit
        self.assertEqual(self.r._quota_problem(8, self.r._auth.get_role(8)), "")
        user_prefs.update(self.r._state, 8, daily_limit=1)
        adders.count_add(self.r._state, 8, 1)
        self.assertEqual(self.r._quota_problem(8, self.r._auth.get_role(8)), self.t("quota_reached", limit=1))
        self.assertEqual(self.r._quota_problem(self.RC.ADMIN, self.r._auth.get_role(self.RC.ADMIN), 50), "", "admins: no limit")

    def test_assigned_category_is_locked_for_the_person(self) -> None:
        from core import user_prefs
        user_prefs.update(self.r._state, 8, category="linux")
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'1' * 40}", uid=8)
        pid = self._pid(before)
        item = self.r._pending_adds[pid]
        self.assertEqual((item["category"], item["category_locked"]), ("linux", True))
        self.assertIn("🔒", json.dumps(self.tg.out[-1]["markup"], ensure_ascii=False))
        self._press(f"pa:{pid}:cm", uid=8)
        self.assertEqual(self.tg.answers[-1], (self.t("preadd_category_locked"), True))
        self._press(f"pa:{pid}:cm")
        self.assertNotEqual(self.tg.answers[-1][0], self.t("preadd_category_locked"), "an admin may change it")
        user_prefs.update(self.r._state, 8, category="removed-in-qbt")
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'2' * 40}", uid=8)
        item = self.r._pending_adds[self._pid(before)]
        self.assertEqual((item["category"], item["category_locked"]), ("", False), "a deleted category is ignored")

    # ---- requests ----

    def _request(self, n: int = 1) -> str:
        from core import add_requests
        self.r._save_cfg({("telegram", "users_can_add"): False})
        self._send(f"{self.MAG}{n:040x}&dn=Wanted{n}", uid=8)
        rid = add_requests.pending(self.r._state, 8)[-1][0]
        entry = add_requests.get(self.r._state, rid) or {}
        msgs = add_requests.admin_messages(entry)
        self.assertIn(self.RC.ADMIN, msgs)
        add_requests.set_messages(self.r._state, rid, {**msgs, 77: 555})   # a second admin's copy
        return rid

    def test_approved_request_is_reported_after_adding(self) -> None:
        rid = self._request()
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._press(f"rq:ok:{rid}")
        edits = [m for m in self.tg.out[before:] if m["chat_id"] == 77]
        self.assertEqual([m["message_id"] for m in edits], [555], "the other admin's copy is updated")
        self.assertIn("Wanted1", edits[0]["text"])
        self.assertEqual(self._texts(before, chat=8), "", "nothing for the user yet")
        pid = self._pid(before)
        before = len(self.tg.out)
        self._press(f"pa:{pid}:ok")
        self.assertEqual(self._texts(before, chat=8), self.t("rq_approved_user", label="Wanted1"))

    def test_failed_and_cancelled_approvals(self) -> None:
        rid = self._request(1)
        self.qbt.add_magnet = mock.Mock(return_value=False)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._press(f"rq:ok:{rid}")
        self._press(f"pa:{self._pid(before)}:ok")
        self.assertIn(self.t("rq_failed_user", label="Wanted1"), self._texts(before, chat=8))
        rid = self._request(2)
        before = len(self.tg.out)
        self._press(f"rq:ok:{rid}")
        self._press(f"pa:{self._pid(before)}:no")
        self.assertIn(self.t("rq_rejected_user", label="Wanted2"), self._texts(before, chat=8))

    def test_requests_list(self) -> None:
        rid = self._request(1)
        self._request(2)
        before = len(self.tg.out)
        self._send("/requests")
        self.assertIn("Wanted1", self._texts(before))
        self.assertIn(f"rq:ok:{rid}:l", self._data(before))
        self.assertIn("rq:ls", self._data(before))
        before = len(self.tg.out)
        self._press(f"rq:no:{rid}:l")
        self.assertIn(self.t("rq_rejected_user", label="Wanted1"), self._texts(before, chat=8))
        listed = self._texts(before, chat=100)
        self.assertNotIn("Wanted1", listed)
        self.assertIn("Wanted2", listed, "the list is drawn again")
        self._press(f"rq:no:{rid}:l")
        self.assertEqual(self.tg.answers[-1], (self.t("rq_gone"), True))
        before = len(self.tg.out)
        self._press("us:m")
        self.assertIn("rq:ls", self._data(before), "Settings → Users links to the waiting requests")

    def test_me_page_and_withdrawing_a_request(self) -> None:
        from core import add_requests, user_prefs
        rid = self._request()
        before = len(self.tg.out)
        self._send("/me", uid=8)
        self.assertIn(self.t("me_title"), self._texts(before))
        self.assertIn(self.t("me_role", role=self.t("me_role_user")), self._texts(before))
        self.assertEqual({"me:nd", "ln:open", "me:rq"} - set(self._data(before)), set())
        self._press("me:nd", uid=8)
        self.assertFalse(user_prefs.notify_done(self.r._state, 8))
        before = len(self.tg.out)
        self._press("me:rq", uid=8)
        self.assertIn(f"me:cx:{rid}", self._data(before))
        before = len(self.tg.out)
        self._press(f"me:cx:{rid}", uid=8)
        self.assertEqual(self.tg.answers[-1][0], self.t("me_request_cancelled"))
        self.assertIsNone(add_requests.get(self.r._state, rid))
        self.assertTrue(any(m["chat_id"] == 77 and m["message_id"] == 555 for m in self.tg.out[before:]))
        self._press(f"me:cx:{rid}", uid=8)
        self.assertEqual(self.tg.answers[-1][0], self.t("rq_gone"))
        before = len(self.tg.out)
        self._send("/me", uid=9)
        self.assertIn(self.t("me_role", role=self.t("me_role_operator")), self._texts(before))
        before = len(self.tg.out)
        self._send("/me")
        self.assertNotIn(self.t("me_today_count", done=0, limit="∞"), self._texts(before), "admins have no limits")

    def test_old_requests_expire(self) -> None:
        from core import add_requests
        old = add_requests.create(self.r._state, 8, "links", "Stale", links=["x"], now=time.time() - add_requests.MAX_AGE_SEC - 60)
        assert old
        add_requests.set_messages(self.r._state, old, {self.RC.ADMIN: 900})
        before = len(self.tg.out)
        self.assertEqual(self.r.expire_requests(), 1)
        self.assertIn(self.t("rq_expired_user", label="Stale"), self._texts(before, chat=8))
        self.assertTrue(any(m["message_id"] == 900 for m in self.tg.out[before:]))
        self.assertEqual(self.r.expire_requests(), 0)
        self.assertTrue(any(job[0] == self.r.expire_requests for job in self.auto._periodic), "run hourly by the automation loop")

    def test_finish_notice_can_be_turned_off(self) -> None:
        from core import adders, user_prefs
        notifier = self.r._notifier
        adders.record(self.r._state, [self.RC.H2], 8)
        user_prefs.update(self.r._state, 8, notify_done=False)
        before = len(self.tg.out)
        notifier._notify_adder({"hash": self.RC.H2, "name": "Debian", "size": 1})
        self.assertEqual(self._texts(before, chat=8), "")
        adders.record(self.r._state, [self.RC.H3], 8)
        user_prefs.update(self.r._state, 8, notify_done=True)
        notifier._notify_adder({"hash": self.RC.H3, "name": "Fedora", "size": 1})
        self.assertIn("Fedora", self._texts(before, chat=8))

    # ---- Settings → Users → person ----

    def test_person_page(self) -> None:
        from core import user_prefs
        before = len(self.tg.out)
        self._press("us:m")
        self.assertIn("us:u:8", self._data(before))
        self._press("us:u:8")
        self.assertIn("us:ul:8", self._data(before))
        self._press("us:ul:8")
        self.assertEqual(user_prefs.get(self.r._state, 8).get("daily_limit"), 0)
        self._press("us:ul:8")
        self.assertEqual(user_prefs.get(self.r._state, 8).get("daily_limit"), 3)
        self._press("us:ug:8")
        self.assertEqual(user_prefs.get(self.r._state, 8).get("daily_gb"), 0)
        before = len(self.tg.out)
        self._press("us:uc:8")
        self.assertIn("us:us:8:-1", self._data(before))
        self._press("us:us:8:1")
        self.assertEqual(user_prefs.category(self.r._state, 8), sorted(self.qbt.get_categories())[1])
        self._press("us:us:8:-1")
        self.assertEqual(user_prefs.category(self.r._state, 8), "")
        before = len(self.tg.out)
        self._press("us:u:4242")
        self.assertIn("us:add", self._data(before), "not a user: back to the list")
        self.assertNotIn("4242", json.dumps(self.r._state.get(user_prefs.STATE_KEY) or {}))
        self._press("us:qg")
        self.assertEqual(self._cfg()["telegram"]["user_daily_gb"], 5)

    # ---- panels: indexer categories, traffic, push, packages ----

    def test_indexer_categories(self) -> None:
        before = len(self.tg.out)
        self._press("ix:cg")
        self.assertEqual(sum(1 for d in self._data(before) if d.startswith("ix:ct:")), 8)
        self._press("ix:ct:2000")
        self._press("ix:ct:5000")
        self.assertEqual(self._cfg()["search"]["indexer_categories"], [2000, 5000])
        self._press("ix:ct:2000")
        self.assertEqual(self._cfg()["search"]["indexer_categories"], [5000])
        self._press("ix:ct:0")
        self.assertEqual(self._cfg()["search"]["indexer_categories"], [])
        self._press("ix:ct:1234")
        self.assertEqual(self._cfg()["search"]["indexer_categories"], [])

    def test_traffic_reset_day_and_turtle_switch(self) -> None:
        self._press("tf:rd")
        self._send("31")
        self.assertIn(self.t("tf_reset_day_invalid"), self._texts())
        self._send("15")
        self.assertEqual(self._cfg()["traffic"]["cap_reset_day"], 15)
        self.assertEqual(self.auto.traffic.reset_day, 15, "applied live")
        self._press("tf:ct")
        self.assertEqual(self._cfg()["traffic"]["cap_action"], "turtle")
        self.assertEqual(self.auto._cap_action, "turtle")
        self.r._save_cfg({("traffic", "monthly_cap_gb"): 10})
        before = len(self.tg.out)
        self._press("tf:m")
        period = self.auto.traffic.cap_status()["month"]
        self.assertIn(self.t("tf_cap_period", period=period), self._texts(before))

    def test_turtle_mode_at_the_limit_and_off_in_the_next_period(self) -> None:
        mode = [False]
        self.qbt.get_speed_limits_mode = lambda: mode[0]  # type: ignore[method-assign]

        def toggle() -> None:
            mode[0] = not mode[0]
        self.qbt.toggle_speed_limits_mode = toggle  # type: ignore[attr-defined]
        self.auto.traffic.set_cap(1)
        self.auto.set_cap_action("turtle")
        self.auto.traffic._data["months"][date.today().strftime("%Y-%m")] = [2 * GIB, 0, 0, 0]
        before = len(self.tg.out)
        self.auto._check_traffic_cap_once()
        self.assertTrue(mode[0])
        self.assertIn(self.t("tf_cap_turtle_on"), self._texts(before))
        next_period = dict(self.auto.traffic.cap_status(), period="next", pct=0)
        before = len(self.tg.out)
        with mock.patch.object(self.auto.traffic, "cap_status", return_value=next_period):
            self.auto._check_traffic_cap_once()
        self.assertFalse(mode[0])
        self.assertIn(self.t("tf_cap_turtle_off"), self._texts(before))

    def test_turtle_already_on_by_hand_is_left_alone(self) -> None:
        self.qbt.get_speed_limits_mode = lambda: True  # type: ignore[method-assign]
        self.auto.traffic.set_cap(1)
        self.auto.set_cap_action("turtle")
        self.auto.traffic._data["months"][date.today().strftime("%Y-%m")] = [2 * GIB, 0, 0, 0]
        before = len(self.tg.out)
        self.auto._check_traffic_cap_once()
        self.assertNotIn("toggle_speed_limits_mode", self.qbt.calls)
        self.assertNotIn(self.t("tf_cap_turtle_on"), self._texts(before))
        self.assertIsNone(self.r._state.get("traffic_cap_turtle"), "not switched on by qBot: not switched off either")

    def test_periodic_jobs(self) -> None:
        ran: list[str] = []

        def bad() -> None:
            raise RuntimeError("boom")
        self.auto._periodic = []
        self.auto.add_periodic(bad, 60, first_after=0)
        self.auto.add_periodic(lambda: ran.append("ok"), 60, first_after=0)
        with self.assertLogs("qbot", level="ERROR"):
            self.auto._run_periodic()
        self.assertEqual(ran, ["ok"], "one failing job does not stop the others")
        self.auto._run_periodic()
        self.assertEqual(ran, ["ok"], "not due again yet")

    def test_push_panel(self) -> None:
        from core import push
        before = len(self.tg.out)
        self._press("cf:c:ntf")
        self.assertIn("nt:m", self._data(before))
        self._press("nt:m")
        self._press("nt:kd")
        self.assertEqual(self._cfg()["push"]["kind"], "ntfy")
        self._press("nt:url")
        self._send("ntfy.sh/no-scheme")
        self.assertIn(self.t("md_bad_url"), self._texts())
        self._press("nt:url")
        self._send("https://ntfy.sh/qbot-secret-topic-123/")
        self.assertEqual(self._cfg()["push"]["url"], "https://ntfy.sh/qbot-secret-topic-123")
        self.assertTrue(push.CHANNEL.ready, "applied live")
        self.assertIn("https://ntfy.sh/qbot-secret-topic-123", self.r._secrets)
        self.assertNotIn("qbot-secret-topic", self._texts())
        with mock.patch.object(push.CHANNEL, "send_now", return_value=(True, "")) as send:
            before = len(self.tg.out)
            self._press("nt:ts")
        send.assert_called_once()
        self.assertIn(self.t("nt_test_ok"), self._texts(before))
        self._press("nt:oc")
        self.assertFalse(self._cfg()["push"]["only_critical"])
        self._press("nt:kd")
        self.assertEqual(self._cfg()["push"]["kind"], "gotify")
        self.assertFalse(push.CHANNEL.ready, "Gotify needs a token")
        self._press("nt:tok")
        self._send("bad token")
        self.assertIn(self.t("md_bad_token"), self._texts())
        self._press("nt:tok")
        self._send("AbCdEf123")
        self.assertTrue(push.CHANNEL.ready)
        self._press("nt:cl")
        self.assertEqual((self._cfg()["push"]["url"], self._cfg()["push"]["token"]), ("", ""))
        self.assertFalse(push.CHANNEL.ready)

    def test_alerts_are_mirrored(self) -> None:
        from core import push
        push.CHANNEL.configure({"kind": "ntfy", "url": "https://ntfy.sh/t", "only_critical": True})
        sent: list[tuple[str, bool]] = []
        with mock.patch.object(push.threading, "Thread", _SyncThread), \
             mock.patch.object(push.CHANNEL, "send_now", lambda text, critical=True, timeout=10: sent.append((text, critical)) or (True, "")):
            self.auto.traffic.set_cap(1)
            self.auto.traffic._data["months"][date.today().strftime("%Y-%m")] = [2 * GIB, 0, 0, 0]
            self.auto._check_traffic_cap_once()
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0][1])

    def test_missing_packages_can_be_installed(self) -> None:
        import handlers.features.startup as S
        self.r.notify_missing_packages([self.RC.ADMIN], ["python3-xml"])
        self.assertIn("qs:pk", self._data())
        with mock.patch.object(S.deps, "missing_packages", return_value=[]):
            self._press("qs:pk")
        self.assertEqual(self.tg.answers[-1], (self.t("deps_all_present"), True))
        install = mock.Mock(return_value={"ok": True, "error": ""})
        with mock.patch.object(S.deps, "missing_packages", side_effect=[["python3-xml"], []]), \
             mock.patch.object(S, "install_opkg_packages", install):
            before = len(self.tg.out)
            self._press("qs:pk")
        install.assert_called_once_with(["python3-xml"])
        self.assertIn(self.t("deps_installed", packages="python3-xml"), self._texts(before))
        self.assertIn("qs:pk", (self.d / "audit.log").read_text())
        with mock.patch.object(S.deps, "missing_packages", side_effect=[["python3-xml"], ["python3-xml"]]), \
             mock.patch.object(S, "install_opkg_packages", return_value={"ok": False, "error": "no space"}):
            before = len(self.tg.out)
            self._press("qs:pk")
        self.assertIn(self.t("deps_install_failed", error="no space"), self._texts(before))

    # ---- add dialog: file selection, magnet metadata ----

    def test_torrent_file_with_a_partial_selection(self) -> None:
        doc = {"message": {"message_id": 2, "from": {"id": self.RC.ADMIN, "language_code": "tr"}, "chat": {"id": 100, "type": "private"},
                           "document": {"file_id": "F", "file_name": "arch.torrent", "file_size": 200}}}
        before = len(self.tg.out)
        self.r.handle_update(doc)
        pid = self._pid(before)
        item = self.r._pending_adds[pid]
        self.assertEqual(item["selected"], {0, 1})
        self._press(f"pa:{pid}:fm:0")
        self._press(f"pa:{pid}:fj:0")
        self.assertEqual(item["selected"], {0}, "the sample is dropped")
        self._press(f"pa:{pid}:fj:0")
        self.assertEqual(self.tg.answers[-1][0], self.t("preadd_nojunk_none"))
        self._press(f"pa:{pid}:fv:0")
        self.assertEqual(item["selected"], {1}, "only videos")
        self._press(f"pa:{pid}:fa:1:0")
        self.assertEqual(item["selected"], {0, 1})
        self._press(f"pa:{pid}:ft:0:1")
        self.assertEqual(item["selected"], {0})
        self._press(f"pa:{pid}:dr:0")
        self._press(f"pa:{pid}:dt:0:0")
        self.assertEqual(item["selected"], {0, 1}, "the folder is switched on")
        self._press(f"pa:{pid}:dt:0:0")
        self._press(f"pa:{pid}:da:0:0")
        self._press(f"pa:{pid}:ok")
        self.assertEqual(self.tg.answers[-1], (self.t("preadd_select_one"), True))
        self._press(f"pa:{pid}:da:1:0")
        self._press(f"pa:{pid}:ft:0:1")
        self._press(f"pa:{pid}:bk")
        full = "f" * 40
        self.qbt.add_torrent_file = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        self.qbt.set_file_priority = mock.Mock()  # type: ignore[attr-defined]
        self.r._wait_for_torrent_files = lambda h, timeout_sec=0: (full, [{"index": 0, "name": "Arch ISO/arch.iso"},
                                                                          {"index": 1, "name": "Arch ISO/sample/s.mkv"}])
        before = len(self.tg.out)
        self._press(f"pa:{pid}:ok")
        self.assertTrue(self.qbt.add_torrent_file.call_args.kwargs["paused"], "started only after the selection")
        self.assertEqual(self.qbt.set_file_priority.call_args_list, [mock.call(full, [1], 0), mock.call(full, [0], 1)])
        self.assertIn("resume_torrents", self.qbt.calls)
        self.assertIn(self.t("preadd_added_selective", selected=1, total=2), self._texts(before))

    def test_magnet_metadata_is_fetched_for_the_file_list(self) -> None:
        h = "a" * 40
        files = [{"index": 0, "name": "Show/e01.mkv", "size": 5}, {"index": 1, "name": "Show/Extras/info.nfo", "size": 1}]
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        self.r._wait_for_torrent_files = lambda info_hash, timeout_sec=0, **_: (h, files)
        before = len(self.tg.out)
        self._send(f"{self.MAG}{h}&dn=Show")
        pid = self._pid(before)
        self._press(f"pa:{pid}:mg")
        item = self.r._pending_adds[pid]
        self.assertEqual((item["already_added_hash"], item["folders"], item["fetching"]), (h, ["Extras"], False))
        self.assertIn("pause_torrents", self.qbt.calls)
        self._press(f"pa:{pid}:fj:0")
        self.qbt.get_torrent_files = lambda _h: files  # type: ignore[method-assign]
        self.qbt.set_file_priority = mock.Mock()  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._press(f"pa:{pid}:ok")
        self.assertEqual(self.qbt.set_file_priority.call_args_list, [mock.call(h, [1], 0), mock.call(h, [0], 1)])
        self.assertIn(self.t("preadd_added_selective", selected=1, total=2), self._texts(before))

    def test_magnet_metadata_timeout_and_failure(self) -> None:
        self.r._wait_for_torrent_files = lambda info_hash, timeout_sec=0, **_: ("", [])
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'b' * 40}")
        pid = self._pid(before)
        self._press(f"pa:{pid}:mg")
        self.assertIn(self.t("preadd_meta_timeout"), self._texts(before))
        self.assertNotIn(pid, self.r._pending_adds)
        self.qbt.add_magnet = mock.Mock(return_value=False)  # type: ignore[attr-defined]
        before = len(self.tg.out)
        self._send(f"{self.MAG}{'c' * 40}")
        pid = self._pid(before)
        self._press(f"pa:{pid}:mg")
        self.assertIn(self.t("add_failed"), self._texts(before))
        self.assertNotIn(pid, self.r._pending_adds)

    def test_metadata_only_for_the_file_list_leaves_nothing_behind(self) -> None:
        """The Mini App keeps its dialog open when the list does not come; the torrent goes again."""
        h = "d" * 40
        self.qbt.add_magnet = mock.Mock(return_value=True)  # type: ignore[attr-defined]
        self.qbt.delete_torrents = mock.Mock()  # type: ignore[method-assign]
        self.r._find_by_short_hash = lambda _s: {"hash": h}
        before = len(self.tg.out)
        self._send(f"{self.MAG}{h}&dn=Show")
        pid = self._pid(before)
        self.r._wait_for_torrent_files = lambda info_hash, timeout_sec=0, **_: ("", [])
        self.assertEqual(self.r._fetch_metadata(pid, keep=False), "timeout")
        self.qbt.delete_torrents.assert_called_once_with(h, delete_files=True)
        self.assertIn(pid, self.r._pending_adds)
        self.assertTrue(self.qbt.add_magnet.call_args.kwargs["metadata_only"])

        def leave(*_a: Any, **_k: Any) -> tuple[str, list[dict[str, Any]]]:   # the person leaves the page meanwhile
            self.r._pending_adds.pop(pid)
            return h, [{"index": 0, "name": "a.mkv", "size": 5}]
        self.r._wait_for_torrent_files = leave
        self.assertEqual(self.r._fetch_metadata(pid, keep=False), "")
        self.assertEqual(self.qbt.delete_torrents.call_count, 2)
        self.assertEqual(self.r._fetch_metadata("gone"), "")

    def test_waiting_for_the_files_of_a_torrent(self) -> None:
        h, files = self.r._wait_for_torrent_files(self.RC.H1, timeout_sec=1)
        self.assertEqual(h, self.RC.H1)
        self.assertTrue(files)
        h, _files = self.r._wait_for_torrent_files(self.RC.H2[:12], timeout_sec=1)
        self.assertEqual(h, self.RC.H2, "a short hash is looked up in the list")
        self.assertEqual(self.r._wait_for_torrent_files("0" * 40, timeout_sec=0), ("", []))

    # ---- watchdog (core/notifier_parts/watchdog.py) ----

    def test_watchdog_down_and_back(self) -> None:
        from core import push
        n = self.r._notifier
        n._wd_threshold = 2
        n._wd_restart_cmd = "/opt/etc/init.d/S89qbittorrent restart"
        mirror = mock.Mock()
        with mock.patch.object(push.CHANNEL, "mirror", mirror):
            before = len(self.tg.out)
            n._handle_poll_error(ConnectionError("refused"))
            self.assertEqual(self._texts(before), "", "one failure is not enough")
            n._handle_poll_error(ConnectionError("refused"))
            self.assertIn("refused", self._texts(before))
            self.assertIn("wd:rs", self._data(before))
            count = len(self.tg.out)
            n._handle_poll_error(ConnectionError("refused"))
            self.assertEqual(len(self.tg.out), count, "not again within the cool-down")
            n._handle_poll_success()
            self.assertIn(self.t("watchdog_recovered"), self._texts(count))
            n._handle_poll_success()
        self.assertEqual([c.args[1] for c in mirror.call_args_list], [True, True], "both copied to the second channel")
        n._wd_enabled = False
        before = len(self.tg.out)
        for _ in range(3):
            n._handle_poll_error(ConnectionError("x"))
        self.assertEqual(len(self.tg.out), before, "switched off: silent")

    # ---- dashboard ----

    def test_dashboard_counts_only_own_torrents_and_compares_versions(self) -> None:
        from core import adders
        adders.record(self.r._state, [self.RC.H2], 8)
        self.r._save_cfg({("telegram", "users_see_own_only"): True})
        with mock.patch.object(type(self.r), "_viewer_uid", lambda _self: 8):
            _lines, own = self.r._dash_qbt_section(False)
        with mock.patch.object(type(self.r), "_viewer_uid", lambda _self: self.RC.ADMIN):
            _lines, every = self.r._dash_qbt_section(True)
        self.assertEqual([t["hash"] for t in own], [self.RC.H2])
        self.assertEqual(len(every), 3)
        from core.release_check import version_key
        self.assertGreater(version_key("v2.31.0"), version_key("2.31.0-beta.2"))
        self.assertGreater(version_key("2.31.0-rc.1"), version_key("2.31.0-beta.9"))
        self.assertGreater(version_key("2.31.10"), version_key("2.31.9"))


for _name in [n for n in dir(_RC.FullServicesCrawlTests) if n.startswith("test_")]:
    if _name not in PeopleAndAlertScenarioTests.__dict__:
        setattr(PeopleAndAlertScenarioTests, _name, None)


if __name__ == "__main__":
    unittest.main()
