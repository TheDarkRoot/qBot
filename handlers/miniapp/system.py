"""Mini App: the device itself, its storage and network, Entware services and the logs."""

from __future__ import annotations

from typing import Any

from core.auth import Role
from core.miniapp_auth import AppSession
from handlers.miniapp.base import ApiError, Args, Reply, Routes
from handlers.miniapp.disks import DiskSection
from monitor import memory

LOG_LINES = 300


class SystemSection(DiskSection):
    ROUTES: Routes = {
        ("GET", "memory"): (Role.ADMIN, "_memory"),
        ("POST", "memory"): (Role.ADMIN, "_memory_set"),
        ("GET", "system"): (Role.ADMIN, "_system"),
        ("GET", "syshub"): (Role.ADMIN, "_system_hub"),
        ("GET", "devday"): (Role.ADMIN, "_device_day"),
        ("POST", "alerts"): (Role.ADMIN, "_alerts"),
        ("GET", "services"): (Role.ADMIN, "_services"),
        ("POST", "services"): (Role.ADMIN, "_service_action"),
        ("GET", "logs"): (Role.ADMIN, "_logs"),
        ("POST", "logs"): (Role.ADMIN, "_log_file"),
    }

    def _memory(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Who uses the memory, and how early idle programs move to the swap."""
        was = self._r._state.get("swappiness_was") if self._r._state is not None else None
        return {**memory.report(), "set": int(self._r._cfg_section("memory").get("swappiness") or 0), "was": was}

    def _memory_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Use the advised value from now on (also after a restart of the device), or go back to the earlier one."""
        self._need_pin(sess)
        state, now, on = self._r._state, memory.swappiness(), args.get("on")
        want = memory.report()["advice"] if on is True else state.get("swappiness_was") if state is not None else None
        if on not in (True, False) or now is None or type(want) is not int or state is None:
            raise ApiError(400, "bad_request")
        if on and not self._r._cfg_section("memory").get("swappiness"):
            state.set("swappiness_was", now)
        if not memory.set_swappiness(want):
            raise ApiError(502, "failed")
        self._store({("memory", "swappiness"): want if on else 0})
        if not on:
            state.set("swappiness_was", None)
        self._audit(sess, "swappiness", detail=str(want))
        return self._memory(sess, role, args)

    def _system(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from monitor.network_info import collect_network_snapshot
        from monitor.system_info import collect_system_snapshot

        def read() -> dict[str, Any]:
            r = self._r
            s = collect_system_snapshot(r._disk_paths, smart_devices=[], preferred_save_path=r._default_save_path)
            net = collect_network_snapshot(sample_sec=0.35)
            return {**{k: s[k] for k in ("os_name", "uptime_sec", "load", "mem_total", "mem_used", "swap_total", "swap_used", "bot_rss", "qbt_rss")},
                    "swaps": [{k: w[k] for k in ("name", "used", "total")} for w in s.get("swaps") or []],
                    "temps": list(s["thermals"])[:4], "disks": self._storages(),
                    "net": [{k: n[k] for k in ("name", "is_default", "rx_bps", "tx_bps", "rx_bytes", "tx_bytes")} for n in net["interfaces"][:4]],
                    "wan_ip": str(r._state.get("last_wan_ip") or "").strip() if r._state is not None else ""}
        found: dict[str, Any] = self._cached("system", 4, read)
        watcher = self._r._watcher
        return {**found, "alerts": bool(watcher.enabled) if watcher is not None else None}

    def _system_hub(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """The short hints on the tiles of the System page. Only stored values: nothing slow is asked."""
        from core.release_check import version_key
        from monitor.entware_ops import count_entware_services
        r, auto = self._r, self._r._automation
        upd, opk = r._cache_get("update_cache"), r._cache_get("opkg_cache")
        latest = str(upd.get("latest") or "")
        smart, speed = r._smart_history(), r._speedtest_history()
        out: Reply = {"services": count_entware_services(), "version": r._app_version, "packages": int(opk.get("count") or 0),
                      "latest": latest if latest and version_key(latest) > version_key(r._app_version) else "",
                      "smart": str(smart[0].get("health") or "") if smart else "",
                      "speed": [speed[0].get("down"), speed[0].get("up")] if speed else None, "today": None, "offline": None}
        if auto is not None:
            out["today"] = sum(auto.traffic.summary()["today"][:2]) if auto.traffic.enabled else None
            out["offline"] = auto.wan.outage_since()
        return out

    def _device_day(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Memory, swap and temperature over the last 24 hours."""
        auto = self._r._automation
        found: Reply = auto.device_history.series() if auto is not None else {}
        return found

    def _alerts(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Warnings about disk space, heat, memory and load."""
        if self._r._watcher is None or not isinstance(args.get("on"), bool):
            raise ApiError(400, "bad_request")
        self._store({("monitor", "enabled"): args["on"]})
        self._audit(sess, "alerts", detail=str(args["on"]))
        return {"alerts": bool(self._r._watcher.enabled)}

    # ---- services ----

    def _services(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from monitor.entware_ops import list_entware_services
        found = self._cached("services", 5, list_entware_services)
        return {"list": [{"n": s["name"], "s": s["status"], "me": s["is_self"] == "true", "d": str(s.get("detail") or "")[:200]} for s in found]}

    def _service_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from monitor.entware_ops import control_entware_service
        name, act = str(args.get("n") or ""), str(args.get("a") or "")
        if act not in ("start", "stop", "restart"):
            raise ApiError(400, "bad_request")
        self._need_pin(sess)
        if name == "S99qbot":
            if act != "restart":   # stopping the bot would also end this page, with no way back from it
                raise ApiError(400, "self_stop")
            if self._r._state is not None:
                self._r._state.set("restart_notice", True, durable=True)
        ok, out = control_entware_service(name, act)
        self._audit(sess, f"service-{act}", ok, name)
        self._stale("services")
        if not ok:
            raise ApiError(409, "failed", msg=out[:160])
        return {"ok": True}

    # ---- logs ----

    def _logs(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if args.get("src") == "qbt":
            rows = []
            for it in self._r._qbt.get_main_log()[-LOG_LINES:]:
                ts = float(it.get("timestamp") or 0)
                rows.append({"t": int(ts / 1000 if ts > 1e10 else ts), "l": {4: 1, 8: 2}.get(int(it.get("type") or 1), 0),
                             "m": str(it.get("message") or "").strip()[:600]})
            return {"src": "qbt", "rows": rows}
        path, text = self._r._bot_log(LOG_LINES)
        rows = []
        for line in text.splitlines():
            head, sep, msg = line.partition("] ")
            when, _, level = head.rpartition(" [")
            if sep and when[:2] == "20" and level.isupper():
                if msg.startswith("qbot.audit: AUDIT "):   # its own time and the id of the person are for machines
                    part = msg.split(" | ")
                    if len(part) >= 4:
                        msg = " | ".join([self._person_label(part[1].removeprefix("uid=")), part[2].removeprefix("app:"), *part[3:]])
                rows.append({"t": when, "l": {"WARNING": 1, "ERROR": 2, "CRITICAL": 2}.get(level, 0), "m": msg[:600]})
            elif rows:   # a traceback belongs to the message above it
                rows[-1]["m"] = f"{rows[-1]['m']}\n{line}"[:3000]
            elif line.strip():
                rows.append({"t": "", "l": 0, "m": line[:600]})
        return {"src": "qbot", "path": str(path or ""), "rows": rows}

    def _log_file(self, sess: AppSession, role: Role, args: Args) -> Reply:
        name, text = self._r._log_file_content("qbt" if args.get("src") == "qbt" else "qbot")
        self._audit(sess, "log-file", detail=name)
        return {"url": self._share(text, name)}
