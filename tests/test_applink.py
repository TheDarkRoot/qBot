"""The Android app's side door (core/applink.py, /ui/app): its key, what it may ask, and what ends it."""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlencode
from xml.etree import ElementTree

from core import applink, localize, notices
from tests.test_webui import WebUiBase

ANDROID = Path(__file__).resolve().parent.parent / "android"


class AppLinkTests(WebUiBase):
    def setUp(self) -> None:
        super().setUp()
        self.owner = self.enter()
        self.log = notices.LOG
        self.number = 0

    def pair(self, who: dict[str, str] | None = None, old: str = "") -> dict[str, Any]:
        code, out = self.api("applink", {"id": old}, who or self.owner)
        self.assertEqual(code, 200, out)
        return out

    def ask(self, app: dict[str, Any], after: int = 0, wait: int = 0, enter: int = 0, **change: Any) -> tuple[int, dict[str, Any]]:
        self.number += 1
        q: dict[str, Any] = {"i": app["id"], "n": self.number, "a": after, "w": wait, "e": enter}
        q["s"] = applink.mac(app["key"], f"app|{q['i']}|{q['n']}|{after}|{wait}|{enter}")
        q.update(change)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        conn.request("GET", "/ui/app?" + urlencode(q))
        res = conn.getresponse()
        out = json.loads(res.read())
        conn.close()
        return res.status, out

    def tell(self, text: str, critical: bool = False, page: str = "") -> None:
        with mock.patch.object(localize, "first_group", return_value=True):
            self.log.add(text, critical, page)

    def test_the_key_stays_and_proves_both_sides(self) -> None:
        app = self.pair()
        self.assertEqual(self.pair(old=app["id"])["key"], app["key"])
        code, out = self.ask(app, after=app["last"])
        self.assertEqual((code, out["list"]), (200, []))
        self.assertEqual(out["p"], applink.mac(app["key"], f"qbot|{self.number}|127.0.0.1:{self.port}"))
        self.assertNotIn(app["key"], json.dumps(out))

    def test_what_is_refused(self) -> None:
        app = self.pair()
        self.assertEqual(self.ask(app, s="0" * 64)[0], 403)
        self.assertEqual(self.ask({**app, "id": "f" * 16})[0], 404)
        self.assertEqual(self.ask({**app, "key": "ab" * 32})[0], 403)
        self.assertEqual(self.ask(app, n="x")[0], 400)
        self.assertEqual(self.ask(app)[0], 200)
        self.number -= 1
        self.assertEqual(self.ask(app)[0], 403)   # the same question once more: somebody listened
        self.assertEqual(self.ask(app, after=1, a=0)[0], 403)

    def test_alerts_come_at_once(self) -> None:
        app = self.pair()
        self.tell("<b>Disk full</b>\nBig", True, "du")
        code, out = self.ask(app, after=app["last"])
        self.assertEqual([(r["x"], r["c"], r["p"]) for r in out["list"]], [("Disk full\nBig", True, "du")])
        last = out["list"][-1]["id"]
        self.assertEqual(self.ask(app, after=last)[1]["list"], [])
        threading.Timer(0.4, lambda: self.tell("Done", False, "tor-" + "a" * 40)).start()
        start = time.monotonic()
        rows = self.ask(app, after=last, wait=15)[1]["list"]
        self.assertEqual([r["x"] for r in rows], ["Done"])
        self.assertLess(time.monotonic() - start, 5)

    def test_quiet_hours_are_told(self) -> None:
        app = self.pair()
        self.tell("A", False, "du")
        self.tell("B", True, "du")
        with mock.patch.object(self.ui.apps, "_quiet", return_value=True):
            self.assertEqual([r["q"] for r in self.ask(app, after=app["last"])[1]["list"]], [True, False])

    def test_the_other_address_without_a_password(self) -> None:
        app = self.pair()
        code, out = self.ask(app, enter=1)
        self.assertEqual(code, 200)
        there = {"qbot_ui": out["token"]}
        self.assertEqual(self.api("session", None, there)[0], 200)
        self.assertEqual(len(self.store.sessions()), 2)
        for _ in range(4):
            self.assertEqual(self.ask(app, enter=1)[0], 200)
        self.assertLessEqual(len([s for s in self.store.sessions() if s.get("app") == app["id"]]), 4)

    def test_signing_out_ends_all_of_it(self) -> None:
        app = self.pair()
        there = {"qbot_ui": self.ask(app, enter=1)[1]["token"]}
        self.assertEqual(self.api("logout", {}, there)[0], 200)
        self.assertEqual(self.api("session", None, self.owner)[0], 401)
        self.assertEqual(self.ask(app)[0], 404)
        self.assertNotIn(app["key"], self.store.path.read_text(encoding="utf-8"))

    def test_closing_the_others_leaves_the_app_that_asks(self) -> None:
        app = self.pair()
        self.ask(app, enter=1)
        other = self.pair(self.enter())
        here = self.store.session(self.owner["qbot_ui"])
        assert here is not None
        self.store.close_sessions(lambda s: s["id"] != here["id"], here["id"])
        self.assertEqual((self.ask(app)[0], self.ask(other)[0]), (200, 404))

    def test_the_app_needs_a_session(self) -> None:
        self.assertEqual(self.api("applink", {"id": ""})[0], 401)


class AndroidSourceTests(unittest.TestCase):
    """What can be checked of the app without building it."""

    def names(self, folder: Path) -> dict[str, str]:
        return {str(e.get("name")): "".join(e.itertext()) for e in ElementTree.parse(folder / "strings.xml").getroot()}

    def test_every_language_has_every_text(self) -> None:
        base = self.names(ANDROID / "res" / "values")
        own = {k for k in base if k in ("app_name", "lan_hint", "wan_hint")}
        folders = sorted(p for p in (ANDROID / "res").glob("values-*") if (p / "strings.xml").exists())
        self.assertEqual(len(folders), 16)
        for folder in folders:
            got = self.names(folder)
            self.assertEqual(set(got), set(base) - own, folder.name)
            for k, v in got.items():
                self.assertEqual(v.count("%s"), base[k].count("%s"), (folder.name, k))
                self.assertNotRegex(v, r"(?<!\\)'", (folder.name, k))   # an apostrophe alone is lost by the compiler

    def test_used_texts_exist(self) -> None:
        code = "\n".join(p.read_text(encoding="utf-8") for p in ANDROID.rglob("*.java")) + "\n".join(p.read_text(encoding="utf-8") for p in ANDROID.rglob("*.xml"))
        used = set(re.findall(r"R\.string\.(\w+)", code)) | set(re.findall(r"@string/(\w+)", code))
        self.assertEqual(used, set(self.names(ANDROID / "res" / "values")))

    def test_the_page_and_the_app_agree(self) -> None:
        main = (ANDROID / "src/io/github/thedarkroot/qbot/MainActivity.java").read_text(encoding="utf-8")
        offers = set(re.findall(r"@JavascriptInterface\s+public \w+ (\w+)\(", main))
        page = "\n".join(p.read_text(encoding="utf-8") for p in (ANDROID.parent / "webui" / "js").glob("*.js"))
        asked = set(re.findall(r"(?:\bAPP|window\.qBotApp)\.(\w+)\(", page))
        self.assertEqual(asked, offers)

    def test_it_asks_for_no_more_than_it_needs(self) -> None:
        """Play Protect judges an app by its permissions and by the Android it was made for."""
        found = set(re.findall(r'<uses-permission android:name="android\.permission\.(\w+)"', (ANDROID / "AndroidManifest.xml").read_text(encoding="utf-8")))
        self.assertEqual(found, {"INTERNET", "ACCESS_NETWORK_STATE", "VIBRATE", "WAKE_LOCK", "USE_BIOMETRIC", "POST_NOTIFICATIONS", "RECEIVE_BOOT_COMPLETED",
                                 "FOREGROUND_SERVICE", "FOREGROUND_SERVICE_SPECIAL_USE", "WRITE_EXTERNAL_STORAGE"})
        target = re.search(r"--target-sdk-version (\d+)", (ANDROID / "build.sh").read_text(encoding="utf-8"))
        self.assertGreaterEqual(int(target[1]) if target else 0, 36)

    def test_no_secret_lies_here(self) -> None:
        self.assertEqual([p.name for p in ANDROID.rglob("*") if p.suffix in (".jks", ".keystore", ".p12", ".apk")], [])


if __name__ == "__main__":
    unittest.main()
