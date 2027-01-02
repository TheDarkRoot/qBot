"""Mini App: the settings of the automations and notifications. Most of them are plain values in one section
of config.json: RULES says which keys the page may change and what they may hold; saving goes through the
same store as the chat, so every running part takes a change over at once."""

from __future__ import annotations

import re
import time
import urllib.parse
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core import push
from core.auth import Role
from core.automation import read_live_memory_stats
from core.automation_parts.watchlist import MAX_WATCH_ITEMS, WATCH_INTERVALS, clean_watch_items
from core.disk_forecast import ALERT_STEPS
from core.heartbeat import INTERVAL_STEPS, url_host, validate_ping_url
from core.media_server import KIND_LABELS, KINDS
from core.media_server import validate_url as validate_media_url
from core.miniapp_auth import AppSession
from core.notifier import MAX_CATEGORY_RULES, clean_category_rules
from handlers.miniapp.adding import AddSection
from handlers.miniapp.base import ApiError, Args, Reply, Routes, is_bool, is_int, one_of
from monitor.network_info import get_public_ip

if TYPE_CHECKING:
    from handlers.router import BotRouter

Check = Callable[[Any], bool]
_HHMM = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def is_time(value: Any) -> bool:
    return isinstance(value, str) and _HHMM.fullmatch(value) is not None


def number(low: float, high: float) -> Check:
    return lambda v: type(v) in (int, float) and low <= v <= high


def member(*allowed: int) -> Check:
    return lambda v: type(v) is int and v in allowed


RULES: dict[str, dict[str, Check]] = {
    "monitor": {"enabled": is_bool, "temp_warn_celsius": is_int(30, 85), "disk_warn_percent": is_int(50, 99), "alert_cooldown_min": is_int(5, 10_080)},
    "oom_guardian": {"enabled": is_bool, "auto_restart_qbt": is_bool, "cooldown_min": is_int(5, 10_080), "ram_warn_percent": is_int(0, 100),
                     "swap_warn_percent": is_int(0, 100), "qbt_rss_limit_mb": is_int(0, 100_000), "ram_warn_mb": is_int(0, 1_000_000),
                     "swap_warn_mb": is_int(0, 1_000_000)},
    "disk_guard": {"enabled": is_bool, "suggest_cleanup": is_bool, "min_free_gb": number(0.5, 10_000), "resume_margin_gb": number(0, 10_000)},
    "disk_forecast": {"enabled": is_bool, "alert_hours": member(*ALERT_STEPS)},
    "smart_rules": {"enabled": is_bool, "action": one_of("notify", "pause"), "ratio_limit": number(0, 10_000), "stalled_days": is_int(0, 3650)},
    "auto_recover": {"enabled": is_bool},
    "auto_tasks": {"opkg_enabled": is_bool, "opkg_frequency": one_of("daily", "weekly"), "opkg_weekday": is_int(0, 6), "opkg_time": is_time,
                   "smart_enabled": is_bool, "smart_day_of_month": is_int(1, 28), "smart_time": is_time, "wan_ip_enabled": is_bool,
                   "wan_ip_interval_min": is_int(5, 1440), "qbot_update_enabled": is_bool, "qbot_update_time": is_time},
    "heartbeat": {"enabled": is_bool, "interval_min": member(*INTERVAL_STEPS)},
    "watchlist": {"enabled": is_bool, "interval_h": member(*WATCH_INTERVALS)},
    "media_server": {"enabled": is_bool, "kind": one_of(*KINDS)},
    "category_rules": {"enabled": is_bool},
    "digest": {"enabled": is_bool, "frequency": one_of("daily", "weekly"), "weekday": is_int(0, 6), "time": is_time},
    "quiet_hours": {"enabled": is_bool, "start": is_time, "end": is_time},
    "push": {"only_critical": is_bool},
}
NEEDS_PIN = {("oom_guardian", "auto_restart_qbt")}   # as in the chat (core/security.py)


class PrefsSection(AddSection):
    ROUTES: Routes = {
        ("GET", "prefs"): (Role.ADMIN, "_prefs"),
        ("POST", "prefs"): (Role.ADMIN, "_prefs_set"),
        ("POST", "prefdo"): (Role.ADMIN, "_prefs_do"),
        ("POST", "service"): (Role.ADMIN, "_service_link"),
        ("POST", "watch"): (Role.ADMIN, "_watch_set"),
        ("POST", "watchpick"): (Role.ADMIN, "_watch_pick"),
        ("POST", "catrules"): (Role.ADMIN, "_category_rules_set"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._watch_busy = False
        self._watch_result: int | None = None

    # ---- everything the pages show ----

    def _prefs(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r, auto, note = self._r, self._r._automation, self._r._notifier
        out: Reply = {name: {k: r._cfg_section(name).get(k) for k in rules} for name, rules in RULES.items()}
        try:
            torrents = self._r._qbt.get_torrents()
        except QBittorrentError:
            torrents = []
        out["oom_guardian"]["live"] = read_live_memory_stats()
        out["auto_recover"].update(broken=sum(1 for t in torrents if t.get("state") in ("missingFiles", "error")),
                                   local=bool(note.qbt_is_local()) if note is not None else False)
        out["auto_tasks"]["ip"] = str(r._state.get("last_wan_ip") or "") if r._state is not None else ""
        hb = r._hk_state()
        out["heartbeat"].update(host=url_host(hb["url"]) if hb["url"] else "", at=hb.get("at") or 0, ok=hb.get("ok"), detail=str(hb.get("detail") or "")[:120])
        md, server = r._md_cfg(), r._md()
        status = server.status() if server is not None else {}
        out["media_server"].update(url=md["url"], token=bool(md["token"]), kinds=KIND_LABELS, at=status.get("at") or 0, ok=status.get("ok"),
                                   detail=str(status.get("detail") or "")[:120])
        ch = r._cfg_section("push")
        host = urllib.parse.urlsplit(str(ch.get("url") or "")).hostname or ""
        out["push"].update(kind=str(ch.get("kind") or ""), host=host, token=bool(ch.get("token")), ready=bool(push.CHANNEL.ready))
        wl = r._wl_cfg()
        out["watchlist"].update(items=wl["items"], max=MAX_WATCH_ITEMS, busy=self._watch_busy, result=self._watch_result, hits=[
            {"id": k, "n": h["title"], "z": h.get("size", 0), "s": h.get("seeders", 0)} for k, h in (auto.recent_watch_hits() if auto is not None else [])
            if h.get("magnet")][:40])
        cg = r._cg_cfg()
        out["category_rules"].update(rules=cg["rules"], max=MAX_CATEGORY_RULES, target=r._seed_target_hours)
        if auto is not None:
            path, free = auto.disk_guard_free_bytes()
            forecast = auto.disk_forecast() if out["disk_forecast"]["enabled"] else None
            offer = r._state.get("disk_cleanup_offer") if r._state is not None else None
            names = {str(t.get("hash")): str(t.get("name") or "") for t in torrents}
            fresh = isinstance(offer, dict) and not offer.get("used") and time.time() - float(offer.get("at") or 0) < 12 * 3600
            out["disk_guard"].update(path=path or "", free=free, paused=len(auto.disk_guard_paused_hashes()),
                                     offer={"id": offer["id"], "bytes": offer.get("bytes") or 0, "names": [names[h] for h in offer.get("hashes") or [] if h in names]}
                                     if fresh and offer else None)
            out["disk_forecast"].update(hours=forecast["hours"] if forecast else None, rate=forecast["rate_per_day"] if forecast else None, known=bool(forecast))
            out["quiet_hours"]["now"] = bool(auto.is_quiet_now())
        return out

    # ---- saving ----

    def _prefs_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        name, values = str(args.get("s") or ""), args.get("v")
        if name not in RULES or not isinstance(values, dict) or not set(values) <= set(RULES[name]):
            raise ApiError(400, "bad_request")
        if any((name, k) in NEEDS_PIN for k in values):
            self._need_pin(sess)
        if values.get("enabled") is True:
            if name == "heartbeat" and not self._r._hk_state()["url"]:
                raise ApiError(400, "need_setup")
            if name == "media_server" and not (self._r._md_cfg()["url"] and self._r._md_cfg()["token"]):
                raise ApiError(400, "need_setup")
        self._store_checked(name, values, RULES[name])
        out: Reply = {"ok": True}
        if name == "disk_guard" and values.get("enabled") is False and self._r._automation is not None:
            out["resumed"] = self._r._automation.resume_disk_guard_now()   # nothing stays paused behind a guard that is off
        self._audit(sess, "settings", detail=f"{name}: {', '.join(values)}")
        return out

    def _secret(self, value: str) -> str:
        if value and value not in self._r._secrets:
            self._r._secrets.append(value)   # masked in logs from now on
        return value

    def _service_link(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Address and key of an outside service. An empty key keeps the stored one."""
        what, url, token = str(args.get("s") or ""), str(args.get("url") or "").strip(), str(args.get("token") or "").strip()
        if what not in ("heartbeat", "media_server", "push"):
            raise ApiError(400, "bad_request")
        if args.get("clear") is True:
            blank: dict[str, dict[str, Any]] = {"heartbeat": {"url": "", "enabled": False}, "media_server": {"url": "", "token": "", "enabled": False},
                                     "push": {"kind": "", "url": "", "token": ""}}
            self._store({(what, k): v for k, v in blank[what].items()})
            self._audit(sess, f"{what}-clear")
            return {"ok": True}
        if token and (" " in token or len(token) > 300):
            raise ApiError(400, "field", field="token")
        check: dict[str, Callable[[str], str]] = {"heartbeat": validate_ping_url, "media_server": validate_media_url, "push": push.validate_url}
        have = self._r._cfg_section(what)
        try:
            if url or not have.get("url"):
                url = check[what](url)
        except ValueError as exc:
            raise ApiError(400, "field", field="url") from exc
        values: dict[str, Any] = {"url": self._secret(url) if what != "media_server" else url} if url else {}
        if what == "heartbeat":
            values["enabled"] = True
        else:
            kind = str(args.get("kind") or "")
            if kind not in (KINDS if what == "media_server" else ("ntfy", "gotify")):
                raise ApiError(400, "field", field="kind")
            same = kind == have.get("kind")
            needed = what == "media_server" or kind == "gotify"
            if token and len(token) < 8 or needed and not token and not (same and have.get("token")):
                raise ApiError(400, "field", field="token")
            values["kind"] = kind
            if token or not same:   # another service never gets the key of the one before
                values["token"] = self._secret(token)
            if what == "media_server":
                values["enabled"] = True
        self._store({(what, k): v for k, v in values.items()})
        self._audit(sess, f"{what}-set")
        return {"ok": True}

    # ---- buttons ----

    def _prefs_do(self, sess: AppSession, role: Role, args: Args) -> Reply:
        act = str(args.get("a") or "")
        func = {"resume": self._do_resume, "recover": self._do_recover, "ip": self._do_ip, "heartbeat": self._do_heartbeat, "media": self._do_media,
                "push": self._do_push, "digest": self._do_digest, "watch": self._do_watch, "cleanup": self._do_cleanup}.get(act)
        if func is None:
            raise ApiError(400, "bad_request")
        return func(sess, args)

    def _auto_or_fail(self) -> Any:
        if self._r._automation is None:
            raise ApiError(503, "failed")
        return self._r._automation

    def _do_resume(self, sess: AppSession, args: Args) -> Reply:
        return {"count": self._auto_or_fail().resume_disk_guard_now()}

    def _do_recover(self, sess: AppSession, args: Args) -> Reply:
        if self._r._notifier is None:
            raise ApiError(503, "failed")
        return {"count": self._r._notifier.recover_now()}

    def _do_ip(self, sess: AppSession, args: Args) -> Reply:
        ip, provider = get_public_ip(timeout=6)
        if not ip:
            raise ApiError(502, "failed", msg=str(provider)[:120])
        if self._r._state is not None:
            self._r._state.set("last_wan_ip", ip)
        self._stale("system")
        return {"ip": ip}

    def _do_heartbeat(self, sess: AppSession, args: Args) -> Reply:
        hb = getattr(self._r, "_heartbeat", None)
        ok, detail = hb.ping_now() if hb is not None else (False, "")
        if not ok:
            raise ApiError(502, "failed", msg=str(detail)[:160])
        return {"ok": True}

    def _do_media(self, sess: AppSession, args: Args) -> Reply:
        server = self._r._md()
        ok, detail = server.refresh_now() if server is not None else (False, "")
        if not ok:
            raise ApiError(502, "failed", msg=str(detail)[:160])
        return {"ok": True}

    def _do_push(self, sess: AppSession, args: Args) -> Reply:
        ok, err = push.CHANNEL.send_now(self._r._tr.t("nt_test_text"), critical=False)
        if not ok:
            raise ApiError(502, "failed", msg=str(err)[:160])
        return {"ok": True}

    def _do_digest(self, sess: AppSession, args: Args) -> Reply:
        return {"text": self._plain(self._auto_or_fail().build_digest_text())}

    def _do_cleanup(self, sess: AppSession, args: Args) -> Reply:
        """The disk guard's offer to delete finished torrents: take it (a critical action) or turn it down."""
        yes = args.get("ok") is True
        if yes:
            self._need_pin(sess)
        offer = self._auto_or_fail().take_cleanup_offer(str(args.get("id") or ""))
        if offer is None:
            raise ApiError(404, "no_record")
        if not yes:
            return {"count": 0, "freed": 0}
        hashes = [str(h) for h in offer.get("hashes") or []]
        present = [t for t in (self._r._qbt.get_torrents(hashes=hashes) if hashes else []) if str(t.get("hash")) in hashes]
        if present:
            self._r._qbt.delete_torrents([str(t["hash"]) for t in present], delete_files=True)
        freed = sum(int(t.get("size") or t.get("total_size") or 0) for t in present)
        self._audit(sess, "disk-cleanup", detail=f"{len(present)} torrents, {freed} bytes")
        self._stale("torrents")
        return {"count": len(present), "freed": freed}

    # ---- watch list ----

    def _watch_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        items = clean_watch_items(args.get("items"))
        if not isinstance(args.get("items"), list) or len(items) != len(args["items"]):   # too short, twice or too many
            raise ApiError(400, "field", field="q")
        before = len(self._r._wl_cfg()["items"])
        self._store({("watchlist", "items"): items, **({("watchlist", "enabled"): True} if len(items) > before else {})})
        self._audit(sess, "watchlist", detail=f"{len(items)} searches")
        return {"ok": True}

    def _do_watch(self, sess: AppSession, args: Args) -> Reply:
        auto = self._auto_or_fail()
        with self._lock:
            if self._watch_busy:
                raise ApiError(409, "busy")
            self._watch_busy, self._watch_result = True, None

        def run() -> None:
            try:
                self._watch_result = sum(auto.check_watchlist_now(notify=False).values())
            finally:
                self._watch_busy = False
        self._thread(run)
        return {"ok": True}

    def _watch_pick(self, sess: AppSession, role: Role, args: Args) -> Reply:
        hit = self._auto_or_fail().watch_hit(str(args.get("id") or ""))
        if not hit or not hit.get("magnet"):
            raise ApiError(404, "search_gone")
        self._gate(sess, role, 1)
        return self._open(sess, [str(hit["magnet"])], str(hit.get("title") or ""))

    # ---- category rules ----

    def _category_rules_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Save one rule (its category names it), or remove it."""
        cat = str(args.get("category") or "")
        rules = [r for r in self._r._cg_cfg()["rules"] if r["category"] != cat]
        if args.get("remove") is not True:
            path = args.get("move_to")
            if cat not in self._r._qbt.get_categories():
                raise ApiError(400, "bad_category")
            if not isinstance(path, str) or len(path) > 250 or any(ord(c) < 32 for c in path) or (path.strip() and not path.strip().startswith("/")):
                raise ApiError(400, "field", field="move_to")
            if len(rules) >= MAX_CATEGORY_RULES:
                raise ApiError(409, "failed")
            delete = args.get("delete_after_seed") is True
            if not path.strip() and not delete:
                raise ApiError(400, "field", field="nothing")
            rules.append({"category": cat, "move_to": path.strip(), "delete_after_seed": delete, "delete_files": args.get("delete_files") is True})
        self._store({("category_rules", "rules"): clean_category_rules(rules), **({("category_rules", "enabled"): True} if args.get("first") is True else {})})
        self._audit(sess, "category-rule", detail=cat)
        return {"ok": True}

