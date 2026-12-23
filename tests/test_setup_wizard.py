"""Installer password capture and the setup wizard in Telegram."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import setup
from tests.helpers import bare_router


class TempPasswordCaptureTests(unittest.TestCase):
    def test_capture_from_log_text(self) -> None:
        log = ("qBittorrent v4.6.0\nThe WebUI administrator username is: admin\n"
               "A temporary password is provided for this session: Ab3@kZ9qLm\n")
        self.assertEqual(setup.capture_qbt_temp_password(log), "Ab3@kZ9qLm")

    def test_latest_password_wins(self) -> None:
        log = ("temporary password is provided for this session: OLDone\n"
               "...restart...\ntemporary password is provided for this session: NEWone\n")
        self.assertEqual(setup.capture_qbt_temp_password(log), "NEWone")

    def test_no_password(self) -> None:
        self.assertEqual(setup.capture_qbt_temp_password("nothing to see"), "")

    def test_discover_reads_newest_file(self) -> None:
        with TemporaryDirectory() as td:
            old = Path(td) / "old.log"
            new = Path(td) / "new.log"
            old.write_text("temporary password is provided for this session: OLD\n", encoding="utf-8")
            new.write_text("temporary password is provided for this session: NEW\n", encoding="utf-8")
            os.utime(old, (1000, 1000))
            os.utime(new, (2000, 2000))
            self.assertEqual(setup.discover_qbt_temp_password([old, new]), "NEW")


class SetupWizardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.r = bare_router()

    def _cbs(self, mk: dict) -> list[str]:
        return [b["callback_data"] for row in mk["inline_keyboard"] for b in row if "callback_data" in b]

    def test_panel_links_every_step(self) -> None:
        _t, mk = self.r._render_setup_panel()
        for target in ("ln:open", "cf:in:path", "cf:sec", "tf:m"):
            self.assertIn(target, self._cbs(mk))

    def test_save_path_step_reflects_config(self) -> None:
        self.r._cfg.setdefault("qbittorrent", {})["default_save_path"] = ""
        steps = {k: ok for ok, k, _ in self.r._setup_steps()}
        self.assertFalse(steps["setup_step_path"])
        self.r._cfg["qbittorrent"]["default_save_path"] = "/mnt/dl"
        steps = {k: ok for ok, k, _ in self.r._setup_steps()}
        self.assertTrue(steps["setup_step_path"])

    def test_cb_su_refreshes(self) -> None:
        with mock.patch.object(self.r, "_update_msg") as upd, mock.patch.object(self.r, "_ack"):
            ctx = mock.Mock(chat_id=100, msg_id=5, cb_id="cb")
            self.r._cb_su(ctx)
        self.assertTrue(upd.called)


if __name__ == "__main__":
    unittest.main()
