"""Mini App: My Computer - everything the chat panel can do (power, set-up, SSH key, schedules)."""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from core import clock
from core.auth import Role
from core.computer import local_ip_towards, normalize_mac, read_arp_table, validate_ip, validate_user, windows_setup_script
from core.config import ConfigError
from core.miniapp_auth import AppSession
from handlers.miniapp.base import SHARE_TTL_SEC, ApiError, Args, Reply, Routes, SectionBase
from handlers.router_parts.computer import MAX_EXTRA_PCS, MAX_SCHEDULES, clean_schedules

if TYPE_CHECKING:
    from core.computer import ComputerManager
    from handlers.router import BotRouter

POWER = ("off", "sl", "rb")
JOB_KEEP_SEC = 90          # a finished job stays visible this long
_CHECKS = {"mac": normalize_mac, "ip": validate_ip, "ssh_user": lambda v: validate_user(v.split("\\")[-1])}


def _sched_id(sc: dict[str, Any]) -> str:
    """What the page saw when a button was pressed; a list changed meanwhile must not hit another entry."""
    return "|".join(str(sc.get(k, "")) for k in ("pc", "action", "time", "recur", "date", "dow", "dom", "repeat", "enabled"))


class ComputerSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "pcs"): (Role.ADMIN, "_computers"),
        ("POST", "pcs"): (Role.ADMIN, "_computer_action"),
        ("POST", "pcsave"): (Role.ADMIN, "_computer_save"),
        ("POST", "pcdel"): (Role.ADMIN, "_computer_remove"),
        ("GET", "pcfind"): (Role.ADMIN, "_computer_find"),
        ("POST", "pckey"): (Role.ADMIN, "_computer_key"),
        ("POST", "pctest"): (Role.ADMIN, "_computer_test"),
        ("POST", "pcnotify"): (Role.ADMIN, "_computer_notify"),
        ("POST", "pcsched"): (Role.ADMIN, "_computer_schedule"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._pc_jobs: dict[int, dict[str, Any]] = {}

    def _get_pc(self, args: Args) -> tuple[int, ComputerManager]:
        idx = args.get("i")
        pc = self._r._pc(idx) if type(idx) is int else None
        if pc is None or type(idx) is not int:
            raise ApiError(400, "bad_request")
        return idx, pc

    # ---- view ----

    def _computers(self, sess: AppSession, role: Role, args: Args) -> Reply:
        now, r = time.monotonic(), self._r
        pcs = r._pc_list()
        rows = []
        for i, pc in enumerate(pcs):
            with self._lock:
                job = dict(self._pc_jobs.get(i) or {})
            if job.get("end") and now - job["end"] > JOB_KEEP_SEC:
                job = {}
            rows.append({"i": i, "n": r._pc_name(i), "name": pc.cfg["name"], "mac": pc.cfg["mac"], "ip": pc.cfg["ip"], "user": pc.cfg["ssh_user"],
                         "port": pc.cfg["ssh_port"], "set": pc.configured(), "ready": pc.power_ready(),
                         "on": pc.is_online(max_age=5) if pc.configured() else None,
                         "job": {"a": job["a"], "st": job["st"], "secs": int((job.get("end") or now) - job["start"]), "err": job.get("err", "")} if job else None})
        return {"list": rows, "more": len(pcs) <= MAX_EXTRA_PCS, "notify": r._pc_notify_on(),
                "client": pcs[0].ssh.backend() if pcs else "", "key": bool(pcs) and pcs[0].ssh.has_key(),
                "sched": [{**sc, "id": _sched_id(sc)} for sc in r._pc_schedules()], "sched_more": len(r._pc_schedules()) < MAX_SCHEDULES,
                "clock": datetime.now().strftime("%Y-%m-%d %H:%M"), "clock_ok": clock.time_trusted()}

    # ---- power ----

    def _computer_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        idx, pc = self._get_pc(args)
        act = str(args.get("a") or "")
        if not pc.configured() or act not in (*POWER, "wake"):
            raise ApiError(400, "bad_request")
        if act in POWER:
            self._need_pin(sess)
        try:
            ok, out = (pc.wake() > 0, "") if act == "wake" else pc.power(act)
        except (RuntimeError, ValueError, OSError) as exc:
            ok, out = False, str(exc)
        self._audit(sess, f"pc-{act}", ok, f"{self._r._pc_name(idx)} {out}")
        if not ok:
            raise ApiError(409, "failed", msg=out[:160])
        if pc.cfg["ip"]:
            job: dict[str, Any] = {"a": act, "st": "run", "start": time.monotonic()}
            with self._lock:
                self._pc_jobs[idx] = job
            self._thread(self._follow, pc, job)
        return {"ok": True}

    def _follow(self, pc: ComputerManager, job: dict[str, Any]) -> None:
        """Wait until the computer really is on or off, so the page can say so."""
        stop, act = self._r._shutdown_event, job["a"]
        secs = pc.wait_for(act == "wake", timeout=150 if act == "wake" else 120, interval=4, stop=stop)
        if act == "rb" and secs is not None:
            secs = pc.wait_for(True, timeout=300, interval=5, stop=stop)
        with self._lock:
            job.update(st="ok" if secs is not None else "late", end=time.monotonic())

    # ---- set-up ----

    def _computer_save(self, sess: AppSession, role: Role, args: Args) -> Reply:
        values: dict[str, Any] = {"name": str(args.get("name") or "").strip()[:40]}
        for key, check in _CHECKS.items():
            raw = str(args.get(key) or "").strip()
            try:
                values[key] = check(raw) if raw else ""
            except ValueError as exc:
                raise ApiError(400, "field", field=key) from exc
        port = args.get("ssh_port", 22)
        if type(port) is not int or not 0 < port < 65536:
            raise ApiError(400, "field", field="ssh_port")
        if not values["mac"]:
            raise ApiError(400, "field", field="mac")
        values["ssh_port"] = port
        r, idx = self._r, args.get("i")
        try:
            if idx is None:
                pcs = r._pc_list()
                if pcs and not pcs[0].configured():
                    idx = 0
                    r._save_computer(0, **values)
                elif len(pcs) > MAX_EXTRA_PCS:
                    raise ApiError(409, "pc_limit")
                else:
                    r._settings.save({("computers", "extra"): [*(dict(m.cfg) for m in pcs[1:]), {**values, "broadcast": ""}]})
                    idx = len(pcs)
            else:
                idx, _pc = self._get_pc(args)
                r._save_computer(idx, **values)
        except ConfigError as exc:
            raise ApiError(500, "save_failed") from exc
        self._audit(sess, "pc-save", detail=r._pc_name(idx))
        return {"i": idx}

    def _computer_remove(self, sess: AppSession, role: Role, args: Args) -> Reply:
        idx, _pc = self._get_pc(args)
        if idx == 0:
            raise ApiError(400, "pc_first")
        self._need_pin(sess)
        self._r._remove_computer(idx, sess.uid)
        with self._lock:
            self._pc_jobs.clear()   # the later computers have new numbers
        return {"ok": True}

    def _computer_find(self, sess: AppSession, role: Role, args: Args) -> Reply:
        known = {pc.cfg["mac"]: self._r._pc_name(i) for i, pc in enumerate(self._r._pc_list()) if pc.cfg["mac"]}
        return {"list": [{"ip": d["ip"], "mac": d["mac"], "n": known.get(d["mac"], "")} for d in read_arp_table()[:40]]}

    def _computer_key(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """The one-time Windows set-up: a command to paste, backed by a short-lived link to the script.
        The script holds only the public key, so the link gives nobody access to anything."""
        _idx, pc = self._get_pc(args)
        fresh = args.get("new") is True
        if fresh:
            self._need_pin(sess)
        if not pc.ssh.backend():
            raise ApiError(409, "no_client")
        try:
            pub = pc.ssh.generate_key() if fresh or not pc.ssh.has_key() else pc.ssh.public_key()
        except (RuntimeError, OSError) as exc:
            raise ApiError(409, "failed", msg=str(exc)[:160]) from exc
        self._audit(sess, "pc-key", detail="new" if fresh else "")
        script = windows_setup_script(pub, local_ip_towards(str(pc.cfg.get("ip") or "")))
        return {"pub": pub, "url": self._share(script, "qbot_windows_setup.ps1"), "script": script, "minutes": SHARE_TTL_SEC // 60}

    def _computer_test(self, sess: AppSession, role: Role, args: Args) -> Reply:
        _idx, pc = self._get_pc(args)
        try:
            ok, out = pc.power("test")
        except (RuntimeError, ValueError, OSError) as exc:
            ok, out = False, str(exc)
        return {"ok": ok, "out": out[:200]}

    def _computer_notify(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if self._r._state is not None:
            self._r._state.set("pc_notify", args.get("on") is True, durable=True)
        return {"notify": self._r._pc_notify_on()}

    # ---- schedules ----

    def _computer_schedule(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r, op = self._r, str(args.get("op") or "")
        scheds, pos = r._pc_schedules(), -1
        if op in ("edit", "toggle", "delete"):
            pos = next((i for i, sc in enumerate(scheds) if _sched_id(sc) == args.get("id")), -1)
            if pos < 0:
                raise ApiError(409, "changed")
        if op in ("add", "edit"):
            sc = self._new_schedule(args)
            if op == "add" and len(scheds) >= MAX_SCHEDULES:
                raise ApiError(409, "sched_limit")
            if op == "edit" or sc["action"] != "wake":   # as in the chat: planning to switch off needs the PIN
                self._need_pin(sess)
            if op == "add":
                scheds.append(sc)
            else:
                scheds[pos] = sc
        elif op in ("toggle", "delete"):
            self._need_pin(sess)
            if op == "delete":
                scheds.pop(pos)
            else:
                on = not scheds[pos]["enabled"]
                if on and scheds[pos]["recur"] == "once":
                    self._check_future(scheds[pos])
                scheds[pos]["enabled"] = on
        else:
            raise ApiError(400, "bad_request")
        try:
            r._save_schedules(scheds)
        except ConfigError as exc:
            raise ApiError(500, "save_failed") from exc
        self._audit(sess, f"pc-schedule-{op}")
        return {"ok": True}

    def _new_schedule(self, args: Args) -> dict[str, Any]:
        raw = args.get("sc")
        if not isinstance(raw, dict) or type(raw.get("repeat", 0)) is not int or not 0 <= raw.get("repeat", 0) <= 999:
            raise ApiError(400, "bad_sched")
        found = clean_schedules([{**raw, "enabled": True}], len(self._r._pc_list()))
        if not found:
            raise ApiError(400, "bad_sched")
        if found[0]["recur"] == "once":
            self._check_future(found[0])
        return found[0]

    @staticmethod
    def _check_future(sc: dict[str, Any]) -> None:
        if datetime.strptime(f"{sc['date']} {sc['time']}", "%Y-%m-%d %H:%M") <= datetime.now():
            raise ApiError(400, "past")
