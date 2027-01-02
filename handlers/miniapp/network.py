"""Mini App: the traffic counter with the monthly limit, and internet outages."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.auth import Role
from core.miniapp_auth import AppSession
from core.traffic import MAX_CAP_GB
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase, is_bool, is_int, one_of

if TYPE_CHECKING:
    from core.automation import AutomationService


class NetworkSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "traffic"): (Role.ADMIN, "_traffic"),
        ("POST", "trafficset"): (Role.ADMIN, "_traffic_set"),
        ("POST", "trafficreset"): (Role.ADMIN, "_traffic_reset"),
        ("POST", "wanset"): (Role.ADMIN, "_wan_set"),
        ("POST", "wanclear"): (Role.ADMIN, "_wan_clear"),
    }

    @property
    def _auto(self) -> AutomationService:
        if self._r._automation is None:
            raise ApiError(503, "failed")
        return self._r._automation

    def _traffic(self, sess: AppSession, role: Role, args: Args) -> Reply:
        meter, wan = self._auto.traffic, self._auto.wan
        s, stats = meter.summary(), wan.stats(30)
        return {"on": meter.enabled, "iface": s["iface"], "since": s["since"], "chart": s["chart"], "cap": meter.cap_status(),
                "cap_gb": meter.cap_gb, "reset_day": meter.reset_day,
                "turtle": self._r._cfg_section("traffic").get("cap_action") == "turtle",
                "month_key": s["month_key"], "prev_month_key": s["prev_month_key"],
                **{k: s[k] for k in ("today", "yesterday", "week", "month", "prev_month")},
                "wan": {"on": wan.enabled, "since": wan.outage_since(), "count": stats[0], "total": stats[1],
                        "list": [[h["start"], h["end"]] for h in list(reversed(wan.history()))[:30]]}}

    def _traffic_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        def cap(v: Any) -> bool:
            return type(v) in (int, float) and 0 <= v <= MAX_CAP_GB
        if isinstance(args.get("monthly_cap_gb"), float):
            args = {**args, "monthly_cap_gb": round(args["monthly_cap_gb"], 1)}
        meter = self._auto.traffic
        was = meter.enabled
        self._store_checked("traffic", args, {"enabled": is_bool, "monthly_cap_gb": cap, "cap_reset_day": is_int(1, 28),
                                              "cap_action": one_of("none", "turtle")})
        if not was and args.get("enabled"):
            meter.sample()   # start counting now, not at the next round
        self._audit(sess, "traffic-set")
        return {"ok": True}

    def _traffic_reset(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._auto.traffic.reset()
        self._audit(sess, "traffic-reset")
        return {"ok": True}

    def _wan_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._store_checked("wan_monitor", args, {"enabled": is_bool})
        self._audit(sess, "wan-set")
        return {"ok": True}

    def _wan_clear(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._auto.wan.clear_history()
        self._audit(sess, "wan-clear")
        return {"ok": True}
