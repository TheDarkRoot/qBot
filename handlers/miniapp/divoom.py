"""Mini App and WebUI: qBot on the displays of Divoom (core/divoom). Times Gate and Times Frame have settings of their own."""

from __future__ import annotations

import base64
import re
import time
from collections.abc import Callable
from datetime import date
from typing import Any

from core import notices
from core.auth import Role
from core.miniapp_auth import AppSession
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase, is_bool, is_int

DEVICES = {"gate": "timesgate", "frame": "timesframe"}   # the extra, and the section of its settings


def _faces(value: Any) -> bool:
    from core.divoom.times_gate.screens import KINDS
    return isinstance(value, list) and len(value) == 5 and all(v == "" or isinstance(v, str) and v in KINDS for v in value)


def _address(value: Any) -> bool:
    from core.divoom.link import good_address
    return isinstance(value, str) and (not value or good_address(value))


def _token(value: Any) -> bool:
    return isinstance(value, str) and len(value) <= 12 and (not value or value.isascii() and value.isdigit())


def _color(value: Any) -> bool:
    from core.divoom.look import good_color
    return good_color(value)


def _clock(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value) is not None


COMMON: dict[str, Callable[[Any], bool]] = {"ip": _address, "token": _token, "color": _color, "follow": is_bool, "power": is_bool, "wake": is_bool,
                                            "night": is_bool, "night_from": _clock, "night_to": _clock, "night_bright": is_int(0, 100)}
CHECKS: dict[str, dict[str, Callable[[Any], bool]]] = {
    "gate": {**COMMON, "faces": _faces, "wolf_move": is_bool, "seconds": is_bool, "digits": is_int(0, 4), "wolf_sec": is_int(5, 3600), "time_sec": is_int(5, 3600), "early": is_int(-60, 60),
             "alert": is_bool, "light": is_bool, "bright": is_int(1, 100)}, "frame": COMMON}


def _when(moment: int) -> str:
    """The time of something today, the day of anything older."""
    at, now = time.localtime(moment), time.localtime()
    return time.strftime("%H:%M" if at[:3] == now[:3] else "%d.%m", at)


class DivoomSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "timesgate"): (Role.ADMIN, "_gate_look"),
        ("POST", "timesgate"): (Role.ADMIN, "_gate_set"),
        ("GET", "timesframe"): (Role.ADMIN, "_frame_look"),
        ("POST", "timesframe"): (Role.ADMIN, "_frame_set"),
        ("POST", "gatecolor"): (Role.ADMIN, "_desk_color"),
    }

    def _divoom_on(self, name: str) -> bool:
        return bool(self._r._cfg_section("extras").get(name))

    def _divoom_apply(self) -> None:
        """Start or wake the loop of every device that is switched on; nothing is loaded for the others."""
        for name, section in DEVICES.items():
            loop = self._r._divoom.get(name)
            if loop is None and self._divoom_on(name):
                loop = self._r._divoom[name] = self._divoom_loop(name, section)
            if loop is not None:
                loop.apply()

    def _divoom_loop(self, name: str, section: str) -> Any:
        kind: Any
        if name == "gate":
            from core.divoom.times_gate.service import Gate as kind
        else:
            from core.divoom.times_frame.service import FrameLoop as kind
        return kind(lambda: self._r._cfg_section(section), lambda: self._divoom_on(name), self._divoom_data,
                    lambda: str(self._r._tr.default_language), self._r._shutdown_event,
                    lambda key, value: self._store({(section, key): value}))

    def _divoom_look(self, name: str) -> Reply:
        cfg, loop = self._r._cfg_section(DEVICES[name]), self._r._divoom.get(name)
        out: Reply = {**{k: cfg[k] for k in CHECKS[name]}, "token": bool(cfg["token"]), "on": self._divoom_on(name), "ok": None, "error": "", "now": time.time(), "asleep": False,
                      "desk": round(time.time() - self._r._divoom_desk) if self._r._divoom_desk else None}
        if loop is not None and out["on"]:
            out.update(ok=loop.ok, error=loop.error, asleep=loop.night() == 0)
        return out

    def _gate_look(self, sess: AppSession, role: Role, args: Args) -> Reply:
        out, loop = self._divoom_look("gate"), self._r._divoom.get("gate")
        shown = loop.pictures() if loop is not None and out["on"] else [None] * 5
        return {**out, "still": bool(loop is not None and loop.still), "img": [base64.b64encode(p).decode() if p else None for p in shown]}

    def _frame_look(self, sess: AppSession, role: Role, args: Args) -> Reply:
        out, loop = self._divoom_look("frame"), self._r._divoom.get("frame")
        shown = loop.picture() if loop is not None and out["on"] else b""
        return {**out, "img": base64.b64encode(shown).decode() if shown and args.get("img") else None, "has": bool(shown)}

    def _gate_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._divoom_set(sess, "gate", args)
        return self._gate_look(sess, role, {})

    def _frame_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._divoom_set(sess, "frame", args)
        return self._frame_look(sess, role, {})

    def _divoom_set(self, sess: AppSession, name: str, args: Args) -> None:
        if "color" in args and "follow" not in args:
            args = {**args, "follow": False}   # chosen by hand: the desktop must not take it back a minute later
        self._store_checked(DEVICES[name], args, CHECKS[name])
        self._audit(sess, DEVICES[name], detail=", ".join(k for k in args if k in CHECKS[name]))
        self._divoom_apply()

    def _desk_color(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """TDRainmeter tells the colours of its theme. Every device that is on and follows it takes them."""
        color, used, new = args.get("color"), False, {}
        self._r._divoom_desk = time.time()
        for name, section in DEVICES.items():
            cfg = self._r._cfg_section(section)
            if not self._divoom_on(name) or not cfg["follow"]:
                continue
            if not _color(color):
                raise ApiError(400, "field", field="color")
            used = True
            if color != cfg["color"]:
                new[(section, "color")] = color
        if new:
            self._store(new)
            self._divoom_apply()
        return {"used": used}

    # ---- what the screens say ----

    def _divoom_data(self, kind: str, when: float) -> dict[str, Any]:
        """The figures of one screen, rounded so far that the same picture is not drawn twice. Only what shows the time asks
        for `when`: it is drawn before its minute begins."""
        me: Any = self   # the other sections of the same app
        if kind == "clock":
            return {"clock": time.strftime("%H:%M", time.localtime(when)), **self._last_event()}
        out: dict[str, Any] = getattr(self, f"_show_{kind}_data")(me)
        return out

    def _twelve_hours(self) -> dict[str, Any]:
        auto = self._r._automation
        down, up = auto.speed_history.half_day() if auto is not None else ([], [])
        return {"past": [round(v / 52429) * 52429 for v in down], "past_up": [round(v / 52429) * 52429 for v in up]}

    def _show_speed_data(self, me: Any) -> dict[str, Any]:
        day = me._day(None, Role.ADMIN, {})
        try:
            info, _alt = self._cached("speeds", 2, lambda: (self._r._qbt.get_transfer_info(), self._r._qbt.get_speed_limits_mode()))
        except Exception:
            return {"ok": False, "day": day["dl"], "day_up": day["ul"], **self._twelve_hours()}

        def near(v: Any) -> int:
            return round(int(v or 0) / 52429) * 52429 if int(v or 0) >= 1048576 else int(v or 0) // 8192 * 8192
        return {"dl": near(info.get("dl_info_speed")), "ul": near(info.get("up_info_speed")), "day": day["dl"], "day_up": day["ul"], **self._twelve_hours()}

    def _show_torrent_data(self, me: Any) -> dict[str, Any]:
        from handlers.miniapp.torrents import group_of
        try:
            rows = me._torrents()
        except Exception:
            return {"ok": False}
        counts = {"down": 0, "seed": 0, "pause": 0, "err": 0}
        for t in rows:
            counts[group_of(str(t.get("state") or ""))] += 1
        busy = [t for t in rows if group_of(str(t.get("state") or "")) == "down"]
        first = max(busy, key=lambda t: (t.get("dlspeed") or 0, t.get("progress") or 0), default=None)
        done = max(rows, key=lambda t: int(t.get("completion_on") or 0), default=None)
        out: dict[str, Any] = {}
        if first is None and done is not None and int(done.get("completion_on") or 0) > 0:
            speed = sum(int(t.get("upspeed") or 0) for t in rows)
            out = {"last": {"n": str(done.get("name") or ""), "at": _when(int(done["completion_on"]))}, "ul": speed // 104858 * 104858 if speed >= 1048576 else speed // 8192 * 8192}
        return {**out, "counts": counts, "top": {"n": str(first.get("name") or ""), "p": int(float(first.get("progress") or 0) * 100) / 100,
                                          "e": int(first.get("eta") or 0) // 60 * 60, "d": int(first.get("dlspeed") or 0) // 104858 * 104858} if first else None}

    def _show_disk_data(self, me: Any) -> dict[str, Any]:
        found = [{k: d[k] for k in ("label", "total", "used", "free")} for d in me._storage_list() if d["total"]]
        return {"disks": sorted(found, key=lambda d: -d["total"])[:3]}

    def _show_system_data(self, me: Any) -> dict[str, Any]:
        from monitor.system_info import device_figures
        return device_figures()

    def _show_queue_data(self, me: Any) -> dict[str, Any]:
        from handlers.miniapp.torrents import group_of
        busy = [t for t in me._torrents() if group_of(str(t.get("state") or "")) == "down"]
        busy.sort(key=lambda t: (-int(t.get("dlspeed") or 0), -float(t.get("progress") or 0)))
        return {"rows": [{"n": str(t.get("name") or ""), "p": int(float(t.get("progress") or 0) * 100) / 100, "d": int(t.get("dlspeed") or 0) // 104858 * 104858,
                          "e": int(t.get("eta") or 0) // 60 * 60} for t in busy[:3]]}

    def _show_recent_data(self, me: Any) -> dict[str, Any]:
        done = sorted((t for t in me._torrents() if int(t.get("completion_on") or 0) > 0), key=lambda t: -int(t["completion_on"]))
        return {"rows": [{"n": str(t.get("name") or ""), "at": _when(int(t["completion_on"])), "s": int(t.get("size") or 0)} for t in done[:3]]}

    def _show_traffic_data(self, me: Any) -> dict[str, Any]:
        auto = self._r._automation
        if auto is None or not auto.traffic.enabled:
            return {"on": False}
        found = auto.traffic.summary()
        return {"on": True, "today": [v // 10485760 * 10485760 for v in found["today"][:2]], "month": [v // 104857600 * 104857600 for v in found["month"][:2]],
                "week": [(d + u) // 104857600 for _day, d, u in found["chart"]]}

    def _show_net_data(self, me: Any) -> dict[str, Any]:
        auto, test = self._r._automation, self._r._speedtest_history()[:1]
        out: dict[str, Any] = {"cut": bool(auto and auto.wan.outage_since()), "count": auto.wan.stats(30)[0] if auto else 0}
        if test:
            day, at = (str(test[0].get("when") or "") + " ").split(" ")[:2]
            out["test"] = {**{k: test[0].get(k) for k in ("down", "up", "ping")}, "at": at if day == date.today().isoformat() else f"{day[8:10]}.{day[5:7]}"}
        return out

    def _show_pcs_data(self, me: Any) -> dict[str, Any]:
        return {"rows": [{"n": self._r._pc_name(i), "on": bool(pc.is_online(max_age=12))} for i, pc in enumerate(self._r._pc_list()) if pc.configured()][:4]}

    def _show_shows_data(self, me: Any) -> dict[str, Any]:
        """The next episodes of the followed series; empty as long as that extra is off."""
        if not self._divoom_on("shows"):
            return {"rows": []}
        rows = []
        for show in me._shows(None, Role.ADMIN, {})["list"]:
            coming = (show.get("i") or {}).get("next")
            if coming:
                days = (date.fromisoformat(coming["day"]) - date.today()).days
                rows.append({"n": str((show.get("i") or {}).get("t") or show.get("t") or ""), "s": coming["s"], "e": coming["e"], "in": days})
        return {"rows": sorted((r for r in rows if r["in"] >= 0), key=lambda r: r["in"])[:3]}

    def _show_date_data(self, me: Any) -> dict[str, Any]:
        now = time.localtime()
        return {"mday": now.tm_mday, "month": now.tm_mon, "year": now.tm_year, "weekday": now.tm_wday}

    def _show_alert_data(self, me: Any) -> dict[str, Any]:
        """What the lamps signal when it grows: the last finished download and the last important alert."""
        auto = self._r._automation
        try:
            done = max((int(t.get("completion_on") or 0) for t in me._torrents()), default=0)
        except Exception:
            return {"ok": False}   # qBittorrent is away: nothing new, and nothing to be told later
        return {"done": done, "bad": max((r["id"] for r in notices.LOG.rows() if r["c"]), default=0), "cut": bool(auto and auto.wan.outage_since())}

    def _show_event_data(self, me: Any) -> dict[str, Any]:
        return {**self._last_event(), **self._twelve_hours()}

    @staticmethod
    def _last_event() -> dict[str, Any]:
        out: dict[str, Any] = {}
        rows = notices.LOG.rows()
        if rows:
            lines = [line.strip() for line in str(rows[-1]["x"]).split("\n") if line.strip()]
            out.update(head=lines[0] if lines else "", body=lines[1] if len(lines) > 1 else "", crit=rows[-1]["c"],
                       at=_when(rows[-1]["t"]))
        return out
