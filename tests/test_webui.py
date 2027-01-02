"""WebUI: sign-in, lockout, sessions, sections of an account, the bell, and life without Telegram, over a real HTTP server."""

from __future__ import annotations

import http.client
import io
import json
import re
import threading
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from typing import Any
from unittest import mock

import webui as command
from core import notices, webui_store
from core.localize import per_recipient_language
from core.notify_buttons import set_web_url
from core.webui_store import SECTIONS, WebUiStore
from handlers.miniapp import PAGE_DIR
from handlers.webui import WebUi
from handlers.webui.app import UI_DIR, WRONG_PER_ADDRESS, load_page
from telegram.client import TelegramAPIError, TelegramNetworkError
from tests.helpers import tmpdir
from tests.test_miniapp import MiniAppTests

OWNER_PW, WEB_PW = "sahip-parola-1", "s3cret-pw"


class WebUiBase(unittest.TestCase):
    PIN = ""
    ACCOUNT = True

    def setUp(self) -> None:
        notices.LOG._rows, notices.LOG._state = [], None
        self.addCleanup(set_web_url, "")
        self.host = MiniAppTests()
        self.host.PIN = self.PIN
        self.host.setUp()
        self.addCleanup(self.host.doCleanups)
        self.router, self.web, self.cfg = self.host.router, self.host.web, self.host.cfg
        self.router._tg_health = (True, "ornek_bot")
        self.store = WebUiStore(self.host.base / "webui.json")
        if self.ACCOUNT:
            self.store.add("Sahip", OWNER_PW)
        self.ui = self.web.ui = WebUi(self.router, self.store)
        notices.LOG.attach(self.host.state)
        self.start()

    def start(self) -> None:
        self.assertTrue(self.web.apply())
        assert self.web.server is not None and self.web.server._httpd is not None
        self.port = self.web.server._httpd.server_address[1]

    def req(self, path: str, body: Any = None, cookies: dict[str, str] | None = None, **headers: str) -> tuple[int, dict[str, Any], http.client.HTTPMessage]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        head = {"X-QBot": "1", **{k.replace("_", "-"): v for k, v in headers.items()}}
        if cookies:
            head["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        conn.request("GET" if body is None else "POST", path, body=None if body is None else json.dumps(body).encode(), headers=head)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, json.loads(data) if data[:1] in b"{[" and data else {"raw": data}, resp.headers

    def api(self, name: str, body: Any = None, who: dict[str, str] | None = None, **headers: str) -> tuple[int, dict[str, Any]]:
        return self.req("/ui/api/" + name, body, who, **headers)[:2]

    def enter(self, name: str = "Sahip", password: str = OWNER_PW, who: dict[str, str] | None = None, **extra: Any) -> dict[str, str]:
        code, out, head = self.req("/ui/api/login", {"name": name, "password": password, **extra}, who)
        self.assertEqual(code, 200, out)
        self.cookie_lines = head.get_all("Set-Cookie") or []
        return {m[1]: m[2] for m in (re.match(r"(\w+)=([^;]*)", line) for line in self.cookie_lines) if m}


class PageTests(unittest.TestCase):
    """The page's own scripts: their icons exist and every text has its translations."""

    def test_icons_and_size(self) -> None:
        page = load_page()
        icons = set(re.findall(r'<symbol id="(\w+)"', page))
        own = "".join(p.read_text(encoding="utf-8") for p in (UI_DIR / "js").glob("*.js"))
        used = {a or b for a, b in re.findall(r"\bI\('(\w+)'\)|(?:tile|em|go2|swr|setR|hb)\('(?:\w+',')?(\w+)'", own)}
        self.assertEqual({u for u in used if not icons & {u}} - set(re.findall(r"hb\('(\w+)'", own)), set())
        self.assertLess(len(page), 610_000)

    def test_texts(self) -> None:
        words = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (PAGE_DIR / "lang").glob("*.json")}
        shared = "".join(p.read_text(encoding="utf-8") for p in (PAGE_DIR / "js").glob("*.js"))
        for path in sorted((UI_DIR / "js").glob("*.js")):
            code = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
            used = {re.sub(r"\\(.)", r"\1", m) for m in re.findall(r"\bT\('((?:[^'\\]|\\.)*)'", code)}
            for lang, table in words.items():
                self.assertEqual(sorted(used - set(table)), [], (path.name, lang))
            rest = re.sub(r"\bT\('(?:[^'\\]|\\.)*'", "T(", code)
            swapped = re.findall(r"\['((?:[^'\\]|\\.)*)',(?=T\()", rest) if path.name == "boot.js" else []
            for old in swapped:   # a text of the Mini App that reads differently here must still be one of its texts
                self.assertIn(f"T('{old}'", shared)
                rest = rest.replace(f"['{old}'", "")
            self.assertEqual(re.findall(r"[^\n'`\"{}<>;]*[çğışÇĞİŞ][^\n'`\"{}<>;]*", rest), [], path.name)


class SignInTests(WebUiBase):
    def test_page_and_headers(self) -> None:
        code, _out, head = self.req("/")
        self.assertEqual((code, head["X-Frame-Options"]), (200, None))
        self.assertIn("frame-ancestors 'none'", head["Content-Security-Policy"])
        page = load_page()
        self.assertNotIn("/*@", page)
        self.assertNotIn("<!--@", page)
        self.assertNotRegex(page, r"(?:src|href|@import)\s*=\s*[\"']?(?:https?:)?//")   # nothing is loaded from outside
        self.assertEqual({p.name for p in (UI_DIR / "js").iterdir()} - set(re.findall(r"/\*@js/(\S+)\*/", (UI_DIR / "index.html").read_text(encoding="utf-8"))), set())

    def test_the_page_uses_every_script_of_the_mini_app(self) -> None:
        def parts(folder: Any, prefix: str) -> set[str]:
            return set(re.findall(r"/\*@" + prefix + r"js/(\S+)\*/", (folder / "index.html").read_text(encoding="utf-8")))
        self.assertEqual(parts(PAGE_DIR, "") - parts(UI_DIR, "app:"), {"start.js", "boot.js", "confirm.js"})

    def test_name_and_password(self) -> None:
        self.assertEqual(self.api("session"), (401, {"error": "auth", "setup": ""}))
        for body in ({"name": "Sahip", "password": "yanlis-parola"}, {"name": "Kimse", "password": OWNER_PW}, {}):
            self.assertEqual(self.api("login", body), (403, {"error": "wrong"}))
        me = self.enter("sahip")   # capital letters do not matter
        code, out = self.api("session", who=me)
        self.assertEqual((code, out["name"], out["owner"], out["sec"], out["role"], out["token"]), (200, "Sahip", True, list(SECTIONS), "admin", ""))
        self.assertNotIn("Max-Age", self.cookie_lines[0])
        for line in self.cookie_lines:
            self.assertIn("HttpOnly; SameSite=Strict", line)
        self.assertEqual(self.api("logout", {}, me)[0], 200)
        self.assertEqual(self.api("session", who=me)[0], 401)

    def test_a_password_is_never_written_down(self) -> None:
        self.enter(remember=True)
        kept = self.store.path.read_text(encoding="utf-8")
        self.assertNotIn(OWNER_PW, kept)
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(OWNER_PW, (self.host.base / "audit.log").read_text(encoding="utf-8"))

    def test_other_sites_cannot_use_the_session(self) -> None:
        me = self.enter()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)   # a form of another site: no header of ours
        conn.request("POST", "/ui/api/alt", body=b'{"on": true}', headers={"Cookie": f"qbot_ui={me['qbot_ui']}"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()
        self.assertEqual(self.api("alt", {"on": True}, me, Origin="https://kotu.example")[0], 403)
        self.assertEqual(self.api("alt", {"on": True}, me, Origin=f"http://127.0.0.1:{self.port}")[0], 200)
        self.assertEqual(self.api("alt", {"on": True}, me, Origin="https://qbot.example.net")[0], 200)   # a proxy may replace the Host header
        self.assertEqual(self.api("alt", {"on": True}, me, Origin="https://baska.ad", Sec_Fetch_Site="same-origin")[0], 200)

    def test_https_behind_a_proxy_marks_the_cookies(self) -> None:
        _c, _o, head = self.req("/ui/api/login", {"name": "Sahip", "password": OWNER_PW}, X_Forwarded_Proto="https", X_Forwarded_For="203.0.113.9")
        self.assertTrue(all("; Secure" in line for line in head.get_all("Set-Cookie") or []))
        self.assertEqual(self.store.sessions()[0]["ip"], "203.0.113.9")

    def test_guessing_is_stopped_but_a_known_browser_still_gets_in(self) -> None:
        me = self.enter()
        for _ in range(WRONG_PER_ADDRESS):
            self.assertEqual(self.api("login", {"name": "Sahip", "password": "x"}, **{"X-Forwarded-For": "198.51.100.7, 127.0.0.1"})[0], 403)
        self.assertEqual(self.api("login", {"name": "Sahip", "password": OWNER_PW}, **{"X-Forwarded-For": "198.51.100.7"}), (429, {"error": "too_many", "minutes": 10}))
        self.enter(who={"qbot_dev": me["qbot_dev"]})
        self.assertEqual(self.api("session", who=me)[0], 200)

    def test_big_bodies_are_not_read(self) -> None:
        self.assertEqual(self.api("login", {"name": "x" * 5000})[0], 413)
        self.assertEqual(self.api("addfile", {"x": 1})[0], 401)
        self.assertEqual(self.api("words?l=de")[1]["lang"], "de")

    def test_switched_off(self) -> None:
        me = self.enter()
        self.store.switch(False)
        self.assertEqual(self.req("/", cookies=me)[0], 404)
        self.assertEqual(self.api("session", who=me)[0], 404)


class SessionTests(WebUiBase):
    PIN = "482913"

    def test_remembered_sessions_survive_a_restart(self) -> None:
        kept, short = self.enter(remember=True), self.enter()
        self.assertIn("Max-Age=2592000", self.api_cookies(remember=True))
        again = WebUiStore(self.store.path)
        self.assertIsNotNone(again.session(kept["qbot_ui"]))
        self.assertIsNone(again.session(short["qbot_ui"]))

    def api_cookies(self, **extra: Any) -> str:
        self.enter(**extra)
        return self.cookie_lines[0]

    def test_sessions_end_when_unused(self) -> None:
        now = time.time()
        for remember, limit in ((False, webui_store.IDLE_SEC), (True, webui_store.REMEMBER_SEC)):
            me = self.enter(remember=remember)
            with mock.patch.object(webui_store, "time", SimpleNamespace(time=lambda late=now + limit + 60: late)):
                self.assertIsNone(self.store.session(me["qbot_ui"]))

    def test_closing_needs_the_pin(self) -> None:
        here, other = self.enter(), self.enter()
        rows = self.api("logins", who=here)[1]["list"]
        self.assertEqual([r["here"] for r in rows].count(True), 1)
        target = next(r["id"] for r in rows if not r["here"])
        self.assertEqual(self.api("logins", {"id": target}, here), (423, {"error": "pin"}))
        self.assertEqual(self.api("pin", {"pin": self.PIN}, here)[0], 200)
        self.assertEqual(self.api("logins", {"id": target}, here), (200, {"count": 1}))
        self.assertEqual(self.api("session", who=other)[0], 401)
        self.assertEqual(self.api("logins", {"id": target}, here)[0], 404)
        self.enter()
        self.assertEqual(self.api("logins", {"a": "others"}, here), (200, {"count": 1}))
        self.assertEqual(self.api("session", who=here)[0], 200)

    def test_a_new_password_ends_the_other_sessions(self) -> None:
        here, other = self.enter(), self.enter(remember=True)
        self.assertEqual(self.api("account", {"old": "yanlis", "password": "yeni-parola-2"}, here)[0], 403)
        self.assertEqual(self.api("account", {"old": OWNER_PW, "password": "kisa"}, here), (400, {"error": "field", "field": "password"}))
        self.assertEqual(self.api("account", {"old": OWNER_PW, "password": "yeni-parola-2", "name": "Kaptan"}, here), (200, {"closed": 1}))
        self.assertEqual((self.api("session", who=here)[0], self.api("session", who=other)[0]), (200, 401))
        self.enter("kaptan", "yeni-parola-2")

    def test_a_sign_in_from_a_new_browser_is_told(self) -> None:
        sent: list[tuple[str, bool]] = []
        self.router._automation = mock.Mock(_broadcast=lambda text, critical=False: sent.append((text, critical)))
        me = self.enter()
        for _ in range(50):
            if sent:
                break
            time.sleep(0.02)
        self.assertTrue(sent and "Sahip" in sent[0][0] and sent[0][1])
        self.enter(who={"qbot_dev": me["qbot_dev"]})   # the same browser again
        time.sleep(0.1)
        self.assertEqual(len(sent), 1)


class FirstAccountTests(WebUiBase):
    ACCOUNT = False

    def test_the_web_password_opens_the_first_account_once(self) -> None:
        self.assertEqual(self.api("session"), (401, {"error": "auth", "setup": "web"}))
        good = {"web": WEB_PW, "name": "Kaptan", "password": "uzun-parola-1"}
        self.assertEqual(self.api("first", {**good, "web": "x"})[0], 403)
        self.assertEqual(self.api("first", {**good, "name": "a b"}), (400, {"error": "field", "field": "name"}))
        self.assertEqual(self.api("first", good)[0], 200)
        self.assertEqual(self.api("first", {**good, "name": "Ikinci"})[0], 409)
        self.assertEqual(self.api("session"), (401, {"error": "auth", "setup": ""}))
        self.cfg["web"]["enabled"] = False   # from now on the page does not depend on the Telegram side's switch
        self.start()
        me = self.enter("Kaptan", "uzun-parola-1")
        self.assertEqual(self.api("session", who=me)[0], 200)
        self.assertEqual(self.req("/app")[0], 404)

    def test_without_a_web_password_there_is_nothing_to_open(self) -> None:
        self.cfg["web"]["password"] = ""
        self.assertFalse(self.web.apply())
        self.assertFalse(self.ui.open_for_setup)


class AccountTests(WebUiBase):
    PIN = "482913"

    def setUp(self) -> None:
        super().setUp()
        self.me = self.enter()
        self.api("pin", {"pin": self.PIN}, self.me)

    def make(self, name: str, manage: bool, *sections: str) -> dict[str, str]:
        self.assertEqual(self.api("accounts", {"a": "add", "name": name, "password": "baska-parola", "manage": manage, "sections": list(sections)}, self.me)[0], 200)
        return self.enter(name, "baska-parola")

    def test_the_server_keeps_closed_sections_closed(self) -> None:
        disk = {"path": str(tmpdir()), "total": 1, "used": 0, "free": 1}
        self.host.router._filemanager._roots = ["/"]
        patch = mock.patch.object(type(self.host.router), "_fm_storages", return_value=[disk])
        patch.start()
        self.addCleanup(patch.stop)
        reader, helper = self.make("Okur", False), self.make("Yardim", True, "files", "sys")
        self.assertEqual(self.api("status", who=reader)[0], 200)
        for name, body in (("alt", {"on": True}), ("files", None), ("system", None), ("term", None), ("prefs", None), ("accounts", None), ("telegram", None), ("backup", None)):
            self.assertEqual(self.api(name, body, reader)[0], 403, name)
        self.assertEqual([self.api(n, None, helper)[0] for n in ("files", "system", "pcs", "term", "prefs", "accounts", "telegram")], [200, 200, 403, 403, 403, 403, 403])
        self.assertEqual(self.api("alt", {"on": True}, helper)[0], 200)
        self.assertEqual(self.api("pin", {"pin": self.PIN}, helper)[0], 200)
        out = self.api("session", who=helper)[1]
        self.assertEqual((out["sec"], out["owner"]), (["files", "sys"], False))

    def test_editing_and_removing(self) -> None:
        other = self.make("Ali", True, "set")
        self.assertEqual(self.api("accounts", None, other)[0], 403)   # settings do not include the accounts
        self.assertEqual(self.api("telegram", {"token": "1:x"}, other)[0], 403)
        uid = next(u["id"] for u in self.api("accounts", who=self.me)[1]["list"] if u["name"] == "Ali")
        self.assertEqual(self.api("accounts", {"a": "edit", "id": uid, "name": "Sahip"}, self.me), (400, {"error": "field", "field": "taken"}))
        self.assertEqual(self.api("accounts", {"a": "edit", "id": uid, "name": "Ali", "manage": False, "sections": []}, self.me)[0], 200)
        self.assertEqual(self.api("prefs", who=other)[0], 403)   # at once, for the open session too
        self.assertEqual(self.api("accounts", {"a": "edit", "id": uid, "name": "Ali", "password": "yepyeni-parola"}, self.me)[0], 200)
        self.assertEqual(self.api("session", who=other)[0], 401)
        self.assertEqual(self.api("accounts", {"a": "remove", "id": uid}, self.me)[0], 200)
        owner = self.api("accounts", who=self.me)[1]["list"][0]["id"]
        self.assertEqual(self.api("accounts", {"a": "remove", "id": owner}, self.me)[0], 404)
        for bad in ({"a": "x"}, {"a": "add", "sections": ["root"]}, {"a": "add", "manage": 1}):
            self.assertEqual(self.api("accounts", bad, self.me)[0], 400)

    def test_looks_are_kept_with_the_account(self) -> None:
        self.assertEqual(self.api("looks", {"theme": "light", "cols": ["p", "z"], "mute": ["sys"]}, self.me)[0], 200)
        self.assertEqual(self.api("session", who=self.me)[1]["ui"], {"theme": "light", "cols": ["p", "z"], "mute": ["sys"]})
        for bad in ({}, {"theme": "x"}, {"cols": ["p", "p"]}, {"box": 1}, {"html": "<b>"}, {"mute": ["x"]}):
            self.assertEqual(self.api("looks", bad, self.me)[0], 400, bad)

    def test_shared_texts_have_an_address_of_their_own(self) -> None:
        code, out = self.api("audit", {}, self.me)
        self.assertEqual((code, out["url"][:6]), (200, "/ui/s/"))
        self.assertEqual(self.req(out["url"])[0], 200)
        self.assertEqual(self.req("/ui/s/yok")[0], 404)

    def test_bot_token(self) -> None:
        out = self.api("telegram", who=self.me)[1]
        self.assertEqual((out["ok"], out["bot"], out["mini"]), (True, "ornek_bot", True))
        good = "123456789:" + "A" * 35
        self.assertEqual(self.api("telegram", {"token": "x"}, self.me), (400, {"error": "field", "field": "token"}))
        for exc, want in ((TelegramAPIError("no", error_code=401), 400), (TelegramNetworkError("yok"), 502)):
            with mock.patch("handlers.webui.app.TelegramClient") as client:
                client.return_value.get_me.side_effect = exc
                self.assertEqual(self.api("telegram", {"token": good}, self.me)[0], want)
        with mock.patch("handlers.webui.app.TelegramClient") as client, mock.patch.object(WebUi, "_restart_self") as restart:
            client.return_value.get_me.return_value = {"username": "yeni_bot"}
            self.assertEqual(self.api("telegram", {"token": good}, self.me), (200, {"bot": "yeni_bot", "restart": True}))
            time.sleep(0.1)
        restart.assert_called_once()
        self.assertIn(good, (self.host.base / "config.json").read_text(encoding="utf-8"))

    def test_the_mini_app_is_switched_from_here(self) -> None:
        with mock.patch.object(WebUi, "_web_restart") as restart:
            self.assertEqual(self.api("telegram", {"mini": False}, self.me)[0], 200)
            self.router._settings.save({("web", "public_url"): ""})
            self.assertEqual(self.api("telegram", {"mini": True}, self.me), (400, {"error": "field", "field": "mini"}))
            time.sleep(0.05)
        self.assertEqual(restart.call_count, 1)


class BellTests(WebUiBase):
    def add(self, text: str, page: str = "", critical: bool = False) -> None:
        notices.LOG.add(text, critical, page)

    def test_list_seen_and_who_sees_what(self) -> None:
        me = self.enter()
        self.store.add("Okur", "baska-parola", False, [])
        self.ui.sync()
        notices.LOG._rows = []   # the sign-in from a new browser was told too
        self.add("✅ <b>Bitti</b> &amp; hazır", "tor-" + "a" * 40)
        self.add("Disk doldu", "du", True)
        self.add("   ")
        out = self.api("notices", who=me)[1]
        self.assertEqual([(n["x"], n["p"][:3], n["c"]) for n in out["list"]], [("✅ Bitti & hazır", "tor", False), ("Disk doldu", "du", True)])
        self.assertEqual([n["x"] for n in self.api(f"notices?after={out['list'][0]['id']}", who=me)[1]["list"]], ["Disk doldu"])
        self.assertEqual(self.api("notices", {"seen": 999}, me)[0], 200)
        self.assertEqual(self.api("notices", who=me)[1]["seen"], out["list"][-1]["id"])
        self.assertEqual(self.api("notices", {"seen": "1"}, me)[0], 400)
        self.assertEqual(len(self.api("notices", who=self.enter("Okur", "baska-parola"))[1]["list"]), 1)

    def test_cleared_only_for_oneself_and_brought_back(self) -> None:
        me = self.enter()
        self.store.add("Ikinci", "baska-parola", True, ["sys"])
        self.ui.sync()
        notices.LOG._rows = []
        for i in range(3):
            self.add(f"no {i}\nKlasör: /tmp/mnt/bfee1e76-1079-dd01/Filmler", "du")
        with mock.patch.object(type(self.host.router), "_fm_storages", return_value=[{"vol_label": "Disk", "path": "/tmp/mnt/bfee1e76-1079-dd01"}]):
            first = self.api("notices", who=me)[1]
        self.assertEqual(first["list"][0]["x"], "no 0\nKlasör: Disk/Filmler")
        ids = [n["id"] for n in first["list"]]
        self.assertEqual(self.api("notices", {"gone": {"upto": ids[0], "ids": [ids[2]]}}, me)[0], 200)
        self.assertEqual([n["id"] for n in self.api("notices", who=me)[1]["list"]], [ids[1]])
        self.assertEqual(len(self.api("notices", who=self.enter("Ikinci", "baska-parola"))[1]["list"][:3]), 3)
        self.assertEqual(self.api("notices", {"gone": first["gone"]}, me)[0], 200)
        self.assertEqual(len([n for n in self.api("notices", who=me)[1]["list"] if n["id"] in ids]), 3)
        for bad in ({"upto": "1", "ids": []}, {"upto": 1, "ids": ["a"]}, {"upto": 1}):
            self.assertEqual(self.api("notices", {"gone": bad}, me)[0], 400)

    def test_an_address_the_proxy_does_not_name(self) -> None:
        for given, shown in (("", ""), ("127.0.0.1", ""), ("203.0.113.9, 127.0.0.1", "203.0.113.9"), ("x, 203.0.113.9", "203.0.113.9")):
            me = self.enter()
            self.api("session", who=me, **{"X-Forwarded-For": given})
            rows = self.api("logins", who=me, **{"X-Forwarded-For": given})[1]["list"]
            self.assertEqual(next(r["ip"] for r in rows if r["here"]), "" if not shown else next(r["ip"] for r in rows if r["here"]))
        code, _out, head = self.req("/ui/api/login", {"name": "Sahip", "password": OWNER_PW}, **{"X-Forwarded-For": "203.0.113.9, 127.0.0.1"})
        me = {m[1]: m[2] for m in (re.match(r"(\w+)=([^;]*)", line) for line in head.get_all("Set-Cookie") or []) if m}
        self.assertEqual(code, 200)
        self.assertEqual(next(r["ip"] for r in self.api("logins", who=me, **{"X-Forwarded-For": "203.0.113.9, 127.0.0.1"})[1]["list"] if r["here"]), "203.0.113.9")

    def test_kept_over_a_restart_and_limited(self) -> None:
        for i in range(notices.KEEP + 5):
            self.add(f"no {i}")
        self.assertEqual(len(notices.LOG.rows()), notices.KEEP)
        again = notices.NoticeLog()
        again.add("erken")   # before state.json is there
        again.attach(self.host.state)
        rows = again.rows()
        self.assertEqual((rows[-1]["x"], rows[-1]["id"]), ("erken", notices.LOG.rows()[-1]["id"] + 1))

    def test_an_alert_is_kept_once_for_all_languages(self) -> None:
        class Alert:
            _chat_ids = (1, 2)
            _tr = mock.MagicMock(user_language=lambda uid: {1: "tr", 2: "en"}[uid])

            @per_recipient_language
            def send(self) -> None:
                sent.append(1)
                notices.LOG.add("uyarı")
        sent: list[int] = []
        Alert().send()
        self.assertEqual((len(sent), len(notices.LOG.rows())), (2, 1))


class ConsoleCommandTests(unittest.TestCase):
    def run_command(self, *argv: str, typed: tuple[str, ...] = (), hidden: tuple[str, ...] = ()) -> tuple[int, str]:
        out, texts, words = io.StringIO(), iter(typed), iter(hidden)
        with redirect_stdout(out), mock.patch.dict("os.environ", {"QBOT_CONFIG_PATH": str(self.dir / "config.json"), "QBOT_LANG": "tr"}), \
                mock.patch("builtins.input", lambda _p="": next(texts)), mock.patch("getpass.getpass", lambda _p="": next(words)):
            return command.main(list(argv)), out.getvalue()

    def setUp(self) -> None:
        self.dir = tmpdir()

    def test_first_account_then_a_new_password(self) -> None:
        self.assertEqual(self.run_command("off")[0], 1)
        code, text = self.run_command(typed=("a b", "Kaptan"), hidden=("kisa", "uzun-parola", "baska", "uzun-parola", "uzun-parola"))
        self.assertEqual(code, 0)
        self.assertIn("S99qbot restart", text)
        running = WebUiStore(self.dir / "webui.json")   # the bot at work
        uid = running.check("kaptan", "uzun-parola")
        token = running.open_session(uid, True, "x", "1.2.3.4")
        time.sleep(0.02)
        self.assertEqual(self.run_command(hidden=("yeni-parola", "yeni-parola"))[0], 0)
        running.refresh()
        self.assertIsNone(running.session(token))
        self.assertEqual((running.check("Kaptan", "uzun-parola"), running.check("Kaptan", "yeni-parola")), (0, uid))
        running.add("Ali", "uzun-parola")
        self.assertEqual(self.run_command(typed=("Veli",))[0], 1)
        self.assertEqual((self.run_command("off")[0], WebUiStore(self.dir / "webui.json").active), (0, False))
        self.assertEqual((self.run_command("on")[0], WebUiStore(self.dir / "webui.json").active), (0, True))
        self.assertEqual(self.run_command("--help")[0], 2)


class WithoutTelegramTests(unittest.TestCase):
    def test_the_bot_starts_when_telegram_stays_silent(self) -> None:
        import main as M
        stop, log, tg = threading.Event(), M.logging.getLogger("t"), mock.Mock()
        tg.get_me.side_effect = TelegramNetworkError("yok")
        with mock.patch.object(M, "TELEGRAM_WAIT_SEC", -1.0):
            self.assertEqual(M._connect_tg_with_retry(tg, stop, log), {})
        tg.get_me.side_effect = TelegramAPIError("no", error_code=401)
        self.assertIsNone(M._connect_tg_with_retry(tg, stop, log))
        self.assertEqual(M._connect_tg_with_retry(tg, stop, log, True), {})   # the WebUI can put a wrong token right

    def test_a_refused_token_does_not_end_the_loop(self) -> None:
        import main as M
        stop, waits = threading.Event(), []
        svc = mock.Mock(stop_event=stop, cfg={"telegram": {"poll_timeout": 1}}, router=mock.Mock(_tg_health=(True, "b")), logger=M.logging.getLogger("t"))
        svc.tg.get_updates.side_effect = [TelegramAPIError("no", error_code=401), TelegramNetworkError("yok")]
        with mock.patch.object(M, "_wait_alive", lambda _s, sec: (waits.append(sec), len(waits) > 1 and stop.set())):
            M.poll_updates(svc)
        self.assertEqual((waits, svc.router._tg_health), ([60, 5], (False, "")))


if __name__ == "__main__":
    unittest.main()
