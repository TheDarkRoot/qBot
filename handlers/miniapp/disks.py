"""Mini App: disk health (S.M.A.R.T.), self-tests, their history and schedule, and disk sleep."""

from __future__ import annotations

import time
from typing import Any

from core.auth import Role
from core.miniapp_auth import AppSession
from handlers.features._shared import auto_hour
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase, is_bool, is_int, one_of

_KEYS = ("device", "vendor", "model", "serial", "firmware", "usb_speed", "rpm", "media_type", "physical_bytes", "power_state",
         "smart_supported", "passed", "temp_c", "power_on_hours", "power_cycles", "reallocated", "pending", "uncorrectable",
         "crc_errors", "self_test", "conveyance_test", "spindown")
_NEEDS = {"short": "self_test", "long": "self_test", "conveyance": "conveyance_test"}


class DiskSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "smart"): (Role.ADMIN, "_smart"),
        ("POST", "smart"): (Role.ADMIN, "_smart_test"),
        ("POST", "standby"): (Role.ADMIN, "_standby"),
        ("GET", "smartlog"): (Role.ADMIN, "_smart_log"),
        ("POST", "smartlog"): (Role.ADMIN, "_smart_record"),
        ("POST", "smartset"): (Role.ADMIN, "_smart_set"),
    }

    def _smart_devices(self) -> list[dict[str, Any]]:
        from monitor.disk_info import _discover_physical_block_devices, collect_block_devices_info
        from monitor.system_info import discover_storage_mounts

        def read() -> list[dict[str, Any]]:
            wanted = [str(d).strip() for d in self._r._smart_devices or ["auto"]]
            devices = [d for d in wanted if d.lower() != "auto"]
            if len(devices) != len(wanted):
                devices += _discover_physical_block_devices(discover_storage_mounts(self._r._disk_paths))
            return collect_block_devices_info(devices, skip_standby=True)
        found: list[dict[str, Any]] = self._cached("smart", 60, read)
        return found

    def _one_disk(self, dev: str, action: str) -> dict[str, Any]:
        disk = next((d for d in self._smart_devices() if d["device"] == dev), None)
        if disk is None:
            raise ApiError(400, "bad_request")
        if not disk.get(action):
            raise ApiError(400, "unsupported")
        return disk

    def _smart(self, sess: AppSession, role: Role, args: Args) -> Reply:
        with self._r._lock:
            live, busy = {k: dict(v) for k, v in self._r._smart_live.items()}, set(self._r._smart_running)
        history = self._r._smart_history()
        out = []
        for d in self._smart_devices():
            dev = str(d["device"])
            row = {k: d.get(k) for k in _KEYS}
            row["parts"] = [s for s in self._storage_list() if dev and s["device"].startswith(dev)]
            run = live.get(dev)
            row["test"] = {"kind": run.get("kind", ""), "left": run.get("left", 100), "minutes": run.get("minutes", 0),
                           "secs": int(time.time() - run.get("start", time.time()))} if run and dev in busy else ({"kind": "", "left": 100, "minutes": 0, "secs": 0} if dev in busy else None)
            row["error"] = str(run.get("error") or "") if run and dev not in busy else ""
            last = next((e for e in history if e.get("device") == dev), None)
            row["last"] = {k: last.get(k) for k in ("ts", "when", "test_type", "health")} if last else None
            out.append(row)
        return {"disks": out}

    def _storages(self) -> list[dict[str, Any]]:
        """Every storage unit of the router, named like in the file manager."""
        from handlers.features.filemanager import _clean_storage_name
        from monitor.system_info import discover_storage_mounts
        pref = str(self._r._default_save_path or "")
        try:
            found = discover_storage_mounts(explicit_paths=[pref] if pref else None, preferred_path=pref)
        except OSError:
            return []
        return [{"label": _clean_storage_name(s), "path": str(s.get("path") or ""), "device": str(s.get("device") or ""),
                 **{k: int(s.get(k) or 0) for k in ("total", "used", "free")}} for s in found]

    def _storage_list(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self._cached("storages", 30, self._storages)
        return found

    def _smart_test(self, sess: AppSession, role: Role, args: Args) -> Reply:
        kind, dev = str(args.get("kind") or "short"), str(args.get("dev") or "")
        if kind not in _NEEDS:
            raise ApiError(400, "bad_request")
        self._one_disk(dev, _NEEDS[kind])
        with self._r._lock:
            if dev in self._r._smart_running:
                raise ApiError(409, "busy")
        self._audit(sess, f"smart-{kind}", detail=dev)
        # The page shows the progress and the result. A long test takes hours: the page is closed by then,
        # so its result is also sent as a notification.
        self._thread(self._r._run_smart_short_test_bg, sess.uid if kind == "long" else 0, dev, kind, False)
        return {"ok": True}

    def _standby(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from monitor.entware_ops import standby_disk
        dev = str(args.get("dev") or "")
        self._one_disk(dev, "spindown")
        with self._r._lock:
            if dev in self._r._smart_running:   # sleeping would end the test
                raise ApiError(409, "busy")
        ok, msg, _tool = standby_disk(dev)
        self._audit(sess, "standby", ok, dev)
        self._stale("smart")
        if not ok:
            raise ApiError(409, "failed", msg=msg[:160])
        return {"ok": True}

    # ---- history and schedule ----

    def _smart_log(self, sess: AppSession, role: Role, args: Args) -> Reply:
        sec = self._r._cfg_section("smart")
        return {"list": [{**{k: e.get(k) for k in ("ts", "when", "device", "model", "test_type", "health")},
                          "report": self._plain(str(e.get("report") or ""))} for e in self._r._smart_history()],
                "set": {"history_keep": int(sec.get("history_keep") or 20), "auto_enabled": bool(sec.get("auto_enabled")),
                        "auto_frequency": str(sec.get("auto_frequency") or "weekly"), "auto_kind": str(sec.get("auto_kind") or "short"),
                        "auto_hour": auto_hour(sec), "auto_device": str(sec.get("auto_device") or "")},
                "devices": [{"device": d["device"], "model": d.get("model") or ""} for d in self._smart_devices() if d.get("self_test")]}

    def _smart_record(self, sess: AppSession, role: Role, args: Args) -> Reply:
        entry = next((e for e in self._r._smart_history() if e.get("ts") == args.get("ts")), None)
        if entry is None:
            raise ApiError(404, "no_record")
        stamp = "".join(c if c.isdigit() else "-" for c in str(entry.get("when") or ""))
        return {"url": self._share(self._plain(str(entry.get("report") or "")), f"smart-{stamp}.txt")}

    def _smart_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        devices = {"", *(str(d["device"]) for d in self._smart_devices() if d.get("self_test"))}
        self._store_checked("smart", args, {
            "history_keep": is_int(1, 200), "auto_enabled": is_bool, "auto_frequency": one_of("daily", "weekly", "monthly"),
            "auto_kind": one_of("short", "long"), "auto_hour": is_int(0, 23), "auto_device": one_of(*devices)})
        self._audit(sess, "smart-set")
        return {"ok": True}
