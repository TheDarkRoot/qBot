"""The second step of signing in, the QR codes, and the switch that holds the automations."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import unittest
from datetime import datetime
from typing import Any
from unittest import mock

from core import agenda, notices, pausing, qr, twostep
from core import notify_buttons as nb
from core.state import StateStore
from tests.helpers import tmpdir
from tests.test_webui import OWNER_PW, WebUiBase

SECRET = base64.b32encode(b"12345678901234567890").decode()


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Key:
    """A fingerprint reader of a browser, made of a private number."""

    def __init__(self, host: str = "qbot.example.net", number: int = 0x1234567890ABCDEF) -> None:
        self.host, self.d, self.id = host, number, b64(b"key-one")
        self.x, self.y = self.times(number)

    @staticmethod
    def times(number: int) -> tuple[int, int]:
        out, add = (0, 1, 0), (*twostep._G, 1)
        while number:
            if number & 1:
                out = twostep._add(out, add)
            add, number = twostep._double(add), number >> 1
        inv = pow(out[2], -1, twostep._P)
        return out[0] * inv * inv % twostep._P, out[1] * inv ** 3 % twostep._P

    def sign(self, message: bytes, k: int = 0xABCDEF123) -> bytes:
        r = self.times(k)[0] % twostep._N
        s = pow(k, -1, twostep._N) * (int.from_bytes(hashlib.sha256(message).digest(), "big") + r * self.d) % twostep._N
        parts = b"".join(b"\x02" + bytes([len(raw)]) + raw for v in (r, s) if (raw := v.to_bytes(v.bit_length() // 8 + 1, "big")))
        return b"\x30" + bytes([len(parts)]) + parts

    def say(self, kind: str, challenge: str, host: str = "", flags: int = 5) -> tuple[bytes, bytes]:
        client = json.dumps({"type": f"webauthn.{kind}", "challenge": challenge, "origin": f"https://{host or self.host}"}).encode()
        return client, hashlib.sha256((host or self.host).encode()).digest() + bytes([flags]) + bytes(4)

    def made(self, challenge: str) -> dict[str, Any]:
        client, auth = self.say("create", challenge)
        return {"id": self.id, "client": b64(client), "auth": b64(auth), "key": b64(twostep._SPKI + self.x.to_bytes(32, "big") + self.y.to_bytes(32, "big"))}

    def answer(self, challenge: str, **how: Any) -> dict[str, Any]:
        client, auth = self.say("get", challenge, **how)
        return {"id": self.id, "client": b64(client), "auth": b64(auth), "sig": b64(self.sign(auth + hashlib.sha256(client).digest()))}


class CodeTests(unittest.TestCase):
    def test_codes_of_the_standard(self) -> None:
        for at, code in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")):
            self.assertEqual(twostep.check_totp(SECRET, code, now=at), at // 30)
            self.assertEqual(twostep.check_totp(SECRET, code[:3] + " " + code[3:], now=at + 30), at // 30)   # a clock that differs a little
            self.assertEqual(twostep.check_totp(SECRET, code, now=at + 90), 0)
            self.assertEqual(twostep.check_totp(SECRET, code, used=at // 30, now=at), 0)   # not twice
        for bad in ("", "12345", "1234567", "abcdef", "２８７０８２x"):
            self.assertEqual(twostep.check_totp(SECRET, bad, now=59), 0)

    def test_a_key_only_answers_for_its_own_address_and_question(self) -> None:
        key = Key()
        stored = twostep.read_new_key(key.made("abc"), "abc")
        self.assertTrue(twostep.check_key(stored, key.answer("q1"), "q1"))
        self.assertFalse(twostep.check_key(stored, key.answer("q1"), "q2"))
        self.assertFalse(twostep.check_key(stored, key.answer("q1", host="evil.example"), "q1"))
        self.assertFalse(twostep.check_key(stored, key.answer("q1", flags=1), "q1"))   # touched, but nobody recognised
        self.assertFalse(twostep.check_key(stored, {**key.answer("q1"), "sig": b64(key.sign(b"other"))}, "q1"))
        self.assertFalse(twostep.check_key(stored, Key(number=99).answer("q1"), "q1"))
        for bad in ({}, {"client": 5}, {"client": "!!", "auth": "", "sig": ""}, {**key.answer("q1"), "sig": "MAA"}):
            self.assertFalse(twostep.check_key(stored, bad, "q1"))
        with self.assertRaises(ValueError):
            twostep.read_new_key(key.made("abc"), "other")

    def test_qr_codes(self) -> None:
        for length, size in ((5, 21), (60, 33), (213, 57)):
            grid = qr.make("a" * length)
            self.assertEqual((len(grid), len(grid[0])), (size, size))
            self.assertEqual([grid[0][i] for i in range(7)], [True] * 7)
        # A code whose fields were read back with an independent reader when this was written.
        text = "".join("1" if v else "0" for row in qr.make("http://192.168.1.1:7268/") for v in row)
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest()[:16], "b5af77e0f431c914")
        self.assertRaises(ValueError, qr.make, "a" * 214)
        self.assertEqual(len(qr.for_console("abc").split("\n")), 13)
        self.assertTrue(qr.path("abc")[1].startswith("M0 0h1v1h-1z"))


class SignInTests(WebUiBase):
    NAME, WORD = "Sahip", OWNER_PW

    def setUp(self) -> None:
        super().setUp()
        self.me = self.enter()

    def turn_on(self) -> tuple[str, list[str]]:
        self.assertEqual(self.api("twostep", {"a": "begin", "old": "yanlis"}, self.me)[0], 403)
        begun = self.api("twostep", {"a": "begin", "old": self.WORD}, self.me)[1]
        self.assertGreater(begun["size"], 20)
        self.assertEqual(self.api("twostep", {"a": "on", "code": "000"}, self.me), (400, {"error": "code"}))
        out = self.api("twostep", {"a": "on", "code": self.code(begun["secret"], -1)}, self.me)[1]
        self.assertEqual(len(out["codes"]), twostep.SPARE_CODES)
        return begun["secret"], out["codes"]

    @staticmethod
    def code(secret: str, ahead: int = 0) -> str:
        return twostep._code(secret, int(time.time() // 30) + ahead)

    def test_code_after_the_password(self) -> None:
        secret, spare = self.turn_on()
        self.assertNotIn(spare[0], self.store.path.read_text())
        visit = self.ui.answer("POST", "login", {}, self.visit({}), json.dumps({"name": self.NAME, "password": self.WORD, "remember": True}).encode())
        self.assertEqual((visit[0], visit[2]), (200, {}))   # no session yet
        ticket = visit[1]["step"]
        self.assertEqual(self.api("step", {"step": ticket, "code": "123"})[1]["error"], "code")
        code, obj, jar = self.ui.answer("POST", "step", {}, self.visit({}), json.dumps({"step": ticket, "code": self.code(secret)}).encode())
        self.assertEqual((code, obj), (200, {"ok": True}))
        self.assertGreater(jar["session"][1], 86400)
        self.assertEqual(self.api("step", {"step": ticket, "code": self.code(secret, 1)})[1]["error"], "step_gone")   # used up
        again = self.api("login", {"name": self.NAME, "password": self.WORD})[1]["step"]
        self.assertEqual(self.api("step", {"step": again, "code": self.code(secret)})[0], 403)   # the same code again
        self.assertEqual(self.api("step", {"step": again, "code": spare[0].upper().replace("-", " ")})[0], 200)
        again = self.api("login", {"name": self.NAME, "password": self.WORD})[1]["step"]
        self.assertEqual(self.api("step", {"step": again, "code": spare[0]})[0], 403)
        for _ in range(4):
            self.api("step", {"step": again, "code": "1"})
        self.assertEqual(self.api("step", {"step": again, "code": spare[1]})[1]["error"], "step_gone")
        self.assertEqual(self.api("twostep", who=self.me)[1]["spare"], twostep.SPARE_CODES - 1)

    def test_too_many_wrong_codes_stop_the_account_not_the_address(self) -> None:
        self.turn_on()
        seen = set()
        for _ in range(5):
            ticket = self.api("login", {"name": self.NAME, "password": self.WORD})[1]["step"]
            seen |= {self.api("step", {"step": ticket, "code": "111111x"})[0] for _ in range(4)}
        self.assertEqual(seen, {403, 429})

    def test_fingerprint(self) -> None:
        self.assertEqual(self.api("twostep", {"a": "key", "old": self.WORD}, self.me)[0], 409)   # codes come first
        self.turn_on()
        key = Key()
        asked = self.api("twostep", {"a": "key", "old": self.WORD}, self.me)[1]
        self.assertEqual(self.api("twostep", {"a": "keyadd", **key.made("other")}, self.me), (400, {"error": "key_bad"}))
        self.assertEqual(self.api("twostep", {"a": "keyadd", **key.made(asked["challenge"]), "name": "Telefon"}, self.me)[0], 200)
        self.assertEqual(self.api("twostep", who=self.me)[1]["keys"][0]["n"], "Telefon")
        step = self.api("login", {"name": self.NAME, "password": self.WORD})[1]
        self.assertEqual(step["keys"], [{"id": key.id, "host": key.host}])
        self.assertEqual(self.api("step", {"step": step["step"], "key": key.answer("x")})[0], 403)
        self.assertEqual(self.api("step", {"step": step["step"], "key": key.answer(step["challenge"])})[0], 200)
        self.assertEqual(self.api("twostep", {"a": "keydel", "i": 0, "old": self.WORD}, self.me)[0], 200)
        self.assertEqual(self.api("twostep", {"a": "off", "old": self.WORD}, self.me)[0], 200)
        self.assertNotIn("step", self.api("login", {"name": self.NAME, "password": self.WORD})[1])

    def visit(self, who: dict[str, str]) -> Any:
        from handlers.webui.app import Visit
        return Visit(addr="203.0.113.77", agent="Test", **who)


class HoldTests(WebUiBase):
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(pausing.HOLD.set, 0)

    def test_kept_over_a_restart_and_ends_by_itself(self) -> None:
        state = StateStore(tmpdir() / "state.json")
        one = pausing.Hold()
        one.attach(state)
        self.assertFalse(one.on)
        self.assertGreater(one.set(3600), time.time())
        two = pausing.Hold()
        two.attach(state)
        self.assertTrue(two.on)
        with mock.patch("core.pausing.time.time", return_value=time.time() + 4000):
            self.assertFalse(two.on)
        self.assertEqual(two.set(None), pausing.FOREVER)
        self.assertEqual(two.set(0), 0)

    def test_the_switch_and_the_card(self) -> None:
        me = self.enter()
        self.assertEqual(self.api("now", who=me)[1]["hold"], 0)
        self.assertEqual(self.api("hold", {"sec": None}, me)[1], {"hold": -1})
        self.assertEqual(self.api("now", who=me)[1]["hold"], -1)
        for bad in ({"sec": 5}, {"sec": "x"}, {"sec": True}):
            self.assertEqual(self.api("hold", bad, me)[0], 400)
        self.store.add("Okur", "baska-parola", False, [])
        self.ui.sync()
        reader = self.enter("Okur", "baska-parola")
        self.assertEqual(self.api("hold", {"sec": 0}, reader)[0], 403)
        self.assertEqual(self.api("now", who=reader), (200, {"jobs": [], "hold": -1, "next": []}))

    def test_a_finished_job_is_told_when_nobody_looks(self) -> None:
        me = self.enter()
        sess = mock.Mock(uid=self.store.users()[0]["id"], lang="tr")
        notices.LOG._rows = []
        self.api("now", who=me)
        self.ui._tell(sess, "job_search_done", "search", query="a <b>", count=3)
        self.assertEqual(notices.LOG.rows(), [])   # the page is open
        self.ui._here.clear()
        self.ui._tell(sess, "job_search_done", "search", query="a <b>", count=3)
        self.assertEqual([(r["p"], "a <b>" in r["x"]) for r in notices.LOG.rows()], [("search", True)])


class AgendaTests(unittest.TestCase):
    def test_the_next_things(self) -> None:
        cfg = {"auto_tasks": {"opkg_enabled": True, "opkg_frequency": "daily", "opkg_time": "04:00"}, "scheduler": {"enabled": True, "night_start": "01:00", "night_end": "07:00"},
               "auto_backup": {"enabled": True, "weekday": 0, "time": "04:30", "key": "k"}, "smart": {"auto_enabled": True, "auto_frequency": "daily", "auto_hour": 0}}
        now = datetime(2026, 12, 27, 23, 50)   # a Sunday
        pcs = [("Ofis", {"enabled": True, "action": "wake", "time": "08:00"}), ("Ofis", {"enabled": False, "action": "off", "time": "09:00"})]
        got = agenda.upcoming(lambda s: cfg.get(s, {}), now, pcs, lambda job, day: day.weekday() == 0, hours=24)
        self.assertEqual([r["k"] for r in got], ["smart", "night", "opkg", "backup", "dayl", "pc-wake"])
        self.assertEqual(got[-1], {"k": "pc-wake", "t": int(datetime(2026, 12, 28, 8, 0).timestamp()), "n": "Ofis"})
        self.assertEqual(agenda.upcoming(lambda s: {}, now), [])
        for hour, day in ((23, 28), (2, 27)):   # a daily job stands there once, whichever day it is due
            care = agenda.upcoming(lambda s: {"goals": {"night": {"on": True, "at": "04:00"}}} if s == "flows" else {}, now.replace(hour=hour))
            self.assertEqual(care, [{"k": "care", "t": int(datetime(2026, 12, day, 4, 0).timestamp()), "n": ""}])


class ButtonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(nb.set_web_url, "")
        self.addCleanup(nb.set_app_url, "")
        self.addCleanup(nb.set_web_people, lambda: [])
        self.tr = mock.Mock(t=lambda key: key)

    def test_the_webui_opens_from_a_notification_in_the_admins_chats_only(self) -> None:
        nb.set_web_people(lambda: [5])
        for bad in ("", "http://qbot", "qbot.example.net", "ftp://a.b"):
            nb.set_web_url(bad)
            self.assertEqual(nb.app_rows(self.tr, "list"), [])
        nb.set_web_url("http://192.168.1.1:7268/")
        markup = {"inline_keyboard": nb.app_rows(self.tr, "list-err") + [[{"text": "x", "callback_data": "y"}]]}
        self.assertEqual(markup["inline_keyboard"][0][0]["url"], "http://192.168.1.1:7268/#list-err")
        self.assertEqual(nb.for_chat(5, markup), markup)
        self.assertEqual(nb.for_chat(6, markup), {"inline_keyboard": [[{"text": "x", "callback_data": "y"}]]})
        nb.set_app_url("https://a.b/app")
        both = nb.app_rows(self.tr, "home")[0]
        self.assertEqual([("web_app" in b, b.get("url")) for b in both], [(True, None), (False, "http://192.168.1.1:7268/#home")])
        self.assertIsNone(nb.for_chat(-100, {"inline_keyboard": [both]}))


if __name__ == "__main__":
    unittest.main()
