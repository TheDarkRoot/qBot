"""Mini App: the internet speed test, its history and schedule."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from core.auth import Role
from core.miniapp_auth import AppSession
from handlers.features._shared import auto_hour
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase, is_bool, is_int, one_of
from handlers.router_parts.speedtest_ui import SPEEDTEST_SOURCE_GAP_SEC

if TYPE_CHECKING:
    from handlers.router import BotRouter


class SpeedSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "speed"): (Role.ADMIN, "_speed_view"),
        ("POST", "speed"): (Role.ADMIN, "_speed_start"),
        ("POST", "speedlog"): (Role.ADMIN, "_speed_record"),
        ("POST", "speedset"): (Role.ADMIN, "_speed_set"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._speed: dict[str, Any] = {"running": False, "source": "", "step": 0, "steps": 0, "errors": []}
        self._speed_live: dict[str, Any] = {}

    def _speed_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from monitor.speedtest import PROVIDERS
        sec = self._r._cfg_section("speedtest")
        with self._lock:
            state = {**self._speed, "live": dict(self._speed_live) if self._speed["running"] else None}
        if args.get("live"):   # asked every second while a test runs
            return state
        return {**state, "sources": [str(p["name"]) for p in PROVIDERS],
                "history": [{**{k: e.get(k) for k in ("when", "down", "up", "ping", "server", "scores")},
                             "report": self._plain(str(e.get("report") or ""))} for e in self._r._speedtest_history()],
                "set": {"history_keep": int(sec.get("history_keep") or 20), "auto_enabled": bool(sec.get("auto_enabled")),
                        "auto_frequency": str(sec.get("auto_frequency") or "weekly"), "auto_hour": auto_hour(sec),
                        "auto_sources": [str(s).lower() for s in sec.get("auto_sources") or [] if str(s).lower() != "all"]}}

    def _speed_start(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from monitor.speedtest import resolve_providers, run_speedtest
        src = str(args.get("src") or "").lower()
        jobs = resolve_providers([src]) if src else []
        if not jobs or (src != "all" and len(jobs) != 1):
            raise ApiError(400, "bad_request")
        with self._lock:
            if self._speed["running"]:
                raise ApiError(409, "busy")
            self._speed = {"running": True, "source": str(jobs[0]["name"]), "step": 1, "steps": len(jobs), "errors": []}
            self._speed_live = {}

        def watch(phase: str, mbps: float, part: float) -> None:
            with self._lock:
                live = self._speed_live
                if phase in ("find", "down") and phase != live.get("phase"):
                    live.clear()
                live.update(phase=phase, mbps=mbps, part=round(part, 3))
                if phase in ("down", "up") and mbps:
                    live[phase] = mbps   # stays on the page after the phase

        def run() -> None:
            errors: list[dict[str, str]] = []
            try:
                for i, provider in enumerate(jobs):
                    if i and self._r._shutdown_event.wait(SPEEDTEST_SOURCE_GAP_SEC):   # let the line settle
                        return
                    name = str(provider["name"])
                    with self._lock:
                        self._speed.update(source=name, step=i + 1, errors=list(errors))
                    try:
                        res = run_speedtest(providers=[provider], watch=watch)
                    except Exception as exc:
                        res = {"ok": False, "error": str(exc)}
                    with self._lock:
                        self._speed_live = {"phase": "done", **{k: res.get(v) for k, v in (("down", "download_mbps"), ("up", "upload_mbps"), ("ping", "ping_ms"))}}
                    if res["ok"]:
                        self._r._speedtest_record(res, self._r._format_speedtest_report(res))
                    else:
                        errors.append({"source": name, "error": str(res.get("error") or "failed")[:160]})
            finally:
                with self._lock:
                    self._speed = {"running": False, "source": "", "step": 0, "steps": 0, "errors": errors, "ended": time.time()}
                live = self._speed_live
                done: Any = self   # TodaySection of the same app
                if live.get("down"):
                    done._tell(sess, "job_speed_done", "speed", down=round(live["down"]), up=round(live.get("up") or 0))
        self._audit(sess, "speedtest", detail=src)
        self._thread(run)
        return {"ok": True}

    def _speed_record(self, sess: AppSession, role: Role, args: Args) -> Reply:
        entry = next((e for e in self._r._speedtest_history()
                      if e.get("when") == args.get("when") and e.get("server") == args.get("server")), None)
        if entry is None:
            raise ApiError(404, "no_record")
        stamp = str(entry.get("when") or "").replace(":", "").replace(" ", "_")
        return {"url": self._share(self._plain(str(entry.get("report") or "")), f"speedtest-{stamp}.txt")}

    def _speed_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from monitor.speedtest import provider_keys
        known = set(provider_keys())
        self._store_checked("speedtest", args, {
            "history_keep": is_int(1, 200), "auto_enabled": is_bool, "auto_frequency": one_of("daily", "weekly", "monthly"),
            "auto_hour": is_int(0, 23),
            "auto_sources": lambda v: isinstance(v, list) and all(isinstance(s, str) and s in known for s in v)})
        self._audit(sess, "speed-set")
        return {"ok": True}
