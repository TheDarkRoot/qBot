"""Watches, decides, asks or acts. One thread, one thing at a time.

Every decision goes through `offer`: it knows the hold switch, the daily limit, the rest after acting on the
same thing, the trial mode and the level ("only say so", "ask me", "do it yourself"). Whatever deletes files or
turns something off is asked about until it has been approved TRUST times, whatever the level says.

Texts are kept as a key and its values (locales/*.json), so the history can be read in any language.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol

from api.qbittorrent import QBittorrentError
from core import clock
from core.automation_parts.disk import cleanup_candidates
from core.flows import episodes
from core.flows.model import DANGER, HARMLESS, clean_flows
from core.formatters import format_size, is_paused_state
from core.pausing import HOLD

LOG = logging.getLogger("qbot.flows")
TICK_SEC = 20.0
STATE_KEY = "flows"
KEEP_LOG, KEEP_ASKS = 150, 30
ASK_SEC = 24 * 3600.0          # a question that nobody answers is dropped
REST_SEC = 24 * 3600.0         # the same thing is not done, or asked about, twice within a day
TRUST = 3
LOOP_COUNT, LOOP_SEC = 10, 600.0
FEW_KB = 40 * 1024             # with less memory than this free, searches and package updates wait
_LOADING = frozenset({"checkingResumeData", "checkingUP", "checkingDL", "moving", "unknown", "allocating"})   # what these report is not final
_DOWN_STATES = ("downloading", "stalledDL", "metaDL", "forcedDL", "queuedDL", "forcedMetaDL")

Act = dict[str, Any]
Torrent = dict[str, Any]


class Hands(Protocol):
    """What the engine can see and do. handlers/features/flows.py is the real one."""

    def torrents(self) -> list[Torrent]: ...
    def free(self) -> tuple[str, int | None]: ...
    def same_disk(self, torrent: Torrent, path: str) -> bool: ...
    def forecast_hours(self) -> float | None: ...
    def traffic_pct(self) -> int | None: ...
    def offline(self) -> bool: ...
    def qbt_down_min(self) -> float: ...
    def pc_online(self, index: int) -> bool | None: ...
    def pc_name(self, index: int) -> str: ...
    def search(self, query: str) -> list[dict[str, Any]]: ...
    def updates(self) -> list[dict[str, str]]: ...
    def old_trash(self, days: int) -> tuple[int, int]: ...
    def do(self, act: Act) -> None: ...
    def ask(self, ask: dict[str, Any]) -> None: ...
    def tell(self, entry: dict[str, Any], important: bool) -> None: ...
    def memory_kb(self) -> int: ...


def size_of(t: Torrent) -> int:
    return int(t.get("size") or t.get("total_size") or 0)


def _finished(t: Torrent) -> bool:
    return float(t.get("progress") or 0) >= 1.0


def _broken(t: Torrent) -> bool:
    return str(t.get("state") or "") in ("error", "missingFiles")


class Engine:
    def __init__(self, hands: Hands, state: Any, section: dict[str, Any] | None = None) -> None:
        self.hands, self._state = hands, state
        self._lock = threading.RLock()
        self._cfg = clean_flows(section)
        raw = state.get(STATE_KEY) if state is not None else None
        kept = raw if isinstance(raw, dict) else {}
        self._mem: dict[str, Any] = {"log": [], "asks": {}, "day": {}, "rest": {}, "trust": {}, "last": {}, "own": {}, **{k: v for k, v in kept.items() if isinstance(v, (dict, list))}}
        self._events: deque[tuple[str, Torrent]] = deque(maxlen=400)
        self._seen: dict[str, tuple[bool, bool]] | None = None   # hash -> (finished, broken) at the last look
        self._stalled: dict[str, float] = {}                     # hash -> since when nothing has come
        self._was: dict[str, Any] = {}                           # the last value of everything that has an edge
        self._fires: dict[str, deque[float]] = {}
        self._due_disk = self._due_repair = 0.0
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()

    # ---- running ----

    def start(self, stop: threading.Event) -> None:
        def run() -> None:
            while not stop.is_set():
                try:
                    self.tick()
                except Exception as exc:   # one bad round must not end the engine
                    LOG.exception("A round of the automation engine failed: %s", exc)
                self._wake.wait(TICK_SEC)
                self._wake.clear()
        self._thread = threading.Thread(target=run, name="qbot-flows", daemon=True)
        self._thread.start()

    def update_config(self, **changes: Any) -> dict[str, Any]:
        """Settings listener: the section as it is now."""
        with self._lock:
            old = self._cfg
            self._cfg = clean_flows({**old, **changes})
            was = {**{r["id"]: r for r in old["rules"]}, **{f"goal:{k}": v for k, v in old["goals"].items()}}
            now = {**{r["id"]: r for r in self._cfg["rules"]}, **{f"goal:{k}": v for k, v in self._cfg["goals"].items()}}
            for key in was:   # what is changed must earn its trust again; what is off or gone asks nothing any more
                new = now.get(key) or {"on": False}
                if self._sense(new) != self._sense(was[key]):
                    self._mem["trust"].pop(key, None)
                if not new["on"]:
                    self._mem["asks"] = {k: a for k, a in self._mem["asks"].items() if a["src"] != key}
            shows = {s["id"]: s for s in self._cfg["goals"]["series"]["shows"]}
            self._mem["own"] = {k: v for k, v in self._mem["own"].items() if k in shows}
            for show in old["goals"]["series"]["shows"]:   # an episode that somebody typed in counts, also an earlier one
                if show["id"] in self._mem["own"] and shows[show["id"]]["last"] != show["last"]:
                    self._mem["own"][show["id"]].pop("last", None)
            self._mem["last"] = {k: v for k, v in self._mem["last"].items() if not k.startswith("show:") or k[5:] in shows}
            self._due_disk = self._due_repair = 0.0
            self._keep()
            self._wake.set()
            return {k: self._cfg[k] for k in changes if k in self._cfg}

    @staticmethod
    def _sense(part: dict[str, Any]) -> dict[str, Any]:
        """What a rule or goal does, without its name and switches."""
        return {k: v for k, v in part.items() if k not in ("on", "level", "name", "trial", "shows")}

    def config(self) -> dict[str, Any]:
        with self._lock:
            return {"max_day": self._cfg["max_day"], "goals": {k: dict(v) for k, v in self._cfg["goals"].items()}, "rules": [dict(r) for r in self._cfg["rules"]]}

    @property
    def cleans_disk(self) -> bool:
        """The disk goal is on: Disk Guard need not make offers of its own."""
        return bool(self._cfg["goals"]["disk"]["on"])

    def _keep(self) -> None:
        if self._state is not None:
            self._state.set(STATE_KEY, self._mem)

    def busy(self) -> bool:
        """Anything at all to look after."""
        return any(r["on"] for r in self._cfg["rules"]) or any(g["on"] for g in self._cfg["goals"].values())

    def feed(self, torrents: list[Torrent]) -> None:
        """The torrent list the notifier has just fetched: what finished, came or broke since the last time."""
        with self._lock:
            before, today = self._seen, time.time()
            now = {}
            for t in torrents:
                key = str(t.get("hash") or "")
                if key and t.get("state") not in _LOADING:
                    now[key] = (_finished(t), _broken(t))
                elif key and before is None:
                    now[key] = (True, True)   # still being loaded at the first look: whatever it turns out to be is not news
                elif key in (before or {}):
                    now[key] = (before or {})[key]
            self._seen = now
            clockwise = time.monotonic()
            for t in torrents:
                key = str(t.get("hash") or "")
                waiting = str(t.get("state") or "") in _DOWN_STATES and not _finished(t) and int(t.get("dlspeed") or 0) <= 0
                if not waiting:
                    self._stalled.pop(key, None)
                elif key:
                    self._stalled.setdefault(key, clockwise)
                if before is None or not key:
                    continue
                old = before.get(key)
                if t.get("state") in _LOADING:
                    continue
                if old is None and today - int(t.get("added_on") or today) < 900:   # a restarted qBittorrent lists the old ones anew
                    self._events.append(("added", t))
                if _finished(t) and old is not None and not old[0]:
                    self._events.append(("done", t))
                if _broken(t) and old is not None and not old[1]:
                    self._events.append(("error", t))
            self._stalled = {k: v for k, v in self._stalled.items() if k in now}
        if self._events:
            self._wake.set()

    def tick(self, when: datetime | None = None) -> None:
        now = when or datetime.now()
        self._drop_old(time.time())
        with self._lock:
            events = list(self._events)
            self._events.clear()
            rules = [r for r in self._cfg["rules"] if r["on"]]
            goals = self._cfg["goals"]
        for kind, torrent in events:
            for rule in rules:
                if rule["when"]["k"] == kind:
                    self._safely(self._fire, rule, torrent, now)
        for rule in rules:
            self._safely(self._edge, rule, now)
        if HOLD.on:
            return
        if goals["disk"]["on"] and time.monotonic() >= self._due_disk:
            self._due_disk = time.monotonic() + 600.0
            self._safely(self._goal_disk, goals["disk"])
        if goals["repair"]["on"] and time.monotonic() >= self._due_repair:
            self._due_repair = time.monotonic() + 900.0
            self._safely(self._goal_repair, goals["repair"])
        if clock.time_trusted():
            if goals["night"]["on"]:
                self._safely(self._goal_night, goals["night"], now)
            if goals["series"]["on"]:
                self._safely(self._goal_series, goals["series"], time.time())

    @staticmethod
    def _safely(fn: Callable[..., None], *args: Any) -> None:
        """One rule at a time: what goes wrong in one must not keep the others from running."""
        try:
            fn(*args)
        except QBittorrentError as exc:
            LOG.info("Automation waits for qBittorrent: %s", exc)
        except Exception as exc:   # a bug: keep the traceback and go on
            LOG.exception("Automation step failed: %s", exc)

    def _drop_old(self, now: float) -> None:
        with self._lock:
            late = [k for k, a in self._mem["asks"].items() if now - float(a["t"]) > ASK_SEC]
            for key in late:
                ask = self._mem["asks"].pop(key)
                self._note(ask, "late")
            self._mem["rest"] = {k: t for k, t in self._mem["rest"].items() if now - float(t) < 2 * REST_SEC}
            if late:
                self._keep()

    # ---- rules of one's own ----

    def _edge(self, rule: dict[str, Any], now: datetime) -> None:
        """Triggers that are a change of state or a time of day."""
        when = rule["when"]
        kind, key = when["k"], f"{rule['id']}:{when}"
        if kind in ("done", "added", "error"):
            return
        if kind == "time":
            if not clock.time_trusted() or when["days"] and now.weekday() not in when["days"]:
                return
            late = now.hour * 60 + now.minute - int(when["at"][:2]) * 60 - int(when["at"][3:])
            if self._was.get(key) != now.date() and 0 <= late <= (10 if key in self._was else 1):   # a long step may make it a little late
                self._was[key] = now.date()
                self._fire(rule, None, now)
            self._was.setdefault(key, None)
            return
        if kind == "stalled":
            with self._lock:
                long = {h for h, since in self._stalled.items() if time.monotonic() - since >= when["hours"] * 3600}
            for t in self.hands.torrents() if long else []:
                if str(t.get("hash")) in long and not is_paused_state(str(t.get("state") or "")):
                    self._fire(rule, t, now)
            return
        is_so = self._holds(when)
        if is_so is None:
            return
        before, self._was[key] = self._was.get(key), is_so
        if is_so and before is False:   # the first look only notes how things are
            self._fire(rule, None, now)

    def _holds(self, when: dict[str, Any]) -> bool | None:
        """Whether the state a trigger speaks of is there now; None when that is not known."""
        kind = when["k"]
        if kind == "free":
            free = self.hands.free()[1]
            if free is None:
                return None
            was = self._was.get(f"free:{when['gb']}")
            now = free < when["gb"] * 1024 ** 3 * (1.1 if was else 1.0)   # it must recover by a tenth before it counts again
            self._was[f"free:{when['gb']}"] = now
            return now
        if kind == "traffic":
            pct = self.hands.traffic_pct()
            return None if pct is None else pct >= when["pct"]
        if kind == "net":
            return not self.hands.offline()
        if kind == "qbt":
            return self.hands.qbt_down_min() >= when["min"]
        if kind in ("pc_on", "pc_off"):
            on = self.hands.pc_online(when["pc"])
            return None if on is None else on is (kind == "pc_on")
        return None

    def matches(self, rule: dict[str, Any], torrent: Torrent | None, now: datetime) -> bool:
        return all(self._if(i["k"], i["v"], torrent or {}, now) for i in rule["ifs"])

    def _if(self, kind: str, value: Any, t: Torrent, now: datetime) -> bool:
        if kind == "cat":
            return str(t.get("category") or "") in value
        if kind == "name":
            name = episodes.plain(str(t.get("name") or ""))
            return any(episodes.plain(w) in name for w in value.split(",") if w.strip())
        if kind in ("bigger", "smaller"):
            return size_of(t) > value * 1024 ** 3 if kind == "bigger" else 0 < size_of(t) < value * 1024 ** 3
        if kind == "ratio":
            return float(t.get("ratio") or 0) >= value
        if kind == "hours":
            at, (start, end) = now.strftime("%H:%M"), value
            return start <= at < end if start <= end else at >= start or at < end
        if kind == "days":
            return now.weekday() in value
        if kind in ("free_less", "free_more"):
            free = self.hands.free()[1]
            return free is not None and (free < value * 1024 ** 3) is (kind == "free_less")
        return self.hands.pc_online(value) is (kind == "pc_on")

    def _fire(self, rule: dict[str, Any], torrent: Torrent | None, now: datetime) -> None:
        if HOLD.on or not self.matches(rule, torrent, now):
            return
        fires = self._fires.setdefault(rule["id"], deque(maxlen=LOOP_COUNT))
        if rule["when"]["k"] not in ("done", "added", "stalled", "error"):   # many torrents at once are no loop
            fires.append(time.monotonic())
            if len(fires) == LOOP_COUNT and fires[-1] - fires[0] < LOOP_SEC:
                fires.clear()
                self._stop_rule(rule)
                return
        acts = [self._for(torrent, then) for then in rule["then"]]
        about = str((torrent or {}).get("name") or "")
        self.offer(rule["id"], rule["name"], acts, ("fl_w_rule_t" if about else "fl_w_rule", {"rule": rule["name"], "name": about} if about else {"rule": rule["name"]}),
                   (f"fl_y_{rule['when']['k']}", self._why(rule["when"], torrent)), rule["level"], rest=f"{rule['id']}:{(torrent or {}).get('hash') or now.strftime('%d') + str(rule['when'].get('at') or now.strftime('%H%M'))}", trial=rule["trial"])

    def _why(self, when: dict[str, Any], torrent: Torrent | None) -> dict[str, Any]:
        kind = when["k"]
        if kind == "free":
            return {"free": format_size(self.hands.free()[1] or 0)}
        if kind == "stalled":
            return {"hours": when["hours"]}
        if kind == "time":
            return {"at": when["at"]}
        if kind == "traffic":
            return {"pct": self.hands.traffic_pct() or 0}
        if kind == "qbt":
            return {"min": when["min"]}
        return {"pc": self.hands.pc_name(when["pc"])} if "pc" in when else {}

    @staticmethod
    def _for(torrent: Torrent | None, then: dict[str, Any]) -> Act:
        """An action with the torrent it is about; the place holders of a message are filled in."""
        act = dict(then)
        if torrent is not None:
            act["h"], act["n"] = [str(torrent.get("hash") or "")], str(torrent.get("name") or "")[:200]
        if act["k"] == "tell":
            values = {"{name}": act.get("n", ""), "{size}": format_size(size_of(torrent)) if torrent else "", "{category}": str((torrent or {}).get("category") or "")}
            for key, value in values.items():
                act["v"] = act["v"].replace(key, value)
        return act

    def _stop_rule(self, rule: dict[str, Any]) -> None:
        with self._lock:
            for r in self._cfg["rules"]:
                if r["id"] == rule["id"]:
                    r["on"] = False
        entry = self._note({"src": rule["id"], "n": rule["name"], "w": "fl_w_loop", "v": {"rule": rule["name"]}, "why": "fl_y_loop", "wv": {"count": LOOP_COUNT}, "acts": []}, "limit")
        self.hands.tell(entry, True)

    def test(self, rule: dict[str, Any], limit: int = 20) -> list[str]:
        """The names of the torrents a rule would be about now (its trigger aside), for the page's preview."""
        now = datetime.now()
        if rule["when"]["k"] not in ("done", "added", "error", "stalled"):
            return []
        fits = [t for t in self.hands.torrents() if self.matches(rule, t, now)
                and (rule["when"]["k"] == "added" or (_finished(t) if rule["when"]["k"] == "done" else _broken(t) if rule["when"]["k"] == "error" else not _finished(t)))]
        return [str(t.get("name") or "") for t in fits[:limit]]

    # ---- the one door every action goes through ----

    def offer(self, src: str, name: str, acts: list[Act], what: tuple[str, dict[str, Any]], why: tuple[str, dict[str, Any]], level: str,
              rest: str = "", trial: bool = False, rest_sec: float = REST_SEC) -> str:
        """Returns what came of it: held, rest, limit, trial, told, asked, done or failed."""
        now = time.time()
        if HOLD.on:
            return "held"
        entry = {"src": src, "n": name, "w": what[0], "v": what[1], "why": why[0], "wv": why[1], "acts": acts}
        with self._lock:
            if rest and now - float(self._mem["rest"].get(rest) or 0) < rest_sec:
                return "rest"
            if rest:
                self._mem["rest"][rest] = now
            today = datetime.now().strftime("%Y-%m-%d")
            if self._mem["day"].get("d") != today:
                self._mem["day"] = {"d": today, "n": 0}
            if self._mem["day"]["n"] >= self._cfg["max_day"] and not trial:
                if not self._mem["day"].get("said"):
                    self._mem["day"]["said"] = 1
                    said = self._note({**entry, "w": "fl_w_limit", "v": {"count": self._cfg["max_day"]}, "acts": []}, "limit")
                    self._keep()
                    self.hands.tell(said, True)
                return "limit"
        kinds = {a["k"] for a in acts}
        if trial:
            self._note(entry, "trial")
            self._keep()
            return "trial"
        if level == "tell" and kinds != {"tell"}:
            self.hands.tell(self._note(entry, "told"), False)
            self._keep()
            return "told"
        risky = bool(kinds & DANGER)
        if not kinds <= HARMLESS and (level == "ask" or risky and int(self._mem["trust"].get(src) or 0) < TRUST):
            return self._ask(entry, risky)
        return self._act(entry)

    def _ask(self, entry: dict[str, Any], risky: bool) -> str:
        with self._lock:
            asks = self._mem["asks"]
            while len(asks) >= KEEP_ASKS:
                asks.pop(min(asks, key=lambda k: asks[k]["t"]))
            ask = {**entry, "id": secrets.token_hex(4), "t": int(time.time()), "pin": risky}
            asks[ask["id"]] = ask
            self._keep()
        self.hands.ask(ask)
        return "asked"

    def _act(self, entry: dict[str, Any], quiet: bool = False) -> str:
        with self._lock:
            self._mem["day"]["n"] = int(self._mem["day"].get("n") or 0) + 1
        state, error = "done", ""
        for act in entry["acts"]:
            try:
                self.hands.do(act)
            except Exception as exc:   # told and noted; the rest of the chain would build on it, so it ends here
                state, error = "failed", str(exc)[:200] or type(exc).__name__
                LOG.warning("Automation %s: %s failed: %s", entry["src"], act["k"], exc)
                break
        said = self._note(entry, state, error)
        self._keep()
        if state == "failed" or not quiet and all(a["k"] != "tell" for a in entry["acts"]):   # a message of one's own is enough
            self.hands.tell(said, state == "failed")
        return state

    def answer(self, ask_id: str, yes: bool) -> dict[str, Any] | None:
        """A question was answered. Returns the entry as it is in the history, None when it is gone."""
        with self._lock:
            ask = self._mem["asks"].pop(ask_id, None)
            if ask is None:
                return None
            if self._mem["day"].get("d") != datetime.now().strftime("%Y-%m-%d"):
                self._mem["day"] = {"d": datetime.now().strftime("%Y-%m-%d"), "n": 0}
            if ask.get("pin"):   # a refusal starts the counting anew
                self._mem["trust"][ask["src"]] = int(self._mem["trust"].get(ask["src"]) or 0) + 1 if yes else 0
        if yes:
            self._act(ask, quiet=True)
        else:
            self._skip(ask)
            self._note(ask, "no")
            self._keep()
        return dict(self._mem["log"][-1])

    def _skip(self, ask: dict[str, Any]) -> None:
        """An episode that is not wanted is not offered again."""
        for act in ask["acts"]:
            if act["k"] == "add" and act.get("show"):
                self._got(act["show"], act["ep"])

    def _note(self, entry: dict[str, Any], state: str, error: str = "") -> dict[str, Any]:
        with self._lock:
            log = self._mem["log"]
            row = {"id": (log[-1]["id"] if log else 0) + 1, "t": int(time.time()), "s": state, **{k: entry[k] for k in ("src", "n", "w", "v", "why", "wv")},
                   "a": [a["k"] for a in entry.get("acts") or []], **({"e": error} if error else {})}
            log.append(row)
            del log[:-KEEP_LOG]
            return dict(row)

    # ---- what the pages show ----

    def view(self) -> dict[str, Any]:
        with self._lock:
            today = datetime.now().strftime("%Y-%m-%d")
            return {**self.config(), "log": [dict(r) for r in reversed(self._mem["log"])], "asks": sorted((dict(a) for a in self._mem["asks"].values()), key=lambda a: -a["t"]),
                    "today": int(self._mem["day"].get("n") or 0) if self._mem["day"].get("d") == today else 0}

    def open_asks(self) -> int:
        return len(self._mem["asks"])

    def clear_log(self) -> None:
        with self._lock:
            self._mem["log"] = []
            self._keep()

    # ---- goal: do not let the disk fill up ----

    def _goal_disk(self, g: dict[str, Any]) -> None:
        path, free = self.hands.free()
        if free is None:
            return
        want = int(g["gb"]) * 1024 ** 3
        soon = self.hands.forecast_hours()
        if free >= want and (soon is None or soon >= 24):
            return
        why = ("fl_y_low", {"free": format_size(free), "want": f"{g['gb']} GB"}) if free < want else ("fl_y_soon", {"hours": max(1, round(soon or 0))})
        if g["trash"]:
            count, size = self.hands.old_trash(g["trash"])
            if count:
                self.offer("goal:disk", "", [{"k": "trash", "v": g["trash"]}], ("fl_w_trash", {"count": count, "size": format_size(size), "days": g["trash"]}), why, g["level"], rest="disk:trash", rest_sec=12 * 3600)
                if g["level"] == "do" and size >= want - free:
                    return
        need = max(want - free, want // 4)
        ripe = [t for t in self.hands.torrents() if str(t.get("category") or "") not in g["keep"] and self.hands.same_disk(t, path)
                and (float(t.get("ratio") or 0) >= g["ratio"] or int(t.get("seeding_time") or 0) >= g["days"] * 86400)]
        picked = cleanup_candidates(ripe, need)
        if picked:
            names = ", ".join(p["name"][:60] for p in picked)   # all of them: this is what the person says yes to
            self.offer("goal:disk", "", [{"k": "delete", "v": True, "h": [p["hash"] for p in picked], "n": names}],
                       ("fl_w_clean", {"count": len(picked), "size": format_size(sum(p["size"] for p in picked)), "names": names}), why, g["level"], rest="disk:clean", rest_sec=12 * 3600)

    # ---- goal: look after problems ----

    def _goal_repair(self, g: dict[str, Any]) -> None:
        """Downloads that get nothing: announced again after some hours, offered for deletion after some days."""
        clockwise = time.monotonic()
        with self._lock:
            waits = {h: clockwise - since for h, since in self._stalled.items()}
        if not waits:
            return
        for t in self.hands.torrents():
            h = str(t.get("hash") or "")
            hours = waits.get(h, 0.0) / 3600
            if hours < g["hours"] or is_paused_state(str(t.get("state") or "")):
                continue
            name = str(t.get("name") or "")[:120]
            why = ("fl_y_stalled", {"hours": int(hours)})
            if g["drop"] and hours >= g["drop"] * 24:
                self.offer("goal:repair", "", [{"k": "delete", "v": True, "h": [h], "n": name}], ("fl_w_drop", {"name": name}), why, g["level"], rest=f"drop:{h}")
            else:
                self.offer("goal:repair", "", [{"k": "reannounce", "h": [h], "n": name}], ("fl_w_announce", {"name": name}), why, "do" if g["level"] == "ask" else g["level"], rest=f"ann:{h}", rest_sec=6 * 3600)

    # ---- goal: upkeep at night ----

    def _goal_night(self, g: dict[str, Any], now: datetime) -> None:
        if now.strftime("%H:%M") < g["at"] or now.hour >= int(g["at"][:2]) + 3 or self._mem["last"].get("night") == now.strftime("%Y-%m-%d") or self.hands.memory_kb() < FEW_KB:
            return
        self._mem["last"]["night"] = now.strftime("%Y-%m-%d")
        self._keep()
        why = ("fl_y_night", {"at": g["at"]})
        if g["trash"]:
            count, size = self.hands.old_trash(g["trash"])
            if count:
                self.offer("goal:night", "", [{"k": "trash", "v": g["trash"]}], ("fl_w_trash", {"count": count, "size": format_size(size), "days": g["trash"]}), why, g["level"])
        if g["opkg"]:
            found = self.hands.updates()
            if found:
                names = ", ".join(p["name"] for p in found[:6]) + (" …" if len(found) > 6 else "")
                self.offer("goal:night", "", [{"k": "opkg"}], ("fl_w_opkg", {"count": len(found), "names": names}), why, g["level"])

    # ---- goal: follow my series ----

    def _goal_series(self, g: dict[str, Any], now: float) -> None:
        """One series per round, each every few hours: a search keeps a small router busy for some seconds."""
        shows = [s for s in g["shows"] if s["on"] and now - float(self._mem["last"].get(f"show:{s['id']}") or 0) >= g["every"] * 3600]
        self._series_tidy(g)
        if not shows or self.hands.memory_kb() < FEW_KB or self.hands.offline():
            return
        show = shows[0]
        self._mem["last"][f"show:{show['id']}"] = now
        self._keep()
        last = max(self._last(show), episodes.newest([{"title": t.get("name")} for t in self.hands.torrents()], show["name"]))
        if last == (0, 0):   # the first time: note what is out already and take only what comes after it
            last = episodes.newest(self.hands.search(show["name"]), show["name"])
            with self._lock:
                self._mem["own"].setdefault(show["id"], {})["none"] = last == (0, 0)   # perhaps the name is written differently
            if last != (0, 0):
                self._got(show["id"], list(last))
            return
        for _ in range(3):   # at most three episodes in a row
            season, number = last
            found = None
            for wanted in ((season, number + 1), (season + 1, 1)):
                results = self.hands.search(f"{show['name']} S{wanted[0]:02d}E{wanted[1]:02d}")
                found = episodes.best(results, show, wanted)
                if found:
                    break
            if not found or not self._episode(g, show, found, wanted):
                return
            last = wanted

    def _episode(self, g: dict[str, Any], show: dict[str, Any], found: dict[str, Any], wanted: tuple[int, int]) -> bool:
        """Offer one episode. True when the next one may be looked for."""
        name, size = f"{show['name']} S{wanted[0]:02d}E{wanted[1]:02d}", int(found.get("size") or 0)
        free = self.hands.free()[1]
        if free is not None and size and free - size < 1024 ** 3:
            self.offer("goal:series", "", [], ("fl_w_room", {"name": name, "size": format_size(size)}), ("fl_y_low", {"free": format_size(free), "want": format_size(size)}), "tell", rest=f"room:{name}")
            return False
        act = {"k": "add", "u": str(found.get("magnet") or found.get("link")), "n": str(found.get("title") or name)[:200], "cat": show["cat"], "path": show["path"], "show": show["id"], "ep": list(wanted)}
        came = self.offer("goal:series", "", [act], ("fl_w_episode", {"name": name, "title": str(found.get("title") or "")[:160], "size": format_size(size) if size else "?", "seeds": int(found.get("seeders") or 0)}),
                          ("fl_y_episode", {"name": show["name"]}), g["level"], rest=f"ep:{show['id']}:{wanted[0]}:{wanted[1]}")
        return came == "done"

    def show_state(self, show: dict[str, Any]) -> dict[str, Any]:
        """For the page: the newest episode that is there and when it was last looked for."""
        own = self._mem["own"].get(show["id"]) or {}
        return {"last": list(self._last(show)), "at": int(float(self._mem["last"].get(f"show:{show['id']}") or 0)), "none": bool(own.get("none"))}

    def look_now(self) -> bool:
        """Look for every series at the next rounds. False while the goal is off or everything is held."""
        with self._lock:
            goal = self._cfg["goals"]["series"]
            if not goal["on"] or HOLD.on:
                return False
            self._mem["last"] = {k: v for k, v in self._mem["last"].items() if not k.startswith("show:")}
        self._wake.set()
        return True

    def _last(self, show: dict[str, Any]) -> tuple[int, int]:
        """The newest episode that is there: what the person said, or what has been taken since."""
        own = self._mem["own"].get(show["id"]) or {}
        said, had = tuple(show["last"]), tuple(own.get("last") or (0, 0))
        return max((int(said[0]), int(said[1])), (int(had[0]), int(had[1])))

    def _got(self, show_id: str, episode: list[int]) -> None:
        with self._lock:
            own = self._mem["own"].setdefault(show_id, {})
            own["last"] = list(max(tuple(own.get("last") or (0, 0)), tuple(episode)))
            self._keep()

    def took(self, act: Act) -> None:
        """An episode was added: remember it, and which torrent it is once it can be recognised."""
        if act.get("show"):
            self._got(act["show"], act["ep"])
            with self._lock:
                titles = self._mem["own"][act["show"]].setdefault("titles", [])
                titles.append(act["n"])
                del titles[:-60]
                self._keep()

    def _series_tidy(self, g: dict[str, Any]) -> None:
        """Episodes that were taken here and have been there long enough: offered for deletion."""
        old = [s for s in g["shows"] if s["keep"] and (self._mem["own"].get(s["id"]) or {}).get("titles")]
        if not old or time.time() - float(self._mem["last"].get("tidy") or 0) < 6 * 3600:
            return
        self._mem["last"]["tidy"] = time.time()
        torrents = [t for t in self.hands.torrents() if _finished(t) and int(t.get("completion_on") or 0) > 0]
        for show in old:
            titles = {episodes.plain(x) for x in self._mem["own"][show["id"]]["titles"]}
            for t in torrents:
                if episodes.plain(str(t.get("name") or "")) in titles and time.time() - int(t["completion_on"]) > show["keep"] * 86400:
                    name = str(t["name"])[:120]
                    self.offer("goal:series", "", [{"k": "delete", "v": True, "h": [str(t["hash"])], "n": name}], ("fl_w_old", {"name": name, "size": format_size(size_of(t))}),
                               ("fl_y_old", {"days": show["keep"]}), g["level"], rest=f"old:{t['hash']}", rest_sec=7 * REST_SEC)

