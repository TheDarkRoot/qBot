"""One password for everything: the account's password (or a finger) instead of the PIN, in the WebUI, the Mini App and the chat."""

from __future__ import annotations

import json
import time
import unittest
from typing import Any
from unittest import mock

from core import notify_buttons
from core.security import PinGuard, hash_pin
from core.webui_store import WebUiStore
from handlers.webui import WebUi
from tests.helpers import tmpdir
from tests.test_miniapp import ADMIN, OPERATOR
from tests.test_pin_and_audit import _RC, PIN, FakeChat, _panel, _press, _prompts, _router, _say
from tests.test_webui import OWNER_PW, WebUiBase


class GuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.accounts = {-1: (-1, hash_pin("dogru-parola")), 7: (-1, "")}
        self.accounts[7] = self.accounts[-1]
        self.guard = PinGuard(hash_pin(PIN), max_attempts=3)
        self.guard.attach(self.accounts.get)

    def test_nothing_changes_while_it_is_off(self) -> None:
        self.assertFalse(self.guard.by_password(7))
        self.assertEqual(self.guard.check(7, "dogru-parola")[0], "wrong")
        self.assertEqual(self.guard.check(7, PIN)[0], "ok")

    def test_each_person_has_their_own_secret(self) -> None:
        self.guard.set_one(True)
        self.assertEqual((self.guard.by_password(7), self.guard.by_password(8)), (True, False))
        self.assertEqual(self.guard.check(7, PIN)[0], "wrong")
        self.assertEqual(self.guard.check(7, "dogru-parola"), ("ok", 0))
        self.assertTrue(self.guard.is_unlocked(7))
        self.assertFalse(self.guard.is_unlocked(8))
        self.assertEqual(self.guard.check(8, PIN), ("ok", 0))

    def test_wrong_tries_count_for_the_account_wherever_they_were_made(self) -> None:
        self.guard.set_one(True)
        self.guard.check(7, "a")
        self.guard.check(-1, "b")
        self.assertEqual(self.guard.check(7, "c")[0], "locked")
        self.assertGreater(self.guard.locked_remaining_min(-1), 0)
        self.assertEqual(self.guard.check(-1, "dogru-parola")[0], "locked")

    def test_a_new_password_ends_what_the_old_one_opened(self) -> None:
        self.guard.set_one(True)
        self.guard.check(7, "dogru-parola")
        seal = self.guard.seal("anahtar", 7)
        self.accounts[7] = (-1, hash_pin("yeni-parola"))
        self.assertFalse(self.guard.is_unlocked(7))
        self.assertNotEqual(self.guard.seal("anahtar", 7), seal)

    def test_switching_it_does_not_keep_the_other_secrets_window_open(self) -> None:
        self.guard.check(7, PIN)
        self.guard.set_one(True)
        self.assertFalse(self.guard.is_unlocked(7))

    def test_without_a_pin_an_account_is_still_asked(self) -> None:
        self.guard.set_hash("")
        self.guard.set_one(True)
        self.assertEqual((self.guard.asks(7), self.guard.asks(8)), (True, False))
        self.assertFalse(self.guard.is_unlocked(7))


class AccountLinkTests(unittest.TestCase):
    def test_a_person_belongs_to_one_account(self) -> None:
        store = WebUiStore(tmpdir() / "webui.json")
        a, b = store.add("Bir", "parola-bir-1"), store.add("Iki", "parola-iki-2")
        store.link(a, 7)
        self.assertEqual(store.proof(7), store.proof(a))
        store.link(b, 7)
        self.assertEqual((store.proof(7) or (0,))[0], b)
        store.link(b, 0)
        self.assertIsNone(store.proof(7))
        self.assertIsNone(WebUiStore(tmpdir() / "webui.json").proof(7))
        with self.assertRaises(ValueError):
            store.link(-999, 7)


class SwitchTests(WebUiBase):
    PIN = "482913"

    def setUp(self) -> None:
        super().setUp()
        self.me = self.enter()

    def turn_on(self) -> None:
        self.api("pin", {"pin": self.PIN}, self.me)
        self.assertEqual(self.api("onepass", {"on": True, "password": OWNER_PW, "tg": ADMIN}, self.me), (200, {"pin": True, "pw": True}))

    def test_only_the_owners_password_turns_it_on(self) -> None:
        want = {"on": True, "password": OWNER_PW, "tg": ADMIN}
        self.assertEqual(self.api("onepass", want, self.me)[1]["error"], "pin")
        self.api("pin", {"pin": self.PIN}, self.me)
        self.assertEqual(self.api("onepass", {**want, "password": "yanlis"}, self.me)[1], {"error": "pin_wrong", "left": 4, "pw": True})
        self.assertEqual(self.api("onepass", {**want, "tg": 999}, self.me)[0], 400)
        self.assertEqual(self.api("onepass", {"on": 1}, self.me)[0], 400)
        self.assertFalse(self.router._pin.one)
        self.assertEqual(self.api("onepass", want, self.me)[0], 200)
        self.assertTrue(json.loads((self.host.base / "config.json").read_text())["security"]["one_password"])
        self.assertEqual(self.api("secure", who=self.me)[1]["one"]["tg"], ADMIN)

    def test_every_confirmation_asks_for_the_password(self) -> None:
        self.turn_on()
        self.router._pin._unlocked_until.clear()
        self.assertEqual(self.api("logins", {"a": "others"}, self.me), (423, {"error": "pin", "pw": True}))
        self.assertEqual(self.api("pin", {"pin": self.PIN}, self.me)[1], {"error": "pin_wrong", "left": 4, "pw": True})
        self.assertEqual(self.api("pin", {"pin": OWNER_PW}, self.me)[0], 200)
        self.assertEqual(self.api("logins", {"a": "others"}, self.me)[0], 200)
        self.assertTrue(self.api("session", who=self.me)[1]["pw"])

    def test_other_accounts_have_their_own_and_cannot_switch_it(self) -> None:
        self.turn_on()
        self.assertEqual(self.api("accounts", {"a": "add", "name": "Okur", "password": "okur-parola", "manage": False, "sections": [], "tg": OPERATOR}, self.me)[0], 200)
        reader = self.enter("Okur", "okur-parola")
        self.assertEqual(self.api("logins", {"a": "others"}, reader)[1], {"error": "pin", "pw": True})
        self.assertEqual(self.api("pin", {"pin": OWNER_PW}, reader)[0], 403)
        self.assertEqual(self.api("pin", {"pin": "okur-parola"}, reader)[0], 200)
        self.assertEqual(self.api("logins", {"a": "others"}, reader)[0], 200)
        self.assertEqual(self.api("onepass", {"on": False}, reader)[0], 403)
        self.assertTrue(self.router._pin.by_password(OPERATOR))
        for bad in (999, "7", True):
            self.assertEqual(self.api("accounts", {"a": "add", "name": "Ucuncu", "password": "baska-parola", "manage": False, "tg": bad}, self.me)[0], 400, bad)
        self.assertEqual(self.api("accounts", who=self.me)[1]["list"][1]["tg"], OPERATOR)

    def test_off_again_brings_the_pin_back(self) -> None:
        self.turn_on()
        self.router._pin._unlocked_until.clear()
        self.assertEqual(self.api("onepass", {"on": False}, self.me)[1]["error"], "pin")
        self.api("pin", {"pin": OWNER_PW}, self.me)
        self.assertEqual(self.api("onepass", {"on": False}, self.me), (200, {"pin": True, "pw": False}))
        self.assertEqual(self.api("pin", {"pin": self.PIN}, self.me)[0], 200)

    def test_a_new_pin_does_not_count_as_a_wrong_password(self) -> None:
        self.turn_on()
        self.assertEqual(self.api("pinset", {"pin": "739154"}, self.me)[0], 200)
        self.assertEqual(self.router._pin._records, {})
        self.assertTrue(self.router._pin.is_unlocked((self.store.owner() or {})["id"]))

    def test_the_terminal_takes_the_password_or_a_finger(self) -> None:
        self.turn_on()
        self.assertEqual(self.api("term", {"op": "enable"}, self.me)[0], 200)
        self.assertEqual(self.api("term", {"op": "open", "pin": self.PIN}, self.me)[1]["error"], "pin_wrong")
        self.assertEqual(self.api("term", {"op": "open", "pin": OWNER_PW}, self.me)[0], 200)
        key = self.api("bio", {"a": "set", "device": "app:1"}, self.me)[1]["key"]
        self.api("term", {"op": "close"}, self.me)
        self.assertEqual(self.api("term", {"op": "open", "device": "app:1", "key": "x"}, self.me)[1]["error"], "bio_gone")
        self.assertEqual(self.api("term", {"op": "open", "device": "app:1", "key": key}, self.me)[0], 200)

    def test_a_changed_password_makes_the_fingers_key_worthless(self) -> None:
        self.turn_on()
        key = self.api("bio", {"a": "set", "device": "app:1"}, self.me)[1]["key"]
        self.assertEqual(self.api("bio", {"a": "use", "device": "app:1", "key": key}, self.me)[0], 200)
        self.assertEqual(self.api("account", {"old": OWNER_PW, "password": "yeni-parola-2"}, self.me)[0], 200)
        self.assertEqual(self.api("bio", {"a": "use", "device": "app:1", "key": key}, self.me)[1]["error"], "bio_gone")

    def test_in_the_mini_app(self) -> None:
        h = self.host
        token = h.login()
        self.assertEqual(h.api("secure", None, token)[1]["one"], {"on": False, "name": "Sahip", "mine": False, "tg": 0, "people": [{"id": ADMIN, "name": h.api("secure", None, token)[1]["one"]["people"][0]["name"]}]})
        h.api("pin", {"pin": self.PIN}, token)
        self.assertEqual(h.api("onepass", {"on": True, "password": OWNER_PW}, token)[0], 200)
        self.assertEqual((self.store.owner() or {})["tg"], ADMIN)      # whoever turned it on there is the owner in Telegram
        self.router._pin._unlocked_until.clear()
        self.assertEqual(h.api("pinoff", {}, token)[1], {"error": "pin", "pw": True})
        self.assertEqual(h.api("pin", {"pin": OWNER_PW}, token)[0], 200)
        self.assertEqual(h.api("pinoff", {}, token)[0], 200)

    def test_an_admin_who_is_not_the_owner_cannot_turn_it_off(self) -> None:
        self.turn_on()
        self.store.link((self.store.owner() or {})["id"], 0)
        self.assertEqual(self.host.api("onepass", {"on": False}, self.host.login())[0], 403)

    def test_without_an_account_there_is_nothing_to_turn_on(self) -> None:
        self.store._data["users"].clear()
        self.assertEqual(self.host.api("onepass", {"on": True, "password": "x"}, self.host.login())[1]["error"], "no_account")


class ChatTests(unittest.TestCase):
    """A critical button of the chat goes through the Mini App; nothing is typed in the chat."""

    def setUp(self) -> None:
        for patch in (mock.patch("time.sleep", lambda s: None), mock.patch.dict(notify_buttons._app, {"url": "https://qbot.example.net/app"})):
            patch.start()
            self.addCleanup(patch.stop)

    def made(self, pin: str = PIN) -> tuple[Any, FakeChat, Any]:
        r, tg, qbt = _router(pin)
        store = WebUiStore(r._config_path.with_name("webui.json"))
        store.link(store.add("Sahip", OWNER_PW), ADMIN)
        WebUi(r, store)
        r._pin.set_one(True)
        return r, tg, qbt

    def pressed(self, r: Any, tg: FakeChat) -> tuple[int, str]:
        """Press "delete with files": (the prompt's message, the token in its button)."""
        data = f"dc:f:{r._remember_hash(_RC.H1)}:all:0"
        panel = _panel(tg, data)
        _press(r, panel, data)
        button = tg.msgs[panel]["markup"]["inline_keyboard"][0][0]
        return panel, button["web_app"]["url"].split("?p=ok-")[1]

    def app(self, r: Any) -> Any:
        from core.miniapp_auth import AppSession
        from handlers.miniapp import MiniApp
        mini = MiniApp(r, "1:a")
        mini._thread = lambda fn, *a: fn(*a)
        now = time.monotonic()
        return lambda method, name, args, uid=ADMIN: mini.run(method, name, args if method == "GET" else {}, AppSession(uid, "tr", now, now), json.dumps(args).encode())

    def test_the_button_opens_the_app_and_the_action_goes_on_in_the_chat(self) -> None:
        r, tg, qbt = self.made()
        panel, token = self.pressed(r, tg)
        self.assertEqual(_prompts(tg), [])
        run = self.app(r)
        self.assertEqual(run("GET", "confirm", {"id": token})[1]["pw"], True)
        self.assertEqual(run("POST", "confirm", {"id": token, "pin": PIN})[1]["error"], "pin_wrong")
        self.assertEqual(qbt.deleted, [])
        self.assertEqual(run("POST", "confirm", {"id": token, "pin": OWNER_PW})[0], 200)
        self.assertEqual(qbt.deleted, [(_RC.H1, True)])
        self.assertIn("Sayfa", tg.msgs[panel]["text"])
        self.assertEqual(run("POST", "confirm", {"id": token, "pin": OWNER_PW})[1]["error"], "confirm_gone")   # once only

    def test_a_password_written_in_the_chat_is_deleted_and_opens_nothing(self) -> None:
        r, tg, qbt = self.made()
        self.pressed(r, tg)
        mid = _say(r, tg, OWNER_PW)
        self.assertNotIn(mid, tg.msgs)
        self.assertNotIn(_say(r, tg, PIN), tg.msgs)
        self.assertEqual(qbt.deleted, [])

    def test_nobody_else_and_nothing_old_can_confirm(self) -> None:
        r, tg, qbt = self.made()
        _panel_id, token = self.pressed(r, tg)
        run = self.app(r)
        with mock.patch.object(r._auth, "get_role", return_value=r._auth.get_role(ADMIN)):
            self.assertEqual(run("POST", "confirm", {"id": token, "pin": OWNER_PW}, 8)[0], 404)
        self.assertEqual(run("POST", "confirm", {"id": "ş" * 16, "pin": OWNER_PW})[0], 404)
        _press(r, _panel(tg, "mn:home"), "mn:home")   # something else was pressed: the question is over
        self.assertEqual(run("GET", "confirm", {"id": token})[0], 404)
        _panel_id, token = self.pressed(r, tg)
        r._waits()[ADMIN].until = 0.0
        self.assertEqual(run("POST", "confirm", {"id": token, "pin": OWNER_PW})[0], 404)
        self.assertEqual(qbt.deleted, [])

    def test_without_the_mini_app_the_chat_takes_the_pin(self) -> None:
        r, tg, qbt = self.made()
        with mock.patch.dict(notify_buttons._app, {"url": ""}):
            data = f"dc:f:{r._remember_hash(_RC.H1)}:all:0"
            _press(r, _panel(tg, data), data)
            self.assertEqual(len(_prompts(tg)), 1)
            _say(r, tg, PIN)
        self.assertEqual(qbt.deleted, [(_RC.H1, True)])

    def test_with_neither_the_action_is_refused(self) -> None:
        r, tg, qbt = self.made(pin="")
        with mock.patch.dict(notify_buttons._app, {"url": ""}):
            data = f"dc:f:{r._remember_hash(_RC.H1)}:all:0"
            panel = _panel(tg, data)
            _press(r, panel, data)
        self.assertIn("WebUI", tg.msgs[panel]["text"])
        self.assertEqual(qbt.deleted, [])

    def test_the_terminal_opens_the_same_way(self) -> None:
        r, tg, _qbt = self.made()
        r._save_terminal("enabled", True)
        panel = _panel(tg, "sh:o")
        _press(r, panel, "sh:o")
        url = tg.msgs[panel]["markup"]["inline_keyboard"][0][0]["web_app"]["url"]
        self.assertIsNone(r._term().get(ADMIN, ADMIN))
        self.assertEqual(self.app(r)("POST", "confirm", {"id": url.split("?p=ok-")[1], "pin": OWNER_PW})[0], 200)
        self.assertIsNotNone(r._term().get(ADMIN, ADMIN))
        r._term().close_all()


if __name__ == "__main__":
    unittest.main()
