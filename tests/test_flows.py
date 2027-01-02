"""The automation engine: goals, rules, questions and everything that keeps it from doing harm."""

from __future__ import annotations

import time
import unittest
from datetime import datetime
from typing import Any
from unittest import mock

from core.flows import engine as E
from core.flows import episodes as P
from core.flows import model as M
from core.pausing import HOLD

GB = 1024 ** 3


class State:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any, **_kw: Any) -> None:
        self.data[key] = value


class Hands:
    """A device made of plain values."""

    def __init__(self) -> None:
        self.list: list[dict[str, Any]] = []
        self.space: int | None = 100 * GB
        self.hours: float | None = None
        self.pct: int | None = None
        self.off = False
        self.down = 0.0
        self.pcs: dict[int, bool | None] = {0: False}
        self.found: dict[str, list[dict[str, Any]]] = {}
        self.trash_: tuple[int, int] = (0, 0)
        self.packages: list[dict[str, str]] = []
        self.memory = 1 << 20
        self.done: list[dict[str, Any]] = []
        self.asked: list[dict[str, Any]] = []
        self.told: list[dict[str, Any]] = []
        self.searched: list[str] = []
        self.fail = ""

    def torrents(self) -> list[dict[str, Any]]:
        return self.list

    def free(self) -> tuple[str, int | None]:
        return "/disk", self.space

    def same_disk(self, torrent: dict[str, Any], path: str) -> bool:
        return True

    def forecast_hours(self) -> float | None:
        return self.hours

    def traffic_pct(self) -> int | None:
        return self.pct

    def offline(self) -> bool:
        return self.off

    def qbt_down_min(self) -> float:
        return self.down

    def pc_online(self, index: int) -> bool | None:
        return self.pcs.get(index)

    def pc_name(self, index: int) -> str:
        return f"PC{index}"

    def search(self, query: str) -> list[dict[str, Any]]:
        self.searched.append(query)
        return self.found.get(query, [])

    def updates(self) -> list[dict[str, str]]:
        return self.packages

    def old_trash(self, days: int) -> tuple[int, int]:
        return self.trash_

    def do(self, act: dict[str, Any]) -> None:
        if self.fail == act["k"]:
            raise RuntimeError("no luck")
        self.done.append(act)

    def ask(self, ask: dict[str, Any]) -> None:
        self.asked.append(ask)

    def tell(self, entry: dict[str, Any], important: bool) -> None:
        self.told.append(entry)

    def memory_kb(self) -> int:
        return self.memory


def torrent(h: str, **kw: Any) -> dict[str, Any]:
    return {"hash": h, "name": f"Film {h}", "progress": 0.5, "state": "downloading", "size": GB, "category": "", "dlspeed": 10, **kw}


def rule(**kw: Any) -> dict[str, Any]:
    return {"id": "r1", "name": "R", "on": True, "level": "do", "when": {"k": "done"}, "ifs": [], "then": [{"k": "pause"}], **kw}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.hands, self.state = Hands(), State()
        HOLD.attach(State())
        self.addCleanup(HOLD.attach, State())
        for patch in (mock.patch.object(E.clock, "time_trusted", return_value=True),):
            patch.start()
            self.addCleanup(patch.stop)

    def engine(self, rules: list[dict[str, Any]] | None = None, **goals: Any) -> E.Engine:
        return E.Engine(self.hands, self.state, {"rules": rules or [], "goals": goals})


class RuleTests(Base):
    def test_a_finished_torrent_runs_the_rule_once(self) -> None:
        e = self.engine([rule(ifs=[{"k": "cat", "v": ["film"]}])])
        e.feed([torrent("a", category="film"), torrent("b")])
        e.tick()
        self.assertEqual(self.hands.done, [])
        e.feed([torrent("a", category="film", progress=1.0), torrent("b", progress=1.0)])
        e.tick()
        self.assertEqual([a["h"] for a in self.hands.done], [["a"]])   # b is in another category
        e.feed([torrent("a", category="film")])
        e.feed([torrent("a", category="film", progress=1.0)])
        e.tick()
        self.assertEqual(len(self.hands.done), 1, "the same torrent rests for a day")

    def test_a_restart_is_no_event(self) -> None:
        e = self.engine([rule(), rule(id="r2", when={"k": "added"}), rule(id="r3", when={"k": "error"}, then=[{"k": "recheck"}])])
        old = int(time.time()) - 86400
        e.feed([torrent("a", progress=1.0, added_on=old), torrent("c", progress=0.0, state="checkingResumeData", added_on=old)])
        e.feed([])   # qBittorrent restarts: the list is empty for a moment
        e.feed([torrent("a", progress=0.0, state="checkingResumeData", added_on=old), torrent("c", progress=1.0, added_on=old)])
        e.feed([torrent("a", progress=1.0, added_on=old), torrent("c", progress=1.0, added_on=old)])
        e.tick()
        self.assertEqual(self.hands.done, [])
        e.feed([torrent("a", progress=1.0, added_on=old), torrent("c", progress=1.0, added_on=old), torrent("n", added_on=int(time.time()))])
        e.tick()
        self.assertEqual([a["h"] for a in self.hands.done], [["n"]])

    def test_levels(self) -> None:
        for level, want in (("tell", (0, 0, 1)), ("ask", (0, 1, 0)), ("do", (1, 0, 1))):
            self.hands, self.state = Hands(), State()
            e = self.engine([rule(level=level)])
            e.feed([torrent("a")])
            e.feed([torrent("a", progress=1.0)])
            e.tick()
            self.assertEqual((len(self.hands.done), len(self.hands.asked), len(self.hands.told)), want, level)

    def test_deleting_is_asked_about_until_it_was_approved_three_times(self) -> None:
        e = self.engine([rule(then=[{"k": "delete", "v": True}])])
        for n in range(5):
            e.feed([torrent(str(n))])
            e.feed([torrent(str(n), progress=1.0)])
            e.tick()
            if n < 3:
                self.assertEqual((len(self.hands.asked), len(self.hands.done)), (n + 1, n))
                self.assertTrue(self.hands.asked[-1]["pin"])
                self.assertEqual((e.answer(self.hands.asked[-1]["id"], True) or {})["s"], "done")
        self.assertEqual((len(self.hands.asked), len(self.hands.done)), (3, 5))
        e.update_config(rules=[rule(then=[{"k": "delete", "v": False}])])   # another rule now: trust starts anew
        e.feed([torrent("z")])
        e.feed([torrent("z", progress=1.0)])
        e.tick()
        self.assertEqual(len(self.hands.asked), 4)
        e.answer(self.hands.asked[-1]["id"], False)
        self.assertEqual(self.state.get("flows")["trust"]["r1"], 0)

    def test_a_question_is_answered_once_and_goes_with_its_rule(self) -> None:
        e = self.engine([rule(level="ask")])
        e.offer("r1", "R", [{"k": "pause", "h": ["a"]}], ("fl_w_rule", {"rule": "R"}), ("fl_y_net", {}), "ask")
        first = self.hands.asked[0]["id"]
        self.assertEqual((e.answer(first, False) or {})["s"], "no")
        self.assertIsNone(e.answer(first, True))
        e.offer("r1", "R", [{"k": "pause", "h": ["a"]}], ("fl_w_rule", {"rule": "R"}), ("fl_y_net", {}), "ask")
        self.assertEqual(e.open_asks(), 1)
        e.update_config(rules=[rule(level="ask", on=False)])
        self.assertEqual(e.open_asks(), 0)
        self.assertEqual(self.hands.done, [])

    def test_an_old_question_is_dropped(self) -> None:
        e = self.engine([rule()])
        e.offer("r1", "R", [{"k": "pause", "h": ["a"]}], ("fl_w_rule", {"rule": "R"}), ("fl_y_net", {}), "ask")
        e._mem["asks"][self.hands.asked[0]["id"]]["t"] -= 90_000
        e.tick()
        self.assertEqual((e.open_asks(), e.view()["log"][0]["s"]), (0, "late"))

    def test_hold_trial_and_the_daily_limit(self) -> None:
        def finish(e: E.Engine, h: str) -> None:
            e.feed([torrent(h)])
            e.feed([torrent(h, progress=1.0)])
            e.tick()
        e = self.engine([rule()])
        HOLD.set(3600)
        finish(e, "a")
        self.assertEqual(self.hands.done, [])
        HOLD.set(0)
        e.update_config(rules=[rule(trial=True)])
        finish(e, "b")
        self.assertEqual((self.hands.done, e.view()["log"][0]["s"]), ([], "trial"))
        e.update_config(rules=[rule()], max_day=2)
        for h in "cdef":
            finish(e, h)
        self.assertEqual((len(self.hands.done), [t["s"] for t in self.hands.told].count("limit")), (2, 1))

    def test_a_rule_that_runs_in_circles_is_turned_off(self) -> None:
        e = self.engine([rule(when={"k": "pc_on", "pc": 0}, then=[{"k": "tell", "v": "x"}])])
        for n in range(25):
            self.hands.pcs[0] = bool(n % 2)
            e.tick(datetime(2026, 1, 1, 10, n % 60))
        self.assertFalse(e.config()["rules"][0]["on"])
        self.assertEqual(e.view()["log"][0]["w"], "fl_w_loop")

    def test_a_state_counts_when_it_changes(self) -> None:
        cases: list[tuple[dict[str, Any], str, Any, Any]] = [
            ({"k": "free", "gb": 10}, "space", 50 * GB, 5 * GB), ({"k": "traffic", "pct": 80}, "pct", 10, 85), ({"k": "net"}, "off", True, False), ({"k": "qbt", "min": 5}, "down", 0.0, 6.0)]
        for when, field, before, after in cases:
            self.hands, self.state = Hands(), State()
            e = self.engine([rule(when=when, then=[{"k": "slow_on"}])])
            setattr(self.hands, field, after)
            e.tick()
            self.assertEqual(self.hands.done, [], f"{when}: the first look is no change")
            setattr(self.hands, field, before)
            e.tick()
            setattr(self.hands, field, after)
            e.tick()
            e.tick()
            self.assertEqual(len(self.hands.done), 1, when)

    def test_a_time_of_day(self) -> None:
        e = self.engine([rule(when={"k": "time", "at": "02:30", "days": [0]}, then=[{"k": "slow_off"}])])
        monday = datetime(2026, 1, 5, 2, 29)
        e.tick(monday)
        self.assertEqual(self.hands.done, [])
        for minute in (32, 33):   # a little late, once
            e.tick(monday.replace(minute=minute))
        self.assertEqual(len(self.hands.done), 1)
        e.tick(datetime(2026, 1, 6, 2, 30))
        self.assertEqual(len(self.hands.done), 1, "not on a Tuesday")

    def test_a_failed_step_ends_the_chain_and_is_told(self) -> None:
        self.hands.fail = "move"
        e = self.engine([rule(then=[{"k": "pause"}, {"k": "move", "v": "/x"}, {"k": "tell", "v": "{name}"}])])
        e.feed([torrent("a")])
        e.feed([torrent("a", progress=1.0)])
        e.tick()
        self.assertEqual([a["k"] for a in self.hands.done], ["pause"])
        self.assertEqual((self.hands.told[-1]["s"], self.hands.told[-1]["e"]), ("failed", "no luck"))

    def test_the_message_is_filled_in(self) -> None:
        e = self.engine([rule(then=[{"k": "tell", "v": "{name} / {category}"}], level="ask")])
        e.feed([torrent("a", category="k")])
        e.feed([torrent("a", category="k", progress=1.0)])
        e.tick()
        self.assertEqual(self.hands.done[0]["v"], "Film a / k", "a message needs no question")

    def test_one_broken_rule_does_not_stop_the_others(self) -> None:
        e = self.engine([rule(when={"k": "traffic", "pct": 5}, then=[{"k": "slow_on"}]), rule(id="r2", when={"k": "net"}, then=[{"k": "slow_off"}])])
        self.hands.off = True
        with mock.patch.object(self.hands, "traffic_pct", side_effect=ValueError("x")), self.assertLogs("qbot.flows", "ERROR"):
            e.tick()
            self.hands.off = False
            e.tick()
        self.assertEqual([a["k"] for a in self.hands.done], ["slow_off"])

    def test_conditions(self) -> None:
        e, now = self.engine(), datetime(2026, 1, 5, 23, 30)
        t = torrent("a", name="Ülke.Dizi.S01E02.1080p", ratio=1.5, size=3 * GB)
        self.hands.space = 20 * GB
        for kind, value, want in (("name", "ulke dizi", True), ("name", "abc, 1080P", True), ("name", "720p", False), ("bigger", 2, True), ("smaller", 2, False), ("ratio", 1.5, True),
                                  ("hours", ["23:00", "07:00"], True), ("hours", ["08:00", "12:00"], False), ("days", [0], True), ("days", [1, 2], False),
                                  ("free_less", 30, True), ("free_more", 30, False), ("pc_off", 0, True), ("pc_on", 0, False), ("pc_off", 9, False)):
            self.assertIs(e._if(kind, value, t, now), want, (kind, value))

    def test_the_history_survives_a_restart(self) -> None:
        e = self.engine([rule(level="ask")])
        e.offer("r1", "R", [{"k": "pause", "h": ["a"]}], ("fl_w_rule", {"rule": "R"}), ("fl_y_net", {}), "ask")
        again = self.engine([rule(level="ask")])
        self.assertEqual(again.open_asks(), 1)


class GoalTests(Base):
    def test_disk(self) -> None:
        self.hands.space, self.hands.trash_ = 5 * GB, (3, 2 * GB)
        self.hands.list = [torrent("a", progress=1.0, ratio=2.0, size=20 * GB, completion_on=1), torrent("b", progress=1.0, ratio=2.0, size=20 * GB, category="keep", completion_on=1),
                           torrent("c", progress=1.0, ratio=0.1, seeding_time=60, size=20 * GB, completion_on=1), torrent("d", progress=0.4, ratio=5.0)]
        e = self.engine(disk={"on": True, "level": "ask", "gb": 20, "keep": ["keep"]})
        e.tick()
        self.assertEqual([a["acts"][0]["k"] for a in self.hands.asked], ["trash", "delete"])
        self.assertEqual(self.hands.asked[1]["acts"][0]["h"], ["a"], "only what has done its part and may go")
        self.assertTrue(e.cleans_disk)
        e._due_disk = 0.0
        e.tick()
        self.assertEqual(len(self.hands.asked), 2, "not again within half a day")
        self.hands, self.state = Hands(), State()
        self.engine(disk={"on": True}).tick()
        self.assertEqual(self.hands.asked, [], "enough space: nothing to do")

    def test_disk_that_will_be_full_soon(self) -> None:
        self.hands.space, self.hands.hours = 30 * GB, 6.0
        self.hands.list = [torrent("a", progress=1.0, ratio=2.0, size=9 * GB, completion_on=1)]
        self.engine(disk={"on": True, "gb": 20}).tick()
        self.assertEqual(self.hands.asked[0]["why"], "fl_y_soon")

    def test_repair(self) -> None:
        e = self.engine(repair={"on": True, "level": "ask", "hours": 5, "drop": 2})
        self.hands.list = [torrent("a", state="stalledDL", dlspeed=0), torrent("b", state="stalledDL", dlspeed=0), torrent("c")]
        e.feed(self.hands.list)
        e._stalled["a"] -= 6 * 3600
        e._stalled["b"] -= 3 * 86400
        e.tick()
        self.assertEqual([(a["k"], a["h"]) for a in self.hands.done], [("reannounce", ["a"])])
        self.assertEqual([(a["acts"][0]["k"], a["pin"]) for a in self.hands.asked], [("delete", True)])

    def test_night(self) -> None:
        self.hands.trash_, self.hands.packages = (2, GB), [{"name": "curl"}]
        e = self.engine(night={"on": True, "at": "04:00", "level": "ask"})
        e.tick(datetime(2026, 1, 5, 3, 59))
        self.assertEqual(self.hands.asked, [])
        self.hands.memory = 1000
        e.tick(datetime(2026, 1, 5, 4, 1))
        self.assertEqual(self.hands.asked, [], "waits while memory is short")
        self.hands.memory = 1 << 20
        e.tick(datetime(2026, 1, 5, 4, 20))
        e.tick(datetime(2026, 1, 5, 4, 21))
        self.assertEqual([a["acts"][0]["k"] for a in self.hands.asked], ["trash", "opkg"])
        e.tick(datetime(2026, 1, 6, 12, 0))
        self.assertEqual(len(self.hands.asked), 2, "not at noon")

    def test_series(self) -> None:
        def hit(ep: str, seeds: int = 9, size: int = GB, q: str = "1080p") -> dict[str, Any]:
            return {"title": f"My.Show.{ep}.{q}.WEB", "magnet": f"magnet:{ep}{q}{seeds}", "size": size, "seeders": seeds}
        show = {"id": "s1", "name": "My Show", "q": "1080p", "max": 3, "seeds": 2}
        e = self.engine(series={"on": True, "level": "do", "every": 1, "shows": [show]})
        self.hands.found = {"My Show": [hit("S01E03"), hit("S01E04"), {"title": "My Showdown S09E09", "seeders": 5}]}
        e.tick()
        self.assertEqual((self.hands.done, e._mem["own"]["s1"]["last"]), ([], [1, 4]), "the first time only notes what is out")
        self.hands.found = {"My Show S01E05": [hit("S01E05", 50, 9 * GB), hit("S01E05", 5), hit("S01E05", 40, q="720p"), hit("S01E05", 1)], "My Show S02E01": [hit("S02E01")]}
        e._mem["last"].clear()
        self.hands.fail = "add"
        e.tick()
        self.assertEqual(self.hands.told[-1]["s"], "failed")
        self.hands.fail = ""
        e._mem["last"].clear()
        e._mem["rest"].clear()
        with mock.patch.object(self.hands, "do", side_effect=lambda act: (self.hands.done.append(act), e.took(act))):
            e.tick()
        self.assertEqual([a["u"] for a in self.hands.done], ["magnet:S01E051080p5", "magnet:S02E011080p9"], "right quality, not too big, then the next season")
        self.assertEqual(e._mem["own"]["s1"]["last"], [2, 1])

    def test_series_respects_space_and_what_is_there(self) -> None:
        show = {"id": "s1", "name": "My Show", "q": "", "last": [1, 1]}
        self.hands.list = [torrent("x", name="my show s01e07 720p")]
        self.hands.space = GB
        self.hands.found = {"My Show S01E08": [{"title": "My Show S01E08", "magnet": "m", "size": 2 * GB, "seeders": 5}]}
        self.engine(series={"on": True, "level": "do", "shows": [show]}).tick()
        self.assertEqual((self.hands.done, self.hands.told[0]["w"]), ([], "fl_w_room"))

    def test_a_refused_episode_is_not_offered_again(self) -> None:
        show = {"id": "s1", "name": "My Show", "q": "", "last": [1, 1]}
        self.hands.found = {"My Show S01E02": [{"title": "My Show S01E02", "magnet": "m", "size": GB, "seeders": 5}]}
        e = self.engine(series={"on": True, "level": "ask", "shows": [show]})
        e.tick()
        e.answer(self.hands.asked[0]["id"], False)
        self.assertEqual(e._last(e.config()["goals"]["series"]["shows"][0]), (1, 2))


class TitleTests(unittest.TestCase):
    def test_episodes(self) -> None:
        for title, want in (("Show.S01E02.1080p", (1, 2)), ("show 3x07 hdtv", (3, 7)), ("Show S01 Complete", None), ("Show S01E01-E08", None), ("Show S01E01-08 pack", None), ("Film 2024 1920x1080", None)):
            self.assertEqual(P.episode_of(title), want, title)
        self.assertEqual([P.quality_of(t) for t in ("a 1080p", "b 4K", "c", "d.2160p.x")], ["1080p", "2160p", "", "2160p"])

    def test_names(self) -> None:
        self.assertTrue(P.is_show("The.Office.US.S01E01", "The Office"))
        self.assertTrue(P.is_show("Çukur S02E01", "cukur"))
        self.assertTrue(P.is_show("Show 2024 S01E01", "Show"))
        self.assertFalse(P.is_show("The Office Ladies S01E01", "The Office"))
        self.assertFalse(P.is_show("My Showdown S01E01", "My Show"))


class ModelTests(unittest.TestCase):
    def test_what_does_not_fit_is_refused(self) -> None:
        for bad in ({"when": {"k": "shell"}}, {"when": {"k": "free", "gb": 0}}, {"when": {"k": "time", "at": "25:00", "days": []}}, {"then": []}, {"then": [{"k": "run", "v": "rm"}]},
                    {"then": [{"k": "delete"}, {"k": "tell", "v": "x"}]}, {"when": {"k": "net"}, "then": [{"k": "pause"}]}, {"then": [{"k": "move", "v": "a/../b"}]}, {"then": [{"k": "move", "v": "/a/../b"}]},
                    {"ifs": [{"k": "cat", "v": []}]}, {"level": "always"}, {"name": ""}, {"when": {"k": "net"}, "ifs": [{"k": "ratio", "v": 1}]}):
            with self.assertRaises(M.FlowError, msg=str(bad)):
                M.clean_rule(rule(**bad))

    def test_a_damaged_section_loses_only_what_is_damaged(self) -> None:
        flows = M.clean_flows({"rules": [rule(), {"x": 1}, None], "goals": {"disk": {"gb": "many"}, "night": {"on": True}}, "max_day": "x"})
        self.assertEqual((len(flows["rules"]), flows["goals"]["disk"]["gb"], flows["goals"]["night"]["on"], flows["max_day"]), (1, 20, True, 40))
        self.assertEqual(M.clean_flows(None)["rules"], [])
