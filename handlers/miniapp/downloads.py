"""Mini App: download settings: speed limits, the day and night schedule, folders, seeding time and the
router profile of qBittorrent."""

from __future__ import annotations

import re
from typing import Any

from core import qbt_profile as QP
from core.auth import Role
from core.miniapp_auth import AppSession
from core.scheduler import DAY_MODES, normalize_day_modes
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase, is_bool, is_int

_HHMM = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
MAX_KB = 10_000_000
_SHOWN = ("max_active_downloads", "max_active_torrents", "max_connec", "max_connec_per_torrent", "max_uploads", "disk_cache",
          "checking_memory_use")


def _is_time(value: Any) -> bool:
    return isinstance(value, str) and _HHMM.fullmatch(value) is not None


class DownloadSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "limits"): (Role.OPERATOR, "_limits"),
        ("POST", "limits"): (Role.OPERATOR, "_limits_set"),
        ("POST", "sched"): (Role.ADMIN, "_schedule_set"),
        ("POST", "schednow"): (Role.ADMIN, "_schedule_now"),
        ("POST", "dlset"): (Role.ADMIN, "_download_set"),
        ("GET", "qprof"): (Role.ADMIN, "_profile"),
        ("POST", "qprof"): (Role.ADMIN, "_profile_set"),
    }

    def _limits(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r = self._r
        info = r._qbt.get_transfer_info()
        out: Reply = {"dl": int(info.get("dl_rate_limit") or 0) // 1024, "ul": int(info.get("up_rate_limit") or 0) // 1024,
                      "nd": info.get("dl_info_speed") or 0, "nu": info.get("up_info_speed") or 0, "alt": bool(r._qbt.get_speed_limits_mode())}
        if role is not Role.ADMIN:
            return out
        prefs = r._qbt.get_preferences()
        sec = r._cfg_section("scheduler")
        if r._scheduler is not None:
            keys = ("night_start", "night_end", "night_dl_limit_kb", "night_ul_limit_kb", "day_dl_limit_kb", "day_ul_limit_kb", "notify_on_switch")
            out["sched"] = {**{k: sec.get(k) for k in keys}, "enabled": bool(r._scheduler.enabled),
                            "day_modes": normalize_day_modes(sec.get("day_modes")), "now": r._scheduler.get_summary()["current_profile"]}
        folders = [["save", prefs.get("save_path")], ["temp", prefs.get("temp_path") if prefs.get("temp_path_enabled") else ""],
                   ["copy", prefs.get("export_dir")], ["done", prefs.get("export_dir_fin")],
                   *(["watch", p] for p in list(prefs.get("scan_dirs") or {})[:5])]
        out["set"] = {"path": r._default_save_path or "", "hours": r._seed_target_hours,
                      "autopause": bool(r._notifier.global_auto_pause) if r._notifier is not None else False,
                      "folders": [f for f in folders if str(f[1] or "").strip()]}
        return out

    def _limits_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        dl, ul = args.get("dl"), args.get("ul")   # KB/s, 0 = no limit
        if not is_int(0, MAX_KB)(dl) or not is_int(0, MAX_KB)(ul):
            raise ApiError(400, "field", field="limit")
        self._r._qbt.set_global_download_limit(int(dl or 0) * 1024)
        self._r._qbt.set_global_upload_limit(int(ul or 0) * 1024)
        self._audit(sess, "limits", detail=f"{dl}/{ul} KB/s")
        self._stale("speeds")
        return {"ok": True}

    def _schedule_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._store_checked("scheduler", args, {
            "enabled": is_bool, "notify_on_switch": is_bool, "night_start": _is_time, "night_end": _is_time,
            **{k: is_int(0, MAX_KB) for k in ("night_dl_limit_kb", "night_ul_limit_kb", "day_dl_limit_kb", "day_ul_limit_kb")},
            "day_modes": lambda v: isinstance(v, list) and len(v) == 7 and all(m in DAY_MODES for m in v)})
        self._audit(sess, "schedule-set")
        self._stale("speeds")
        return {"ok": True}

    def _schedule_now(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if self._r._scheduler is None:
            raise ApiError(503, "failed")
        self._r._scheduler.apply_now(notify=False)
        self._stale("speeds")
        return {"ok": True}

    def _download_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        values: dict[tuple[str, str], Any] = {}
        if "path" in args:
            path = args["path"]
            if not isinstance(path, str) or len(path) > 500 or (path.strip() and not path.strip().startswith("/")):
                raise ApiError(400, "field", field="path")
            values["qbittorrent", "default_save_path"] = path.strip()
        if "hours" in args:
            if not is_int(0, 87_600)(args["hours"]):
                raise ApiError(400, "field", field="hours")
            values["bot", "seed_target_hours"] = args["hours"]
            values["bot", "notify_on_seed_target"] = args["hours"] > 0
        if "autopause" in args:
            if not is_bool(args["autopause"]):
                raise ApiError(400, "field", field="autopause")
            values["bot", "auto_pause_on_seed_target"] = args["autopause"]
        if not values:
            raise ApiError(400, "bad_request")
        self._store(values)
        self._audit(sess, "download-set")
        return {"ok": True}

    # ---- router profile ----

    def _profile(self, sess: AppSession, role: Role, args: Args) -> Reply:
        from monitor.system_info import _read_meminfo
        mem = int(_read_meminfo().get("MemTotal", 0))
        now = self._r._qbt.get_preferences()
        saved = self._r._state.get(QP.STATE_KEY) if self._r._state is not None else None
        return {"mem": mem, "rec": QP.recommended_profile(mem), "undo": bool(isinstance(saved, dict) and saved.get("previous")),
                "now": {k: now[k] for k in _SHOWN if k in now},
                "list": [{"id": p, "to": {k: QP.PROFILES[p].get(k) for k in _SHOWN if k in now}, "changes": len(QP.changes_for(p, now))}
                         for p in QP.PROFILE_ORDER]}

    def _profile_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if args.get("undo") is True:
            changed = QP.undo(self._r._qbt, self._r._state)
        elif args.get("id") in QP.PROFILES:
            changed = QP.apply_profile(self._r._qbt, self._r._state, str(args["id"]))
        else:
            raise ApiError(400, "bad_request")
        self._audit(sess, "profile", detail="undo" if args.get("undo") else str(args["id"]))
        return {"count": len(changed)}
