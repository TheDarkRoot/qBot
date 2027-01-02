"""Mini App: the torrent list, one torrent with everything the chat can do to it, and batch actions."""

from __future__ import annotations

import re
import shutil
from html import unescape
from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core import add_requests, adders
from core.auth import Role
from core.automation import fetch_public_trackers
from core.filemanager import FileManagerError
from core.formatters import is_paused_state, safe_tracker_host
from core.magnet import build_magnet
from core.miniapp_auth import AppSession
from core.torrent_sync import TorrentSync
from handlers.features.send_files import resolve_file
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase

if TYPE_CHECKING:
    from handlers.router import BotRouter

CACHE_SEC = 1.5
MAX_FILES = 2000
_ERR = {"error", "missingFiles"}
_UP = {"uploading", "forcedUP", "stalledUP", "queuedUP", "checkingUP"}


def group_of(state: str) -> str:
    if state in _ERR:
        return "err"
    if is_paused_state(state):
        return "pause"
    return "seed" if state in _UP else "down"


class TorrentSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "status"): (Role.USER, "_status"),
        ("GET", "day"): (Role.USER, "_day"),
        ("GET", "torrent"): (Role.USER, "_detail"),
        ("GET", "tags"): (Role.OPERATOR, "_tags"),
        ("GET", "tfiles"): (Role.USER, "_torrent_files"),
        ("GET", "trackers"): (Role.USER, "_trackers"),
        ("GET", "peers"): (Role.OPERATOR, "_peers"),
        ("POST", "export"): (Role.USER, "_export"),
        ("POST", "tdl"): (Role.OPERATOR, "_file_download"),
        ("POST", "torrent"): (Role.OPERATOR, "_torrent_action"),
        ("POST", "batch"): (Role.OPERATOR, "_batch"),
        ("POST", "alt"): (Role.OPERATOR, "_alt"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._sync = TorrentSync(router._qbt)

    def _torrents(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = self._cached("torrents", CACHE_SEC, self._sync.torrents)
        return out

    def _disk(self) -> dict[str, Any] | None:
        def read() -> dict[str, Any] | None:
            path = str(self._r._default_save_path or "")
            if not path:
                path = str(self._r._qbt.get_preferences().get("save_path") or "/")
            try:
                du = shutil.disk_usage(path)
            except OSError:
                return None
            info: dict[str, Any] = {"total": du.total, "free": du.free, "hours": None, "guard": False}
            auto = self._r._automation
            if auto is not None:
                info["guard"] = bool(auto.get_disk_guard_config().get("enabled"))
                forecast = auto.disk_forecast()
                if forecast:
                    info["hours"] = forecast["hours"]
                    info["known"] = True
            return info
        found: dict[str, Any] | None = self._cached("disk", 30, read)
        return found

    def _status(self, sess: AppSession, role: Role, args: Args) -> Reply:
        def speeds() -> tuple[dict[str, Any], bool]:
            return self._r._qbt.get_transfer_info(), self._r._qbt.get_speed_limits_mode()
        info, alt = self._cached("speeds", CACHE_SEC, speeds)
        seen = self._r._visible(self._torrents())
        counts = {"down": 0, "seed": 0, "pause": 0, "err": 0}
        rows = []
        mine = adders.owned_by(self._r._state, sess.uid) if args.get("list") else set()
        for t in seen:
            state = str(t.get("state") or "")
            kind = group_of(state)
            counts[kind] += 1
            if args.get("list"):
                rows.append({"h": t["hash"], "n": t.get("name") or t["hash"], "k": kind, "x": state,
                             "z": t.get("size") or t.get("total_size") or 0, "p": round(float(t.get("progress") or 0), 4),
                             "d": t.get("dlspeed") or 0, "u": t.get("upspeed") or 0, "e": t.get("eta") or 0,
                             "c": t.get("category") or "", "s": t.get("num_seeds") or 0, "q": t.get("num_leechs") or 0,
                             "a": t.get("added_on") or 0, "r": round(float(t.get("ratio") or 0), 2),
                             "o": t.get("seeding_time") or 0, "m": int(str(t["hash"]).lower() in mine)})
        out: dict[str, Any] = {"dl": info.get("dl_info_speed") or 0, "ul": info.get("up_info_speed") or 0,
                               "alt": bool(alt), "counts": counts, "disk": self._disk()}
        busy = sorted((t for t in seen if group_of(str(t.get("state") or "")) == "down"), key=lambda t: -(t.get("dlspeed") or 0))[:3]
        out["top"] = [{"h": t["hash"], "n": t.get("name") or t["hash"], "p": round(float(t.get("progress") or 0), 4), "d": t.get("dlspeed") or 0,
                       "e": t.get("eta") or 0} for t in busy]
        if args.get("list"):
            rows.sort(key=lambda r: (("down", "err", "seed", "pause").index(r["k"]), -r["a"]))
            out["list"] = rows
        if role is Role.ADMIN:
            out["asks"] = add_requests.pending_count(self._r._state)
        return out

    def _day(self, sess: AppSession, role: Role, args: Args) -> Reply:
        auto = self._r._automation
        if auto is None:
            return {"dl": [], "ul": []}
        if args.get("span") == "30":
            down, up = auto.speed_history.days()
            return {"dl": [round(v) for v in down], "ul": [round(v) for v in up]}
        dl, ul, _peak_dl, _peak_ul = auto.speed_history.series()
        return {"dl": [round(v or 0) for v in dl], "ul": [round(v or 0) for v in ul]}

    def _find(self, info_hash: str) -> dict[str, Any]:
        for t in self._r._visible(self._torrents()):
            if t["hash"] == info_hash:
                return t
        raise ApiError(404, "gone")

    # ---- one torrent ----

    def _detail(self, sess: AppSession, role: Role, args: Args) -> Reply:
        t = self._find(str(args.get("h") or ""))
        h, state, note = str(t["hash"]), str(t.get("state") or ""), self._r._notifier
        again = note.get_auto_reannounce(h) if note is not None else None
        try:
            # The full link can carry a private tracker's personal key, so read-only people get the plain one.
            magnet = (str(t.get("magnet_uri") or "") if role.can_control else "") or build_magnet(h, str(t.get("name") or ""))
        except ValueError:
            magnet = ""
        nums: tuple[str, ...] = ("completed", "uploaded", "added_on", "completion_on", "last_activity", "time_active", "seeding_time", "dl_limit", "up_limit",
                "num_seeds", "num_complete", "num_leechs", "num_incomplete", "priority")
        return {"h": h, "n": t.get("name") or h, "k": group_of(state), "x": state, "z": t.get("size") or t.get("total_size") or 0,
                "p": round(float(t.get("progress") or 0), 4), "d": t.get("dlspeed") or 0, "u": t.get("upspeed") or 0, "e": t.get("eta") or 0,
                "r": round(float(t.get("ratio") or 0), 2), "c": t.get("category") or "", "path": t.get("save_path") or "",
                "tags": [x.strip() for x in str(t.get("tags") or "").split(",") if x.strip()],
                "forced": bool(t.get("force_start")) or state.startswith("forced"), "magnet": magnet,
                **{k: int(t.get(k) or 0) for k in nums},
                "seq": bool(t.get("seq_dl")), "share": [float(t.get("ratio_limit", -2)), int(t.get("seeding_time_limit", -2))],
                "autopause": bool(note.is_auto_pause_enabled(h)) if note is not None else False, "target": self._r._seed_target_hours,
                "again": {"every": int(float(again["interval_sec"] or 0) // 60), "until": again["until_ts"]} if again else None}

    def _torrent_files(self, sess: AppSession, role: Role, args: Args) -> Reply:
        t = self._find(str(args.get("h") or ""))
        files = self._r._qbt.get_torrent_files(t["hash"])
        return {"count": len(files),
                "list": [{"i": int(f.get("index", pos)), "n": str(f.get("name") or ""), "z": f.get("size") or 0,
                          "p": round(float(f.get("progress") or 0), 3), "q": int(f.get("priority", 1))} for pos, f in enumerate(files[:MAX_FILES])]}

    def _tags(self, sess: AppSession, role: Role, args: Args) -> Reply:
        return {"tags": sorted(set(self._r._qbt.get_tags()))}

    def _trackers(self, sess: AppSession, role: Role, args: Args) -> Reply:
        t = self._find(str(args.get("h") or ""))
        rows = []
        for i, x in enumerate(self._r._qbt.get_torrent_trackers(t["hash"])[:80]):
            url = str(x.get("url") or "")   # a private tracker's address carries a personal key: only its host is shown
            rows.append({"n": url.strip("*[] ") if url.startswith("**") else unescape(safe_tracker_host(url)), "s": int(x.get("status") or 0), "seeds": int(x.get("num_seeds", -1)), "peers": int(x.get("num_peers", -1)),
                         "m": str(x.get("msg") or "").strip()[:160], "i": -1 if url.startswith("**") else i})
        return {"list": rows}

    def _peers(self, sess: AppSession, role: Role, args: Args) -> Reply:
        t = self._find(str(args.get("h") or ""))
        raw = self._r._qbt.get_torrent_peers(t["hash"]).get("peers")
        rows: list[dict[str, Any]] = []
        for addr, p in (raw if isinstance(raw, dict) else {}).items():
            if isinstance(p, dict):
                rows.append({"a": str(addr), "c": str(p.get("client") or ""), "f": str(p.get("country_code") or "").upper()[:2],
                             "p": round(float(p.get("progress") or 0), 3), "d": int(p.get("dl_speed") or 0), "u": int(p.get("up_speed") or 0)})
        rows.sort(key=lambda r: (r["d"] + r["u"], r["p"]), reverse=True)
        return {"list": rows[:200], "count": len(rows)}

    def _export(self, sess: AppSession, role: Role, args: Args) -> Reply:
        t = self._find(str(args.get("h") or ""))
        try:
            data = self._r._qbt.export_torrent(t["hash"])
        except QBittorrentError as exc:
            if "409" in str(exc):
                raise ApiError(409, "no_meta") from exc
            raise
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", str(t.get("name") or "")).strip(" ._")[:80] or str(t["hash"])[:12]
        return {"url": self._share(data, f"{name}.torrent")}

    def _file_download(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """A timed link to one finished file, streamed by the bot's own web server (no 50 MB limit here)."""
        t = self._find(str(args.get("h") or ""))
        files = self._r._qbt.get_torrent_files(t["hash"])
        f = next((f for pos, f in enumerate(files) if int(f.get("index", pos)) == args.get("i")), None)
        path = resolve_file(str(t.get("save_path") or ""), str(f.get("name") or "")) if f and float(f.get("progress") or 0) >= 1 else None
        if not path:
            raise ApiError(404, "no_file")
        return self._links(sess, self._r._filemanager.resolve(path))   # only folders the file manager may show

    def _torrent_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        act, t = str(args.get("a") or ""), self._find(str(args.get("h") or ""))
        func = self.ACTIONS.get(act)
        if func is None:
            raise ApiError(400, "bad_request")
        if act == "move" and role is not Role.ADMIN and not self._may_move(sess, str(args.get("path") or "").strip()):
            raise FileManagerError("not_allowed")
        out: Reply | None = getattr(self, func)(sess, t, args)
        if act not in ("reannounce", "recheck", "pause", "resume"):
            self._audit(sess, "delete-files" if act == "delete" and args.get("files") is True else act, detail=str(t.get("name") or ""))
        self._stale("torrents", "speeds")
        return out or {"ok": True}

    def _may_move(self, sess: AppSession, path: str) -> bool:
        return self._r._may_move_to(sess.uid, path)

    ACTIONS = {"pause": "_do_simple", "resume": "_do_simple", "recheck": "_do_simple", "reannounce": "_do_simple", "top": "_do_simple",
               "up": "_do_simple", "down": "_do_simple", "bottom": "_do_simple", "force": "_do_force", "delete": "_do_delete",
               "limit": "_do_limit", "category": "_do_category", "tag": "_do_tag", "rename": "_do_rename", "move": "_do_move",
               "autopause": "_do_autopause", "again": "_do_again", "trackers": "_do_trackers", "files": "_do_files", "ban": "_do_ban",
               "share": "_do_share", "seq": "_do_seq", "untracker": "_do_untracker", "frename": "_do_file_name"}
    SIMPLE = {"pause": "pause_torrents", "resume": "resume_torrents", "recheck": "recheck_torrents", "reannounce": "reannounce_torrents",
              "top": "top_priority", "up": "increase_priority", "down": "decrease_priority", "bottom": "bottom_priority"}

    @staticmethod
    def _text(args: Args, key: str, limit: int = 250) -> str:
        """A typed, non-empty single line."""
        val = args.get(key)
        if not isinstance(val, str) or not val.strip() or len(val) > limit or any(ord(c) < 32 for c in val):
            raise ApiError(400, "field", field=key)
        return val.strip()

    def _do_simple(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        getattr(self._r._qbt, self.SIMPLE[args["a"]])(t["hash"])

    def _do_force(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        self._r._qbt.force_start_torrents(t["hash"], value=args.get("on") is True)

    def _do_delete(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        files = args.get("files") is True
        if files:   # as in the chat: deleting the files too is a critical action
            self._need_pin(sess)
        self._r._qbt.delete_torrents(t["hash"], delete_files=files)

    def _do_limit(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        dl, ul = args.get("dl"), args.get("ul")   # KB/s, 0 = no limit
        if not all(type(v) is int and 0 <= v <= 10_000_000 for v in (dl, ul)):
            raise ApiError(400, "field", field="limit")
        self._r._qbt.set_torrent_download_limit(t["hash"], int(dl or 0) * 1024)
        self._r._qbt.set_torrent_upload_limit(t["hash"], int(ul or 0) * 1024)

    def _do_category(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        self._r._qbt.set_category(t["hash"], self._known_category(args.get("c")))

    def _known_category(self, name: Any) -> str:
        cat = str(name or "")
        if cat and cat not in self._r._qbt.get_categories():
            raise ApiError(400, "bad_category")
        return cat

    def _do_tag(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        tag = self._text(args, "t", 60)
        if "," in tag:
            raise ApiError(400, "field", field="t")
        (self._r._qbt.add_tags if args.get("on") is True else self._r._qbt.remove_tags)(t["hash"], [tag])

    def _do_rename(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        self._r._qbt.rename_torrent(t["hash"], self._text(args, "name"))

    def _do_move(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        path = self._text(args, "path", 500)
        if not path.startswith("/"):
            raise ApiError(400, "field", field="path")
        self._r._qbt.set_location(t["hash"], path)

    def _do_autopause(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        note = self._r._notifier
        if note is not None and bool(note.is_auto_pause_enabled(t["hash"])) != (args.get("on") is True):
            note.toggle_torrent_auto_pause(t["hash"])

    def _do_again(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        """Announce again and again: one of the chat's presets, or off (-1)."""
        i, note, presets = args.get("i"), self._r._notifier, self._r._REANNOUNCE_PRESETS
        if type(i) is not int or not -1 <= i < len(presets):
            raise ApiError(400, "bad_request")
        if note is not None:
            if i < 0:
                note.cancel_auto_reannounce(t["hash"])
            else:
                note.set_auto_reannounce(t["hash"], *presets[i])

    def _do_trackers(self, sess: AppSession, t: dict[str, Any], args: Args) -> Reply:
        qbt = self._r._qbt
        have = {str(x.get("url") or "").strip() for x in qbt.get_torrent_trackers(t["hash"])}
        found, _fallback = fetch_public_trackers(str(self._r._cfg_section("bot").get("tracker_list_url") or ""), max_count=25)
        new = [u for u in found if u not in have]
        if new:
            qbt.add_trackers(t["hash"], new)
            qbt.reannounce_torrents(t["hash"])
        return {"added": len(new)}

    def _do_untracker(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        """The page knows a tracker by its place and its host only: the address can carry a personal key."""
        rows, i = self._r._qbt.get_torrent_trackers(t["hash"]), args.get("i")
        url = str(rows[i].get("url") or "") if type(i) is int and 0 <= i < len(rows) else ""
        if not url or url.startswith("**") or unescape(safe_tracker_host(url)) != args.get("n"):
            raise ApiError(404, "no_record")
        self._r._qbt.remove_trackers(t["hash"], [url])

    def _do_share(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        """How long this torrent is shared: -2 the general setting, -1 without an end."""
        ratio, minutes = args.get("ratio"), args.get("min")
        if not isinstance(ratio, (int, float)) or type(minutes) is not int or not (ratio in (-2, -1) or 0 <= ratio <= 9999) or not -2 <= minutes <= 5_256_000:
            raise ApiError(400, "field", field="limit")
        self._r._qbt.set_share_limits(t["hash"], round(float(ratio), 2), minutes)

    def _do_seq(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        if bool(t.get("seq_dl")) != (args.get("on") is True):
            self._r._qbt.toggle_sequential(t["hash"])

    def _do_file_name(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        name, files = self._text(args, "name", 240), self._r._qbt.get_torrent_files(t["hash"])
        old = next((str(f.get("name") or "") for pos, f in enumerate(files) if int(f.get("index", pos)) == args.get("i")), "")
        if not old:
            raise ApiError(404, "no_file")
        new = "/".join([*old.split("/")[:-1], name])
        if "/" in name or "\\" in name or name in (".", "..") or any(str(f.get("name")) == new for f in files):
            raise ApiError(400, "field", field="name")
        self._r._qbt.rename_file(t["hash"], old, new)

    def _do_files(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        ids, prio = args.get("ids"), args.get("q")
        known = {int(f.get("index", pos)) for pos, f in enumerate(self._r._qbt.get_torrent_files(t["hash"]))}
        if ids == "all":
            ids = sorted(known)
        if not isinstance(ids, list) or not ids or not all(type(i) is int and i in known for i in ids) or prio not in (0, 1, 6, 7):
            raise ApiError(400, "bad_request")
        self._r._qbt.set_file_priority(t["hash"], ids, prio)

    def _do_ban(self, sess: AppSession, t: dict[str, Any], args: Args) -> None:
        peers = self._r._qbt.get_torrent_peers(t["hash"]).get("peers") or {}
        if args.get("peer") not in peers:
            raise ApiError(404, "no_record")
        self._r._qbt.ban_peers([str(args["peer"])])

    # ---- many at once ----

    def _batch(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """One action on: all, the finished ones, the broken ones, a category, or a list of torrents."""
        act, of, qbt = str(args.get("a") or ""), args.get("of"), self._r._qbt
        seen = self._r._visible(self._torrents())
        if of == "all":
            picked = seen
        elif of == "done":
            picked = [t for t in seen if float(t.get("progress") or 0) >= 1 and not is_paused_state(str(t.get("state") or ""))]
        elif of == "err":
            picked = [t for t in seen if t.get("state") in _ERR]
        elif of == "cat":
            picked = [t for t in seen if t.get("category") == args.get("c") and args.get("c")]
        elif isinstance(of, list):
            want = set(map(str, of))
            picked = [t for t in seen if t["hash"] in want]
        else:
            raise ApiError(400, "bad_request")
        hashes = [str(t["hash"]) for t in picked]
        target: Any = "all" if of == "all" and len(seen) == len(self._torrents()) else hashes
        if act == "delete":
            if not isinstance(of, list):   # only what was ticked one by one, never "everything"
                raise ApiError(400, "bad_request")
            files = args.get("files") is True
            if files:
                self._need_pin(sess)
            if hashes:
                qbt.delete_torrents(hashes, delete_files=files)
        elif act == "category":
            cat = self._known_category(args.get("to"))
            if hashes:
                qbt.set_category(hashes, cat)
        elif act in ("pause", "resume", "recheck", "reannounce"):
            if hashes:
                getattr(qbt, self.SIMPLE[act])(target)
        else:
            raise ApiError(400, "bad_request")
        self._audit(sess, f"batch-{act}" + ("-files" if act == "delete" and args.get("files") is True else ""), detail=f"{len(hashes)} torrents")
        self._stale("torrents", "speeds")
        return {"count": len(hashes)}

    def _alt(self, sess: AppSession, role: Role, args: Args) -> Reply:
        want = args.get("on") is True
        if self._r._qbt.get_speed_limits_mode() != want:
            self._r._qbt.toggle_speed_limits_mode()
        self._stale("speeds")
        return {"alt": want}
