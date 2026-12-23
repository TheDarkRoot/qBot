"""Log downloads and Entware service output."""

from __future__ import annotations

import unittest
from typing import Any

from monitor.entware_ops import control_entware_service, list_entware_services
from tests.helpers import _cbs, full_router, tmpdir


def _t(h: str, seed_h: float = 50.0, progress: float = 1.0, uploaded: int = 5, **kw: Any) -> dict[str, Any]:
    t = {"hash": h, "name": "T-" + h[-2:], "size": 10, "progress": progress, "amount_left": 0 if progress >= 1 else 5,
         "state": "stalledUP", "seeding_time": int(seed_h * 3600), "time_active": int(seed_h * 3600) + 600,
         "added_on": 1_780_000_000, "last_activity": 0, "ratio": 0.5, "uploaded": uploaded,
         "dlspeed": 0, "upspeed": 0, "category": ""}
    t.update(kw)
    return t


class LogDownloadTests(unittest.TestCase):
    """Enh K: logs download as a file named by app and time."""

    def _router(self):
        from tests.helpers import bare_router
        r = bare_router()
        d = tmpdir()
        (d / "qbot.log").write_text("line one\nsecret-token hidden\nline three\n")
        r._log_file = d / "qbot.log"
        r._secrets = ["secret-token"]
        q = type("Q", (), {})()
        q.get_main_log = lambda last_known_id=-1: [{"timestamp": 1_790_000_000, "message": "qbt started"}]
        r._qbt = q
        return r

    def test_qbot_log_filename_and_content(self) -> None:
        r = self._router()
        r._send_log_file(7, "qbot")
        doc = r._tg.docs[-1]
        self.assertRegex(doc["filename"], r"^qBot_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}\.log$")
        self.assertIn(b"line one", doc["content"])
        self.assertNotIn(b"secret-token", doc["content"])   # secrets are redacted

    def test_qbt_log_filename(self) -> None:
        r = self._router()
        r._send_log_file(7, "qbt")
        doc = r._tg.docs[-1]
        self.assertTrue(doc["filename"].startswith("qBittorrent_"))
        self.assertIn(b"qbt started", doc["content"])

    def test_logs_markup_has_download_button(self) -> None:
        from tests.helpers import bare_router
        r = bare_router()
        q = type("Q", (), {})()
        q.get_main_log = lambda **k: []
        r._qbt = q
        r._log_file = None
        r._secrets = []
        _t, mk = r._render_logs("qbot")
        cbs = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertIn("lg:dl:qbot", cbs)


class LogsTests(unittest.TestCase):
    def test_two_download_buttons(self) -> None:
        r = full_router()
        _t, mk = r._render_logs("qbot")
        cbs = _cbs(mk)
        self.assertIn("lg:dl:qbot", cbs)
        self.assertIn("lg:dl:qbt", cbs)


class ServiceOutputTests(unittest.TestCase):
    def test_terminal_colours_are_removed(self) -> None:
        d = tmpdir()
        script = d / "S88demo"
        script.write_text("#!/bin/sh\nprintf '\\033[1;37m Checking demo... \\033[m \\033[1;32m alive. \\033[m\\n'\n", encoding="utf-8")
        script.chmod(0o755)
        ok, out = control_entware_service("S88demo", "stop", init_dir=d)
        svc = list_entware_services(d)[0]
        self.assertTrue(ok)
        self.assertEqual(svc["status"], "running")
        for text in (out, svc["detail"]):
            self.assertIn("Checking demo...", text)
            self.assertNotRegex(text, r"\x1b|\[1;|\[m")


if __name__ == "__main__":
    unittest.main()
