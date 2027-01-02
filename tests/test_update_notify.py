"""Daily "new qBot version" check and notification."""

from __future__ import annotations

import json
import threading
import unittest
from unittest import mock

import core.automation as A
import core.automation_parts.tasks as AT
from core.release_check import is_newer, parse_semver
from core.state import StateStore
from tests.helpers import FakeTG, bare_router, consume, press, tmpdir, translator


class VersionCompareTests(unittest.TestCase):
    def test_semver(self):
        self.assertEqual(parse_semver("v2.10.3"), (2, 10, 3))
        self.assertEqual(parse_semver("junk"), (0, 0, 0))
        self.assertTrue(is_newer("v2.25.0", "2.24.0"))
        self.assertTrue(is_newer("v2.24.10", "2.24.9"))
        self.assertFalse(is_newer("v2.24.0", "2.24.0"))
        self.assertFalse(is_newer("v2.23.9", "2.24.0"))
        self.assertFalse(is_newer(None, "2.24.0"))
        self.assertFalse(is_newer("v3.0.0; rm -rf /", "2.24.0"))


class DailyUpdateCheckTests(unittest.TestCase):
    def _service(self, enabled=True, at="00:00", version="2.24.0"):
        d = tmpdir()
        tg = FakeTG()
        st = StateStore(d / "state.json")
        svc = A.AutomationService(None, tg, translator("en"), [7], threading.Event(), state=st,
                                  auto_tasks_cfg={"qbot_update_enabled": enabled, "qbot_update_time": at},
                                  app_version=version, github_repo="TheDarkRoot/qBot")
        return svc, tg, st

    def _run(self, svc, latest, err=""):
        calls = []

        def fake(repo, ver, timeout=10, channel="stable"):
            calls.append((repo, ver))
            return latest, err
        with mock.patch.object(AT, "fetch_latest_version", fake), mock.patch.object(AT, "RELEASE"):
            svc._check_qbot_update_once()
        return calls

    def test_notifies_once_per_new_version(self):
        svc, tg, st = self._service()
        self.assertEqual(self._run(svc, "v2.25.0"), [("TheDarkRoot/qBot", "2.24.0")])
        self.assertEqual(len(tg.sent), 1)
        msg = tg.sent[0]
        self.assertIn("v2.25.0", msg["text"])
        self.assertIn("v2.24.0", msg["text"])
        self.assertTrue(msg["markup"]["inline_keyboard"][-1][0]["callback_data"].endswith("up:ck"))
        self.assertEqual(st.get("update_cache")["latest"], "v2.25.0")
        # not queried again on the same day
        self.assertEqual(self._run(svc, "v2.25.0"), [])
        # the next day, same version: queried but not announced again
        st.set("auto_upd_last_run", "2000-01-01")
        self.assertEqual(len(self._run(svc, "v2.25.0")), 1)
        self.assertEqual(len(tg.sent), 1)
        # an even newer version: announced once more
        st.set("auto_upd_last_run", "2000-01-01")
        self._run(svc, "v2.26.0")
        self.assertEqual(len(tg.sent), 2)

    def test_silent_when_current_or_failed(self):
        svc, tg, st = self._service()
        self._run(svc, "v2.24.0")
        self.assertEqual(tg.sent, [])
        st.set("auto_upd_last_run", "2000-01-01")
        self._run(svc, None, "HTTP 403")
        self.assertEqual(tg.sent, [])
        cache = st.get("update_cache")
        self.assertEqual(cache["latest"], "v2.24.0")  # an error does not erase the previous result
        self.assertEqual(cache["error"], "HTTP 403")

    def test_disabled_or_not_yet_time(self):
        svc, tg, _ = self._service(enabled=False)
        self.assertEqual(self._run(svc, "v9.0.0"), [])
        svc, tg, _ = self._service(at="23:59")
        real = AT.datetime

        class Noon(real):
            @classmethod
            def now(cls, tz=None):
                return real(2026, 1, 1, 12, 0)
        with mock.patch.object(AT, "datetime", Noon):
            self.assertEqual(self._run(svc, "v9.0.0"), [])
        svc, tg, _ = self._service(version="")
        self.assertEqual(self._run(svc, "v9.0.0"), [])
        self.assertEqual(tg.sent, [])

    def test_config_updates_are_validated(self):
        svc, _, _ = self._service(enabled=False, at="99:99")
        self.assertEqual(svc.get_auto_tasks_config()["qbot_update_time"], "12:00")
        cfg = svc.update_auto_tasks_config(qbot_update_enabled=True, qbot_update_time="7:05")
        self.assertTrue(cfg["qbot_update_enabled"])
        self.assertEqual(cfg["qbot_update_time"], "07:05")


class AutoTasksPanelTests(unittest.TestCase):
    def test_toggle_and_time_from_telegram(self):
        d = tmpdir()
        cfg = d / "config.json"
        cfg.write_text(json.dumps({"auto_tasks": {}}))
        r = bare_router(cfg)
        r._automation = A.AutomationService(None, r._tg, r._tr, [7], threading.Event(), app_version="2.24.0", github_repo="x/y")
        text, mk = r.render_auto_tasks_panel()
        self.assertIn("qBot", text)
        datas = [b["callback_data"] for row in mk["inline_keyboard"] for b in row]
        self.assertIn("at:ut", datas)
        self.assertIn("at:um", datas)
        press(r, "at:ut")
        self.assertTrue(json.loads(cfg.read_text())["auto_tasks"]["qbot_update_enabled"])
        self.assertTrue(r._automation.get_auto_tasks_config()["qbot_update_enabled"])
        press(r, "at:um")
        self.assertEqual(r._pending_inputs[100]["field"], "at:qbot_update_time")
        consume(r, "at:qbot_update_time", "06:30")
        self.assertEqual(json.loads(cfg.read_text())["auto_tasks"]["qbot_update_time"], "06:30")
        self.assertEqual(r._automation.get_auto_tasks_config()["qbot_update_time"], "06:30")


if __name__ == "__main__":
    unittest.main()
