"""v2.34.4: the installer/setup learns about Transmission (discovery, login, the optional dual step)."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import setup


class ParseTransmissionTests(unittest.TestCase):
    def test_parse_reads_port_user_auth(self) -> None:
        text = json.dumps({"rpc-port": 9191, "rpc-username": "bob", "rpc-authentication-required": True})
        out = setup.parse_transmission_settings(text)
        self.assertEqual(out["url"], "http://127.0.0.1:9191/transmission/rpc")
        self.assertEqual(out["username"], "bob")
        self.assertTrue(out["auth_required"])

    def test_parse_defaults_and_bad_json(self) -> None:
        self.assertEqual(setup.parse_transmission_settings("{}")["url"], "http://127.0.0.1:9091/transmission/rpc")
        self.assertEqual(setup.parse_transmission_settings("not json")["url"], "")

    def test_discover_reads_settings_file(self) -> None:
        with TemporaryDirectory() as d:
            conf = Path(d) / "settings.json"
            conf.write_text(json.dumps({"rpc-port": 9393}), encoding="utf-8")
            info = setup.discover_transmission(candidates=[conf])
            self.assertEqual(info["url"], "http://127.0.0.1:9393/transmission/rpc")
            self.assertEqual(info["conf"], str(conf))


class _FakeTr:
    """Stand-in for TransmissionClient: accepts one password, raises auth otherwise, 'down' for a bad url."""
    good_pw = "sekret"

    def __init__(self, base_url: str, username: str = "", password: str = "", **kw: Any) -> None:
        self.url, self.password = base_url, password

    def login(self) -> None:
        if "bad" in self.url:
            raise setup.QBittorrentError("connection refused")
        if self.password != self.good_pw:
            raise setup.QBittorrentAuthError("401")

    def get_app_version(self) -> str:
        return "4.0.5"


class TransmissionLoginTests(unittest.TestCase):
    def setUp(self) -> None:
        import api.transmission as T
        self._orig = T.TransmissionClient
        T.TransmissionClient = _FakeTr  # type: ignore[assignment,misc]

    def tearDown(self) -> None:
        import api.transmission as T
        T.TransmissionClient = self._orig  # type: ignore[misc]

    def test_login_ok(self) -> None:
        status, pw, ver = setup.try_transmission_login("http://127.0.0.1:9091/transmission/rpc", "", ["sekret"])
        self.assertEqual((status, pw, ver), ("ok", "sekret", "4.0.5"))

    def test_login_auth_fail(self) -> None:
        status, pw, _ver = setup.try_transmission_login("http://127.0.0.1:9091/transmission/rpc", "", ["wrong"])
        self.assertEqual(status, "auth")
        self.assertIsNone(pw)

    def test_login_down(self) -> None:
        status, _pw, _ver = setup.try_transmission_login("http://bad/rpc", "", ["sekret"])
        self.assertEqual(status, "down")


class StepTransmissionTests(unittest.TestCase):
    def test_declined_returns_none(self) -> None:
        os.environ["QBOT_TRANSMISSION"] = "n"
        try:
            self.assertIsNone(setup.step_transmission({"transmission": {}}))
        finally:
            del os.environ["QBOT_TRANSMISSION"]

    def test_enabled_writes_dual_backend(self) -> None:
        import api.transmission as T
        orig = T.TransmissionClient
        T.TransmissionClient = _FakeTr  # type: ignore[assignment,misc]
        os.environ["QBOT_TRANSMISSION"] = "1"
        os.environ["QBOT_TR_PASS"] = "sekret"
        try:
            result = setup.step_transmission({"transmission": {}})
        finally:
            T.TransmissionClient = orig  # type: ignore[misc]
            del os.environ["QBOT_TRANSMISSION"]
            del os.environ["QBOT_TR_PASS"]
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["password"], "sekret")
        self.assertEqual(result["version"], "4.0.5")


if __name__ == "__main__":
    unittest.main()
