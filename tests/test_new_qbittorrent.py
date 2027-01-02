"""qBittorrent 5.2 and newer: another answer to the sign-in, keys for programs, more fields for a sharing limit. Also
where an operator may move a torrent, and the faults found in the last look over v2.48.0."""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock
from urllib.parse import parse_qsl

from api.qbittorrent import QBittorrentAuthError, QBittorrentClient, QBittorrentRefusedError
from core import shows, unpack
from core.notify_buttons import painted
from tests import test_miniapp as app
from tests.helpers import tmpdir

KEY = "qbt_" + "k" * 28


class NewQbt:
    """The parts of qBittorrent 5.3's web server that differ from older ones."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, dict[str, str]]] = []
        self.host_ok = True
        me = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                pass

            def answer(self, code: int, body: bytes = b"", cookie: str = "") -> None:
                self.send_response(code)
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def allowed(self) -> bool:
                return "QBT_SID_9080=ok" in self.headers.get("Cookie", "") or self.headers.get("Authorization") == f"Bearer {KEY}"

            def do_POST(self) -> None:
                form = dict(parse_qsl(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()))
                me.seen.append((self.path, form))
                if not me.host_ok:
                    self.answer(401, b"Unauthorized")
                elif self.path.endswith("/auth/login"):
                    right = form.get("password") == "right"
                    self.answer(204 if right else 401, b"" if right else b"Unauthorized", "QBT_SID_9080=ok; HttpOnly; path=/" if right else "")
                elif not self.allowed():
                    self.answer(403)
                elif self.path.endswith("/setShareLimits") and not {"shareLimitAction", "shareLimitsMode", "ratioLimit"} <= set(form):
                    self.answer(400)
                else:
                    self.answer(204)

            def do_GET(self) -> None:
                me.seen.append((self.path, {}))
                if not me.host_ok:
                    self.answer(401, b"Unauthorized")
                elif not self.allowed():
                    self.answer(403)
                else:
                    self.answer(200, b"2.16.2" if self.path.endswith("webapiVersion") else b"v5.3.2")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class NewQbtTests(unittest.TestCase):
    def setUp(self) -> None:
        self.qbt = NewQbt()
        self.addCleanup(self.qbt.close)

    def client(self, password: str) -> QBittorrentClient:
        return QBittorrentClient(self.qbt.url, "admin", password, timeout=5)

    def test_an_empty_answer_is_a_sign_in(self) -> None:
        q = self.client("right")
        q.login()
        self.assertEqual((q.get_app_version(), q.is_v5, q.login_pause()), ("v5.3.2", True, ("", 0)))
        q.set_share_limits("a" * 40, 1.5, 60)

    def test_a_wrong_password_pauses_the_sign_in(self) -> None:
        q = self.client("wrong")
        with self.assertLogs("qbot.api", "WARNING"), self.assertRaises(QBittorrentAuthError):
            q.login()
        self.assertEqual(q.login_pause()[0], "wrong_password")
        before = len(self.qbt.seen)
        with self.assertRaises(QBittorrentAuthError):
            q.login()
        self.assertEqual(len(self.qbt.seen), before)   # nothing more is asked: a ban would follow

    def test_a_refused_address_is_not_called_a_wrong_password(self) -> None:
        self.qbt.host_ok = False
        q = self.client("right")
        with self.assertRaises(QBittorrentRefusedError):
            q.login()
        self.assertEqual(q.login_pause(), ("", 0))

    def test_a_key_instead_of_the_password(self) -> None:
        q = self.client(KEY)
        self.assertEqual(q.get_app_version(), "v5.3.2")
        q.login()
        q.pause_torrents("a" * 40)
        self.assertEqual((q.is_v5, q.get_connection_info()["key"]), (True, True))
        self.assertFalse([p for p, _f in self.qbt.seen if p.endswith("/auth/login")])

    def test_a_wrong_key_is_not_tried_again_and_again(self) -> None:
        q = self.client("qbt_" + "x" * 28)
        with self.assertLogs("qbot.api", "WARNING"), self.assertRaises(QBittorrentAuthError):
            q.get_app_version()
        before = len(self.qbt.seen)
        for _ in range(3):
            with self.assertRaises(QBittorrentAuthError):
                q.get_app_version()
        self.assertEqual((len(self.qbt.seen), q.login_pause()[0]), (before, "wrong_password"))


class OperatorMoveTests(app.MiniAppTests):
    """An operator manages torrents; qBittorrent, which mostly runs as root, must not carry them into the system for one."""

    def setUp(self) -> None:
        super().setUp()
        self.disk = tmpdir()
        patch = mock.patch.object(self.router, "_fm_storages", return_value=[{"path": str(self.disk), "total": 1, "used": 0, "free": 1}])
        patch.start()
        self.addCleanup(patch.stop)
        self.moved = mock.MagicMock()
        for name, value in (("set_location", self.moved), ("get_categories", mock.MagicMock(return_value={}))):
            patch = mock.patch.object(self.qbt, name, value, create=True)
            patch.start()
            self.addCleanup(patch.stop)

    def move(self, who: int, path: str) -> Any:
        code, out = self.api("torrent", {"h": app.H1, "a": "move", "path": path}, self.login(who))
        return out.get("code") if code == 400 else code

    def test_in_the_app(self) -> None:
        for path in ("/etc", "/usr/bin/x", str(self.base.parent / "x" / ".." / ".." / ".." / "etc"), f"{self.disk}/../../etc"):
            self.assertEqual(self.move(app.OPERATOR, path), "not_allowed", path)
        self.moved.assert_not_called()
        for who, path in ((app.OPERATOR, f"{self.disk}/Films/New"), (app.ADMIN, "/etc")):   # the owner names any folder
            self.assertEqual(self.move(who, path), 200)
            self.moved.assert_called_with(app.H1, path)

    def test_a_link_out_of_the_disk(self) -> None:
        os.symlink("/etc", self.disk / "out")
        self.assertEqual(self.move(app.OPERATOR, f"{self.disk}/out"), "not_allowed")

    def test_in_the_chat(self) -> None:
        with mock.patch.object(self.router, "_find_by_short_hash", return_value={"hash": app.H1, "name": "x"}), \
                mock.patch.object(self.router, "render_torrent_manage", return_value=("panel", {})), mock.patch.object(self.router, "_update_msg") as shown:
            for who, path, done in ((app.OPERATOR, "/etc", False), (app.OPERATOR, str(self.disk), True), (app.ADMIN, "/etc", True)):
                self.moved.reset_mock()
                self.router._input_tm(who, "tm:move", 1, path, {"sh": "x", "flt": "all", "page": 0, "user_id": who}, False)
                self.assertEqual(self.moved.called, done, (who, path))
                self.assertEqual("⚠️" in shown.call_args.args[2], not done)


for _name in [n for n in dir(app.MiniAppTests) if n.startswith("test")]:   # its helpers, not its tests once more
    setattr(OperatorMoveTests, _name, None)


class SmallFaultTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "needs a shell")
    def test_a_program_that_says_a_lot_does_not_hang(self) -> None:
        folder = tmpdir()
        tool = folder / "7zz"
        tool.write_text('#!/bin/sh\ni=0; while [ $i -lt 4000 ]; do echo "ERROR: Dangerous link path was ignored : a/very/long/way/to/$i" >&2; i=$((i+1)); done\n'
                        'for a in "$@"; do case "$a" in -o*) echo x > "${a#-o}/a.txt";; esac; done\nexit 2\n', encoding="utf-8")
        tool.chmod(0o755)
        (folder / "x.7z").write_bytes(b"7z")
        start = time.monotonic()

        def tick(_n: int) -> None:
            if time.monotonic() - start > 40:
                raise TimeoutError
        with mock.patch.object(unpack, "program", return_value=str(tool)):
            made = unpack.unpack(str(folder / "x.7z"), str(folder), tick)
        self.assertEqual(os.path.basename(made), "a.txt")

    def test_series_without_a_connection(self) -> None:
        state = mock.MagicMock()
        state.get.return_value = None
        book, followed = shows.Shows(state, lambda: False), [{"id": "a", "name": "A Series"}]
        self.assertFalse(book.failed())
        with mock.patch.object(shows, "ask_json", side_effect=OSError("no network")):
            book.refresh(followed, {"a"})
        self.assertTrue(book.failed())
        self.assertFalse(book.busy)
        book.pick("a", 5)
        self.assertFalse(book.failed())   # the person did something: ask at once

    def test_colours_of_the_buttons(self) -> None:
        rows = [[{"text": "a", "callback_data": d}] for d in ("dc:f:x:all:0", "wn:clok", "rq:ok:1", "pa:7:ok", "fw:y:3", "fw:yd:3", "pa:7:no", "dt:x", "sm:cl")]
        given = {"inline_keyboard": [*rows, [{"text": "u", "url": "https://example.org"}]]}
        out = painted(given)
        assert out is not None
        self.assertEqual([r[0].get("style") for r in out["inline_keyboard"]], ["danger", "danger", "success", "success", "success", "danger", None, None, None, None])
        self.assertNotIn("style", given["inline_keyboard"][0][0])
        self.assertIsNone(painted(None))


if __name__ == "__main__":
    unittest.main()
