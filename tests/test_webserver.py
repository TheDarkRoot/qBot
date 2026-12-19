"""Web File Manager: the security gates (auth, rate limit, CSRF, read-only) and the file API, end to end."""

from __future__ import annotations

import http.client
import logging
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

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
               "allow_write": self.allow_write, "session_ttl_min": 10, "max_login_attempts": 3}
        self.server = WebFileServer(cfg, fm, _LOG)
        self.assertTrue(self.server.start())
        assert self.server._httpd is not None
        self.port = self.server._httpd.server_address[1]

    def tearDown(self) -> None:
        self.server.shutdown()
        self._td.cleanup()

    # tiny HTTP client that tracks the session cookie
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

    def login(self, password: str | None = None) -> str:
        pw = self.PASSWORD if password is None else password
        body = f"password={quote(pw)}".encode()
        status, hdrs, _ = self.req("POST", "/login", body,
                                   {"Content-Type": "application/x-www-form-urlencoded"})
        cookie = hdrs.get("set-cookie", "")
        return cookie.split(";")[0] if "qbot_session=" in cookie else ""

    def csrf(self, cookie: str) -> str:
        _s, _h, body = self.req("GET", "/", cookie=cookie)
        text = body.decode("utf-8")
        marker = 'const CSRF="'
        i = text.index(marker) + len(marker)
        return text[i : text.index('"', i)]


class AuthTests(WebBase):
    def test_no_password_refuses_start(self) -> None:
        srv = WebFileServer({"password": "", "port": 0}, FileManager([self.root]), _LOG)
        self.assertFalse(srv.start())

    def test_root_requires_login(self) -> None:
        status, _h, body = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Sign in", body)          # the login page, not the app

    def test_api_requires_auth(self) -> None:
        status, _h, _b = self.req("GET", "/api/list?path=" + quote(self.root))
        self.assertEqual(status, 401)

    def test_wrong_password_then_lockout(self) -> None:
        for _ in range(3):
            self.assertEqual(self.login("nope"), "")      # bad password: no cookie
        status, _h, _b = self.req("POST", "/login", b"password=nope",
                                  {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 429)                      # locked out after max attempts

    def test_login_grants_access(self) -> None:
        cookie = self.login()
        self.assertTrue(cookie)
        status, _h, body = self.req("GET", "/", cookie=cookie)
        self.assertIn(b"qBot File Manager", body)
        self.assertIn(b"const CSRF=", body)


class ReadApiTests(WebBase):
    def test_list_and_download(self) -> None:
        cookie = self.login()
        status, _h, body = self.req("GET", "/api/list?path=" + quote(self.root), cookie=cookie)
        self.assertEqual(status, 200)
        names = {e["name"] for e in __import__("json").loads(body)["entries"]}
        self.assertEqual(names, {"a.txt", "sub"})
        status, _h, body = self.req("GET", "/api/download?path=" + quote(os.path.join(self.root, "a.txt")), cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body, b"hello")


class WriteApiTests(WebBase):
    def test_mutation_requires_csrf(self) -> None:
        cookie = self.login()
        body = f"path={quote(os.path.join(self.root, 'a.txt'))}&name=b.txt".encode()
        status, _h, _b = self.req("POST", "/api/rename", body,
                                  {"Content-Type": "application/x-www-form-urlencoded"}, cookie=cookie)
        self.assertEqual(status, 403)                      # no csrf token

    def test_rename_mkdir_delete(self) -> None:
        cookie = self.login()
        token = self.csrf(cookie)
        ct = {"Content-Type": "application/x-www-form-urlencoded"}
        # mkdir
        body = f"csrf={quote(token)}&path={quote(self.root)}&name=made".encode()
        status, _h, _b = self.req("POST", "/api/mkdir", body, ct, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "made")))
        # rename
        body = f"csrf={quote(token)}&path={quote(os.path.join(self.root, 'a.txt'))}&name=z.txt".encode()
        self.req("POST", "/api/rename", body, ct, cookie=cookie)
        self.assertTrue(os.path.exists(os.path.join(self.root, "z.txt")))
        # delete
        body = f"csrf={quote(token)}&path={quote(os.path.join(self.root, 'z.txt'))}&recursive=0".encode()
        self.req("POST", "/api/delete", body, ct, cookie=cookie)
        self.assertFalse(os.path.exists(os.path.join(self.root, "z.txt")))

    def test_upload(self) -> None:
        cookie = self.login()
        token = self.csrf(cookie)
        url = f"/api/upload?path={quote(self.root)}&csrf={quote(token)}"
        status, _h, _b = self.req("POST", url, b"uploaded-bytes", {"X-Filename": quote("new.bin")}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual((Path(self.root) / "new.bin").read_bytes(), b"uploaded-bytes")


class ReadOnlyTests(WebBase):
    allow_write = False

    def test_writes_blocked(self) -> None:
        cookie = self.login()
        token = self.csrf(cookie)
        body = f"csrf={quote(token)}&path={quote(self.root)}&name=made".encode()
        status, _h, _b = self.req("POST", "/api/mkdir", body,
                                  {"Content-Type": "application/x-www-form-urlencoded"}, cookie=cookie)
        self.assertEqual(status, 403)
        self.assertFalse(os.path.isdir(os.path.join(self.root, "made")))


class PathSafetyApiTests(WebBase):
    def test_outside_root_is_rejected(self) -> None:
        cookie = self.login()
        with TemporaryDirectory() as outside:
            status, _h, body = self.req("GET", "/api/list?path=" + quote(outside), cookie=cookie)
            self.assertEqual(status, 400)
            self.assertIn(b"not_allowed", body)


if __name__ == "__main__":
    unittest.main()
