"""The web server without an account in the WebUI: only signed links are answered (the WebUI: test_webui.py)."""

from __future__ import annotations

import http.client
import logging
import os
import socket
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.parse import quote

from core import webserver
from core.filemanager import FileManager
from core.webserver import WebFileServer

_LOG = logging.getLogger("qbot.test.web")
_LOG.setLevel(logging.CRITICAL)   # the "no password" test logs an expected error; keep test output clean


class WebBase(unittest.TestCase):
    PASSWORD = "s3cret-pw"
    allow_write = True

    def setUp(self) -> None:
        self._td = TemporaryDirectory()
        self.root = os.path.realpath(self._td.name)
        (Path(self.root) / "a.txt").write_text("hello", encoding="utf-8")
        (Path(self.root) / "sub").mkdir()
        fm = FileManager(roots=[self.root], allow_write=self.allow_write)
        cfg = {"password": self.PASSWORD, "host": "127.0.0.1", "port": 0,
               "allow_write": self.allow_write, "link_secret": "k" * 40}
        self.server = WebFileServer(cfg, fm, _LOG)
        self.assertTrue(self.server.start())
        assert self.server._httpd is not None
        self.port = self.server._httpd.server_address[1]

    def tearDown(self) -> None:
        self.server.shutdown()
        self._td.cleanup()

    def req(self, method: str, path: str, body: bytes = b"", headers: dict | None = None,
            cookie: str = "") -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = dict(headers or {})
        if cookie:
            h["Cookie"] = cookie
        conn.request(method, path, body=body, headers=h)
        resp = conn.getresponse()
        data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, hdrs, data


class HostileRequestTests(WebBase):
    def test_the_old_file_page_is_gone(self) -> None:
        for method, path in (("GET", "/"), ("GET", "/login"), ("POST", "/login"), ("GET", "/api/list?path=/"), ("POST", "/api/upload?path=/"), ("GET", "/ui/api/session")):
            self.assertEqual(self.req(method, path)[0], 404, path)

    def test_only_paths_inside_the_roots_are_served(self) -> None:
        def link(path: str) -> str:
            return "/d/" + quote(webserver.sign_download_token(self.server.link_secret, path, int(time.time()) + 60))
        self.assertEqual(self.req("GET", link(os.path.join(self.root, "a.txt")))[2], b"hello")
        self.assertEqual(self.req("GET", link("/etc/passwd"))[0], 400)
        self.assertEqual(self.req("GET", link(os.path.join(self.root, "none")))[0], 404)

    def test_odd_link_tokens(self) -> None:
        for token in (quote("ş.ş"), "a.b", ".", "x" * 300):
            self.assertEqual(self.req("GET", "/d/" + token)[0], 403, token)

    def test_silent_connections_end(self) -> None:
        with mock.patch.object(webserver._Handler, "timeout", 0.3), socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(b"GET / HT")
            self.assertEqual(s.recv(100), b"")


if __name__ == "__main__":
    unittest.main()
