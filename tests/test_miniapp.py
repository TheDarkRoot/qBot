"""Telegram Mini App: the signature check, sessions, roles, PIN and the API over a real HTTP server."""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import http.client
import json
import logging
import re
import time
import unittest
from typing import Any
from unittest import mock
from urllib.parse import quote, urlencode

from core.auth import AuthManager
from core.filemanager import FileManager
from core.miniapp_auth import INIT_MAX_AGE_SEC, AppSessions, validate_init_data
from core.security import AuditLog, PinGuard, hash_pin
from core.state import StateStore
from core.webserver import WebController, verify_download_token
from handlers.miniapp import PAGE_DIR, MiniApp, load_page, sync_menu_button
from tests.helpers import tmpdir, translator
from tests.test_router_crawl import H1, FakeQbt, FakeTG

TOKEN = "123456:TEST-token"
ADMIN, OPERATOR, USER, STRANGER = 7, 8, 9, 10


def sign(uid: int, token: str = TOKEN, age: int = 0, **extra: str) -> str:
    data = {"auth_date": str(int(time.time()) - age), "query_id": "AAA", "signature": "x_y",
            "user": json.dumps({"id": uid, "first_name": "Ayşe & Ali", "language_code": "tr"}), **extra}
    check = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    return urlencode({**data, "hash": hmac.new(key, check.encode(), hashlib.sha256).hexdigest()})


class InitDataTests(unittest.TestCase):
    def test_a_correct_signature_names_the_user(self) -> None:
        user = validate_init_data(sign(ADMIN), TOKEN)
        assert user is not None
        self.assertEqual(user["id"], ADMIN)

    def test_anything_changed_is_refused(self) -> None:
        good = sign(ADMIN)
        bad = [good.replace("%22id%22%3A+7", "%22id%22%3A+8"), good[:-1] + ("0" if good[-1] != "0" else "1"), good + "&x=1",
               good + "&auth_date=1", sign(ADMIN, token="1:other"), sign(ADMIN, age=INIT_MAX_AGE_SEC + 5), sign(ADMIN, age=-3600),
               "", "hash=", "x" * 9000, good.split("&hash=")[0], good.split("&hash=")[0] + "&hash=é"]
        self.assertNotEqual(bad[0], good)
        for raw in bad:
            self.assertIsNone(validate_init_data(raw, TOKEN), raw[:60])
        self.assertIsNone(validate_init_data(good, ""))

    def test_sessions_end(self) -> None:
        s = AppSessions()
        token = s.create(1, "tr")
        self.assertIsNotNone(s.get(token))
        self.assertIsNone(s.get(""))
        with mock.patch("core.miniapp_auth.time.monotonic", return_value=time.monotonic() + 3 * 3600):
            self.assertIsNone(s.get(token))
        first = s.create(1, "tr")
        for i in range(60):
            s.create(i, "tr")
        self.assertIsNone(s.get(first))
        self.assertLessEqual(len(s._items), 40)


class MiniAppTests(unittest.TestCase):
    PIN = ""

    def setUp(self) -> None:
        import handlers.router as R
        app_check = mock.patch("handlers.miniapp.updates.RELEASE")   # it would ask GitHub
        app_check.start()
        self.addCleanup(app_check.stop)
        self.base = tmpdir()
        (self.base / "film.mkv").write_bytes(b"x" * 10)
        (self.base / "sub").mkdir()
        self.qbt = FakeQbt(str(self.base))
        self.state = StateStore(self.base / "state.json")
        self.cfg: dict[str, Any] = {"web": {"enabled": True, "mini_app": True, "password": "s3cret-pw", "port": 0, "host": "127.0.0.1",
                                            "public_url": "https://qbot.example.net", "link_secret": "k" * 40},
                                    "telegram": {"users_can_add": True}, "filemanager": {"roots": [str(self.base)]}}
        self.auth = AuthManager([ADMIN], [USER], operator_ids=[OPERATOR])
        self.cfg["computer"] = {"name": "Ofis", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.1.5", "ssh_user": "ali", "ssh_port": 22}
        (self.base / "config.json").write_text(json.dumps(self.cfg), encoding="utf-8")
        self.router = R.BotRouter(config_path=self.base / "config.json", tg=FakeTG(), qbt=self.qbt, auth=self.auth, translator=translator("tr"), default_save_path=str(self.base),
                                  items_per_page=5, scheduler=mock.MagicMock(), disk_paths=[], smart_devices=[], watcher=mock.MagicMock(),
                                  state=self.state, app_version="9.9.9", cfg=self.cfg)
        self.addCleanup(self.router.shutdown)
        self.router._filemanager = FileManager(roots=[str(self.base)])
        self.router._audit = AuditLog(self.base / "audit.log")
        self.router._pin = PinGuard(hash_pin(self.PIN) if self.PIN else "")
        self.web = WebController(lambda: self.cfg["web"], self.router._filemanager, logging.getLogger("qbot.test.app"), lambda _s: None)
        self.web.mini = MiniApp(self.router, TOKEN)
        self.assertTrue(self.web.apply())
        self.addCleanup(self.web.join)
        assert self.web.server is not None and self.web.server._httpd is not None
        self.port = self.web.server._httpd.server_address[1]

    def req(self, path: str, body: Any = None, token: str = "", headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        head = {**({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
        raw = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        conn.request("GET" if body is None else "POST", path, body=raw, headers=head)
        resp = conn.getresponse()
        out = resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
        conn.close()
        return out

    def api(self, name: str, body: Any = None, token: str = "") -> tuple[int, dict[str, Any]]:
        code, _h, data = self.req("/app/api/" + name, body, token)
        return code, json.loads(data)

    def login(self, uid: int = ADMIN) -> str:
        code, data = self.api("login", {"init": sign(uid)})
        self.assertEqual(code, 200, data)
        return str(data["token"])

    # ---- page and access ----

    def test_page_headers_and_that_it_is_off_by_default(self) -> None:
        code, head, page = self.req("/app")
        self.assertEqual(code, 200)
        self.assertNotIn(b"__NONCE__", page)
        self.assertNotIn("x-frame-options", head)
        script = page.split(b"<script>")[1].split(b"</script>")[0]   # allowed by its hash, so the page is the same for everybody
        self.assertIn("'sha256-" + base64.b64encode(hashlib.sha256(script).digest()).decode() + "'", head["content-security-policy"])
        code, again, body = self.req("/app", headers={"If-None-Match": head["etag"], "Accept-Encoding": "gzip"})
        self.assertEqual((code, body, again["etag"]), (304, b"", head["etag"]))
        code, zipped, body = self.req("/app", headers={"Accept-Encoding": "gzip"})
        self.assertEqual((code, zipped["content-encoding"], gzip.decompress(body)), (200, "gzip", page))
        self.assertNotRegex(load_page(), r"(?:src|href|url\(|@import)\s*=?\s*[\"']?(?:https?:)?//")   # nothing is loaded from outside
        self.assertEqual(self.req("/d/x")[1]["x-frame-options"], "DENY")
        self.cfg["web"]["mini_app"] = False
        self.web.apply()
        assert self.web.server is not None and self.web.server._httpd is not None
        self.port = self.web.server._httpd.server_address[1]
        self.assertEqual(self.req("/app")[0], 404)
        self.assertEqual(self.req("/app/api/login", {"init": sign(ADMIN)})[0], 404)

    def test_only_known_people_get_in(self) -> None:
        self.assertEqual(self.api("login", {"init": sign(STRANGER)})[0], 403)
        self.assertEqual(self.api("login", {"init": "x"})[0], 401)
        self.assertEqual(self.api("login", b"[1]")[0], 400)
        for name, body in (("status", None), ("system", None), ("torrent", {"h": H1, "a": "pause"}), ("files", None)):
            self.assertEqual(self.api(name, body)[0], 401)
            self.assertEqual(self.api(name, body, "wrong")[0], 401)
        token = self.login(USER)
        self.assertEqual(self.api("status", None, token)[0], 200)
        self.auth.remove_user(USER)
        self.assertEqual(self.api("status", None, token)[0], 403)
        self.assertEqual(self.api("status", None, token)[0], 401)

    def test_roles(self) -> None:
        user, operator = self.login(USER), self.login(OPERATOR)
        for name, body in (("system", None), ("files", None), ("services", None), ("pcs", None), ("speed", {"src": "ovh"}),
                           ("files", {"a": "trash", "path": str(self.base / "film.mkv")}), ("filelink", {"path": str(self.base)})):
            self.assertEqual(self.api(name, body, operator)[0], 403, name)
        self.assertEqual(self.api("torrent", {"h": H1, "a": "pause"}, user)[0], 403)
        self.assertEqual(self.api("search", {"q": "ubuntu"}, user)[0], 403)
        self.assertEqual(self.api("torrent", {"h": H1, "a": "pause"}, operator)[0], 200)
        self.assertIn("pause_torrents", self.qbt.calls)
        self.assertTrue((self.base / "film.mkv").exists())

    def test_a_user_who_sees_only_their_own_torrents(self) -> None:
        self.cfg["telegram"]["users_see_own_only"] = True
        with mock.patch.object(self.router, "_cfg_section", lambda name: self.cfg.get(name, {})):
            token = self.login(USER)
            data = self.api("status?list=1", None, token)[1]
            self.assertEqual((data["list"], sum(data["counts"].values())), ([], 0))
            self.assertEqual(self.api(f"torrent?h={H1}", None, token)[0], 404)
            self.assertEqual(len(self.api("status?list=1", None, self.login())[1]["list"]), 3)

    # ---- torrents ----

    def test_status_and_details(self) -> None:
        token = self.login()
        data = self.api("status?list=1", None, token)[1]
        self.assertEqual(data["counts"], {"down": 1, "seed": 1, "pause": 1, "err": 0})
        self.assertEqual(data["dl"], 1500000)
        self.assertGreater(data["disk"]["total"], 0)
        self.assertNotIn("list", self.api("status", None, token)[1])
        self.assertEqual(self.api(f"tfiles?h={H1}", None, token)[1]["count"], 3)
        self.assertEqual(self.api(f"torrent?h={H1}", None, token)[1]["c"], data["list"][0]["c"])
        code, head, body = self.req("/app/api/status?list=1", None, token, {"Accept-Encoding": "gzip"})
        if head.get("content-encoding") == "gzip":
            body = gzip.decompress(body)
        self.assertEqual((code, len(json.loads(body)["list"])), (200, 3))

    def add(self, token: str, links: str, **options: Any) -> tuple[int, dict[str, Any]]:
        code, data = self.api("prep", {"links": links}, token)
        if code != 200:
            return code, data
        return self.api("prepadd", {"id": data["id"], "cat": "", "sel": [f["i"] for f in data["files"]], **options}, token)

    def test_adding(self) -> None:
        token = self.login()
        magnet = "magnet:?xt=urn:btih:" + "a" * 40
        with mock.patch.object(self.qbt, "add_magnet", create=True, return_value=True) as add:
            self.assertEqual(self.add(token, magnet, cat="linux", paused=True, seq=True)[0], 200)
            self.assertEqual(add.call_args.kwargs, {"urls": magnet, "save_path": "", "category": "linux", "paused": True,
                                                    "sequential": True, "first_last_piece_prio": True})
            for links in ("file:///etc/passwd", "http://192.168.1.1/x", "", magnet + "\nhttp://x", "\n".join(f"magnet:?xt=urn:btih:{i:040x}" for i in range(21))):
                self.assertEqual(self.add(token, links)[0], 400, links[:60])
            self.assertEqual(self.add(token, magnet, cat="nope")[0], 400)
            self.assertEqual(add.call_count, 1)
        self.assertIn("a" * 40, self.state.get("torrent_adders"))

    def test_adding_a_file_with_only_some_of_its_files(self) -> None:
        token = self.login()
        raw = self.router._tg.download_file("x")
        code, data = self.api("addfile?name=" + quote("../../x.torrent"), raw, token)
        self.assertEqual((code, data["name"], data["count"]), (200, "Arch ISO", 2))
        self.assertEqual([f["j"] for f in data["files"]], [0, 1])
        self.assertEqual(self.api("prepadd", {"id": data["id"], "sel": []}, token)[1]["error"], "no_selection")
        self.assertEqual(self.api("prepadd", {"id": data["id"], "sel": [9]}, token)[0], 400)
        self.assertEqual(self.api(f"prep?id={data['id']}", None, self.login(OPERATOR))[0], 404)   # someone else's dialog
        with mock.patch.object(self.qbt, "add_torrent_file", create=True, return_value=True) as add, \
                mock.patch.object(self.router, "_wait_for_torrent_files", return_value=("h", [{"index": 0, "name": "Arch ISO/arch.iso"},
                                                                                             {"index": 1, "name": "Arch ISO/sample/s.mkv"}])), \
                mock.patch.object(self.qbt, "set_file_priority", create=True) as prio:
            self.assertEqual(self.api("prepadd", {"id": data["id"], "sel": [0]}, token)[0], 200)
            self.assertEqual((add.call_args.kwargs["filename"], add.call_args.kwargs["paused"]), ("x.torrent", True))
            prio.assert_any_call("h", [1], 0)
        self.assertEqual(self.api("prepadd", {"id": data["id"], "sel": [0]}, token)[1]["error"], "add_gone")   # a second tap
        self.assertEqual(self.api("addfile?name=a.torrent", b"<html>", token)[0], 400)

    def test_adding_can_be_tried_again_when_qbittorrent_was_away(self) -> None:
        from api.qbittorrent import QBittorrentError
        token = self.login()
        data = self.api("prep", {"links": f"magnet:?xt=urn:btih:{'c' * 40}&dn=Film"}, token)[1]
        with mock.patch.object(self.qbt, "add_magnet", create=True, side_effect=[QBittorrentError("down"), True]):
            self.assertEqual(self.api("prepadd", {"id": data["id"]}, token)[0], 502)
            self.assertEqual(self.api("prepadd", {"id": data["id"]}, token)[0], 200)

    def test_a_magnets_files_can_be_chosen_first(self) -> None:
        token, new = self.login(), "d" * 40
        data = self.api("prep", {"links": f"magnet:?xt=urn:btih:{new}&dn=Film"}, token)[1]
        self.assertTrue(data["more"])
        with mock.patch.object(self.qbt, "add_magnet", create=True, return_value=True), \
                mock.patch.object(self.router, "_wait_for_torrent_files", return_value=(new, self.qbt.get_torrent_files(new))):
            self.assertEqual(self.api("prepfiles", {"id": data["id"]}, token)[0], 200)
            for _ in range(100):
                got = self.api(f"prep?id={data['id']}", None, token)[1]
                if not got["fetching"]:
                    break
                time.sleep(0.02)
        self.assertEqual((got["count"], got["fetched"]), (3, True))
        with mock.patch.object(self.qbt, "delete_torrents", create=True) as delete:
            self.assertEqual(self.api("prepcancel", {"id": data["id"]}, token)[0], 200)
            delete.assert_called_once_with(new, delete_files=True)
        # A torrent that is already in the list is never taken over by the dialog, so Cancel cannot delete it.
        data = self.api("prep", {"links": f"magnet:?xt=urn:btih:{H1}"}, token)[1]
        self.assertEqual((data["dup"], data["more"]), (True, False))
        self.assertEqual(self.api("prepfiles", {"id": data["id"]}, token)[0], 400)
        with mock.patch.object(self.qbt, "add_magnet", create=True) as add:
            self.assertEqual(self.router._fetch_metadata(data["id"]), "failed")
            add.assert_not_called()

    def test_daily_limit_counts_here_too(self) -> None:
        self.state.set("user_prefs", {str(USER): {"daily_limit": 1}})
        token = self.login(USER)
        with mock.patch.object(self.qbt, "add_magnet", create=True, return_value=True):
            opened = [self.api("prep", {"links": "magnet:?xt=urn:btih:" + c * 40}, token)[1]["id"] for c in "bc"]   # both before one is added
            codes = [self.api("prepadd", {"id": i}, token)[0] for i in opened]
        self.assertEqual(codes, [200, 403])

    def test_a_request_and_its_answer(self) -> None:
        self.router._settings.save({("telegram", "users_can_add"): False})
        user, admin, magnet = self.login(USER), self.login(), "magnet:?xt=urn:btih:" + "e" * 40 + "&dn=Dizi"
        self.assertEqual(self.add(user, magnet)[1]["error"], "ask")
        code, data = self.api("addfile?name=x.torrent", self.router._tg.download_file("x"), user)
        self.assertEqual((code, data["error"], data["link"][:20]), (403, "ask", "magnet:?xt=urn:btih:"))
        self.assertEqual(self.api("ask", {"links": magnet}, user)[0], 200)
        self.assertEqual(self.api("ask", {"links": magnet}, admin)[0], 403)
        self.assertEqual(self.api("askanswer", {"id": "x", "ok": True}, user)[0], 403)
        self.assertEqual(self.api("status?list=1", None, admin)[1]["asks"], 1)
        rid = self.api("asks", None, admin)[1]["list"][0]["id"]
        code, data = self.api("askanswer", {"id": rid, "ok": True}, admin)
        self.assertEqual((code, data["name"]), (200, "Dizi"))
        with mock.patch.object(self.qbt, "add_magnet", create=True, return_value=True), mock.patch.object(self.router, "_rq_tell_user") as tell:
            self.assertEqual(self.api("prepadd", {"id": data["id"]}, admin)[0], 200)
            tell.assert_called_once_with(USER, "rq_approved_user", "Dizi")
        self.assertEqual(self.state.get("torrent_adders")["e" * 40]["uid"], USER)
        self.assertEqual(self.api("askanswer", {"id": rid, "ok": False}, admin)[1]["error"], "ask_gone")
        self.assertEqual(self.api("ask", {"links": magnet}, user)[0], 200)
        rid = self.api("asks", None, user)[1]["list"][0]["id"]
        self.assertEqual(self.api("askcancel", {"id": rid}, self.login(OPERATOR))[0], 404)
        self.assertEqual(self.api("askcancel", {"id": rid}, user)[0], 200)

    def test_body_limits(self) -> None:
        self.assertEqual(self.api("login", {"init": "x" * 20000})[0], 413)
        token = self.login()
        self.assertEqual(self.api("prep", {"links": "x" * 70000}, token)[0], 413)

    def test_errors_are_answered(self) -> None:
        from api.qbittorrent import QBittorrentError
        token = self.login()
        with mock.patch.object(self.qbt, "get_transfer_info", side_effect=QBittorrentError("down")):
            self.assertEqual(self.api("status", None, token), (502, {"error": "qbt", "msg": "down"}))
        with mock.patch.object(self.qbt, "get_categories", side_effect=RuntimeError("secret detail")), self.assertLogs("qbot.miniapp", "ERROR"):
            self.assertEqual(self.api("cats", None, token), (500, {"error": "server"}))

    # ---- files ----

    def test_files_stay_inside_the_roots(self) -> None:
        token = self.login()
        listing = self.api("files", None, token)[1]
        self.assertEqual(listing["dir"], str(self.base.resolve()))
        self.assertEqual(self.api("files?path=/etc", None, token)[0], 400)
        self.assertEqual(self.api("filelink", {"path": "/etc/passwd"}, token)[0], 400)
        film = str(self.base.resolve() / "film.mkv")
        self.assertEqual(self.api("filelink", {"path": film}, token)[0], 423 if getattr(self, "PIN", "") else 200)   # the bot's own folder
        elsewhere = mock.patch.object(type(self.web.mini), "_bot_dir", return_value="/nowhere")
        elsewhere.start()
        self.addCleanup(elsewhere.stop)
        url = self.api("filelink", {"path": film}, token)[1]["url"]
        self.assertTrue(url.startswith("https://qbot.example.net/d/"))
        self.assertEqual(verify_download_token("k" * 40, url.rsplit("/", 1)[1], time.time()), film)
        self.assertEqual(self.api("files", {"a": "rename", "path": film, "name": "../x.mkv"}, token)[0], 400)
        self.assertEqual(self.api("files", {"a": "rename", "path": film, "name": "yeni.mkv"}, token)[0], 200)
        self.assertTrue((self.base / "yeni.mkv").exists())
        self.assertEqual(self.api("files", {"a": "mkdir", "path": listing["dir"], "name": "klasor"}, token)[0], 200)
        self.assertEqual(self.api("files", {"a": "trash", "paths": [listing["dir"] + "/yeni.mkv"]}, token), (200, {"done": 1, "errors": []}))
        self.assertFalse((self.base / "yeni.mkv").exists())
        self.cfg["web"]["allow_write"] = False
        with mock.patch.object(self.router, "_cfg_section", lambda name: self.cfg.get(name, {})):
            self.assertEqual(self.api("files", {"a": "mkdir", "path": listing["dir"], "name": "b"}, token)[0], 403)

    # ---- router ----

    def test_system_pages_answer(self) -> None:
        token = self.login()
        for name in ("system", "smart", "services", "speed", "pcs", "day"):
            code, data = self.api(name, None, token)
            self.assertEqual(code, 200, (name, data))
        self.assertGreater(self.api("system", None, token)[1]["mem_total"], 0)

    def test_speed_test_runs_once_and_is_kept(self) -> None:
        import threading
        token, gate, told = self.login(), threading.Event(), threading.Event()
        res = {"ok": True, "download_mbps": 90.0, "upload_mbps": 9.0, "ping_ms": 8.0, "bytes_up": 1, "server": "OVH", "os": "", "scores": {"gaming": 3}, "error": ""}

        def slow(watch: Any, **_k: Any) -> dict[str, Any]:
            watch("find", 0.0, 0.0)
            watch("down", 88.5, 0.5)
            watch("up", 7.5, 0.25)
            told.set()
            gate.wait(5)
            return res
        with mock.patch("monitor.speedtest.run_speedtest", slow):
            self.assertEqual(self.api("speed", {"src": "nope"}, token)[0], 400)
            self.assertEqual(self.api("speed", {"src": "OVH"}, token)[0], 200)
            self.assertEqual(self.api("speed", {"src": "OVH"}, token)[0], 409)
            self.assertTrue(told.wait(5))
            live = self.api("speed?live=1", None, token)[1]   # the needle: no history, only where the test is
            self.assertNotIn("history", live)
            self.assertEqual(live["live"], {"phase": "up", "mbps": 7.5, "part": 0.25, "down": 88.5, "up": 7.5})
            gate.set()
            for _ in range(100):
                data = self.api("speed", None, token)[1]
                if not data["running"]:
                    break
                time.sleep(0.02)
        self.assertEqual((data["running"], data["errors"], data["history"][0]["down"]), (False, [], 90.0))


class PinTests(MiniAppTests):
    """Everything above again with a PIN set, plus what the PIN protects."""

    PIN = "482913"

    def test_critical_actions_ask_for_the_pin(self) -> None:
        token = self.login()
        gone = {"h": H1, "a": "delete", "files": True}
        self.assertEqual(self.api("torrent", gone, token), (423, {"error": "pin"}))
        self.assertNotIn("delete_torrents", self.qbt.calls)
        self.assertEqual(self.api("torrent", {"h": H1, "a": "delete"}, token)[0], 200)   # keeps the files: no PIN, as in the chat
        self.qbt.calls.clear()
        with mock.patch("monitor.entware_ops.control_entware_service", return_value=(True, "OK")) as control:
            self.assertEqual(self.api("services", {"n": "S99x", "a": "stop"}, token)[0], 423)
            control.assert_not_called()
            self.assertEqual(self.api("pin", {"pin": "0000"}, token), (403, {"error": "pin_wrong", "left": 4}))
            self.assertEqual(self.api("pin", {"pin": self.PIN}, token)[0], 200)
            self.assertEqual(self.api("services", {"n": "S99x", "a": "stop"}, token)[0], 200)
            self.assertEqual(self.api("services", {"n": "S99qbot", "a": "stop"}, token)[0], 400)
        self.assertEqual(self.api("torrent", gone, token)[0], 200)
        self.assertIn("delete_torrents", self.qbt.calls)
        log = (self.base / "audit.log").read_text(encoding="utf-8")
        self.assertIn("app:delete-files", log)
        self.assertNotIn(self.PIN, log)

    def test_too_many_wrong_pins_lock(self) -> None:
        token = self.login()
        last = [self.api("pin", {"pin": "1"}, token) for _ in range(5)][-1]
        self.assertEqual(last[1]["error"], "pin_locked")
        self.assertEqual(self.api("pin", {"pin": self.PIN}, token)[1]["error"], "pin_locked")
        self.assertEqual(self.api("services", {"n": "S99x", "a": "stop"}, token)[1]["error"], "pin_locked")

    def test_power_needs_the_pin_but_waking_does_not(self) -> None:
        token = self.login()
        pc = self.router._pc(0)
        assert pc is not None
        with mock.patch.object(pc, "wake", return_value=1), mock.patch.object(pc, "power", return_value=(True, "")) as power, \
                mock.patch.object(pc, "is_online", return_value=True), mock.patch.object(pc, "wait_for", return_value=3.0):
            self.assertEqual(self.api("pcs", {"i": 0, "a": "wake"}, token)[0], 200)
            for _ in range(100):
                row = self.api("pcs", None, token)[1]["list"][0]
                if row["job"]["st"] != "run":
                    break
                time.sleep(0.02)
            self.assertEqual((row["on"], row["job"]["a"], row["job"]["st"]), (True, "wake", "ok"))
            self.assertEqual(self.api("pcs", {"i": 0, "a": "off"}, token)[0], 423)
            power.assert_not_called()
            self.api("pin", {"pin": self.PIN}, token)
            self.assertEqual(self.api("pcs", {"i": 0, "a": "off"}, token)[0], 200)
            for body in ({"i": True, "a": "off"}, {"i": "0", "a": "off"}, {"i": 5, "a": "off"}, {"i": 0, "a": "format"}):
                self.assertEqual(self.api("pcs", body, token)[0], 400, body)

    def test_schedules_and_removal_ask_like_the_chat(self) -> None:
        token = self.login()
        wake = {"pc": 0, "action": "wake", "recur": "weekly", "dow": [0, 4], "time": "07:30", "repeat": 0}
        self.assertEqual(self.api("pcsched", {"op": "add", "sc": wake}, token)[0], 200)
        self.assertEqual(self.api("pcsched", {"op": "add", "sc": {**wake, "action": "off"}}, token)[0], 423)
        key = self.api("pcs", None, token)[1]["sched"][0]["id"]
        for op in ("toggle", "delete"):
            self.assertEqual(self.api("pcsched", {"op": op, "id": key}, token)[0], 423)
        self.assertEqual(self.api("pcsave", {"i": None, "name": "Salon", "mac": "aabbccddee02"}, token), (200, {"i": 1}))
        self.assertEqual(self.api("pcdel", {"i": 1}, token)[0], 423)
        self.assertEqual(self.api("pckey", {"i": 0, "new": True}, token)[0], 423)


class ComputerTests(MiniAppTests):
    """My Computer without a PIN: set-up, the Windows script and schedules, saved to the config file."""

    def saved(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((self.base / "config.json").read_text(encoding="utf-8"))
        return data

    def test_edit_add_remove(self) -> None:
        token = self.login()
        good = {"i": 0, "name": "Ofis PC", "mac": "aa-bb-cc-dd-ee-0f", "ip": "192.168.1.9", "ssh_user": "PC\\ali", "ssh_port": 2222}
        self.assertEqual(self.api("pcsave", good, token)[0], 200)
        self.assertEqual({k: self.saved()["computer"][k] for k in ("name", "mac", "ip", "ssh_user", "ssh_port")},
                         {"name": "Ofis PC", "mac": "AA:BB:CC:DD:EE:0F", "ip": "192.168.1.9", "ssh_user": "ali", "ssh_port": 2222})
        for key, bad in (("mac", "xyz"), ("mac", ""), ("ip", "8.8.8.8"), ("ssh_user", "a b;reboot"), ("ssh_port", 0), ("ssh_port", True), ("ssh_port", "22")):
            code, data = self.api("pcsave", {**good, key: bad}, token)
            self.assertEqual((code, data.get("field")), (400, key), bad)
        for n in range(1, 6):
            self.assertEqual(self.api("pcsave", {"i": None, "name": f"PC{n}", "mac": f"AABBCCDDEE1{n}"}, token), (200, {"i": n}))
        self.assertEqual(self.api("pcsave", {"i": None, "name": "fazla", "mac": "AABBCCDDEE20"}, token)[0], 409)
        self.api("pcsched", {"op": "add", "sc": {"pc": 1, "action": "wake", "recur": "daily", "time": "08:00"}}, token)
        self.api("pcsched", {"op": "add", "sc": {"pc": 2, "action": "off", "recur": "daily", "time": "23:00"}}, token)
        self.assertEqual(self.api("pcdel", {"i": 0}, token)[0], 400)
        self.assertEqual(self.api("pcdel", {"i": 1}, token)[0], 200)
        data = self.api("pcs", None, token)[1]
        self.assertEqual([p["n"] for p in data["list"]], ["Ofis PC", "PC2", "PC3", "PC4", "PC5"])
        self.assertEqual([(s["pc"], s["action"]) for s in data["sched"]], [(1, "off")])   # follows PC2 to its new number

    def test_schedules(self) -> None:
        token = self.login()

        def add(**sc: Any) -> tuple[int, dict[str, Any]]:
            return self.api("pcsched", {"op": "add", "sc": {"pc": 0, "action": "wake", "recur": "daily", "time": "08:00", "repeat": 0, **sc}}, token)
        for bad in ({"action": "format"}, {"pc": 4}, {"time": "25:00"}, {"time": ""}, {"recur": "weekly"}, {"recur": "monthly", "dom": 31},
                    {"recur": "once", "date": "2020-01-01"}, {"recur": "once", "date": "x"}, {"repeat": -1}, {"repeat": True}):
            self.assertEqual(add(**bad)[0], 400, bad)
        self.assertEqual(add(recur="once", date="2099-01-01")[0], 200)
        first = self.api("pcs", None, token)[1]["sched"][0]
        self.assertEqual(self.api("pcsched", {"op": "edit", "id": first["id"], "sc": {**first, "time": "09:15"}}, token)[0], 200)
        self.assertEqual(self.api("pcsched", {"op": "delete", "id": first["id"]}, token), (409, {"error": "changed"}))
        now = self.api("pcs", None, token)[1]["sched"][0]
        self.assertEqual(now["time"], "09:15")
        self.assertEqual(self.api("pcsched", {"op": "toggle", "id": now["id"]}, token)[0], 200)
        self.assertFalse(self.saved()["computers"]["schedules"][0]["enabled"])
        for _ in range(9):
            self.assertEqual(add()[0], 200)
        self.assertEqual(add()[0], 409)

    def test_windows_script_link(self) -> None:
        token = self.login()
        ssh = self.router._pc_list()[0].ssh
        with mock.patch.object(ssh, "backend", return_value=""):
            self.assertEqual(self.api("pckey", {"i": 0}, token)[1]["error"], "no_client")
        with mock.patch.object(ssh, "backend", return_value="openssh"), mock.patch.object(ssh, "has_key", return_value=True), \
                mock.patch.object(ssh, "public_key", return_value="ssh-ed25519 AAAA qbot@router"):
            data = self.api("pckey", {"i": 0}, token)[1]
        path = data["url"].removeprefix("https://qbot.example.net")
        code, head, body = self.req(path)   # no sign-in: the computer fetches it
        self.assertEqual((code, body.decode()), (200, data["script"]))
        self.assertIn("ssh-ed25519 AAAA", data["script"])
        self.assertNotIn("content-disposition", head)
        self.assertIn("qbot_windows_setup.ps1", self.req(path + "?dl")[1]["content-disposition"])
        self.assertEqual(self.req("/app/s/wrong")[0], 404)
        with mock.patch("handlers.miniapp.base.time.monotonic", return_value=time.monotonic() + 31 * 60):
            self.assertEqual(self.req(path)[0], 404)

    def test_find_test_and_notify(self) -> None:
        token = self.login()
        with mock.patch("handlers.miniapp.computer.read_arp_table", return_value=[{"ip": "192.168.1.5", "mac": "AA:BB:CC:DD:EE:01", "iface": "br0"}]):
            self.assertEqual(self.api("pcfind", None, token)[1]["list"], [{"ip": "192.168.1.5", "mac": "AA:BB:CC:DD:EE:01", "n": "Ofis"}])
        self.assertFalse(self.api("pctest", {"i": 0}, token)[1]["ok"])   # no key yet: said, not raised
        self.assertEqual(self.api("pcnotify", {"on": False}, token)[1], {"notify": False})
        self.assertFalse(self.router._pc_notify_on())
        for name, body in (("pcsave", {"i": 0}), ("pcdel", {"i": 1}), ("pckey", {"i": 0}), ("pcsched", {"op": "add"}), ("pcnotify", {"on": True})):
            self.assertEqual(self.api(name, body, self.login(OPERATOR))[0], 403)


class TerminalTests(MiniAppTests):
    """The terminal with a PIN set; commands really run (in the test directory)."""

    PIN = "482913"

    def setUp(self) -> None:
        super().setUp()
        self.router._terminal.home = str(self.base.resolve())
        self.token = self.login()

    def term(self, **body: Any) -> tuple[int, dict[str, Any]]:
        return self.api("term", body, self.token)

    def view(self, query: str = "") -> dict[str, Any]:
        return self.api("term" + query, None, self.token)[1]

    def start(self) -> None:
        self.router._terminal.update_config(enabled=True)
        self.assertEqual(self.term(op="open", pin=self.PIN)[0], 200)

    def run_cmd(self, cmd: str, **more: Any) -> dict[str, Any]:
        self.assertEqual(self.term(op="run", cmd=cmd, **more), (200, {"st": "run"}))
        for _ in range(200):
            data = self.view()
            if data["run"] is None:
                entry: dict[str, Any] = data["entries"][-1]
                return entry
            time.sleep(0.02)
        raise AssertionError("still running")

    def test_off_until_enabled_and_a_pin_each_time(self) -> None:
        self.assertEqual((self.view()["enabled"], self.view()["open"]), (False, False))
        self.assertEqual(self.term(op="open", pin=self.PIN)[1]["error"], "need_pin")
        self.assertEqual(self.term(op="run", cmd="id")[1]["error"], "term_closed")
        self.assertEqual(self.term(op="enable")[0], 423)
        self.api("pin", {"pin": self.PIN}, self.token)
        self.assertEqual(self.term(op="enable")[0], 200)
        self.assertTrue(self.cfg_saved()["terminal"]["enabled"])
        self.assertEqual(self.term(op="open")[0], 403)          # the window without PIN does not open a terminal
        self.assertEqual(self.term(op="open", pin="1")[1]["error"], "pin_wrong")
        self.assertEqual(self.term(op="open", pin=self.PIN)[0], 200)
        self.assertTrue(self.view()["open"])
        self.assertIsNone(self.router._terminal.get(ADMIN, ADMIN))   # chat messages stay chat messages
        self.assertEqual(self.term(op="close")[0], 200)
        self.assertFalse(self.view()["open"])
        self.start()
        self.assertEqual(self.term(op="disable")[0], 200)
        self.assertEqual((self.view()["enabled"], self.view()["open"]), (False, False))

    def cfg_saved(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((self.base / "config.json").read_text(encoding="utf-8"))
        return data

    def test_commands(self) -> None:
        self.start()
        self.assertEqual(self.run_cmd("echo merhaba; echo hata >&2; exit 3")["out"], "merhaba\nhata")
        first = self.view()
        self.assertEqual(first["entries"][0]["rc"], 3)
        self.assertEqual(self.view(f"?sid={first['sid']}&after=1")["entries"], [])
        self.assertEqual(len(self.view("?sid=999&after=1")["entries"]), 1)   # a page from an older session gets everything
        self.run_cmd("cd sub")
        self.assertTrue(self.view()["cwd"].endswith("/sub"))
        self.assertEqual(self.term(op="run", cmd="vi x")[1]["st"], "interactive")
        self.assertIn("-c 4", self.term(op="run", cmd="ping 1.1.1.1")[1]["hint"])
        self.assertEqual(self.term(op="run", cmd="rm -rf ./*")[1], {"st": "danger"})
        self.assertIsNone(self.view()["run"])
        self.assertEqual(self.run_cmd("rm -rf ./*", sure=True)["rc"], 0)
        for bad in ("", "x" * 5000, "a\x00b"):
            self.assertEqual(self.term(op="run", cmd=bad)[0], 400)
        self.term(op="clear")
        self.assertEqual(self.view()["entries"], [])
        self.assertEqual(self.term(op="run", cmd="exit")[1]["st"], "closed")
        log = (self.base / "audit.log").read_text(encoding="utf-8")
        for word in ("sh:open", "sh:run", "sh:danger", "sh:blocked", "sh:close"):
            self.assertIn(word, log)

    def test_live_output_busy_and_stop(self) -> None:
        self.start()
        self.term(op="run", cmd="echo ilk; sleep 20; echo son")
        for _ in range(100):
            run = self.view()["run"]
            if run and run["out"]:
                break
            time.sleep(0.02)
        self.assertEqual(run["out"], "ilk\n")
        self.assertEqual(self.term(op="run", cmd="id")[1]["error"], "term_busy")
        self.assertEqual(self.term(op="kill")[0], 200)
        for _ in range(100):
            data = self.view()
            if data["run"] is None:
                break
            time.sleep(0.02)
        self.assertTrue(data["entries"][0]["killed"])
        self.assertEqual(self.term(op="kill")[1]["error"], "nothing_running")

    def test_long_output_is_cut_and_kept_behind_a_link(self) -> None:
        self.start()
        entry = self.run_cmd("i=0; while [ $i -lt 9000 ]; do echo satir$i; i=$((i+1)); done")
        self.assertTrue(entry["cut"])
        self.assertLessEqual(len(entry["out"]), 60_000)
        url = self.api(f"termout?id={entry['id']}", None, self.token)[1]["url"]
        text = self.req(url.removeprefix("https://qbot.example.net"))[2].decode()
        self.assertIn("satir0\n", text)
        self.assertIn("satir8999", text)
        self.assertEqual(self.api("termout?id=99", None, self.token)[0], 404)

    def test_idle_session_closes(self) -> None:
        self.start()
        sess = self.router._terminal.get(0, ADMIN)
        assert sess is not None
        sess.last -= 3600
        self.assertEqual(self.term(op="run", cmd="touch olmadi")[1]["error"], "term_closed")
        self.assertFalse((self.base / "olmadi").exists())
        self.assertFalse(self.view()["open"])

    def test_completion(self) -> None:
        self.start()
        (self.base / "film iki.mkv").write_bytes(b"")
        (self.base / "seri1").mkdir()
        (self.base / "seri2").mkdir()
        (self.base / "state.json.bak").unlink(missing_ok=True)
        self.assertEqual(self.term(op="tab", cmd="ls su")[1], {"line": "ls sub/", "names": ["sub/"]})
        self.assertEqual(self.term(op="tab", cmd="ls s")[1]["names"], ["seri1/", "seri2/", "state.json", "sub/"])
        self.assertEqual(self.term(op="tab", cmd="ls se")[1]["line"], "ls seri")
        self.assertEqual(self.term(op="tab", cmd="ls yok/x")[1], {"line": "ls yok/x", "names": []})
        self.assertIn("uname", self.term(op="tab", cmd="unam")[1]["names"])
        self.assertEqual(self.term(op="tab", cmd="")[1]["names"], [])

    def test_settings_and_operators(self) -> None:
        self.assertEqual(self.term(op="set", idle=15, timeout=300)[0], 200)
        self.assertEqual((self.view()["idle"], self.view()["timeout"]), (15, 300))
        for bad in ({"idle": 7}, {"timeout": True}, {"timeout": 100000}):
            self.assertEqual(self.term(op="set", **bad)[0], 400)
        self.assertEqual(self.term(op="format")[0], 400)
        operator = self.login(OPERATOR)
        self.assertEqual(self.api("term", {"op": "open", "pin": self.PIN}, operator)[0], 403)
        self.assertEqual(self.api("pinset", {"pin": "123456"}, operator)[0], 403)

    def test_changing_the_pin_asks_for_the_present_one(self) -> None:
        self.assertEqual(self.api("pinset", {"pin": "123456"}, self.token)[0], 423)
        self.api("pin", {"pin": self.PIN}, self.token)
        for bad in ("12345", "abcdef", ""):
            self.assertEqual(self.api("pinset", {"pin": bad}, self.token)[0], 400)
        self.assertEqual(self.api("pinset", {"pin": "123456"}, self.token)[0], 200)
        self.start_with("123456")

    def start_with(self, pin: str) -> None:
        self.router._terminal.update_config(enabled=True)
        self.assertEqual(self.term(op="open", pin=self.PIN)[0], 403)
        self.assertEqual(self.term(op="open", pin=pin)[0], 200)


class SystemTests(MiniAppTests):
    """The System section: everything the chat can do there, done from the page."""

    PIN = "482913"
    DISK: dict[str, Any] = {"device": "/dev/sda", "model": "MQ04", "smart_supported": True, "passed": True, "self_test": True,
                            "conveyance_test": False, "spindown": True}

    def setUp(self) -> None:
        super().setUp()
        self.token = self.login()
        assert self.web.mini is not None
        self.web.mini._smart_devices = lambda: [dict(self.DISK), {"device": "/dev/sdb", "smart_supported": False}]

    def ok(self, name: str, body: Any = None) -> dict[str, Any]:
        code, data = self.api(name, body, self.token)
        self.assertEqual(code, 200, (name, body, data))
        return data

    def refused(self, name: str, body: Any, code: int, error: str) -> None:
        got, data = self.api(name, body, self.token)
        self.assertEqual((got, data["error"]), (code, error), (name, body))

    def section(self, name: str) -> dict[str, Any]:
        return dict(self.router._cfg_section(name))

    def wait(self, check: Any) -> None:
        for _ in range(150):
            if check():
                return
            time.sleep(0.02)
        self.fail("timed out")

    def fetch(self, url: str) -> tuple[int, dict[str, str], bytes]:
        return self.req(url.split("example.net", 1)[1] + "?dl")

    def test_admins_only(self) -> None:
        for uid in (USER, OPERATOR):
            token = self.login(uid)
            for method, name in MiniApp.ROUTES:
                if name in ("system", "syshub", "alerts", "services", "logs", "smart", "standby", "smartlog", "smartset", "speed", "speedlog",
                            "speedset", "traffic", "trafficset", "trafficreset", "wanset", "wanclear", "update", "channel", "opkg"):
                    self.assertEqual(self.api(name, None if method == "GET" else {}, token)[0], 403, (uid, name))

    def test_overview_and_alerts(self) -> None:
        data = self.ok("system")
        self.assertGreater(data["mem_total"], 0)
        self.assertTrue(all(d["total"] >= d["free"] for d in data["disks"]))
        self.assertIn("services", self.ok("syshub"))
        self.ok("alerts", {"on": False})
        self.assertIs(self.section("monitor")["enabled"], False)
        self.refused("alerts", {"on": "no"}, 400, "bad_request")

    def test_disk_test_is_followed_on_the_page(self) -> None:
        import threading
        gate, sent = threading.Event(), self.router._tg.sent if hasattr(self.router._tg, "sent") else []
        start = {"ok": True, "started_ts": time.time(), "started_str": "x", "est_minutes": 2, "est_finish_str": "y", "used_sat": False}
        snap = {"ok": True, "in_progress": False, "remaining_pct": None, "model": "MQ04", "serial": "S1", "health": "PASSED", "test_type": "Short offline",
                "test_status": "Completed without error", "test_lifetime_hours": "5", "test_lba": "-", "temp_c": 30, "power_on_hours": 5}

        def follow(device: str, info: Any) -> dict[str, Any]:
            gate.wait(5)
            return snap
        before = len(sent)
        with mock.patch("handlers.features.smart.start_smart_short_test", return_value=start), \
                mock.patch.object(self.router, "_smart_test_wait", follow), mock.patch.object(self.router, "_smart_action_allowed", return_value=True):
            self.refused("smart", {"dev": "/dev/sdb", "kind": "short"}, 400, "unsupported")
            self.refused("smart", {"dev": "/dev/sda", "kind": "conveyance"}, 400, "unsupported")
            self.refused("smart", {"dev": "/dev/sdz; rm", "kind": "short"}, 400, "bad_request")
            self.ok("smart", {"dev": "/dev/sda", "kind": "short"})
            self.wait(lambda: (self.ok("smart")["disks"][0]["test"] or {}).get("kind") == "short")
            self.refused("smart", {"dev": "/dev/sda", "kind": "short"}, 409, "busy")
            self.refused("standby", {"dev": "/dev/sda"}, 409, "busy")
            gate.set()
            self.wait(lambda: self.ok("smart")["disks"][0]["test"] is None)
        disk = self.ok("smart")["disks"][0]
        self.assertEqual((disk["last"]["health"], disk["error"], len(sent)), ("PASSED", "", before))   # nothing in the chat
        entry = self.ok("smartlog")["list"][0]
        self.assertIn("MQ04", entry["report"])
        self.assertNotIn("<", entry["report"])
        code, head, body = self.fetch(self.ok("smartlog", {"ts": entry["ts"]})["url"])
        self.assertEqual((code, body.decode()), (200, entry["report"]))
        self.assertIn("attachment", head["content-disposition"])
        self.refused("smartlog", {"ts": 1}, 404, "no_record")

    def test_a_test_that_cannot_start_says_why(self) -> None:
        with mock.patch("handlers.features.smart.start_smart_short_test", return_value={"ok": False, "error": "device busy"}), \
                mock.patch.object(self.router, "_smart_action_allowed", return_value=True):
            self.ok("smart", {"dev": "/dev/sda", "kind": "short"})
            self.wait(lambda: self.ok("smart")["disks"][0]["error"])
        self.assertEqual(self.ok("smart")["disks"][0]["error"], "device busy")

    def test_standby(self) -> None:
        with mock.patch("monitor.entware_ops.standby_disk", return_value=(True, "", "hdparm")) as sleep:
            self.ok("standby", {"dev": "/dev/sda"})
        sleep.assert_called_once_with("/dev/sda")
        with mock.patch("monitor.entware_ops.standby_disk", return_value=(False, "no tool", "")):
            self.refused("standby", {"dev": "/dev/sda"}, 409, "failed")
        self.refused("standby", {"dev": "/dev/sdb"}, 400, "unsupported")

    def test_scheduled_tests(self) -> None:
        self.ok("smartset", {"auto_enabled": True, "auto_frequency": "monthly", "auto_kind": "long", "auto_hour": 0, "auto_device": "/dev/sda"})
        got = self.ok("smartlog")["set"]
        self.assertEqual((got["auto_enabled"], got["auto_frequency"], got["auto_kind"], got["auto_hour"], got["auto_device"]),
                         (True, "monthly", "long", 0, "/dev/sda"))   # midnight stays midnight
        self.ok("speedset", {"auto_sources": ["ovh"], "auto_hour": 23, "history_keep": 5})
        self.assertEqual(self.ok("speed")["set"]["auto_sources"], ["ovh"])
        before = self.section("smart"), self.section("speedtest")
        for name, bad in (("smartset", {"auto_hour": 24}), ("smartset", {"auto_hour": True}), ("smartset", {"auto_device": "/dev/sdb"}),
                          ("smartset", {"history_keep": 0}), ("smartset", {"auto_enabled": True, "auto_kind": "x"}),
                          ("speedset", {"auto_sources": ["nope"]}), ("speedset", {"auto_sources": "ovh"}), ("speedset", {"history_keep": 201})):
            self.refused(name, bad, 400, "field")
        self.refused("speedset", {"auto_last_run": "x"}, 400, "bad_request")
        self.assertEqual((self.section("smart"), self.section("speedtest")), before)

    def test_midnight_schedule_runs_at_midnight(self) -> None:
        from datetime import datetime
        self.ok("speedset", {"auto_enabled": True, "auto_frequency": "daily", "auto_hour": 0})
        with mock.patch.object(self.router, "_run_bg") as run:
            self.router._speedtest_auto_tick(datetime(2026, 12, 24, 4, 0))
            run.assert_not_called()
            self.router._speedtest_auto_tick(datetime(2026, 12, 24, 0, 5))
            run.assert_called_once()

    def test_every_source_in_turn(self) -> None:
        def run(providers: list[dict[str, Any]], **_k: Any) -> dict[str, Any]:
            name = str(providers[0]["name"])
            if name == "OVH":
                return {"ok": False, "error": "down <b>"}
            return {"ok": True, "download_mbps": 50.0, "upload_mbps": 5.0, "ping_ms": 9.0, "bytes_up": 1, "server": name, "os": "", "scores": {"gaming": 2}, "error": ""}
        with mock.patch("monitor.speedtest.run_speedtest", run), mock.patch("handlers.miniapp.speed.SPEEDTEST_SOURCE_GAP_SEC", 0):
            self.ok("speed", {"src": "all"})
            self.wait(lambda: not self.ok("speed")["running"])
        data = self.ok("speed")
        self.assertEqual(len(data["history"]), len(data["sources"]) - 1)
        self.assertEqual(data["errors"], [{"source": "OVH", "error": "down <b>"}])
        rec = data["history"][0]
        self.assertEqual(rec["scores"], {"gaming": 2})
        self.assertEqual(self.fetch(self.ok("speedlog", {"when": rec["when"], "server": rec["server"]})["url"])[2].decode(), rec["report"])

    def test_traffic_and_outages(self) -> None:
        from core.traffic import TrafficMeter
        from core.wan_monitor import WanMonitor
        auto = mock.MagicMock()
        auto.traffic = TrafficMeter(self.state, self.qbt, enabled=False)
        auto.wan = WanMonitor(self.state, {"enabled": True})
        self.router._automation = auto
        self.assertIs(self.ok("traffic")["on"], False)
        self.ok("trafficset", {"monthly_cap_gb": 499.96, "cap_reset_day": 15, "cap_action": "turtle", "enabled": True})
        sec = self.section("traffic")
        self.assertEqual((sec["monthly_cap_gb"], sec["cap_reset_day"], sec["cap_action"], sec["enabled"]), (500.0, 15, "turtle", True))
        for bad in ({"monthly_cap_gb": -1}, {"monthly_cap_gb": True}, {"monthly_cap_gb": 1e9}, {"cap_reset_day": 29}, {"cap_action": "stop"}):
            self.refused("trafficset", bad, 400, "field")
        self.ok("trafficreset", {})
        self.ok("wanset", {"enabled": False})
        self.assertIs(self.section("wan_monitor")["enabled"], False)
        self.ok("wanclear", {})
        self.assertEqual(self.ok("traffic")["wan"]["list"], [])

    def test_logs(self) -> None:
        log = self.base / "qbot.log"
        log.write_text("2026-12-24 21:00:00 [INFO] qbot: started\n2026-12-24 21:00:01 [ERROR] qbot: broke\nTraceback <x>\n  File y\n", encoding="utf-8")
        self.router._log_file = log
        rows = self.ok("logs?src=qbot")["rows"]
        self.assertEqual([(r["t"], r["l"]) for r in rows], [("2026-12-24 21:00:00", 0), ("2026-12-24 21:00:01", 2)])
        self.assertIn("File y", rows[1]["m"])
        log.write_text("2026-12-24 21:00:00 [INFO] qbot.audit: AUDIT 2026-12-24 21:00:00 | uid=77 | app:pin-ok | ok | web\n", encoding="utf-8")
        said = self.ok("logs?src=qbot")["rows"][0]["m"]
        self.assertTrue(said.endswith(" | pin-ok | ok | web"), said)
        self.assertNotIn("uid=", said)
        log.write_text("2026-12-24 21:00:00 [INFO] qbot: started\n", encoding="utf-8")
        code, head, body = self.fetch(self.ok("logs", {"src": "qbot"})["url"])
        self.assertIn(b"started", body)
        self.assertIn("qBot_", head["content-disposition"])
        self.qbt.get_main_log = lambda **_k: [{"timestamp": 1766600000, "type": 4, "message": "warn"}]
        self.assertEqual(self.ok("logs?src=qbt")["rows"], [{"t": 1766600000, "l": 1, "m": "warn"}])

    def test_update_needs_the_pin_and_starts_once(self) -> None:
        r = self.router
        with mock.patch.object(r, "_fetch_latest_github_version", return_value=("v10.0.0", "")), \
                mock.patch.object(r, "_whats_new_items", return_value=[("10.0.0", ["New"])]):
            view = self.ok("update")
            self.assertEqual((view["newer"], view["latest"], view["notes"]), (True, "v10.0.0", [["10.0.0", ["New"]]]))
        self.assertEqual(set(self.ok("update?brief=1")), {"version", "error", "running"})
        self.refused("update", {"a": "nonsense"}, 400, "bad_request")
        self.refused("update", {"a": "update"}, 423, "pin")
        self.ok("pin", {"pin": self.PIN})
        with mock.patch.object(r, "_spawn_updater", return_value="") as spawn:
            with mock.patch.object(r, "_update_blocker", return_value="<b>needs git</b>"):
                self.assertEqual(self.api("update", {"a": "update"}, self.token), (409, {"error": "failed", "msg": "needs git"}))
            spawn.assert_not_called()   # and the claim was given back: the next try may start
            with mock.patch.object(r, "_update_blocker", return_value=""):
                self.ok("update", {"a": "update"})
                self.refused("update", {"a": "rollback"}, 409, "update_busy")
            spawn.assert_called_once_with(ADMIN, False)
        self.ok("channel", {"channel": "beta"})
        self.assertEqual(r._update_channel(), "beta")
        self.refused("channel", {"channel": "x"}, 400, "bad_request")

    def test_packages(self) -> None:
        found = {"supported": True, "ok": True, "error": "", "checked_at": "now", "packages": [{"name": "curl", "old": "1", "new": "2"}]}
        done = {"ok": True, "error": "", "upgraded": found["packages"], "remaining": [], "duration_sec": 3}
        with mock.patch("handlers.miniapp.updates.check_opkg_updates", return_value=found), \
                mock.patch("handlers.miniapp.updates.run_opkg_upgrade", return_value=done) as upgrade:
            self.refused("opkg", {"a": "upgrade"}, 423, "pin")
            self.ok("pin", {"pin": self.PIN})
            self.refused("opkg", {"a": "upgrade"}, 400, "bad_request")   # nothing was looked up yet
            self.ok("opkg", {"a": "check"})
            self.wait(lambda: not self.ok("opkg")["running"])
            self.assertEqual(self.ok("opkg")["found"]["packages"][0]["name"], "curl")
            self.ok("opkg", {"a": "upgrade"})
            self.wait(lambda: self.ok("opkg")["result"])
            upgrade.assert_called_once_with(found["packages"])
        lacking = [["python3-openssl"], ["python3-openssl"], []]
        with mock.patch("handlers.miniapp.updates.missing_packages", side_effect=lambda: lacking.pop(0) if len(lacking) > 1 else lacking[0]), \
                mock.patch("handlers.miniapp.updates.install_opkg_packages", return_value={"ok": True, "error": ""}) as install:
            self.assertEqual(self.ok("opkg")["missing"], ["python3-openssl"])
            self.ok("opkg", {"a": "deps"})
            self.wait(lambda: not self.ok("opkg")["running"])
            install.assert_called_once()
            self.assertEqual([p["name"] for p in self.ok("opkg")["result"]["upgraded"]], ["python3-openssl"])
            self.refused("opkg", {"a": "deps"}, 400, "bad_request")   # nothing is missing any more


class TorrentTests(MiniAppTests):
    """The Torrents section: one torrent, batches, search, categories, RSS and download settings."""

    PIN = "482913"

    def setUp(self) -> None:
        super().setUp()
        self.token = self.login()

    def ok(self, name: str, body: Any = None) -> dict[str, Any]:
        code, data = self.api(name, body, self.token)
        self.assertEqual(code, 200, (name, body, data))
        return data

    def refused(self, name: str, body: Any, code: int, error: str) -> None:
        got, data = self.api(name, body, self.token)
        self.assertEqual((got, data.get("error")), (code, error), (name, body))

    def called(self, name: str, body: dict[str, Any], method: str, *args: Any, **kwargs: Any) -> None:
        with mock.patch.object(self.qbt, method, create=True) as call:
            self.ok(name, body)
            call.assert_called_once_with(*args, **kwargs)

    def test_actions_on_one_torrent(self) -> None:
        for act, method in (("pause", "pause_torrents"), ("recheck", "recheck_torrents"), ("reannounce", "reannounce_torrents"),
                            ("top", "top_priority"), ("up", "increase_priority"), ("down", "decrease_priority"), ("bottom", "bottom_priority")):
            self.called("torrent", {"h": H1, "a": act}, method, H1)
        self.called("torrent", {"h": H1, "a": "force", "on": True}, "force_start_torrents", H1, value=True)
        self.called("torrent", {"h": H1, "a": "category", "c": "film"}, "set_category", H1, "film")
        self.called("torrent", {"h": H1, "a": "tag", "t": "yeni", "on": True}, "add_tags", H1, ["yeni"])
        self.called("torrent", {"h": H1, "a": "tag", "t": "iso", "on": False}, "remove_tags", H1, ["iso"])
        self.called("torrent", {"h": H1, "a": "rename", "name": " Yeni ad "}, "rename_torrent", H1, "Yeni ad")
        self.called("torrent", {"h": H1, "a": "move", "path": "/mnt/a"}, "set_location", H1, "/mnt/a")
        self.called("torrent", {"h": H1, "a": "limit", "dl": 512, "ul": 0}, "set_torrent_download_limit", H1, 512 * 1024)
        self.called("torrent", {"h": H1, "a": "files", "ids": [1], "q": 6}, "set_file_priority", H1, [1], 6)
        self.called("torrent", {"h": H1, "a": "files", "ids": "all", "q": 0}, "set_file_priority", H1, [0, 1, 2], 0)
        self.called("torrent", {"h": H1, "a": "ban", "peer": "1.2.3.4:6881"}, "ban_peers", ["1.2.3.4:6881"])
        for body, error in (({"a": "category", "c": "x"}, "bad_category"), ({"a": "tag", "t": "a,b", "on": True}, "field"), ({"a": "rename", "name": "a\nb"}, "field"),
                            ({"a": "rename", "name": ""}, "field"), ({"a": "move", "path": "rel"}, "field"), ({"a": "limit", "dl": -1, "ul": 0}, "field"),
                            ({"a": "limit", "dl": True, "ul": 0}, "field"), ({"a": "files", "ids": [7], "q": 1}, "bad_request"), ({"a": "again", "i": 9}, "bad_request"),
                            ({"a": "files", "ids": [1], "q": 3}, "bad_request"), ({"a": "ACTIONS"}, "bad_request")):
            self.refused("torrent", {"h": H1, **body}, 400, error)
        self.refused("torrent", {"h": H1, "a": "ban", "peer": "9.9.9.9:1"}, 404, "no_record")
        self.refused("torrent", {"h": "all", "a": "pause"}, 404, "gone")

    def test_public_trackers_and_repeated_announce(self) -> None:
        with mock.patch("handlers.miniapp.torrents.fetch_public_trackers", return_value=(["udp://t.example:80/announce", "udp://new"], False)):
            self.called("torrent", {"h": H1, "a": "trackers"}, "add_trackers", H1, ["udp://new"])
        note = mock.MagicMock()
        self.router._notifier = note
        self.ok("torrent", {"h": H1, "a": "again", "i": 1})
        note.set_auto_reannounce.assert_called_once_with(H1, 600, 43200)
        self.ok("torrent", {"h": H1, "a": "again", "i": -1})
        note.cancel_auto_reannounce.assert_called_once_with(H1)

    def test_what_a_reader_sees(self) -> None:
        self.qbt.torrents[0]["magnet_uri"] = f"magnet:?xt=urn:btih:{H1}&tr=https%3A%2F%2Fpriv%2FPASSKEY"
        with mock.patch.object(self.qbt, "get_torrent_trackers", return_value=[{"url": "https://priv.example/PASSKEY/announce", "status": 2}]):
            self.assertEqual(self.ok(f"trackers?h={H1}")["list"][0]["n"], "priv.example")
        self.assertIn("PASSKEY", self.ok(f"torrent?h={H1}")["magnet"])
        self.token = self.login(USER)
        self.assertNotIn("PASSKEY", self.ok(f"torrent?h={H1}")["magnet"])
        self.refused(f"peers?h={H1}", None, 403, "forbidden")
        for name in ("batch", "tdl", "limits", "search", "pick", "categories", "rss", "sched", "dlset", "qprof", "engines", "indexer"):
            self.refused(name, {"h": H1}, 403, "forbidden")
        self.token = self.login(OPERATOR)
        self.assertNotIn("sched", self.ok("limits"))
        for name in ("categories", "rss", "sched", "dlset", "qprof", "engines", "indexer", "askanswer"):
            self.refused(name, {}, 403, "forbidden")

    def test_export_and_file_link(self) -> None:
        self.qbt.torrents[0]["name"] = "Şarkı/2026"
        url = self.ok("export", {"h": H1})["url"]
        code, head, body = self.req(url.split("example.net", 1)[1] + "?dl")
        self.assertEqual((code, body), (200, self.qbt.export_torrent(H1)))
        self.assertIn(quote("Şarkı_2026.torrent"), head["content-disposition"])
        (self.base / "ubuntu" / "sample").mkdir(parents=True)
        film = self.base / "ubuntu" / "sample" / "sample.mkv"
        film.write_bytes(b"x")
        url = self.ok("tdl", {"h": H1, "i": 1})["url"]
        self.assertEqual(verify_download_token("k" * 40, url.rsplit("/", 1)[1], time.time()), str(film.resolve()))
        for index in (0, 2, 99, None):   # unfinished, missing, unknown
            self.refused("tdl", {"h": H1, "i": index}, 404, "no_file")

    def test_batches(self) -> None:
        from tests.test_router_crawl import H2, H3
        self.called("batch", {"a": "pause", "of": "all"}, "pause_torrents", "all")
        self.called("batch", {"a": "pause", "of": "done"}, "pause_torrents", [H2])
        self.called("batch", {"a": "category", "of": [H1, H3, "f" * 40], "to": "film"}, "set_category", [H1, H3], "film")
        self.assertEqual(self.ok("batch", {"a": "recheck", "of": "err"})["count"], 0)
        self.refused("batch", {"a": "delete", "of": "all"}, 400, "bad_request")
        self.refused("batch", {"a": "delete", "of": [H1], "files": True}, 423, "pin")
        self.called("batch", {"a": "delete", "of": [H1]}, "delete_torrents", [H1], delete_files=False)
        self.refused("batch", {"a": "pause", "of": "everything"}, 400, "bad_request")

    def test_search_keeps_the_links_to_itself(self) -> None:
        hits = {"results": [{"title": "A", "magnet": "", "link": "http://192.168.1.9:9696/dl?apikey=SECRET", "size": 1, "seeders": 2, "source": "Prowlarr"}],
                "elapsed_sec": 0.1}
        with mock.patch("handlers.miniapp.finder.search_torrents", return_value=hits):
            found = self.ok("search", {"q": "ubuntu"})
        self.assertNotIn("SECRET", json.dumps(found))
        got = self.ok("pick", {"sid": found["sid"], "i": 0})
        self.assertNotIn("SECRET", json.dumps(got))
        with mock.patch.object(self.qbt, "add_magnet", create=True, return_value=True) as add:
            self.ok("prepadd", {"id": got["id"]})
            self.assertIn("SECRET", add.call_args.kwargs["urls"])
        self.refused("pick", {"sid": found["sid"], "i": 1}, 404, "search_gone")

    def test_a_search_goes_on_when_the_page_is_cut_off(self) -> None:
        import threading
        gate = threading.Event()

        def slow(_q: str, on_done: Any = None, **_k: Any) -> dict[str, Any]:
            on_done(1, 3)
            gate.wait(10)
            return {"results": [{"title": "A", "magnet": "magnet:?xt=urn:btih:" + "a" * 40, "seeders": 2}], "elapsed_sec": 9.0}
        with mock.patch("handlers.miniapp.finder.search_torrents", slow):
            got = self.ok("search", {"q": "ubuntu"})
            self.assertEqual((got["running"], got["done"], got["of"]), (True, 1, 3))
            self.assertEqual(self.ok("search", {"q": "ubuntu"})["id"], got["id"])   # asked again: the same search
            self.refused("search", {"q": "fedora"}, 409, "busy")
            gate.set()
            out = self.ok(f"search?id={got['id']}")
        self.assertEqual([x["n"] for x in out["list"]], ["A"])
        self.refused("search?id=nope", None, 404, "search_gone")
        with mock.patch("handlers.miniapp.finder.search_torrents", side_effect=RuntimeError("x")):
            self.refused("search", {"q": "ubuntu"}, 502, "failed")

    def test_a_request_sent_twice_is_carried_out_once(self) -> None:
        with mock.patch.object(type(self.web.server.mini), "_alt", autospec=True, return_value={"alt": True}) as work:
            heads = {"X-Once": "abcdef0123456789"}
            for _ in range(2):
                code, head, _body = self.req("/app/api/alt", {"on": True}, self.token, heads)
                self.assertEqual((code, head["x-run"]), (200, self.web.server.mini.boot))
            self.assertEqual(work.call_count, 1)
            self.req("/app/api/alt", {"on": True}, self.token, {"X-Once": "bbbbbb0123456789"})
            self.assertEqual(work.call_count, 2)

    def test_engines_and_indexer(self) -> None:
        self.assertEqual([e["c"] for e in self.ok("engines", {"list": ["yts", "qbt"]})["list"] if e["on"]], ["qbt", "yts"])
        self.refused("engines", {"list": []}, 400, "bad_request")
        self.refused("engines", {"list": ["indexer"]}, 400, "bad_request")
        good = {"kind": "jackett", "url": "http://192.168.1.10:9117", "key": "k" * 32, "cats": [5000, 2000]}
        self.refused("indexer", {**good, "key": ""}, 400, "field")
        self.refused("indexer", {**good, "url": "ftp://x"}, 400, "field")
        data = self.ok("indexer", good)
        self.assertEqual((data["indexer"]["ready"], data["indexer"]["key"], data["indexer"]["cats"]), (True, True, [2000, 5000]))
        self.assertNotIn("k" * 32, json.dumps(data))
        self.assertIn("k" * 32, self.router._secrets)
        self.ok("indexer", {**good, "key": ""})   # the stored key stays
        self.assertFalse(self.ok("indexer", {"clear": True})["indexer"]["ready"])

    def test_categories_and_rss(self) -> None:
        self.called("categories", {"a": "add", "name": "Dizi", "path": "/mnt/dizi"}, "create_category", "Dizi", "/mnt/dizi")
        self.called("categories", {"a": "edit", "name": "film", "path": ""}, "edit_category", "film", "")
        self.called("categories", {"a": "delete", "name": "film"}, "remove_categories", ["film"])
        for body in ({"a": "add", "name": "film"}, {"a": "add", "name": ""}, {"a": "add", "name": "x", "path": "rel"}, {"a": "add", "name": "a//b"}):
            self.refused("categories", body, 400, "field")
        data = self.ok("rss")
        self.assertEqual((data["feeds"][0]["path"], data["feeds"][0]["last"], data["rules"][0]["must"]), ("Linux", ["Ubuntu 1080p"], "1080p"))
        feed = "https://example.org/rss"
        self.called("rss", {"a": "feedadd", "url": feed, "name": "Yeni"}, "add_rss_feed", url=feed, path="Yeni")
        self.refused("rss", {"a": "feedadd", "url": "file:///x"}, 400, "field")
        self.called("rss", {"a": "feeddel", "path": "Linux"}, "remove_rss_item", "Linux")
        self.refused("rss", {"a": "feeddel", "path": "nope"}, 404, "no_record")
        rule = {"a": "rule", "old": "Dizi", "name": "Dizi", "must": "720p", "mnot": "CAM", "cat": "film", "feeds": [feed]}
        self.called("rss", rule, "set_rss_rule", "Dizi", {"enabled": True, "mustContain": "720p", "mustNotContain": "CAM", "affectedFeeds": [feed], "assignedCategory": "film"})
        self.called("rss", {**rule, "name": "Yeni"}, "remove_rss_rule", "Dizi")   # renamed
        self.refused("rss", {**rule, "old": ""}, 400, "field")                    # would replace another rule
        self.refused("rss", {**rule, "feeds": []}, 400, "field")
        self.called("rss", {"a": "ruleon", "name": "Dizi", "on": False}, "set_rss_rule", "Dizi", {"enabled": False, "mustContain": "1080p", "affectedFeeds": [feed]})
        self.assertEqual(self.ok("rsstest", {"must": "ubuntu", "mnot": ""}), {"hits": ["Ubuntu 1080p"], "count": 1, "total": 1})

    def test_download_settings(self) -> None:
        self.called("limits", {"dl": 2048, "ul": 0}, "set_global_download_limit", 2048 * 1024)
        self.refused("limits", {"dl": "1", "ul": 0}, 400, "field")
        self.ok("sched", {"enabled": True, "night_start": "23:30", "night_dl_limit_kb": 0, "day_modes": ["window"] * 5 + ["night"] * 2})
        sec = self.router._cfg_section("scheduler")
        self.assertEqual((sec["enabled"], sec["night_start"], sec["day_modes"][6]), (True, "23:30", "night"))
        for bad in ({"night_start": "24:00"}, {"day_modes": ["window"]}, {"day_dl_limit_kb": -5}, {"enabled": 1}):
            self.refused("sched", bad, 400, "field")
        self.ok("dlset", {"path": "/mnt/x", "hours": 72, "autopause": True})
        bot = self.router._cfg_section("bot")
        self.assertEqual((bot["seed_target_hours"], bot["notify_on_seed_target"], bot["auto_pause_on_seed_target"]), (72, True, True))
        for bad in ({"path": "rel"}, {"hours": -1}, {"hours": 1.5}, {"autopause": "x"}):
            self.refused("dlset", bad, 400, "field")
        data = self.ok("qprof")
        self.assertEqual(len(data["list"]), 3)
        with mock.patch.object(self.qbt, "set_preferences", create=True) as save:
            self.ok("qprof", {"id": "low"})
            save.assert_called_once()
        self.refused("qprof", {"id": "x"}, 400, "bad_request")


class FileTests(MiniAppTests):
    """The File Manager section."""

    def setUp(self) -> None:
        super().setUp()
        self.token, self.dir = self.login(), str(self.base.resolve())
        self.storages = mock.patch.object(self.router, "_fm_storages", return_value=[
            {"path": self.dir, "vol_label": "Disk", "total": 100, "used": 40, "free": 60}])
        self.storages.start()
        self.addCleanup(self.storages.stop)

    def ok(self, name: str, body: Any = None) -> dict[str, Any]:
        code, data = self.api(name, body, self.token)
        self.assertEqual(code, 200, (name, body, data))
        return data

    def failed(self, name: str, body: Any, reason: str) -> None:
        code, data = self.api(name, body, self.token)
        self.assertEqual((code >= 400, data.get("code") or data.get("error")), (True, reason), (name, body))

    def finish(self) -> dict[str, Any]:
        for _ in range(200):
            job = self.ok("filejob")
            if not job["running"]:
                return job
            time.sleep(0.02)
        self.fail("the job did not end")

    def test_admins_only(self) -> None:
        for uid in (USER, OPERATOR):
            token = self.login(uid)
            for method, name in [r for r in MiniApp.ROUTES if r[1].startswith(("file", "up", "trash", "drives")) and r[1] != "update"]:
                self.assertEqual(self.api(name, None if method == "GET" else {}, token)[0], 403, (uid, name))

    def test_drives_and_crumbs(self) -> None:
        drives = self.ok("drives")
        self.assertEqual((drives["list"][0]["n"], drives["save"], drives["root"], drives["trash"]), ("Disk", self.dir, False, 0))
        (self.base / "sub" / "alt").mkdir()
        self.assertEqual([c[0] for c in self.ok("files?path=" + quote(f"{self.dir}/sub/alt"))["crumbs"]], ["Disk", "sub", "alt"])
        self.failed("files?path=/etc", None, "not_allowed")

    def test_copy_and_move(self) -> None:
        (self.base / "sub" / "in").mkdir()
        (self.base / "sub" / "in" / "a.bin").write_bytes(b"x" * 3_000_000)
        (self.base / "hedef").mkdir()
        self.ok("filejob", {"a": "copy", "paths": [f"{self.dir}/sub", f"{self.dir}/film.mkv"], "dest": f"{self.dir}/hedef"})
        job = self.finish()
        self.assertEqual((job["ok"], job["errors"], job["done"], job["total"]), (2, [], 3_000_010, 3_000_010))
        self.assertEqual((self.base / "hedef" / "sub" / "in" / "a.bin").stat().st_size, 3_000_000)
        self.ok("filejob", {"a": "move", "paths": [f"{self.dir}/film.mkv", f"{self.dir}/sub"], "dest": f"{self.dir}/hedef"})
        self.assertEqual(sorted(e[1] for e in self.finish()["errors"]), ["exists", "exists"])
        self.assertTrue((self.base / "film.mkv").exists())
        self.ok("filejob", {"a": "copy", "paths": [f"{self.dir}/sub"], "dest": f"{self.dir}/sub/in"})
        self.assertEqual(self.finish()["errors"], [["sub", "inside_itself"]])
        self.failed("filejob", {"a": "copy", "paths": ["/etc/passwd"], "dest": "/etc"}, "not_allowed")
        self.ok("filejob", {"a": "copy", "paths": ["/etc/passwd"], "dest": self.dir})
        self.assertEqual(self.finish()["errors"], [["passwd", "not_allowed"]])
        for body in ({"a": "copy", "paths": []}, {"a": "x", "paths": ["/a"], "dest": self.dir}, {"a": "copy", "paths": ["rel"], "dest": self.dir}):
            self.failed("filejob", body, "bad_request")

    def test_a_stopped_copy_leaves_nothing(self) -> None:
        (self.base / "big.bin").write_bytes(b"x" * 5_000_000)
        assert self.web.mini is not None
        real = self.router._filemanager.copy

        def slow(path: str, dest: str, tick: Any) -> str:
            def stop_then(count: int) -> None:
                self.ok("filestop", {})
                tick(count)
            return real(path, dest, stop_then)
        with mock.patch.object(self.router._filemanager, "copy", slow):
            self.ok("filejob", {"a": "copy", "paths": [f"{self.dir}/big.bin"], "dest": f"{self.dir}/sub"})
            job = self.finish()
        self.assertEqual((job["cancelled"], job["ok"], list((self.base / "sub").iterdir())), (True, 0, []))

    def put(self, path: str, data: bytes) -> tuple[int, dict[str, Any]]:
        return self.api(path, data, self.token)

    def test_upload_in_pieces(self) -> None:
        data = bytes(range(256)) * 12000   # 3 MB: two pieces
        up = self.ok("upnew", {"dir": self.dir, "name": "Şarkı 1.bin", "size": len(data)})
        first = self.put(f"upchunk?id={up['id']}&at=0", data[:up["chunk"]])
        self.assertEqual(first, (200, {"at": up["chunk"]}))
        self.assertNotIn("upload", json.dumps(self.ok("files?path=" + quote(self.dir))["list"]))   # the piece is not shown
        self.assertEqual(self.put(f"upchunk?id={up['id']}&at=0", b"again"), (200, {"at": up["chunk"]}))   # a repeated piece changes nothing
        self.assertEqual(self.put(f"upchunk?id={up['id']}&at={up['chunk']}", data[up["chunk"]:])[1]["ok"], True)
        self.assertEqual((self.base / "Şarkı 1.bin").read_bytes(), data)
        self.assertEqual(self.ok("upnew", {"dir": self.dir, "name": "bos.txt", "size": 0})["ok"], True)
        self.failed("upnew", {"dir": self.dir, "name": "bos.txt", "size": 5}, "exists")
        self.failed("upnew", {"dir": self.dir, "name": "../x", "size": 5}, "invalid_name")
        self.failed("upnew", {"dir": "/etc", "name": "x", "size": 5}, "not_allowed")
        self.failed("upnew", {"dir": self.dir, "name": "dev", "size": 1 << 60}, "no_space")
        up = self.ok("upnew", {"dir": self.dir, "name": "y.bin", "size": 5})
        self.assertEqual(self.put(f"upchunk?id={up['id']}&at=0", b"123456")[0], 400)   # more than announced
        self.assertEqual(self.api("upstop", {"id": up["id"]}, self.login())[0], 200)
        self.assertEqual(self.put(f"upchunk?id={up['id']}&at=0", b"12345")[1]["error"], "upload_gone")
        self.assertEqual([p.name for p in self.base.iterdir() if "qbot-upload" in p.name], [])
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)   # refused by its announced size, before the body is read
        self.addCleanup(conn.close)
        conn.putrequest("POST", f"/app/api/upchunk?id={up['id']}&at=0")
        conn.putheader("Authorization", f"Bearer {self.token}")
        conn.putheader("Content-Length", str(3 << 20))
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)

    def test_places_of_abandoned_uploads_are_freed(self) -> None:
        old = [self.ok("upnew", {"dir": self.dir, "name": f"u{i}.bin", "size": 5})["id"] for i in range(4)]
        self.assertEqual(self.api("upnew", {"dir": self.dir, "name": "v.bin", "size": 5}, self.token)[0], 409)
        assert self.web.mini is not None
        self.web.mini._uploads[old[0]]["seen"] -= 200   # the app was closed in the middle of it
        self.ok("upnew", {"dir": self.dir, "name": "v.bin", "size": 5})
        self.assertEqual(self.put(f"upchunk?id={old[0]}&at=0", b"12345")[1]["error"], "upload_gone")
        self.assertEqual(self.put(f"upchunk?id={old[1]}&at=0", b"12345")[1]["ok"], True)

    def test_text_files(self) -> None:
        path = self.base / "ayar.conf"
        path.write_bytes("ad=çay\r\nb=1\r\n".encode())
        path.chmod(0o640)
        got = self.ok("filetext?path=" + quote(str(path)))
        self.ok("filetext", {"path": str(path), "text": "ad=kahve\nb=2\n", "stamp": got["stamp"]})
        self.assertEqual(path.read_bytes(), b"ad=kahve\r\nb=2\r\n")   # the line ends of the file stay
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.failed("filetext", {"path": str(path), "text": "x", "stamp": got["stamp"]}, "changed")
        (self.base / "a.bin").write_bytes(b"\x00\x01")
        self.failed("filetext?path=" + quote(f"{self.dir}/a.bin"), None, "not_text")
        (self.base / "b.log").write_bytes(b"x" * 300_000)
        self.failed("filetext?path=" + quote(f"{self.dir}/b.log"), None, "too_large")

    def test_properties_picture_and_links(self) -> None:
        import base64
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
        (self.base / "nokta.png").write_bytes(png)
        self.assertEqual(self.ok("fileprops?path=" + quote(f"{self.dir}/nokta.png"))["dims"], [1, 1])
        code, head, body = self.req(self.ok("fileview?path=" + quote(f"{self.dir}/nokta.png"))["src"])
        self.assertEqual((code, head["content-type"], body), (200, "image/png", png))
        self.assertTrue(head["content-disposition"].startswith("inline"))
        self.failed("fileview?path=" + quote(f"{self.dir}/yok.mp4"), None, "not_found")
        self.assertEqual(self.ok("fileprops?path=" + quote(f"{self.dir}/sub"))["files"], 0)
        self.assertEqual(self.ok("filelink", {"path": f"{self.dir}/film.mkv"})["lan"], "")
        with mock.patch.object(self.router._tg, "send_document_file", create=True) as send:
            self.ok("filesend", {"path": f"{self.dir}/film.mkv"})
            for _ in range(100):
                if send.called:
                    break
                time.sleep(0.02)
            self.assertEqual(send.call_args.args[:2], (ADMIN, f"{self.dir}/film.mkv"))

    def test_video_is_sent_in_parts(self) -> None:
        (self.base / "v.mp4").write_bytes(bytes(range(100)))
        src = self.ok("fileview?path=" + quote(f"{self.dir}/v.mp4"))["src"]
        for want, code, part, body in (("bytes=0-9", 206, "bytes 0-9/100", bytes(range(10))), ("bytes=90-", 206, "bytes 90-99/100", bytes(range(90, 100))),
                                       ("bytes=-5", 206, "bytes 95-99/100", bytes(range(95, 100))), ("bytes=100-", 416, "bytes */100", b""),
                                       ("items=1-2", 200, None, bytes(range(100)))):
            got, head, data = self.req(src, headers={"Range": want})
            self.assertEqual((got, head.get("content-range"), data), (code, part, body), want)
        self.assertEqual(self.req(src)[1]["content-type"], "video/mp4")
        plain = self.req(src.split("?")[0])[1]   # the same address without "play" is an ordinary download
        self.assertEqual((plain["content-type"], plain["content-disposition"][:10]), ("application/octet-stream", "attachment"))
        (self.base / "x.html").write_text("<script>1</script>")
        page = self.req(self.ok("fileview?path=" + quote(f"{self.dir}/x.html"))["src"])[1]   # never shown as a page of ours
        self.assertEqual((page["content-type"], page["content-disposition"][:10]), ("application/octet-stream", "attachment"))

    def test_trash(self) -> None:
        film = f"{self.dir}/film.mkv"
        self.assertEqual(self.ok("files", {"a": "trash", "paths": [film, f"{self.dir}/yok"]})["errors"], [["yok", "not_found"]])
        item = self.ok("trash")["list"][0]
        self.assertEqual((item["n"], item["from"]), ("film.mkv", self.dir))
        self.failed("trash", {"a": "purge", "path": f"{self.dir}/sub"}, "not_found")   # only what is in the trash
        self.assertEqual(self.ok("trash", {"a": "restore", "path": item["p"]})["dir"], self.dir)
        self.assertTrue((self.base / "film.mkv").exists())
        self.ok("files", {"a": "trash", "paths": [film, f"{self.dir}/sub"]})
        self.ok("trash", {"a": "purge", "path": self.ok("trash")["list"][0]["p"]})
        self.assertEqual(self.ok("trash", {"a": "empty"})["count"], 1)
        self.assertEqual(self.ok("trash")["list"], [])


class PageFilesTests(unittest.TestCase):
    def test_two_forms_never_share_a_name(self) -> None:
        """The second would answer for the first. A part that adds to a form keeps the old one ("const f=FORM.x")."""
        for folders in ((PAGE_DIR,), (PAGE_DIR, PAGE_DIR.parent / "webui")):
            code = "\n".join(p.read_text(encoding="utf-8") for d in folders for p in sorted((d / "js").glob("*.js")))
            names = re.findall(r"(?<![=\w])FORM\.(\w+)=(?!=)", code)
            twice = {n for n in names if names.count(n) > 1 and not re.search(rf"const \w+=FORM\.{n}\b", code)}
            self.assertEqual(twice, set())
            ids = re.findall(r'<form[^>]*\bid="([\w-]+)"', code)
            self.assertEqual({i for i in ids if ids.count(i) > 1}, set())

    def test_every_part_is_used_and_every_icon_exists(self) -> None:
        import re
        page = load_page()
        self.assertNotRegex(page, r"/\*@|<!--@")
        index = (PAGE_DIR / "index.html").read_text(encoding="utf-8")
        for path in [*(PAGE_DIR / "js").glob("*.js"), PAGE_DIR / "style.css", PAGE_DIR / "icons.svg"]:
            self.assertIn("@" + path.relative_to(PAGE_DIR).as_posix(), index)
        icons = set(re.findall(r'<symbol id="(\w+)"', page))
        used = {a or b for a, b in re.findall(r"I\('(\w+)'\)|(?:tile|em)\('(\w+)'", page)}
        self.assertEqual(used - icons, set())
        self.assertLess(len(page), 470_000)   # it comes (gzipped) from a small router over a phone connection


class PageLanguageTests(MiniAppTests):
    def test_every_language_has_every_text_with_its_placeholders(self) -> None:
        import re

        from core.i18n import SUPPORTED_LANGUAGES
        words = {code: json.loads((PAGE_DIR / "lang" / f"{code}.json").read_text(encoding="utf-8")) for code, _flag, _name in SUPPORTED_LANGUAGES if code != "tr"}
        page = load_page()
        used = {re.sub(r"\\\\(.)", r"\\1", m) for m in re.findall(r"\bT\('((?:[^'\\\\]|\\\\.)*)'", page)}
        self.assertGreater(len(used), 1000)
        for code, table in words.items():
            self.assertEqual(sorted(used - set(table)), [], code)
            self.assertEqual(set(table), set(words["en"]), code)
            for key, text in table.items():
                want = set(re.findall(r"\{\d\}", key))
                self.assertTrue(text.strip(), (code, key))
                self.assertNotRegex(text, r"[<>]", (code, key))
                for form in text.split("||"):
                    self.assertEqual(set(re.findall(r"\{\d\}", form)), want, (code, key))

    def test_no_turkish_text_is_left_outside_the_dictionary(self) -> None:
        import re
        for path in sorted((PAGE_DIR / "js").glob("*.js")):
            code = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
            rest = re.sub(r"\bT\('(?:[^'\\]|\\.)*'", "T(", code)
            self.assertEqual(re.findall(r"[^\n'`\"{}<>;]*[çğışÇĞİŞ][^\n'`\"{}<>;]*", rest), [], path.name)

    def test_words_and_session(self) -> None:
        self.assertEqual(self.api("words?l=tr")[1], {"lang": "tr", "words": {}})
        self.assertEqual(self.api("words?l=../../config")[1]["lang"], "en")
        self.assertEqual(self.api("words?l=ja")[1]["lang"], "ja")
        self.assertEqual(self.api("session")[0], 401)
        self.assertEqual(self.api("session", None, self.login(USER))[0], 200)


for _name in [n for n in dir(MiniAppTests) if n.startswith("test_")]:   # they ran in their own class already
    setattr(PageLanguageTests, _name, None)


class MenuButtonTests(unittest.TestCase):
    def test_button_is_set_and_given_back(self) -> None:
        router = mock.MagicMock()
        router._auth = AuthManager([ADMIN], [USER], operator_ids=[OPERATOR])
        router._state = StateStore(tmpdir() / "state.json")
        self.assertFalse(sync_menu_button(router, False, ""))
        router._tg.set_chat_menu_button.assert_not_called()
        with self.assertLogs("qbot.miniapp", "WARNING"):
            self.assertFalse(sync_menu_button(router, True, "http://192.168.1.1:7268"))
        self.assertTrue(sync_menu_button(router, True, "https://x.example/"))
        calls = router._tg.set_chat_menu_button.call_args_list
        self.assertEqual({c.args[0] for c in calls}, {ADMIN, OPERATOR, USER})
        self.assertEqual(calls[0].args[1]["web_app"]["url"], "https://x.example/app")
        sync_menu_button(router, False, "")
        self.assertEqual(router._tg.set_chat_menu_button.call_args.args[1], {"type": "commands"})


if __name__ == "__main__":
    unittest.main()
