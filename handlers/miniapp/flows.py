"""Goals and rules of the automation engine (core/flows): settings, questions, history and trying a rule out."""

from __future__ import annotations

from typing import Any

from api.qbittorrent import QBittorrentError
from core.auth import Role
from core.flows.model import (
    DANGER,
    GOALS,
    IFS,
    MAX_RULES,
    THEN,
    TORRENT_IFS,
    TORRENT_THEN,
    TORRENT_WHEN,
    WHEN,
    FlowError,
    clean_goal,
    clean_rule,
)
from core.miniapp_auth import AppSession
from core.pausing import HOLD
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase


class FlowSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "flows"): (Role.ADMIN, "_flows"),
        ("GET", "flowparts"): (Role.ADMIN, "_flow_parts"),
        ("POST", "flowgoal"): (Role.ADMIN, "_flow_goal"),
        ("POST", "flowrule"): (Role.ADMIN, "_flow_rule"),
        ("POST", "flowtest"): (Role.ADMIN, "_flow_test"),
        ("POST", "flowask"): (Role.ADMIN, "_flow_ask"),
        ("POST", "flowlog"): (Role.ADMIN, "_flow_log"),
        ("POST", "flownow"): (Role.ADMIN, "_flow_now"),
    }

    def _said(self, entry: dict[str, Any]) -> dict[str, Any]:
        """A question or a line of the history in the reader's language."""
        r = self._r
        out = {"id": entry["id"], "t": entry["t"], "src": entry["src"], "x": r._flow_what(entry, html=False), "y": r._flow_why(entry, html=False)}
        if "s" in entry:
            out.update(s=entry["s"], sx=r._tr.t(f"fl_s_{entry['s']}"), **({"e": entry["e"]} if entry.get("e") else {}))
        else:
            out["pin"] = bool(entry.get("pin"))
        return out

    def _flows(self, sess: AppSession, role: Role, args: Args) -> Reply:
        t, view = self._r._tr.t, self._r._flows.view()
        goals = {k: {**v, "n": t(f"fl_g_{k}")} for k, v in view["goals"].items()}
        goals["series"]["shows"] = [{**s, **self._r._flows.show_state(s)} for s in goals["series"]["shows"]]
        return {"goals": goals, "rules": view["rules"], "max": MAX_RULES, "hold": HOLD.until(),
                "levels": [[k, t(f"fl_l_{k}")] for k in ("tell", "ask", "do")], "asks": [self._said(a) for a in view["asks"]],
                "log": [self._said(e) for e in view["log"][:80]], "today": view["today"], "max_day": view["max_day"]}

    def _flow_parts(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """What a rule can be put together from, with its names, and the categories and computers there are."""
        t, r = self._r._tr.t, self._r
        try:
            cats = sorted(r._qbt.get_categories())
        except QBittorrentError:
            cats = []
        return {"when": [[k, t(f"fl_t_{k}"), k in TORRENT_WHEN] for k in WHEN], "ifs": [[k, t(f"fl_c_{k}"), k in TORRENT_IFS] for k in IFS],
                "then": [[k, t(f"fl_a_{k}"), k in TORRENT_THEN, k in DANGER] for k in THEN if k != "unpack" or r._cfg_section("extras")["unpack"]], "cats": cats, "pcs": [r._pc_name(i) for i in range(len(r._pc_list()))],
                "cap": r._automation is not None and r._automation.traffic.cap_status() is not None,
                "wan": bool(r._cfg_section("wan_monitor").get("enabled")), "dog": bool(r._watchdog_restart_cmd)}

    def _flow_goal(self, sess: AppSession, role: Role, args: Args) -> Reply:
        name, given = args.get("name"), args.get("v")
        goals = self._r._flows.config()["goals"]
        if name not in GOALS or not isinstance(given, dict):
            raise ApiError(400, "bad_request")
        try:
            goal = clean_goal(name, given, goals[name])
        except FlowError as exc:
            raise ApiError(400, "field", field=str(exc)) from exc
        if name == "series" and goal["on"] and not goal["shows"]:
            goal["on"] = False
        self._store({("flows", "goals"): {**goals, name: goal}})
        self._audit(sess, f"flows:{name}", detail=("on" if goal["on"] else "off") + f" {goal['level']}")
        return {"goal": goal}

    def _flow_rule(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Save, switch or delete one rule."""
        rules, action = self._r._flows.config()["rules"], args.get("a")
        if action == "save":
            try:
                rule = clean_rule(args.get("rule"))
            except FlowError as exc:
                raise ApiError(400, "field", field=str(exc)) from exc
            known = any(r["id"] == rule["id"] for r in rules)
            if not known and len(rules) >= MAX_RULES:
                raise ApiError(400, "field", field="many")
            rules = [rule if r["id"] == rule["id"] else r for r in rules] if known else [*rules, rule]
        elif action in ("on", "del") and any(r["id"] == args.get("id") for r in rules):
            rules = [{**r, "on": bool(args.get("on"))} if r["id"] == args["id"] else r for r in rules] if action == "on" else [r for r in rules if r["id"] != args["id"]]
        else:
            raise ApiError(400, "bad_request")
        self._store({("flows", "rules"): rules})
        self._audit(sess, f"flows:rule:{action}", detail=str((args.get("rule") or {}).get("name") or args.get("id") or ""))
        return {"rules": rules}

    def _flow_test(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Which of the torrents that are there now a rule would be about. Nothing is done."""
        try:
            rule = clean_rule({"name": "?", "then": [{"k": "tell", "v": "?"}], **{k: args[k] for k in ("when", "ifs") if k in args}})
        except FlowError as exc:
            raise ApiError(400, "field", field=str(exc)) from exc
        names = self._r._flows.test(rule, 500)
        return {"count": len(names), "names": names[:8]}

    def _flow_ask(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if args.get("id") == "all":   # whatever deletes something is still answered one by one
            asks = [a for a in self._r._flows.view()["asks"] if not a["pin"]]
            done = [e for e in (self._r._flow_settle(a["id"], True) for a in asks) if e is not None]
            self._audit(sess, "flows:answer", True, f"yes x{len(done)}")
            self._forget()
            return {"n": len(done), "bad": sum(e["s"] == "failed" for e in done)}
        ask = next((a for a in self._r._flows.view()["asks"] if a["id"] == args.get("id")), None)
        if ask is None:
            raise ApiError(404, "ask_over")
        yes = args.get("yes") is True
        if yes and ask["pin"]:
            self._need_pin(sess)
        entry = self._r._flow_settle(ask["id"], yes)
        if entry is None:
            raise ApiError(404, "ask_over")
        self._audit(sess, "flows:answer", entry["s"] != "failed", f"{'yes' if yes else 'no'} {ask['v'].get('name') or ask['n'] or ask['src']}")
        self._forget()
        return {"r": self._said(entry)}

    def _flow_now(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Look for the series right away; what comes of it is a question or a line of the history."""
        if not self._r._flows.look_now():
            raise ApiError(409, "failed", msg="")
        self._audit(sess, "flows:look")
        return {"ok": True}

    def _flow_log(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._r._flows.clear_log()
        self._audit(sess, "flows:log-cleared")
        return {"ok": True}
