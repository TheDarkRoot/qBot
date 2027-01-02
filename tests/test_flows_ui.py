"""The automation engine seen from the outside: its hands on the device, the pages, the chat and who may use them."""

from __future__ import annotations

import time
from typing import Any
from unittest import mock

from api.qbittorrent import QBittorrentError
from handlers.features.flows import FlowHands
from tests import test_miniapp, test_webui
from tests.test_miniapp import ADMIN, OPERATOR

RULE = {"name": "Biten", "level": "do", "when": {"k": "done"}, "ifs": [{"k": "name", "v": "film"}], "then": [{"k": "delete", "v": True}]}


def quiet(base: type) -> type:
    """The same set-up without the tests that come with it."""
    return type("Quiet", (base,), dict.fromkeys(n for n in dir(base) if n.startswith("test_")))


class FlowPageTests(quiet(test_miniapp.MiniAppTests)):  # type: ignore[misc]
    def setUp(self) -> None:
        super().setUp()
        self.token = self.login()

    def ok(self, name: str, body: Any = None) -> dict[str, Any]:
        code, data = self.api(name, body, self.token)
        self.assertEqual(code, 200, (name, body, data))
        return data

    def field(self, name: str, body: Any) -> str:
        code, data = self.api(name, body, self.token)
        self.assertEqual(code, 400, data)
        return str(data.get("field"))

    def test_goals_and_rules_are_saved(self) -> None:
        self.assertFalse(any(g["on"] for g in self.ok("flows")["goals"].values()), "nothing is on until somebody turns it on")
        self.ok("flowgoal", {"name": "disk", "v": {"on": True, "gb": 50}})
        self.assertEqual(self.field("flowgoal", {"name": "disk", "v": {"gb": 0}}), "gb")
        self.assertFalse(self.ok("flowgoal", {"name": "series", "v": {"on": True}})["goal"]["on"], "without a series there is nothing to follow")
        self.assertTrue(self.ok("flowgoal", {"name": "series", "v": {"on": True, "shows": [{"name": "Dizi"}]}})["goal"]["on"])
        rule = self.ok("flowrule", {"a": "save", "rule": RULE})["rules"][0]
        self.assertEqual(self.field("flowrule", {"a": "save", "rule": {**RULE, "then": [{"k": "shell", "v": "reboot"}]}}), "then")
        self.ok("flowrule", {"a": "on", "id": rule["id"], "on": False})
        out = self.ok("flows")
        self.assertEqual((out["goals"]["disk"]["gb"], out["goals"]["disk"]["on"], out["rules"][0]["on"]), (50, True, False))
        self.assertTrue(self.router._cfg_section("flows")["goals"]["disk"]["on"], "it is in the settings, so backups have it")
        self.ok("flowrule", {"a": "del", "id": rule["id"]})
        self.assertEqual(self.ok("flows")["rules"], [])
        self.assertEqual(self.api("flowrule", {"a": "del", "id": "x"}, self.token)[0], 400)

    def test_a_series_shows_where_it_stands(self) -> None:
        flows = self.router._flows
        self.assertEqual(self.api("flownow", {}, self.token)[0], 409, "the goal is off")
        show = self.ok("flowgoal", {"name": "series", "v": {"on": True, "shows": [{"name": "Dizi", "last": [1, 2]}]}})["goal"]["shows"][0]
        flows._got(show["id"], [1, 5])
        flows._mem["last"][f"show:{show['id']}"] = 1000.0
        seen = self.ok("flows")["goals"]["series"]["shows"][0]
        self.assertEqual((seen["last"], seen["at"], seen["none"]), ([1, 5], 1000, False))
        self.ok("flownow", {})
        self.assertEqual(self.ok("flows")["goals"]["series"]["shows"][0]["at"], 0)
        self.ok("flowgoal", {"name": "series", "v": {"shows": [{**seen, "last": [1, 3]}]}})
        self.assertEqual(self.ok("flows")["goals"]["series"]["shows"][0]["last"], [1, 3], "a step back is possible")

    def test_trying_a_rule_out_does_nothing(self) -> None:
        before = [t["hash"] for t in self.qbt.torrents]
        out = self.ok("flowtest", {"when": {"k": "added"}, "ifs": []})
        self.assertEqual((out["count"], [t["hash"] for t in self.qbt.torrents]), (len(before), before))
        self.assertEqual(self.ok("flowtest", {"when": {"k": "net"}})["count"], 0)

    def test_only_admins(self) -> None:
        token = self.login(OPERATOR)
        for name, body in (("flows", None), ("flowparts", None), ("flowrule", {"a": "save", "rule": RULE}), ("flowask", {"id": "x", "yes": True})):
            self.assertEqual(self.api(name, body, token)[0], 403, name)
        self.assertNotIn("asks", self.api("now", None, token)[1])

    def test_a_question_on_the_page(self) -> None:
        flows, h = self.router._flows, self.qbt.torrents[0]["hash"]
        with mock.patch.object(self.router._tg, "send_message", return_value={"message_id": 77}) as sent:
            flows.offer("goal:repair", "", [{"k": "delete", "v": True, "h": [h], "n": "Film <1>"}], ("fl_w_drop", {"name": "Film <1>"}), ("fl_y_stalled", {"hours": 30}), "ask")
        chat, text = sent.call_args.args
        self.assertEqual(chat, ADMIN)
        self.assertIn("Film &lt;1&gt;", text)
        self.assertRegex(sent.call_args.kwargs["reply_markup"]["inline_keyboard"][-1][0]["callback_data"], r"^fw:yd:\w{8}$")
        self.assertEqual(self.ok("now")["asks"], 1)
        ask = self.ok("flows")["asks"][0]
        self.assertIn("Film <1>", ask["x"])
        with mock.patch.object(self.qbt, "delete_torrents") as gone, mock.patch.object(self.router._tg, "edit_message_text") as edited:
            out = self.ok("flowask", {"id": ask["id"], "yes": True})
        self.assertEqual(edited.call_args.args[:2], (ADMIN, 77), "the message in the chat shows that it was answered elsewhere")
        gone.assert_called_once_with([h], delete_files=True)
        self.assertEqual((out["r"]["s"], self.ok("now")["asks"]), ("done", 0))
        self.assertEqual(self.api("flowask", {"id": ask["id"], "yes": True}, self.token)[0], 404)
        self.ok("flowlog", {})
        self.assertEqual(self.ok("flows")["log"], [])

    def test_the_hands(self) -> None:
        hands, h = FlowHands(self.router), self.qbt.torrents[0]["hash"]
        for kind, method in (("pause", "pause_torrents"), ("resume", "resume_torrents"), ("recheck", "recheck_torrents"), ("reannounce", "reannounce_torrents")):
            with mock.patch.object(self.qbt, method, create=True) as call:
                hands.do({"k": kind, "h": [h]})
                call.assert_called_once_with([h])
        with mock.patch.multiple(self.qbt, create=True, get_categories=mock.DEFAULT, create_category=mock.DEFAULT, set_category=mock.DEFAULT, set_location=mock.DEFAULT,
                                 get_speed_limits_mode=mock.DEFAULT, toggle_speed_limits_mode=mock.DEFAULT) as fake:
            fake["get_categories"].return_value = {"var": {}}
            hands.do({"k": "cat", "h": [h], "v": "yeni"})
            fake["create_category"].assert_called_once_with("yeni")
            hands.do({"k": "move", "h": [h], "v": "/tmp/x"})
            fake["set_location"].assert_called_once_with([h], "/tmp/x")
            fake["get_speed_limits_mode"].return_value = True
            hands.do({"k": "slow_on"})
            fake["toggle_speed_limits_mode"].assert_not_called()
            hands.do({"k": "slow_off"})
            fake["toggle_speed_limits_mode"].assert_called_once_with()
        with mock.patch.object(self.qbt, "get_torrents", return_value=[]), self.assertRaises(RuntimeError):
            hands.do({"k": "delete", "h": ["0" * 40], "v": True})
        with self.assertRaises(RuntimeError):
            hands.do({"k": "pc_off", "v": 7})

    def test_old_trash_goes_by_the_day_it_was_thrown_away(self) -> None:
        hands, trash = FlowHands(self.router), self.base / ".qbot_trash"
        trash.mkdir()
        old, new = int(time.time()) - 9 * 86400, int(time.time())
        for stamp, name in ((old, "eski.mkv"), (new, "yeni.mkv")):
            (trash / f"{stamp}__{name}").write_bytes(b"x" * 100)
        with mock.patch.object(type(self.router), "_fm_storages", return_value=[{"path": str(self.base)}]):
            self.assertEqual(hands.old_trash(7), (1, 100))
            hands.do({"k": "trash", "v": 7})
        self.assertEqual([p.name for p in trash.iterdir()], [f"{new}__yeni.mkv"])


class FlowChatTests(quiet(test_miniapp.MiniAppTests)):  # type: ignore[misc]
    def press(self, data: str, uid: int = ADMIN) -> list[str]:
        with mock.patch.object(self.router, "_update_msg") as shown, mock.patch.object(self.router, "_run_bg", side_effect=lambda fn, *a, **_k: fn(*a)):
            self.router.handle_update({"callback_query": {"id": "1", "data": data, "from": {"id": uid}, "message": {"message_id": 5, "chat": {"id": uid, "type": "private"}}}})
        return [c.args[2] for c in shown.call_args_list]

    def test_the_panel_switches_goals(self) -> None:
        self.assertIn("Diski dolu bırakma", self.press("fw:m")[0])
        self.press("fw:g:disk")
        self.press("fw:l:disk")
        self.press("fw:g:series")   # no series yet: stays off
        goals = self.router._flows.config()["goals"]
        self.assertEqual((goals["disk"]["on"], goals["disk"]["level"], goals["series"]["on"]), (True, "do", False))
        self.assertIn("Henüz bir şey yok", self.press("fw:log")[0])

    def test_answers(self) -> None:
        flows = self.router._flows
        flows.offer("goal:night", "", [{"k": "slow_on"}], ("fl_w_opkg", {"count": 1, "names": "x"}), ("fl_y_night", {"at": "04:00"}), "ask")
        flows.offer("goal:disk", "", [{"k": "trash", "v": 7}], ("fl_w_trash", {"count": 1, "size": "1", "days": 7}), ("fl_y_night", {"at": "04:00"}), "do")
        asks = {a["src"]: a for a in flows.view()["asks"]}
        with mock.patch.object(FlowHands, "do", side_effect=QBittorrentError("kapalı")):
            self.assertIn("kapalı", self.press(f"fw:y:{asks['goal:night']['id']}")[0])
        self.press(f"fw:y:{asks['goal:disk']['id']}")
        self.assertEqual(flows.open_asks(), 1, "what deletes goes through the PIN's button only")
        self.press(f"fw:n:{asks['goal:disk']['id']}", OPERATOR)
        self.assertEqual(flows.open_asks(), 1, "an operator answers nothing")
        self.press(f"fw:n:{asks['goal:disk']['id']}")
        self.assertEqual((flows.open_asks(), flows.view()["log"][0]["s"]), (0, "no"))


class FlowWebUiTests(quiet(test_webui.AccountTests)):  # type: ignore[misc]
    def test_the_owner_only(self) -> None:
        other = self.make("Ali", True, "set", "files", "sys")
        for name, body in (("flows", None), ("flowrule", {"a": "save", "rule": RULE}), ("flowask", {"id": "x", "yes": True})):
            self.assertEqual(self.api(name, body, other)[0], 403, name)
        self.assertNotIn("asks", self.api("now", who=other)[1])
        self.assertEqual((self.api("flows", who=self.me)[0], self.api("now", who=self.me)[1]["asks"]), (200, 0))

