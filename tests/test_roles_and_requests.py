"""Operators, add requests and who added what."""

from __future__ import annotations

import json
import time
import unittest
from typing import Any
from unittest import mock

from tests.helpers import _MemState, bare_router, press, tmpdir


class OperatorRoleTests(unittest.TestCase):
    def test_auth_promotion(self) -> None:
        from core.auth import AuthManager, Role

        auth = AuthManager([1], [2, 3], operator_ids=[3, 1])
        self.assertEqual((auth.get_role(1), auth.get_role(2), auth.get_role(3)), (Role.ADMIN, Role.USER, Role.OPERATOR))
        self.assertTrue(auth.set_operator(2, True))
        self.assertFalse(auth.set_operator(2, True))
        self.assertFalse(auth.set_operator(1, True))
        self.assertTrue(auth.set_operator(3, False))
        self.assertEqual((auth.list_operators(), auth.list_users()), ([2], [3]))
        self.assertTrue(auth.remove_user(2))
        self.assertFalse(auth.add_user(1))
        self.assertTrue(Role.OPERATOR.can_control and not Role.USER.can_control)

    def test_routes_commands_and_menus(self) -> None:
        from core.auth import Role
        from handlers import commands as C
        from handlers.routing import ROUTES
        from tests.helpers import translator

        for kind in ("ac", "dc", "ba", "gl", "sp", "ft", "tl", "tm", "pr", "sr"):
            self.assertTrue(ROUTES[kind].allows(Role.OPERATOR), kind)
        for kind in ("cf", "sh", "pc", "up", "sv", "us", "bk", "hk", "ab", "cg", "sy"):
            self.assertFalse(ROUTES[kind].allows(Role.OPERATOR), kind)
            self.assertTrue(ROUTES[kind].allows(Role.ADMIN), kind)
        self.assertFalse(ROUTES["ac"].allows(Role.USER))
        def names(access: Any) -> set[str]:
            return {c.name for c in C.visible_commands(access)}

        self.assertTrue({"pauseall", "search", "speed"} <= names("operator") <= names(True))
        self.assertFalse({"settings", "update", "pc", "wake"} & names(Role.OPERATOR))
        self.assertFalse({"pauseall", "search"} & names(False))
        self.assertIn("/pauseall", C.build_help(translator("en"), Role.OPERATOR, "1"))
        plan = C.plan_menu_registration(translator("en"), ["en"], [1], {}, operator_ids=[5, 1])
        scopes = {json.dumps(scope.get("scope")): cmds for scope, cmds in plan}
        op_cmds = {c["command"] for c in scopes[json.dumps({"type": "chat", "chat_id": 5})]}
        self.assertIn("pauseall", op_cmds)
        self.assertNotIn("settings", op_cmds)
        self.assertNotIn(json.dumps({"type": "chat", "chat_id": 1}) + "x", scopes)

    def test_operator_can_control_torrents_but_not_settings(self) -> None:
        from core.auth import AuthManager
        from tests.helpers import callback

        r = bare_router()
        r._auth = AuthManager([7], [], operator_ids=[9])
        r._chat_allowed = lambda chat: True
        r._run_torrent_action = mock.Mock()
        r._handle_settings_callback = mock.Mock()
        r._handle_callback(callback("ac:ps:abcdef123456:all:0", user_id=9))
        r._run_torrent_action.assert_called_once()
        r._handle_callback(callback("cf:m", user_id=9))
        r._handle_settings_callback.assert_not_called()
        self.assertTrue(any(c[0] == "answer" and c[2] for c in r._tg.calls))

    def test_users_panel_promotes_and_saves(self) -> None:
        from core.auth import AuthManager

        cfg = tmpdir() / "config.json"
        cfg.write_text("{}")
        r = bare_router(cfg)
        r._auth = AuthManager([7], [8])
        refreshed: list[int] = []
        r._on_language_change = lambda: refreshed.append(1)
        press(r, "us:op:8")
        saved = json.loads(cfg.read_text())["telegram"]
        self.assertEqual((saved["operator_ids"], saved["user_ids"]), ([8], []))
        self.assertEqual(refreshed, [1])
        self.assertIn("8", r.updates[-1][1])
        press(r, "us:op:8")
        self.assertEqual(json.loads(cfg.read_text())["telegram"]["operator_ids"], [])


class AdderTests(unittest.TestCase):
    def test_hashes(self) -> None:
        from core import adders
        hexhash = "0123456789abcdef0123456789abcdef01234567"
        b32 = __import__("base64").b32encode(bytes.fromhex(hexhash)).decode()
        self.assertEqual(adders.normalize_hash(hexhash.upper()), hexhash)
        self.assertEqual(adders.normalize_hash(b32), hexhash)
        self.assertEqual(adders.normalize_hash("xyz"), "")
        links = [f"magnet:?xt=urn:btih:{hexhash}&dn=a", f"magnet:?xt=urn:btih:{b32}", "https://x/y.torrent"]
        self.assertEqual(adders.hashes_from_links(links), [hexhash])

    def test_record_notice_prune_and_cap(self) -> None:
        from core import adders
        st = _MemState()
        h1, h2 = "a" * 40, "b" * 40
        adders.record(st, [h1], 42, now=1000.0)
        adders.record(st, [h2], 43, now=1000.0)
        self.assertEqual(adders.take_notice(st, h2.upper()), 43)
        self.assertIsNone(adders.take_notice(st, h2), "told once")
        self.assertEqual(adders.owner(st, h2), 43, "kept for My torrents (v2.30)")
        first = 1000.0 + adders.PRUNE_GRACE_SEC + 1
        self.assertEqual(adders.prune(st, [h2], now=first), 0, "v2.31: first only marked as missing")
        self.assertEqual(adders.prune(st, [h2], now=first + adders.GONE_GRACE_SEC + 1), 1)
        self.assertIsNone(adders.owner(st, h1), "deleted from qBittorrent: forgotten")
        with mock.patch.object(adders, "MAX_ENTRIES", 3):
            adders.record(st, [f"{n:040x}" for n in range(5)], 1, now=5000.0)
        self.assertEqual(len(st.get(adders.STATE_KEY)), 3)


class AddersTests(unittest.TestCase):
    def test_added_since_and_today(self) -> None:
        from core import adders
        st = _MemState()
        now = time.time()
        adders.record(st, ["a" * 40], 8, now=now - 3 * 86400)
        adders.record(st, ["b" * 40], 8, now=now)
        adders.record(st, ["c" * 40], 9, now=now)
        self.assertEqual(adders.added_since(st, 8, adders.start_of_today(now)), ["b" * 40])
        start = adders.start_of_today(now)
        self.assertLessEqual(start, now)
        self.assertLess(now - start, 86400 + 3600)

    def test_a_returning_torrent_is_kept(self) -> None:
        from core import adders
        st = _MemState()
        t0 = 1_000_000.0
        adders.record(st, ["a" * 40], 8, now=t0)
        later = t0 + adders.PRUNE_GRACE_SEC + 10
        self.assertEqual(adders.prune(st, [], now=later), 0)
        self.assertIn("gone_at", st.get(adders.STATE_KEY)["a" * 40])
        self.assertEqual(adders.prune(st, ["A" * 40], now=later + 60), 0)
        self.assertNotIn("gone_at", st.get(adders.STATE_KEY)["a" * 40], "back in the list: the mark is cleared")
        self.assertEqual(adders.prune(st, [], now=later + 120), 0)
        self.assertEqual(adders.prune(st, [], now=later + 120 + adders.GONE_GRACE_SEC + 1), 1)
        self.assertIsNone(adders.owner(st, "a" * 40))


class AddRequestsTests(unittest.TestCase):
    def test_messages_order_close_and_expire(self) -> None:
        from core import add_requests as A
        st = _MemState()
        t0 = time.time()
        r1 = A.create(st, 8, "links", "One", links=["magnet:?xt=urn:btih:" + "1" * 40], now=t0 - 100)
        r2 = A.create(st, 9, "file", "Two", file_id="F", filename="two.torrent", now=t0 - 50)
        r3 = A.create(st, 8, "links", "Old", links=["x"], now=t0 - A.MAX_AGE_SEC - 5)
        assert r1 and r2 and r3
        A.set_messages(st, r1, {7: 501, 77: 502, 78: 0})
        self.assertEqual(A.admin_messages(A.get(st, r1) or {}), {7: 501, 77: 502}, "a failed send (0) is not kept")
        self.assertEqual([rid for rid, _v in A.pending(st)], [r1, r2], "oldest first, the expired one left out")
        self.assertEqual([rid for rid, _v in A.pending(st, 8)], [r1])
        self.assertIsNone(A.get(st, r3), "expired requests can no longer be approved")
        self.assertIsNone(A.close(st, r1, user_id=9), "only the person who asked may withdraw it")
        self.assertEqual(A.close(st, r1, user_id=8)["label"], "One")
        self.assertIsNone(A.close(st, r1))
        old = A.expire(st, now=t0)
        self.assertEqual([rid for rid, _v in old], [r3])
        self.assertEqual(A.expire(st, now=t0), [])
        self.assertEqual(A.admin_messages({"msgs": {"7": "x", "8": 3}}), {8: 3})
        self.assertEqual(A.admin_messages({"msgs": "bad"}), {})


if __name__ == "__main__":
    unittest.main()
