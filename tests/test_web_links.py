"""Download links and the live web server."""

from __future__ import annotations

import io
import logging
import os
import socket
import threading
import time
import unittest
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import core.webserver as ws
from core.filemanager import FileManager
from core.webserver import sign_download_token, verify_download_token
from tests import test_router_crawl as _RC
from tests.helpers import _cbs, full_router, tmpdir
from tests.test_fm_ui import FmUiBase


class TokenTests(unittest.TestCase):
    def test_roundtrip_and_failures(self) -> None:
        sec = "s3cr3t-value"
        tok = sign_download_token(sec, "/mnt/d/movie.mkv", int(time.time()) + 300)
        self.assertEqual(verify_download_token(sec, tok, time.time()), "/mnt/d/movie.mkv")
        self.assertIsNone(verify_download_token(sec, tok, time.time() + 400), "expired")
        self.assertIsNone(verify_download_token(sec, tok[:-3] + "zzz", time.time()), "tampered sig")
        self.assertIsNone(verify_download_token("other", tok, time.time()), "wrong secret")
        self.assertIsNone(verify_download_token(sec, "nodot", time.time()), "malformed")
        self.assertIsNone(verify_download_token("", tok, time.time()), "no secret")

    def test_path_cannot_be_swapped(self) -> None:
        sec = "k"
        tok = sign_download_token(sec, "/a/safe.txt", int(time.time()) + 60)
        payload, _, sig = tok.partition(".")
        forged = sign_download_token(sec, "/a/safe.txt", int(time.time()) + 60).split(".")[0]
        # a signature from one payload must not validate a different payload
        self.assertIsNone(verify_download_token(sec, f"{forged}XX.{sig}", time.time()))


class LinkButtonTests(FmUiBase):
    def _enable_web(self, **extra: object) -> None:
        web = {"enabled": True, "public_url": "https://box.keenetic.link", "link_ttl_min": 30}
        web.update(extra)
        self.r._cfg["web"] = web

    def test_link_button_hidden_without_config(self) -> None:
        self.r._cfg["web"] = {"enabled": False}
        _t, mk = self.r._fm_entry_menu(100, self._idx_of("a.txt"))
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row if "callback_data" in b]
        self.assertFalse(any(c.startswith("fm:lk:") for c in cbs))

    def test_link_button_shown_and_builds_url(self) -> None:
        self._enable_web()
        idx = self._idx_of("a.txt")
        _t, mk = self.r._fm_entry_menu(100, idx)
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row if "callback_data" in b]
        self.assertIn(f"fm:lk:{idx}", cbs)
        with mock.patch.object(self.r, "_update_msg") as upd:
            self.r._fm_make_link(100, 5, "cb", idx)
        shown = upd.call_args.args[2] if upd.call_args else ""
        self.assertIn("https://box.keenetic.link/d/", shown)
        secret = self.r._cfg["web"]["link_secret"]
        self.assertTrue(secret, "secret auto-generated and persisted")
        # the token embedded in the URL round-trips to the file's real path
        token = shown.split("/d/", 1)[1].split("<")[0].strip()
        self.assertEqual(verify_download_token(secret, token, time.time()),
                         self.r._fm_entry_at(100, idx).path)


class _Ctx:
    def __init__(self, chat_id: int, cb_id: str, msg_id: int = 0) -> None:
        self.chat_id = chat_id
        self.cb_id = cb_id
        self.msg_id = msg_id


class LargeFileDownloadTests(FmUiBase):
    """v2.43.0 (D1): files >= 50 MB are NEVER pushed through Telegram (it locked the router). They are offered
    as a download link instead; sub-threshold files are sent in the background."""

    def test_large_file_not_sent_via_telegram(self) -> None:
        big = Path(self.root) / "big.bin"
        big.write_bytes(b"x" * 1000)
        self.r._fm_load(100, self.root)
        idx = self._idx_of("big.bin")
        self.r._run_bg = lambda fn, *a, **k: fn(*a)
        with mock.patch("handlers.features.filemanager.FM_MAX_DOWNLOAD", 100):
            self.r._fm_download(_Ctx(100, "cb", 5), idx)
        self.assertEqual(self.r._tg.docs, [], "a big file is offered as a link, never uploaded")

    def test_small_file_sent_in_background(self) -> None:
        small = Path(self.root) / "small.bin"
        small.write_bytes(b"z" * 40)
        self.r._fm_load(100, self.root)
        idx = self._idx_of("small.bin")
        self.r._run_bg = lambda fn, *a, **k: fn(*a)
        with mock.patch("handlers.features.filemanager.FM_MAX_DOWNLOAD", 100):
            self.r._fm_download(_Ctx(100, "cb", 5), idx)
        self.assertEqual(len(self.r._tg.docs), 1)
        self.assertEqual(self.r._tg.docs[0]["content"], b"z" * 40)


class WebLinksPanelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = full_router()
        self.r._audit = mock.Mock()   # must not write into the repository folder
        self.r._update_msg = lambda *a, **k: None

    def test_render_has_all_controls(self) -> None:
        _t, mk = self.r._render_web_links()
        cbs = _cbs(mk)
        for cb in ("cf:web:tg", "cf:web:app", "cf:in:web_pass", "cf:in:web_wan", "cf:in:web_lan"):
            self.assertIn(cb, cbs)

    def test_enable_requires_password(self) -> None:
        self.r._settings.save({("web", "password"): "", ("web", "enabled"): False})
        self.r._ack = lambda *a, **k: None
        self.r._cf_web("tg", "cb", 7, 2, 7)
        self.assertFalse(self.r._web_cfg().get("enabled"))   # not enabled without a password

    def test_enable_after_password(self) -> None:
        self.r._settings.save({("web", "password"): "secret", ("web", "enabled"): False})
        self.r._ack = lambda *a, **k: None
        self.r._cf_web("tg", "cb", 7, 2, 7)
        self.assertTrue(self.r._web_cfg().get("enabled"))

    def test_mini_app_switch(self) -> None:
        said: list[Any] = []
        self.r._ack = lambda _cb, text=None, alert=False: said.append((text, alert))
        self.r._run_bg = lambda fn, *a: fn(*a)
        self.r._sync_app_button = mock.Mock()
        self.r._settings.save({("web", "enabled"): True, ("web", "password"): "x", ("web", "public_url"): "", ("web", "mini_app"): False})
        self.r._cf_web("app", "cb", 7, 2, 7)
        self.assertEqual(said.pop(), (self.r._tr.t("web_app_needs"), True))
        self.assertFalse(self.r._web_cfg().get("mini_app"))
        self.r._settings.save({("web", "public_url"): "https://qbot.example.net"})
        self.r._cf_web("app", "cb", 7, 2, 7)
        self.assertTrue(self.r._web_cfg()["mini_app"])
        self.r._sync_app_button.assert_called_once_with()
        self.r._cf_web("app", "cb", 7, 2, 7)
        self.assertFalse(self.r._web_cfg()["mini_app"])

    def test_url_validation_and_save(self) -> None:
        self.assertTrue(self.r._input_web_wan(7, 7, "https://qbot.example.keenetic.pro/"))
        self.assertEqual(self.r._web_cfg().get("public_url"), "https://qbot.example.keenetic.pro")
        self.r._input_web_lan(7, 7, "http://192.168.1.1:7268")
        self.assertEqual(self.r._web_cfg().get("lan_url"), "http://192.168.1.1:7268")
        with self.assertRaises(ValueError):
            self.r._input_web_wan(7, 7, "ftp://nope")


class FolderLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = full_router()
        self.r._fm_enabled = True
        self.d = tmpdir()
        (self.d / "sub").mkdir()
        (self.d / "sub" / "a.txt").write_text("hi")
        self.r._filemanager = FileManager(roots=[str(self.d)], allow_write=True)
        self.r._fm_get(7)["dir"] = str(self.d)
        self.r._fm_load(7, str(self.d))
        # enable links
        self.r._settings.save({("web", "enabled"): True, ("web", "password"): "x",
                               ("web", "public_url"): "https://ex.keenetic.pro", ("web", "link_secret"): "s" * 40})

    def test_folder_shows_link_button(self) -> None:
        idx = next(i for i, e in enumerate(self.r._fm_get(7)["entries"]) if e.name == "sub")
        _t, mk = self.r._fm_entry_menu(7, idx)
        self.assertIn(f"fm:lk:{idx}", _cbs(mk))

    def test_folder_link_renders_zip_title(self) -> None:
        idx = next(i for i, e in enumerate(self.r._fm_get(7)["entries"]) if e.name == "sub")
        cap = {}
        self.r._update_msg = lambda c, m, text, reply_markup=None, **k: cap.update(text=text)
        self.r._ack = lambda *a, **k: None
        self.r._fm_make_link(7, 2, "cb", idx)
        self.assertIn("zip", cap["text"].lower())


class WebPanelFlowTests(_RC.FullServicesCrawlTests):
    """Only the flow below; the inherited crawls already run in their own class."""

    def _type(self, field: str, text: str) -> str:
        self.press(f"cf:in:{field}")
        self.r.handle_update(self._message(text))
        return self.tg.out[-1]["text"]

    def press(self, data: str) -> None:
        self.r._handle_callback({"id": "c", "from": {"id": _RC.ADMIN}, "data": data,
                                 "message": {"message_id": 5, "chat": {"id": 100, "type": "private"}}})

    def test_answers_return_to_the_links_panel(self) -> None:
        for field, value in (("web_pass", "Parola123!"), ("web_wan", "qbot.example.keenetic.pro"), ("web_lan", "192.168.1.1")):
            text = self._type(field, value)
            self.assertIn("🔗", text)
            self.assertIn("✅", text)
        web = self.r._web_cfg()
        self.assertEqual((web["password"], web["public_url"], web["lan_url"]),
                         ("Parola123!", "https://qbot.example.keenetic.pro", "http://192.168.1.1:7268"))
        self.assertIn("🔗", self._type("web_wan", "not an address"))
        self.assertEqual(self.r._web_cfg()["public_url"], web["public_url"])


for _name in [n for n in dir(_RC.FullServicesCrawlTests) if n.startswith("test_")]:
    setattr(WebPanelFlowTests, _name, None)


_LOG = logging.getLogger("qbot.test.web")


class _Local(unittest.TestCase):
    """A real HTTP server on loopback; proxies are switched off so requests reach it directly."""

    def serve(self, handler: type[BaseHTTPRequestHandler]) -> int:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        srv.daemon_threads = True
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"})
        env.start()
        self.addCleanup(env.stop)


class WebControllerTests(_Local):
    def setUp(self) -> None:
        super().setUp()
        self.root = os.path.realpath(tmpdir())
        os.makedirs(f"{self.root}/film")
        with open(f"{self.root}/film/a.txt", "w", encoding="utf-8") as fh:
            fh.write("hello")
        os.symlink("/etc/hostname", f"{self.root}/film/link")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.cfg = {"enabled": False, "password": "pw", "host": "127.0.0.1", "port": self.port, "link_secret": "",
                    "lan_url": f"http://192.168.1.1:{self.port}"}
        self.saved: list[str] = []

        def save(secret: str) -> None:
            self.saved.append(secret)
            self.cfg["link_secret"] = secret
        self.ctl = ws.WebController(lambda: dict(self.cfg), FileManager([self.root]), _LOG, save)
        self.addCleanup(self.ctl.join, 5)
        # 127.0.0.2 stands in for the router's own LAN address, which this machine does not have.
        lan = mock.patch.object(ws, "lan_bind_address", lambda cfg, port: ("127.0.0.2", self.port))
        lan.start()
        self.addCleanup(lan.stop)

    def get(self, host: str, path: str) -> bytes:
        with urllib.request.urlopen(f"http://{host}:{self.port}{path}", timeout=5) as resp:
            return resp.read()

    def test_starts_live_on_both_addresses_and_stops(self) -> None:
        self.assertFalse(self.ctl.apply())
        self.cfg["enabled"] = True
        self.assertTrue(self.ctl.apply())
        self.assertEqual(len(self.saved), 1)
        token = ws.sign_download_token(self.saved[0], f"{self.root}/film", int(time.time()) + 60)
        for host in ("127.0.0.1", "127.0.0.2"):
            with zipfile.ZipFile(io.BytesIO(self.get(host, f"/d/{token}"))) as zf:
                self.assertEqual(zf.namelist(), ["film/a.txt"])   # the link to /etc/hostname is not followed
        self.assertTrue(self.ctl.apply())   # a restart can bind the same port again
        self.cfg["enabled"] = False
        self.assertFalse(self.ctl.apply())
        with self.assertRaises(OSError):
            self.get("127.0.0.1", "/")


class LanAddressTests(unittest.TestCase):
    def test_only_private_addresses_are_opened(self) -> None:
        good = ws.lan_bind_address({"lan_url": "http://192.168.1.1:7268"}, 1)
        self.assertEqual(good, ("192.168.1.1", 7268))
        for url in ("", "http://8.8.8.8:7268", "http://0.0.0.0:7268", "http://127.0.0.1", "http://router.local", "http://192.168.1.1:x"):
            self.assertIsNone(ws.lan_bind_address({"lan_url": url}, 7268), url)


if __name__ == "__main__":
    unittest.main()
