"""What is happening now, the switch that holds every automation, the notifications, and word of finished jobs."""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from core import clock, notices
from core.agenda import upcoming
from core.auth import Role
from core.miniapp_auth import AppSession
from core.notify_buttons import with_app
from core.pausing import HOLD
from handlers.features.filemanager import _clean_storage_name
from handlers.miniapp.base import LOG, ApiError, Args, Reply, Routes, SectionBase
from telegram.client import TelegramError, escape_html

if TYPE_CHECKING:
    from handlers.router import BotRouter

HOLD_CHOICES = (0, 3600, 8 * 3600, 24 * 3600)
AWAY_SEC = 20.0   # an open page asks every few seconds: after this long nobody is looking


class TodaySection(SectionBase):
    ROUTES: Routes = {
        ("GET", "now"): (Role.USER, "_now"),
        ("POST", "hold"): (Role.ADMIN, "_hold_set"),
        ("GET", "notices"): (Role.USER, "_notices"),
        ("POST", "notices"): (Role.USER, "_notices_seen"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._here: dict[int, float] = {}   # who asked for something, and when

    def _sees(self, sess: AppSession, section: str) -> bool:
        """Whether this person looks after that part of the device; the WebUI decides by section."""
        return self._r._auth.get_role(sess.uid) is Role.ADMIN

    def _decides(self, sess: AppSession) -> bool:
        """Whether this person answers the automations' questions."""
        return self._r._auth.get_role(sess.uid) is Role.ADMIN

    # ---- word of a finished job ----

    def _seen_now(self, uid: int) -> None:
        self._here[uid] = time.monotonic()

    def _tell(self, sess: AppSession, key: str, page: str, **values: Any) -> None:
        """A long job ended. Whoever started it is told in the chat unless the page is still open."""
        if time.monotonic() - self._here.get(sess.uid, 0.0) < AWAY_SEC:
            return
        with self._r._tr.using(sess.lang):
            text = self._r._tr.t(key, **{k: escape_html(str(v)) for k, v in values.items()})
            self._pass_on(sess, text, page)

    def _pass_on(self, sess: AppSession, text: str, page: str) -> None:
        try:
            self._r._send_msg(sess.uid, text, reply_markup=with_app(self._r._tr, page))
        except TelegramError as exc:
            LOG.info("A finished job could not be reported: %s", exc)

    # ---- now and next ----

    def _now(self, sess: AppSession, role: Role, args: Args) -> Reply:
        mine: Any = self   # the other sections of the same app
        jobs: list[dict[str, Any]] = []

        def add(kind: str, page: str, name: str = "", part: float | None = None) -> None:
            jobs.append({"k": kind, "to": page, "n": name, **({} if part is None else {"p": round(max(0.0, min(1.0, part)), 3)})})
        with self._lock:
            job, usage, speed, opkg, backup, hunt = (dict(getattr(mine, n)) for n in ("_job", "_usage", "_speed", "_opkg", "_bk", "_hunt"))
            smart = {k: dict(v) for k, v in self._r._smart_live.items()}
        if hunt and not hunt["end"].is_set() and hunt["uid"] == sess.uid:
            add("search", "search", hunt["q"], hunt["done"] / hunt["of"] if hunt["of"] else None)
        if self._sees(sess, "files"):
            if job.get("running"):
                add(job["act"], "files", job["name"], job["done"] / job["total"] if job["total"] else None)
            if usage.get("running"):
                add("du", "du")
        if self._sees(sess, "sys"):
            if speed.get("running"):
                add("speed", "speed", str(speed.get("source") or ""))
            for device, live in smart.items():
                left = live.get("left")
                add("smart", "disk", device.rsplit("/", 1)[-1], 1 - left / 100 if isinstance(left, (int, float)) else None)
        if self._sees(sess, "set"):
            if opkg.get("running"):
                add("opkg", "opkg")
            if backup.get("running"):
                add("backup", "bak")
            auto = self._r._automation
            held = auto.disk_guard_paused_hashes() if auto is not None else []
            if isinstance(held, (list, set, tuple, dict)) and held:
                add("guard", "dguard", str(len(held)))
        out: Reply = {"jobs": jobs, "hold": HOLD.until(), "next": []}
        if self._decides(sess):
            out["asks"] = self._r._flows.open_asks()
        if self._sees(sess, "set") and clock.time_trusted():
            out["next"] = [r for r in self._coming() if self._sees(sess, "pc") or not r["k"].startswith("pc-")][:4]
        return out

    def _coming(self) -> list[dict[str, Any]]:
        from handlers.router_parts.computer import schedule_matches_day
        jobs = [(self._r._pc_name(int(s["pc"])), s) for s in self._r._pc_schedules()]
        return upcoming(self._r._cfg_section, datetime.now(), jobs, lambda s, day: schedule_matches_day(s["recur"], day.weekday(), s, day))

    def _hold_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        sec = args.get("sec", 0)
        if sec is not None and (type(sec) is not int or sec not in HOLD_CHOICES):
            raise ApiError(400, "bad_request")
        until = HOLD.set(sec)
        self._audit(sess, "hold", detail="off" if sec == 0 else "on" if sec is None else f"{sec // 3600} h")
        return {"hold": until}

    # ---- notifications ----

    def _notices(self, sess: AppSession, role: Role, args: Args) -> Reply:
        after = str(args.get("after") or "0")
        rows = [r for r in notices.LOG.rows(int(after) if after.isdigit() else 0) if r["p"] != "app" or self._app_old(sess.uid)]
        if not any(self._sees(sess, s) for s in ("files", "sys", "pc", "set")):   # alerts about the device are for those who look after it
            rows = [r for r in rows if str(r["p"]).startswith("tor-") or r["p"] == "app"]
        gone = notices.LOG.gone(sess.uid)
        places = self._cached("disk-names", 10, self._disk_names) if any("/tmp/mnt/" in r["x"] for r in rows) else []
        for row in rows:   # a disk's mount folder is a long number to its owner: say its name instead
            for path, name in places:
                row["x"] = row["x"].replace(path, name)
        return {"list": [r for r in rows if r["id"] > gone["upto"] and r["id"] not in gone["ids"]], "seen": notices.LOG.seen(sess.uid), "gone": gone}

    def _app_old(self, uid: int) -> bool:
        """Whether a phone of this person has an old version of the Android app (handlers/webui/android.py)."""
        return False

    def _disk_names(self) -> list[tuple[str, str]]:
        """Mount folders and names of the disks. Every account may read these names, whatever it may open."""
        found = [(str(s.get("path") or "").rstrip("/"), _clean_storage_name(s)) for s in self._r._fm_storages()]
        return [(path, name) for path, name in found if len(path) > 12]

    def _notices_seen(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """What this account has read, or has cleared from its own list ("gone"; sending the earlier value undoes it)."""
        gone = args.get("gone")
        if isinstance(gone, dict):
            upto, ids = gone.get("upto"), gone.get("ids")
            if type(upto) is not int or not isinstance(ids, list) or len(ids) > notices.KEEP or any(type(i) is not int for i in ids):
                raise ApiError(400, "bad_request")
            notices.LOG.set_gone(sess.uid, upto, ids)
            return {"ok": True}
        if type(args.get("seen")) is not int:
            raise ApiError(400, "bad_request")
        notices.LOG.mark_seen(sess.uid, args["seen"])
        return {"ok": True}
