"""Tests for the network clients, search engines, health watcher and scheduled automations.

Everything external (HTTP, Telegram, qBittorrent, smartctl, opkg) is simulated, so the tests run offline.
"""

from __future__ import annotations

import io
import json
import threading
import time
import unittest
import urllib.error
import urllib.parse
from datetime import datetime
from typing import Any
from unittest import mock

from tests.helpers import FakeTG, bare_router, tmpdir, translator

HASH_A = "a" * 40
HASH_B = "b" * 40


class _Resp:
    def __init__(self, body: bytes) -> None:
        self._buf = io.BytesIO(body)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None


def _http_error(url: str, code: int, body: bytes = b"") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, f"HTTP {code}", None, io.BytesIO(body))  # type: ignore[arg-type]


class FakeOpener:
    """Answers requests from a {path: [responses]} table; a response is bytes or an exception."""

    def __init__(self, routes: dict[str, list[Any]] | None = None, default: bytes = b"Ok.") -> None:
        self.routes = routes or {}
        self.default = default
        self.requests: list[tuple[str, str, dict[str, list[str]], bytes]] = []

    def open(self, req: Any, timeout: float | None = None) -> _Resp:
        parsed = urllib.parse.urlsplit(req.full_url)
        body = req.data or b""
        self.requests.append((req.get_method(), parsed.path, urllib.parse.parse_qs(parsed.query), body))
        queue = self.routes.get(parsed.path)
        answer = queue.pop(0) if queue else self.default
        if isinstance(answer, BaseException):
            raise answer
        return _Resp(answer)

    def paths(self) -> list[str]:
        return [p for _m, p, _q, _b in self.requests]


# ---------------------------------------------------------------------------------------------
# qBittorrent WebUI client
# ---------------------------------------------------------------------------------------------


class QbtClientTests(unittest.TestCase):
    def client(self, routes: dict[str, list[Any]] | None = None, version: str = "2.11.2"):
        from api.qbittorrent import QBittorrentClient

        c = QBittorrentClient("http://qbt.local:8080/", "admin", "secret", timeout=3)
        routes = dict(routes or {})
        routes.setdefault("/api/v2/app/webapiVersion", [version.encode()] * 5)
        c._opener = FakeOpener(routes)  # type: ignore[assignment]
        return c, c._opener

    def test_login_ok_detects_webapi_version(self) -> None:
        c, op = self.client({"/api/v2/auth/login": [b"Ok."]})
        c.login()
        self.assertTrue(c.is_v5)
        method, path, _q, body = op.requests[0]
        self.assertEqual((method, path), ("POST", "/api/v2/auth/login"))
        self.assertEqual(urllib.parse.parse_qs(body.decode()), {"username": ["admin"], "password": ["secret"]})
        self.assertEqual(c.get_connection_info()["url"], "http://qbt.local:8080")

    def test_login_rejected_raises_auth_error(self) -> None:
        from api.qbittorrent import QBittorrentAuthError

        c, _op = self.client({"/api/v2/auth/login": [b"Fails."]})
        with self.assertRaises(QBittorrentAuthError):
            c.login()

    def test_expired_session_logs_in_once_and_retries(self) -> None:
        c, op = self.client({
            "/api/v2/torrents/info": [_http_error("u", 403), json.dumps([{"hash": HASH_A}]).encode()],
            "/api/v2/auth/login": [b"Ok."],
        }, version="2.8.3")
        self.assertEqual(c.get_torrents(), [{"hash": HASH_A}])
        self.assertEqual(op.paths().count("/api/v2/auth/login"), 1)
        self.assertFalse(c.is_v5)

    def test_second_403_is_an_auth_error(self) -> None:
        from api.qbittorrent import QBittorrentAuthError

        c, _op = self.client({
            "/api/v2/app/version": [_http_error("u", 403), _http_error("u", 403)],
            "/api/v2/auth/login": [b"Ok."],
        })
        with self.assertRaises(QBittorrentAuthError):
            c.get_app_version()

    def test_stale_403_after_another_threads_login_does_not_log_in_again(self) -> None:
        c, op = self.client({"/api/v2/auth/login": [b"Ok."]})
        gen = c._session_gen
        c.login()                     # "another thread" logged in after our request started
        c._relogin_if_stale(gen)      # our 403 arrives late: no second login
        self.assertEqual(op.paths().count("/api/v2/auth/login"), 1)

    def test_errors_are_mapped(self) -> None:
        from api.qbittorrent import QBittorrentConnectionError, QBittorrentError

        c, _op = self.client({
            "/api/v2/torrents/files": [_http_error("u", 409)],
            "/api/v2/transfer/info": [urllib.error.URLError("refused")],
            "/api/v2/app/preferences": [b"{not json"],
        })
        with self.assertRaises(QBittorrentError) as ctx:
            c.get_torrent_files(HASH_A)
        self.assertIn("409", str(ctx.exception))
        with self.assertRaises(QBittorrentConnectionError):
            c.get_transfer_info()
        with self.assertRaises(QBittorrentError):
            c.get_preferences()

    def test_requests_do_not_hold_the_client_lock(self) -> None:
        """A slow request must not block another thread's request (parallel chats)."""
        c, _op = self.client()
        started, release = threading.Event(), threading.Event()

        class SlowOpener(FakeOpener):
            def open(self, req: Any, timeout: float | None = None) -> _Resp:
                if req.full_url.endswith("/api/v2/sync/maindata?rid=0"):
                    started.set()
                    release.wait(5)
                return super().open(req, timeout)

        c._opener = SlowOpener({"/api/v2/sync/maindata": [b"{}"], "/api/v2/app/version": [b"v5.0.2"]})  # type: ignore[assignment]
        th = threading.Thread(target=c.sync_maindata, daemon=True)
        th.start()
        self.assertTrue(started.wait(2))
        t0 = time.monotonic()
        self.assertEqual(c.get_app_version(), "v5.0.2")
        self.assertLess(time.monotonic() - t0, 1.0)
        release.set()
        th.join(2)

    def test_v5_and_v4_endpoints(self) -> None:
        c5, op5 = self.client({"/api/v2/torrents/info": [b"[]"]}, version="2.11.2")
        c5.pause_torrents([HASH_A, HASH_B])
        c5.resume_torrents(HASH_A)
        c5.get_torrents(filter_state="paused")
        self.assertEqual(op5.requests[-1][2]["filter"], ["stopped"])
        c4, op4 = self.client({"/api/v2/torrents/info": [b"[]"]}, version="2.8.19")
        c4.pause_torrents(HASH_A)
        c4.resume_torrents(HASH_A)
        c4.get_torrents(filter_state="stopped", category="tv", hashes=[HASH_A, HASH_B])
        self.assertEqual(op4.requests[-1][2]["filter"], ["paused"])
        self.assertEqual(op4.requests[-1][2]["hashes"], [f"{HASH_A}|{HASH_B}"])
        self.assertIn("/api/v2/torrents/stop", op5.paths())
        self.assertIn("/api/v2/torrents/start", op5.paths())
        self.assertIn("/api/v2/torrents/pause", op4.paths())
        self.assertIn("/api/v2/torrents/resume", op4.paths())

    def test_every_endpoint_is_called_with_its_path(self) -> None:
        c, op = self.client({
            "/api/v2/app/preferences": [b'{"save_path": "/d"}'],
            "/api/v2/log/main": [b'[{"id": 1}]'],
            "/api/v2/transfer/info": [b'{"dl_info_speed": 1}'],
            "/api/v2/transfer/speedLimitsMode": [b"1"],
            "/api/v2/sync/torrentPeers": [b'{"peers": {}}'],
            "/api/v2/sync/maindata": [b'{"rid": 3}'],
            "/api/v2/torrents/info": [json.dumps([{"hash": HASH_A}]).encode()],
            "/api/v2/torrents/trackers": [b"[]"],
            "/api/v2/torrents/categories": [b'{"tv": {}}'],
            "/api/v2/torrents/tags": [b'["x", "y"]'],
            "/api/v2/torrents/export": [b"d4:infod4:name1:xee"],
            "/api/v2/rss/items": [b"{}"],
            "/api/v2/rss/rules": [b'{"r": {}}'],
            "/api/v2/search/plugins": [b'[{"enabled": true}]'],
            "/api/v2/search/start": [b'{"id": 12}'],
            "/api/v2/search/status": [b'[{"status": "Stopped"}]'],
            "/api/v2/search/results": [b'{"results": []}'],
        })
        self.assertEqual(c.get_preferences(), {"save_path": "/d"})
        self.assertEqual(c.get_main_log(warning=False, last_known_id=5), [{"id": 1}])
        self.assertEqual(c.get_transfer_info(), {"dl_info_speed": 1})
        self.assertTrue(c.get_speed_limits_mode())
        c.toggle_speed_limits_mode()
        c.set_global_download_limit(1024)
        c.set_global_upload_limit(-5)
        self.assertEqual(c.get_torrent_peers(HASH_A), {"peers": {}})
        c.ban_peers(["1.2.3.4:5", " "])
        c.ban_peers([])
        self.assertEqual(c.sync_maindata(-4), {"rid": 3})
        self.assertEqual(c.get_torrent(HASH_A), {"hash": HASH_A})
        self.assertIsNone(c.get_torrent("  "))
        self.assertEqual(c.get_torrent_trackers(HASH_A), [])
        self.assertEqual(c.get_categories(), {"tv": {}})
        c.create_category("tv", "/d/tv")
        c.edit_category("tv", "/d/tv2")
        c.remove_categories(["tv", " ", "movies"])
        c.remove_categories([])
        self.assertEqual(c.get_tags(), ["x", "y"])
        self.assertTrue(c.add_magnet(f"magnet:?xt=urn:btih:{HASH_A}", save_path="/d", category="tv", paused=True,
                                     sequential=True, first_last_piece_prio=True))
        self.assertTrue(c.add_torrent_file('a"b.torrent', b"d4:infodee", paused=True))
        c.delete_torrents(HASH_A, delete_files=True)
        c.recheck_torrents(HASH_A)
        self.assertTrue(c.export_torrent(HASH_A).startswith(b"d"))
        c.reannounce_torrents(HASH_A)
        c.force_start_torrents(HASH_A, value=False)
        c.rename_torrent(HASH_A, " new ")
        c.set_location(HASH_A, "/d/x")
        c.set_category(HASH_A, "tv")
        c.add_tags(HASH_A, ["a", "b"])
        c.remove_tags(HASH_A, "a")
        c.top_priority(HASH_A)
        c.bottom_priority(HASH_A)
        c.increase_priority(HASH_A)
        c.decrease_priority(HASH_A)
        c.add_trackers(HASH_A, ["udp://t:1", " "])
        c.add_trackers(HASH_A, [])
        c.set_file_priority(HASH_A, [0, 2], 7)
        c.set_torrent_download_limit(HASH_A, 100)
        c.set_torrent_upload_limit(HASH_A, -1)
        self.assertEqual(c.get_rss_items(with_data=True), {})
        c.add_rss_feed("https://f", "Feeds")
        c.remove_rss_item("Feeds")
        self.assertEqual(c.get_rss_rules(), {"r": {}})
        c.set_rss_rule("r", {"enabled": True})
        c.remove_rss_rule(" r ")
        self.assertEqual(c.get_search_plugins(), [{"enabled": True}])
        self.assertEqual(c.start_search(" ubuntu "), 12)
        self.assertEqual(c.get_search_status(12), [{"status": "Stopped"}])
        self.assertEqual(c.get_search_results(12), {"results": []})
        c.stop_search(12)
        c.delete_search(12)

        paths = set(op.paths())
        for expected in (
            "/api/v2/transfer/toggleSpeedLimitsMode", "/api/v2/transfer/setDownloadLimit", "/api/v2/transfer/banPeers",
            "/api/v2/torrents/createCategory", "/api/v2/torrents/editCategory", "/api/v2/torrents/removeCategories",
            "/api/v2/torrents/add", "/api/v2/torrents/delete", "/api/v2/torrents/recheck", "/api/v2/torrents/reannounce",
            "/api/v2/torrents/setForceStart", "/api/v2/torrents/rename", "/api/v2/torrents/setLocation",
            "/api/v2/torrents/setCategory", "/api/v2/torrents/addTags", "/api/v2/torrents/removeTags",
            "/api/v2/torrents/topPrio", "/api/v2/torrents/bottomPrio", "/api/v2/torrents/increasePrio",
            "/api/v2/torrents/decreasePrio", "/api/v2/torrents/addTrackers", "/api/v2/torrents/filePrio",
            "/api/v2/torrents/setDownloadLimit", "/api/v2/torrents/setUploadLimit", "/api/v2/rss/addFeed",
            "/api/v2/rss/removeItem", "/api/v2/rss/setRule", "/api/v2/rss/removeRule", "/api/v2/search/stop",
            "/api/v2/search/delete",
        ):
            self.assertIn(expected, paths)
        bodies = {p: b for _m, p, _q, b in op.requests}
        self.assertEqual(op.paths().count("/api/v2/transfer/banPeers"), 1)
        self.assertEqual(op.paths().count("/api/v2/torrents/addTrackers"), 1)
        self.assertIn(b"limit=0", bodies["/api/v2/torrents/setUploadLimit"])
        self.assertIn(b"name=new", bodies["/api/v2/torrents/rename"])
        self.assertIn(b'filename="a_b.torrent"', bodies["/api/v2/torrents/add"])
        self.assertIn(b"stopped", bodies["/api/v2/torrents/add"])
        add_magnet_body = [b for _m, p, _q, b in op.requests if p == "/api/v2/torrents/add"][0]
        fields = urllib.parse.parse_qs(add_magnet_body.decode())
        self.assertEqual(fields["sequentialDownload"], ["true"])
        self.assertEqual(fields["stopped"], ["true"])

    def test_export_without_metadata_is_an_error(self) -> None:
        from api.qbittorrent import QBittorrentError

        c, _op = self.client({"/api/v2/torrents/export": [b""]})
        with self.assertRaises(QBittorrentError):
            c.export_torrent(HASH_A)

    def test_test_and_update_credentials_swaps_the_session(self) -> None:
        from api.qbittorrent import QBittorrentClient

        c, _op = self.client()
        probe_opener = FakeOpener({"/api/v2/auth/login": [b"Ok."], "/api/v2/app/webapiVersion": [b"2.11.0"],
                                   "/api/v2/app/version": [b"v5.1.0"]})
        orig = QBittorrentClient._build_opener
        with mock.patch.object(QBittorrentClient, "_build_opener", staticmethod(lambda *a: probe_opener)):
            ver = c.test_and_update_credentials(base_url="http://new:1/", password="pw2")
        self.assertEqual(ver, "v5.1.0")
        info = c.get_connection_info()
        self.assertEqual((info["url"], info["has_password"]), ("http://new:1", True))
        self.assertIs(c._opener, probe_opener)
        self.assertIsNotNone(orig)


# ---------------------------------------------------------------------------------------------
# Telegram client
# ---------------------------------------------------------------------------------------------


class TelegramClientTests(unittest.TestCase):
    TOKEN = "123:SECRET_TOKEN"

    def client(self, answers: list[Any]):
        from telegram.client import TelegramClient

        c = TelegramClient(self.TOKEN, request_timeout=2)
        op = FakeOpener({}, default=b"")
        queue = list(answers)

        def _open(req: Any, timeout: float | None = None) -> _Resp:
            op.requests.append((req.get_method(), req.full_url, {}, req.data or b""))
            ans = queue.pop(0)
            if isinstance(ans, BaseException):
                raise ans
            return _Resp(ans if isinstance(ans, bytes) else json.dumps(ans).encode())

        op.open = _open  # type: ignore[method-assign]
        c._opener = op  # type: ignore[assignment]
        return c, op

    def test_send_message_runs_sent_hooks_and_truncates(self) -> None:
        c, op = self.client([{"ok": True, "result": {"message_id": 7, "chat": {"id": 42}}}])
        seen: list[tuple[int, int]] = []
        c.add_sent_hook(lambda chat, mid: seen.append((chat, mid)))
        c.add_sent_hook(lambda chat, mid: 1 / 0)   # a broken hook never fails the send
        c.send_message(42, "<b>x</b>" * 2000, disable_notification=True)
        self.assertEqual(seen, [(42, 7)])
        payload = json.loads(op.requests[0][3])
        self.assertTrue(payload["disable_notification"])
        self.assertLessEqual(len(payload["text"]), 4096)

    def test_rate_limit_waits_and_retries(self) -> None:
        from telegram import client as T

        c, op = self.client([{"ok": False, "error_code": 429, "description": "Too Many Requests",
                              "parameters": {"retry_after": 3}},
                             {"ok": True, "result": True}])
        with mock.patch.object(T.time, "sleep") as slept, self.assertLogs("qbot.telegram", "WARNING"):
            self.assertTrue(c.answer_callback_query("cb", "hi"))
        slept.assert_called_once_with(3)
        self.assertEqual(len(op.requests), 2)

    def test_http_error_body_and_token_redaction(self) -> None:
        from telegram.client import TelegramAPIError

        body = json.dumps({"ok": False, "description": f"bad token {self.TOKEN}", "error_code": 400}).encode()
        c, _op = self.client([_http_error("u", 400, body)])
        with self.assertRaises(TelegramAPIError) as ctx:
            c.get_me()
        self.assertNotIn("SECRET_TOKEN", ctx.exception.description)
        self.assertIn("[REDACTED]", ctx.exception.description)

    def test_network_errors_retry_once_for_idempotent_calls(self) -> None:
        from telegram import client as T
        from telegram.client import TelegramNetworkError

        c, op = self.client([urllib.error.URLError("down"), {"ok": True, "result": True}])
        with mock.patch.object(T.time, "sleep"):
            self.assertTrue(c.delete_message(1, 2))
        self.assertEqual(len(op.requests), 2)
        c2, op2 = self.client([urllib.error.URLError("down"), {"ok": True, "result": []}])
        with mock.patch.object(T.time, "sleep"), self.assertRaises(TelegramNetworkError):
            c2.get_updates(offset=5, timeout=1)     # polling is never retried here
        self.assertEqual(len(op2.requests), 1)
        c3, op3 = self.client([urllib.error.URLError("down"), {"ok": True, "result": {}}])
        with mock.patch.object(T.time, "sleep"), self.assertRaises(TelegramNetworkError):
            c3.send_message(1, "x")                 # sending twice could duplicate the message
        self.assertEqual(len(op3.requests), 1)

    def test_not_modified_is_not_an_error(self) -> None:
        msg = {"ok": False, "error_code": 400, "description": "Bad Request: message is not modified"}
        c, _ = self.client([msg, msg])
        self.assertIsNone(c.edit_message_text(1, 2, "same"))
        self.assertIsNone(c.edit_message_reply_markup(1, 2))

    def test_invalid_json_and_failed_delete(self) -> None:
        from telegram.client import TelegramError

        c, _ = self.client([b"<html>", {"ok": False, "error_code": 400, "description": "message can't be deleted"}])
        with self.assertRaises(TelegramError):
            c.get_me()
        self.assertFalse(c.delete_message(1, 2))

    def test_documents_commands_files(self) -> None:
        c, op = self.client([
            {"ok": True, "result": {"message_id": 3, "chat": {"id": 1}}},
            {"ok": True, "result": True},
            {"ok": True, "result": {"file_path": "documents/a.torrent"}},
            b"d4:infodee",
            b"x" * 40,
        ])
        c.send_document(1, "backup.json", b"{}", caption="<b>c</b>" * 400)
        self.assertTrue(c.set_my_commands([{"command": "menu", "description": "Menu"}],
                                           scope={"type": "chat", "chat_id": 1}, language_code="en"))
        self.assertEqual(c.get_file("F")["file_path"], "documents/a.torrent")
        self.assertEqual(c.download_file("/documents/a.torrent"), b"d4:infodee")
        from telegram.client import TelegramError

        with self.assertRaises(TelegramError):
            c.download_file("documents/big", max_size_bytes=10)
        self.assertIn(b'name="document"; filename="backup.json"', op.requests[0][3])
        self.assertTrue(op.requests[3][1].endswith("/file/bot123:SECRET_TOKEN/documents/a.torrent"))

    def test_download_errors(self) -> None:
        from telegram.client import TelegramAPIError, TelegramNetworkError

        c, _ = self.client([_http_error("u", 404), OSError("reset")])
        with self.assertRaises(TelegramAPIError):
            c.download_file("x")
        with self.assertRaises(TelegramNetworkError):
            c.download_file("x")


# ---------------------------------------------------------------------------------------------
# Torrent search engines
# ---------------------------------------------------------------------------------------------


NYAA_RSS = f"""<?xml version="1.0"?>
<rss xmlns:nyaa="https://nyaa.si/xmlns/nyaa" version="2.0"><channel>
<item><title>Show - 01 [1080p]</title><nyaa:infoHash>{HASH_A.upper()}</nyaa:infoHash>
<nyaa:seeders>50</nyaa:seeders><nyaa:leechers>4</nyaa:leechers><nyaa:size>1.5 GiB</nyaa:size></item>
<item><title></title><nyaa:infoHash>{HASH_B}</nyaa:infoHash></item>
</channel></rss>""".encode()


class SearchEngineTests(unittest.TestCase):
    def fake_get(self, url: str, timeout: int = 8) -> bytes:
        if "apibay" in url:
            return json.dumps([
                {"info_hash": HASH_A.upper(), "name": "Ubuntu 24.04", "size": "100", "seeders": "10", "leechers": "2"},
                {"info_hash": "0" * 40, "name": "No results returned"},
                "junk",
            ]).encode()
        if "torrents-csv" in url:
            return json.dumps({"torrents": [{"infohash": HASH_A, "name": "Ubuntu 24.04", "size_bytes": 100,
                                             "seeders": 30, "leechers": 1}, {"name": "no hash"}]}).encode()
        if "yts.mx" in url:
            raise urllib.error.URLError("blocked")
        if "yts.lt" in url:
            return json.dumps({"data": {"movies": [{"title_long": "Film (2020)", "torrents": [
                {"hash": HASH_B, "quality": "1080p", "type": "web", "video_codec": "x265", "size_bytes": 5, "seeds": 99,
                 "peers": 3}, {"hash": ""}]}]}}).encode()
        if "nyaa" in url:
            return NYAA_RSS
        raise AssertionError(url)

    def fake_post(self, url: str, payload: dict[str, Any], timeout: int = 8) -> Any:
        self.assertEqual(payload["query"], "ubuntu")
        return {"hits": [
            {"title": "Ubuntu ISO", "hash": "c" * 40, "bytes": 7, "seeders": 5, "peers": 1, "cachedOrigin": "1337xxxxxxxxx"},
            {"title": "Magnetless", "hash": "d" * 40},
            {"title": "", "magnetUrl": "magnet:?xt=urn:btih:" + "e" * 40},
            "junk",
        ]}

    def test_all_engines_merge_and_deduplicate(self) -> None:
        import core.search_engines as S

        qbt = mock.Mock()
        qbt.get_search_plugins.return_value = [{"enabled": True}]
        qbt.start_search.return_value = 4
        qbt.get_search_status.return_value = [{"status": "Stopped"}]
        qbt.get_search_results.return_value = {"results": [
            {"fileName": "Ubuntu (plugin)", "fileUrl": f"magnet:?xt=urn:btih:{HASH_A}", "fileSize": 9, "nbSeeders": 3},
            {"fileName": "Direct link", "fileUrl": "https://example.org/x.torrent", "nbSeeders": 1},
            {"fileName": "", "fileUrl": ""},
        ]}
        with mock.patch.object(S, "_http_get_bytes", self.fake_get), \
                mock.patch.object(S, "_http_post_json", self.fake_post), \
                mock.patch.object(S.time, "sleep"):
            res = S.search_torrents("  ubuntu ", engines=["qbt", "apibay", "torrentscsv", "yts", "nyaa", "knaben", "bogus"],
                                    qbt=qbt, max_results=10)
        titles = [r["title"] for r in res["results"]]
        self.assertEqual(res["results"][0]["source"], "YTS")
        self.assertIn("Film (2020) [1080p web x265]", titles)
        self.assertEqual(sum(1 for r in res["results"] if r["info_hash"] == HASH_A), 1)
        best_a = next(r for r in res["results"] if r["info_hash"] == HASH_A)
        self.assertEqual(best_a["seeders"], 50)                      # Nyaa had the most seeders
        self.assertIn("Direct link", titles)                        # kept even without a hash
        self.assertIn("Magnetless", titles)                         # magnet built from the hash
        knaben = next(r for r in res["results"] if r["title"] == "Ubuntu ISO")
        self.assertEqual(knaben["source"], "Knaben/1337xxxxxx")
        self.assertTrue(all(st["ok"] for st in res["stats"].values()))
        qbt.delete_search.assert_called_once_with(4)
        self.assertEqual(S._parse_human_size("1.5 GiB"), 1610612736)
        self.assertEqual(S._parse_human_size("700,5 MB"), 700500000)
        self.assertEqual(S._parse_human_size("?"), 0)

    def test_failing_engine_is_reported_and_empty_query(self) -> None:
        import core.search_engines as S

        def broken(url: str, timeout: int = 8) -> bytes:
            raise urllib.error.URLError("offline")

        with mock.patch.object(S, "_http_get_bytes", broken):
            res = S.search_torrents("x", engines=["apibay", "yts"])
        self.assertEqual(res["results"], [])
        self.assertFalse(res["stats"]["apibay"]["ok"])
        self.assertIn("offline", res["stats"]["yts"]["error"])
        self.assertEqual(S.search_torrents("   ")["results"], [])
        self.assertEqual(S._search_qbt(None, "x"), [])
        q = mock.Mock()
        q.get_search_plugins.return_value = [{"enabled": False}]
        self.assertEqual(S._search_qbt(q, "x"), [])
        self.assertEqual(S._build_magnet(""), "")
        self.assertEqual(S._extract_hash(HASH_A.upper()), HASH_A)
        self.assertEqual(S._extract_hash("nothing"), "")


# ---------------------------------------------------------------------------------------------
# Health watcher
# ---------------------------------------------------------------------------------------------


class HealthWatcherTests(unittest.TestCase):
    def test_alerts_respect_thresholds_and_cooldown(self) -> None:
        import monitor.health_watcher as H

        tg = FakeTG()
        hw = H.HealthWatcher(tg, translator("en"), [1], threading.Event(),
                             {"enabled": True, "disk_warn_percent": 80, "temp_warn_celsius": 45, "alert_cooldown_min": 5})
        snap = {
            "disks": [{"exists": True, "path": "/opt", "label": "USB", "used_pct": 91.5, "free": 10, "total": 100},
                      {"exists": False, "path": "/gone"},
                      {"exists": True, "path": "/tmp", "used_pct": 10.0}],
            "smart": [{"smart_supported": True, "device": "/dev/sda", "model": "WD", "temp_c": 52, "passed": False,
                       "reallocated": 3, "pending": 0},
                      {"smart_supported": False, "device": "/dev/sdb"}],
        }
        with mock.patch.object(H, "collect_system_snapshot", return_value=snap):
            hw._check_once()
            hw._check_once()   # cooldown: nothing new
        texts = [m["text"] for m in tg.sent]
        self.assertEqual(len(texts), 3)
        self.assertTrue(any("/opt" in t for t in texts))
        self.assertTrue(any("52" in t for t in texts))
        self.assertTrue(any("Reallocated=3" in t and "SMART FAIL" in t for t in texts))
        cfg = hw.update_config(enabled=False, disk_warn_percent=10, temp_warn_celsius=99, alert_cooldown_min=1,
                               check_interval=5)
        self.assertEqual(cfg, {"enabled": False, "check_interval": 60, "disk_warn_percent": 50, "temp_warn_celsius": 85,
                               "alert_cooldown_min": 5})
        self.assertTrue(hw.set_enabled(True))

    def test_run_loop_survives_errors_and_stops(self) -> None:
        import monitor.health_watcher as H

        stop = threading.Event()
        hw = H.HealthWatcher(FakeTG(), translator("en"), [1], stop, {"enabled": True})
        calls: list[int] = []

        def boom(**kw: Any) -> dict[str, Any]:
            calls.append(1)
            stop.set()
            raise OSError("proc unreadable")

        with mock.patch.object(H, "collect_system_snapshot", boom), mock.patch.object(stop, "wait", lambda t=None: stop.is_set()), \
                self.assertLogs("qbot.health", "ERROR"):
            hw._run()
        self.assertEqual(calls, [1])


# ---------------------------------------------------------------------------------------------
# Scheduled automations
# ---------------------------------------------------------------------------------------------


def _fixed_datetime(moment: datetime) -> type:
    class _DT(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            return moment

    return _DT


import core.automation_parts.digest as AD  # noqa: E402
import core.automation_parts.health as AH  # noqa: E402
import core.automation_parts.tasks as AT  # noqa: E402


class AutomationTests(unittest.TestCase):
    def service(self, qbt: Any = None, **cfg: Any):
        from core.automation import AutomationService
        from core.state import StateStore

        d = tmpdir()
        (d / "state.json").write_text("{}")
        self.tg = FakeTG()
        self.stop = threading.Event()
        auto = AutomationService(qbt or mock.Mock(), self.tg, translator("en"), [1], self.stop,
                                 state=StateStore(d / "state.json"), app_version="2.28.0",
                                 github_repo="TheDarkRoot/qBot", **cfg)
        return auto

    MEM = {"qbt_rss_mb": 120.0, "ram_pct": 95.0, "ram_used_mb": 480.0, "ram_total_mb": 512.0, "swap_pct": 90.0,
           "swap_used_mb": 900.0, "swap_total_mb": 1000.0}

    def test_oom_alert_cooldown_and_auto_restart(self) -> None:
        qbt = mock.Mock()
        qbt.get_app_version.return_value = "v5.0.2"
        auto = self.service(qbt, oom_cfg={"enabled": True, "ram_warn_mb": 400, "swap_warn_mb": 500,
                                          "auto_restart_qbt": True},
                            watchdog_restart_cmd="/opt/etc/init.d/S80qbittorrent restart")
        ok = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(AH, "read_live_memory_stats", return_value=self.MEM), \
                mock.patch.object(AH, "safe_command_argv", lambda cmd: cmd.split()), \
                mock.patch.object(AH.subprocess, "run", return_value=ok) as run, mock.patch.object(AH.time, "sleep"):
            with self.assertLogs("qbot.automation", "WARNING"):
                auto._check_oom_once()
            auto._last_oom_check = float("-inf")
            auto._check_oom_once()             # still inside the cooldown
        run.assert_called_once()
        texts = [m["text"] for m in self.tg.sent]
        self.assertEqual(len(texts), 2)
        self.assertIn("qBittorrent RSS", texts[0])
        self.assertIn("v5.0.2", texts[1])
        reasons = AH.HealthAlertsMixin._oom_reasons(self.MEM, auto.get_oom_config())
        self.assertEqual(len(reasons), 5)

    def test_oom_alert_right_after_a_router_boot(self) -> None:
        """The monotonic clock starts near 0 at boot: the first check and alert must not wait for it."""
        auto = self.service(oom_cfg={"enabled": True, "cooldown_min": 30})
        with mock.patch.object(AH, "read_live_memory_stats", return_value=self.MEM), \
                mock.patch.object(AH.time, "monotonic", return_value=42.0):
            auto._check_oom_once()
        self.assertEqual(len(self.tg.sent), 1)

    def test_oom_restart_failure_is_reported(self) -> None:
        auto = self.service(oom_cfg={"enabled": True}, watchdog_restart_cmd="/opt/etc/init.d/S80qbittorrent restart")
        bad = mock.Mock(returncode=1, stdout="", stderr="no such service")
        with mock.patch.object(AH, "safe_command_argv", lambda cmd: cmd.split()), \
                mock.patch.object(AH.subprocess, "run", return_value=bad), self.assertLogs("qbot.automation", "WARNING"):
            auto._auto_restart_qbt("/opt/etc/init.d/S80qbittorrent restart")
        with mock.patch.object(AH, "safe_command_argv", lambda cmd: cmd.split()), \
                mock.patch.object(AH.subprocess, "run", side_effect=OSError("gone")), \
                self.assertLogs("qbot.automation", "WARNING"):
            auto._auto_restart_qbt("/opt/etc/init.d/S80qbittorrent restart")
        self.assertEqual(len(self.tg.sent), 2)
        self.assertIn("no such service", self.tg.sent[0]["text"])

    def test_digest_is_sent_once_per_day(self) -> None:
        qbt = mock.Mock()
        qbt.get_torrents.return_value = [{"state": "downloading", "downloaded": 10}, {"state": "stalledUP", "uploaded": 5},
                                         {"state": "stoppedDL"}, {"state": "missingFiles"}]
        qbt.get_transfer_info.return_value = {"dl_info_data": 1000, "up_info_data": 50}
        auto = self.service(qbt, digest_cfg={"enabled": True, "frequency": "daily", "time": "21:00"})
        snap = {"mem_total": 100, "mem_used": 50, "swap_total": 0, "disks": [{"exists": True, "free": 1, "total": 2,
                                                                            "used_pct": 50.0}],
                "smart": [{"temp_c": 41}]}
        with mock.patch.object(AD, "collect_system_snapshot", return_value=snap), \
                mock.patch.object(AD, "datetime", _fixed_datetime(datetime(2026, 12, 12, 20, 0))):
            auto._check_digest_once()        # too early
        self.assertEqual(self.tg.sent, [])
        with mock.patch.object(AD, "collect_system_snapshot", return_value=snap), \
                mock.patch.object(AD, "datetime", _fixed_datetime(datetime(2026, 12, 12, 21, 5))):
            auto._check_digest_once()
            auto._check_digest_once()
        self.assertEqual(len(self.tg.sent), 1)
        self.assertIn("41°C", self.tg.sent[0]["text"])
        weekly = self.service(qbt, digest_cfg={"enabled": True, "frequency": "weekly", "weekday": 0, "time": "00:00"})
        with mock.patch.object(AD, "datetime", _fixed_datetime(datetime(2026, 12, 12, 21, 5))):   # a Saturday
            weekly._check_digest_once()
        self.assertEqual(len(self.tg.sent), 0)

    def test_auto_opkg_notice(self) -> None:
        auto = self.service(auto_tasks_cfg={"opkg_enabled": True, "opkg_frequency": "daily", "opkg_time": "04:00"})
        pkgs = [{"name": f"pkg{i}", "old": "1", "new": "2"} for i in range(23)]
        with mock.patch.object(AT, "check_opkg_updates", return_value={"supported": True, "ok": True, "packages": pkgs}), \
                mock.patch.object(AT, "datetime", _fixed_datetime(datetime(2026, 12, 12, 5, 0))):
            auto._check_auto_opkg_once()
            auto._check_auto_opkg_once()
        self.assertEqual(len(self.tg.sent), 1)
        self.assertIn("+3", self.tg.sent[0]["text"])
        self.assertEqual(auto._state.get("opkg_cache")["count"], 23)

    def test_new_version_is_announced_once(self) -> None:
        auto = self.service(auto_tasks_cfg={"qbot_update_enabled": True, "qbot_update_time": "12:00"})
        with mock.patch.object(AT, "fetch_latest_version", return_value=("v2.29.0", "")), mock.patch.object(AT, "RELEASE"), \
                mock.patch.object(AT, "datetime", _fixed_datetime(datetime(2026, 12, 12, 13, 0))):
            auto._check_qbot_update_once()
            auto._state.set("auto_upd_last_run", "")
            auto._check_qbot_update_once()
        self.assertEqual(len(self.tg.sent), 1)
        self.assertIn("v2.29.0", self.tg.sent[0]["text"])

    def test_wan_ip_change(self) -> None:
        auto = self.service(auto_tasks_cfg={"wan_ip_enabled": True})
        ips = iter([("1.1.1.1", "ipify"), ("2.2.2.2", "ipify"), (None, "")])
        with mock.patch.object(AH, "get_public_ip", lambda timeout=6: next(ips)):
            for _ in range(3):
                auto._last_wan_check = float("-inf")
                auto._check_wan_ip_once()
        self.assertEqual(len(self.tg.sent), 1)
        self.assertIn("2.2.2.2", self.tg.sent[0]["text"])

    def test_monthly_smart_test_runs_and_reports(self) -> None:
        auto = self.service(auto_tasks_cfg={"smart_enabled": True, "smart_day_of_month": 12, "smart_time": "05:00"})
        snap = {"smart": [{"smart_supported": True, "device": "/dev/sda"}, {"smart_supported": True, "device": "/dev/sdb"}]}
        final = {"ok": True, "in_progress": False, "health": "PASSED", "model": "WD", "serial": "S1", "test_type": "Short",
                 "test_status": "Completed", "temp_c": 38, "power_on_hours": 1000, "test_lifetime_hours": 999,
                 "test_lba": "-"}
        starts = {"/dev/sda": {"ok": True, "started_ts": time.time(), "est_minutes": 2, "started_str": "now"},
                  "/dev/sdb": {"ok": False}}
        threads: list[Any] = []

        class _T:
            def __init__(self, target: Any, name: str, daemon: bool) -> None:
                threads.append(target)

            def start(self) -> None:
                return None

        with mock.patch.object(AT, "collect_system_snapshot", return_value=snap), \
                mock.patch.object(AT, "start_smart_short_test", lambda dev: starts[dev]), \
                mock.patch.object(AT, "get_smart_test_snapshot", lambda dev, use_sat=False: final), \
                mock.patch.object(AT, "datetime", _fixed_datetime(datetime(2026, 12, 12, 6, 0))), \
                mock.patch.object(AT.threading, "Thread", _T), \
                mock.patch.object(self.stop, "wait", lambda t=None: False):
            auto._check_auto_smart_once()
            auto._check_auto_smart_once()      # already running / done this month
            self.assertEqual(len(threads), 1)
            threads[0]()
        self.assertEqual(len(self.tg.sent), 1)
        self.assertIn("WD", self.tg.sent[0]["text"])
        self.assertFalse(auto._smart_task_running)

    def test_wan_outage_report_and_seed_counter(self) -> None:
        auto = self.service()
        auto.wan = mock.Mock()
        auto.wan.due.return_value = True
        auto.wan.check.return_value = {"start": time.time() - 120, "end": time.time()}
        auto.wan.stats.return_value = (2, 300.0)
        with self.assertLogs("qbot.automation", "WARNING"):
            auto._check_wan_monitor_once()
        self.assertEqual(len(self.tg.sent), 1)
        auto.record_seed_target_hit()
        auto.record_seed_target_hit()
        self.assertEqual(auto._state.get("digest_seed_hits"), 2)

    def test_run_loop_keeps_going_after_errors(self) -> None:
        auto = self.service()
        boom = mock.Mock(side_effect=RuntimeError("x"))
        auto._check_oom_once = boom  # type: ignore[method-assign]
        waits = iter([False, True])
        with mock.patch.object(self.stop, "wait", lambda t=None: self.stop.set() if next(waits) else None), \
                self.assertLogs("qbot.automation", "ERROR"):
            auto._run()
        self.assertGreaterEqual(boom.call_count, 1)


# ---------------------------------------------------------------------------------------------
# S.M.A.R.T. panel (manual short test and disk standby)
# ---------------------------------------------------------------------------------------------


class _NoWaitEvent:
    def wait(self, timeout: float | None = None) -> bool:
        return False

    def is_set(self) -> bool:
        return False


def _ctx(data: str):
    from core.auth import Role
    from handlers.routing import CallbackCtx

    return CallbackCtx(cb={}, cb_id="cb", chat_id=100, msg_id=5, user_id=7, parts=data.split(":"), role=Role.ADMIN)


class SmartPanelTests(unittest.TestCase):
    def setUp(self) -> None:
        # The abilities of a disk are read from the hardware: never from the machine running the tests
        # (GitHub's runners do have a /dev/sda).
        disk = {"device": "/dev/sda", "smart_supported": True, "self_test": True, "conveyance_test": True, "spindown": True}
        patcher = mock.patch("monitor.disk_info.collect_block_devices_info", return_value=[disk])
        patcher.start()
        self.addCleanup(patcher.stop)

    def router(self):
        r = bare_router(lang="en")
        r._shutdown_event = _NoWaitEvent()
        r._run_bg = lambda fn, *a, **k: fn(*a)
        r._smart_running = {}
        return r

    def test_short_test_reports_and_busy_guard(self) -> None:
        import handlers.features.smart as SM

        r = self.router()
        snaps = iter([
            {"ok": True, "model": "WD Red"},
            {"ok": True, "in_progress": True},
            {"ok": True, "in_progress": False, "health": "FAILED", "model": "WD Red", "serial": "S", "test_type": "Short",
             "test_status": "Completed", "temp_c": None, "power_on_hours": 12, "test_lifetime_hours": 12,
             "test_lba": "-", "reallocated": 4},
        ])
        start = {"ok": True, "started_ts": time.time(), "est_minutes": 1, "started_str": "s", "est_finish_str": "f"}
        r.set_smart_devices_cache(100, ["/dev/sda"])
        with mock.patch.object(SM, "start_smart_short_test", return_value=start), \
                mock.patch.object(SM, "get_smart_test_snapshot", lambda dev, use_sat=False: next(snaps)):
            r._cb_sm(_ctx("sm:st:0"))
        texts = [t for t, _m in r.sent_msgs]
        self.assertEqual(len(texts), 2)
        self.assertIn("WD Red", texts[0])
        self.assertIn("FAILED", texts[1])
        self.assertEqual(r._smart_running, {})
        r._smart_running["/dev/sda"] = time.monotonic()
        r._run_smart_short_test_bg(100, "/dev/sda")
        self.assertEqual(len(r.sent_msgs), 3)

    def test_start_failure_standby_and_bad_index(self) -> None:
        import handlers.features.smart as SM

        r = self.router()
        r.set_smart_devices_cache(100, ["/dev/sda"])
        with mock.patch.object(SM, "start_smart_short_test", return_value={"ok": False, "error": "no smartctl"}):
            r._run_smart_short_test_bg(100, "/dev/sda")
        self.assertIn("no smartctl", r.sent_msgs[-1][0])

        with mock.patch.object(SM, "standby_disk", return_value=(True, "", "hdparm")):
            r._cb_sm(_ctx("sm:sp:0"))
        self.assertIn("hdparm", r.sent_msgs[-1][0])
        with mock.patch.object(SM, "standby_disk", return_value=(False, "busy", "")):
            r._cb_sm(_ctx("sm:sp:0"))
        r._cb_sm(_ctx("sm:st:7"))
        r._cb_sm(_ctx("sm:xx:0"))
        r._cb_sm(_ctx("sm:st:x"))
        answers = [c for c in r._tg.calls if c[0] == "answer"]
        self.assertTrue(any(a[1] == "busy" and a[2] for a in answers))


# ---------------------------------------------------------------------------------------------
# /update panel, safe update trigger and post-update reports
# ---------------------------------------------------------------------------------------------


class UpdatePanelTests(unittest.TestCase):
    def setUp(self) -> None:
        import handlers.router_parts.updates as U
        from core.state import StateStore

        self.U = U
        self.d = tmpdir()
        init = self.d / "S99qbot"
        init.write_text("#!/bin/sh\n")
        (self.d / "state.json").write_text("{}")
        self.popen: list[list[str]] = []
        self.patches = [
            mock.patch.object(U, "_ENTWARE_INIT_SCRIPT", init),
            mock.patch.object(U, "_UPDATE_PREV_FILE", self.d / ".update_prev"),
            mock.patch.object(U, "_UPDATE_RESULT_FILE", self.d / ".update_result.json"),
            mock.patch.object(U, "_git_update_supported", lambda: True),
            mock.patch.object(U.subprocess, "Popen", lambda cmd, **k: self.popen.append(cmd)),
            mock.patch.object(U.threading, "Thread", mock.Mock()),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        r = bare_router(lang="en")
        r._state = StateStore(self.d / "state.json")
        r._app_version = "2.28.0"
        r._github_repo = "TheDarkRoot/qBot"
        r._latest_tag = None
        r._send_panel = lambda chat_id, text, reply_markup=None: r._send_msg(chat_id, text, reply_markup=reply_markup)
        self.r = r

    def _panel(self, latest: tuple[str | None, str]) -> tuple[str, list[str]]:
        with mock.patch.object(self.U, "fetch_latest_version", return_value=latest), \
             mock.patch.object(self.U, "fetch_whats_new", return_value=[]):
            text, mk = self.r._render_update_panel()
        return text, [b["callback_data"] for row in mk["inline_keyboard"] for b in row]

    def test_panel_states(self) -> None:
        (self.d / ".update_prev").write_text("v2.27.0\n")
        text, buttons = self._panel(("v2.29.0", ""))
        self.assertIn("v2.29.0", text)
        self.assertIn("up:go", buttons)
        self.assertIn("up:rb", buttons)
        self.assertEqual(self.r._latest_tag, "v2.29.0")
        self.assertEqual(self.r._state.get("update_cache")["latest"], "v2.29.0")
        text, buttons = self._panel(("v2.28.0", ""))
        self.assertIn("up:go", buttons)                                   # reinstall
        text, buttons = self._panel((None, "GitHub unreachable"))
        self.assertIn("GitHub unreachable", text)
        self.assertNotIn("up:go", buttons)
        rb_text, _rb_mk = self.r._render_rollback_confirm()
        self.assertIn("v2.27.0", rb_text)
        self.r._send_update_check(100, None, cb_id="cb")
        self.assertTrue(self.r.sent_msgs)

    def test_update_runs_the_signed_updater_and_blocks_downgrades(self) -> None:
        self.r._latest_tag = "v2.29.0"
        self.r._trigger_self_update(100, 5)
        self.assertEqual(self.popen[-1][2:4], ["update", "v2.29.0"])
        pending = self.r._state.get("pending_update_report")
        self.assertEqual((pending["chat_id"], pending["from_version"]), (100, "2.28.0"))
        self.r._trigger_self_update(100, 5)                               # a second tap (v2.32.0)
        self.assertEqual(len(self.popen), 1, "no second updater while one runs")
        self.assertIn(self.r._tr.t("update_busy").split("\n")[0], self.r.updates[-1][1])
        self.r._release_update_claim()
        self.r._trigger_self_update(100, 5, rollback=True)
        self.assertEqual(self.popen[-1][2:4], ["rollback", "-"])
        self.r._release_update_claim()
        self.r._latest_tag = "v2.20.0"
        self.r._trigger_self_update(100, 5)
        self.assertEqual(len(self.popen), 2)
        self.assertIn("v2.20.0", self.r.updates[-1][1])
        self.r._latest_tag = None
        with mock.patch.object(self.U, "fetch_latest_version", return_value=(None, "rate limited")):
            self.r._trigger_self_update(100, 5)
        self.assertIn("rate limited", self.r.updates[-1][1])
        before = len(self.popen)
        with mock.patch.object(self.U, "_git_update_supported", lambda: False):
            self.r._trigger_self_update(100, 5, rollback=True)
            self.r._trigger_self_update(100, 5)
        self.assertEqual(len(self.popen), before, "without git nothing unverified is ever run (v2.30)")
        self.assertIn("opkg install git", self.r.updates[-1][1])

    def test_reports_after_restart(self) -> None:
        state = self.r._state
        state.set("pending_update_report", {"chat_id": 100, "from_version": "2.27.0", "started_at": time.time() - 30,
                                            "started_str": "12.12.2026 10:00:00"})
        self.r.send_pending_update_report("v5.0.2")
        self.assertIn("v2.27.0", self.r.sent_msgs[-1][0])
        self.assertIn("v2.28.0", self.r.sent_msgs[-1][0])
        self.assertIsNone(state.get("pending_update_report"))
        state.set("pending_update_report", {"chat_id": 100})
        (self.d / ".update_result.json").write_text(json.dumps({"status": "rolled_back", "error": "import failed"}))
        self.r.send_pending_update_report()
        self.assertIn("import failed", self.r.sent_msgs[-1][0])
        self.assertFalse((self.d / ".update_result.json").exists())
        self.r.send_pending_update_report()           # nothing pending: nothing sent
        self.assertEqual(len(self.r.sent_msgs), 2)

    def test_failed_update_is_reported_before_restart(self) -> None:
        state = self.r._state
        state.set("pending_update_report", {"chat_id": 100})
        results = iter([None, {"status": "running"}, {"status": "failed", "error": "signature check failed"}])
        with mock.patch.object(self.U, "_read_update_result", lambda remove=False: None if remove else next(results)), \
                mock.patch.object(self.U.time, "sleep"):
            self.r._watch_update_result(100)
        self.assertIn("signature check failed", self.r.sent_msgs[-1][0])
        self.assertIsNone(state.get("pending_update_report"))


if __name__ == "__main__":
    unittest.main()
