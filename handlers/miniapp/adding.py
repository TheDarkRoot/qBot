"""Mini App: adding torrents (the chat's add dialog: file choice, category, options), requests of people who
may not add, and the admin's answers to them."""

from __future__ import annotations

import re
import time
from html import unescape
from pathlib import Path
from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core import add_requests
from core.auth import Role
from core.bencode import BencodeError, parse_torrent_bytes
from core.magnet import build_magnet
from core.miniapp_auth import AppSession
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase
from handlers.router_parts.preadd import _get_free_bytes, _is_junk_or_sample, _is_video_file
from telegram.client import TelegramError

if TYPE_CHECKING:
    from handlers.router import BotRouter

MAX_LINKS = 20
MAX_FILES = 3000
FETCH_SEC = 120.0   # how long the swarm is asked for the file list of a magnet
_MAGNET = re.compile(r"magnet:\?xt=urn:bt[^\s]+", re.IGNORECASE)
_TORRENT_URL = re.compile(r"https?://[^\s]+\.torrent(?:\?[^\s]*)?", re.IGNORECASE)


class AddSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "cats"): (Role.USER, "_cats"),
        ("POST", "prep"): (Role.USER, "_prepare_links"),
        ("POST", "addfile"): (Role.USER, "_prepare_file"),
        ("GET", "prep"): (Role.USER, "_prepared"),
        ("POST", "prepfiles"): (Role.USER, "_fetch_files"),
        ("POST", "prepadd"): (Role.USER, "_commit"),
        ("POST", "prepcancel"): (Role.USER, "_cancel"),
        ("GET", "asks"): (Role.USER, "_asks"),
        ("POST", "ask"): (Role.USER, "_ask"),
        ("POST", "askcancel"): (Role.USER, "_ask_cancel"),
        ("POST", "askanswer"): (Role.ADMIN, "_ask_answer"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._ended: dict[str, str] = {}   # dialog -> why looking for its file list ended it

    def _cats(self, sess: AppSession, role: Role, args: Args) -> Reply:
        return {"cats": sorted(self._r._qbt.get_categories())}

    # ---- the add dialog ----

    def _gate(self, sess: AppSession, role: Role, count: int) -> None:
        """Same gates as the chat: the right to add (or to ask for it) and the daily limits."""
        if not self._r._may_add(role):
            asks = role is Role.USER and bool(self._r._cfg_section("telegram").get("user_requests", True))
            raise ApiError(403, "ask" if asks else "no_add")
        problem = self._r._quota_problem(sess.uid, role, count)
        if problem:
            raise ApiError(403, "quota", msg=self._plain(problem))

    @staticmethod
    def _link_list(args: Args) -> list[str]:
        raw = str(args.get("links") or "")[:200_000]
        links = list(dict.fromkeys(m.group(0) for line in raw.split() if (m := _MAGNET.fullmatch(line) or _TORRENT_URL.fullmatch(line))))
        if not links or len(links) != len(set(raw.split())):
            raise ApiError(400, "bad_link")
        if len(links) > MAX_LINKS:
            raise ApiError(400, "many_links")
        return links

    def _prepare_links(self, sess: AppSession, role: Role, args: Args) -> Reply:
        links, label = self._link_list(args), ""
        self._gate(sess, role, len(links))
        return self._open(sess, links, label)

    def _open(self, sess: AppSession, links: list[str], label: str) -> Reply:
        """Open the dialog for links (also for a search result, whose link may be a private address)."""
        label = label or (self._r._extract_magnet_name(links[0]) if len(links) == 1 else f"{len(links)} torrent")
        return self._describe(self._r._create_pending(user_id=sess.uid, kind="links", label=label, links=links), sess)

    def _prepare_file(self, sess: AppSession, role: Role, args: Args) -> Reply:
        content = args["content"]
        try:
            meta = parse_torrent_bytes(content)
        except BencodeError as exc:
            raise ApiError(400, "bad_file") from exc
        try:
            self._gate(sess, role, 1)
        except ApiError as exc:
            if exc.body["error"] == "ask":   # the request keeps a link, not the file
                exc.body["link"] = build_magnet(str(meta["info_hash"]), str(meta.get("name") or ""), list(meta.get("trackers") or []))
            raise
        name = Path(str(args.get("name") or "")).name[:120] or "upload.torrent"
        return self._describe(self._r._create_pending(user_id=sess.uid, kind="file", label=name, filename=name, content=content), sess)

    def _item(self, args: Args, sess: AppSession) -> tuple[str, dict[str, Any]]:
        self._r._prune_pending()
        pid = str(args.get("id") or "")
        with self._r._lock:
            item = self._r._pending_adds.get(pid)
        if item is None or sess.uid not in (item["user_id"], item.get("app_admin")):
            raise ApiError(404, "add_gone")
        return pid, item

    def _describe(self, pid: str, sess: AppSession) -> Reply:
        item = self._r._pending_adds[pid]
        item["created_at"] = time.monotonic()   # the dialog is in use: its ten minutes start again
        locked = bool(item.get("category_locked")) and self._r._auth.get_role(sess.uid) is not Role.ADMIN
        target = self._r._preadd_target_dir(item)
        paths = {"": self._r._default_save_path, **{c: self._r._preadd_target_dir({**item, "category": c}) for c in item["cat_paths"]}}
        free: dict[str, int | None] = {}
        for path in set(paths.values()) | {target}:
            free[path] = _get_free_bytes(path)
        known = item["files"]
        return {"id": pid, "name": unescape(str(item["label"])), "links": len(item["links"]), "dup": bool(item["is_duplicate"]),
                "cat": item["category"], "locked": locked, "cats": sorted(self._r._qbt.get_categories()),
                "paths": paths, "free": free, "seq": item["sequential"], "paused": item["paused"], "fetching": bool(item["fetching"]),
                "fetched": bool(item["already_added_hash"]), "error": str(item.get("app_error") or ""),
                "secs": int(time.monotonic() - item["fetch_at"]) if item["fetching"] and item.get("fetch_at") else 0, "wait": int(FETCH_SEC),
                "more": bool(item["kind"] == "links" and len(item["links"]) == 1 and item["info_hash"] and not known and not item["is_duplicate"]),
                "count": len(known), "for": self._person_name(item["user_id"]) if item.get("request") else "",
                "files": [{"i": int(f["index"]), "n": f["name"], "d": f.get("folder") or "", "z": int(f["size"]),
                           "v": int(_is_video_file(f)), "j": int(_is_junk_or_sample(f))} for f in known[:MAX_FILES]]}

    def _person_name(self, uid: Any) -> str:
        return self._plain(self._r._person(int(uid or 0)))

    def _prepared(self, sess: AppSession, role: Role, args: Args) -> Reply:
        with self._lock:
            ended = self._ended.pop(str(args.get("id") or ""), "")
        if ended:
            raise ApiError(409, ended)
        pid, _item = self._item(args, sess)
        return self._describe(pid, sess)

    def _options(self, item: dict[str, Any], args: Args, sess: AppSession) -> None:
        """Take over category and switches as they are on the page."""
        cat = str(args.get("cat") or "")
        locked = item.get("category_locked") and self._r._auth.get_role(sess.uid) is not Role.ADMIN
        if locked:
            cat = item["category"]
        elif cat and cat not in self._r._qbt.get_categories():
            raise ApiError(400, "bad_category")
        if not item["already_added_hash"]:   # fixed once the torrent was added for its file list
            item["sequential"] = args.get("seq") is True
        item.update(category=cat, paused=args.get("paused") is True)

    def _fetch_files(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Ask the swarm for a magnet's file list. It takes a while; the page asks again until it is there."""
        pid, item = self._item(args, sess)
        if item["kind"] != "links" or len(item["links"]) != 1 or not item["info_hash"] or item["is_duplicate"]:
            raise ApiError(400, "bad_request")
        if item["files"] or item["fetching"]:
            return self._describe(pid, sess)
        self._options(item, args, sess)
        item.update(fetching=True, app_error="", fetch_at=time.monotonic())

        def run() -> None:
            outcome = "failed"
            try:
                outcome = self._r._fetch_metadata(pid, timeout_sec=FETCH_SEC, keep=False)
            except QBittorrentError:
                self._r._preadd_discard(pid, item)
            if outcome == "timeout":   # the dialog stays open: try again, or add without choosing
                item.update(app_error="meta_timeout", fetching=False)
            elif outcome == "failed":
                with self._lock:
                    self._ended = {**dict(list(self._ended.items())[-9:]), pid: "add_failed"}
        self._thread(run)
        return self._describe(pid, sess)

    def _commit(self, sess: AppSession, role: Role, args: Args) -> Reply:
        pid, item = self._item(args, sess)
        if item["fetching"]:
            raise ApiError(409, "busy")
        if item["files"]:
            known, chosen = {int(f["index"]) for f in item["files"]}, args.get("sel")
            if not isinstance(chosen, list) or not all(type(i) is int and i in known for i in chosen):
                raise ApiError(400, "bad_request")
            if not chosen:
                raise ApiError(400, "no_selection")
            item["selected"] = set(chosen)
        if not item.get("approved"):   # again: several dialogs may have been opened before one was finished
            self._gate(sess, role, max(1, len(item["links"])))
        self._options(item, args, sess)
        with self._r._lock:
            if self._r._pending_adds.pop(pid, None) is None:   # a second tap
                raise ApiError(404, "add_gone")
        try:
            ok, _text = self._r._preadd_commit(item)
        except QBittorrentError:   # nothing is lost while qBittorrent does not answer: the dialog stays for another try
            with self._r._lock:
                self._r._pending_adds[pid] = item
            raise
        self._audit(sess, "add", ok, str(item["label"]))
        self._stale("torrents")
        if not ok:
            raise ApiError(409, "add_failed")
        return {"ok": True}

    def _cancel(self, sess: AppSession, role: Role, args: Args) -> Reply:
        pid, item = self._item(args, sess)
        self._r._preadd_discard(pid, item)
        self._stale("torrents")
        return {"ok": True}

    # ---- requests ----

    def _asks(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Waiting requests: everyone's for an admin, one's own for the others."""
        admin = role is Role.ADMIN
        return {"list": [{"id": rid, "n": unescape(str(v.get("label") or "?")), "t": int(float(v.get("at") or 0)),
                          "who": self._person_name(v.get("uid")) if admin else ""}
                         for rid, v in add_requests.pending(self._r._state, None if admin else sess.uid)]}

    def _ask(self, sess: AppSession, role: Role, args: Args) -> Reply:
        links = self._link_list(args)
        if role is not Role.USER or self._r._may_add(role) or not self._r._cfg_section("telegram").get("user_requests", True):
            raise ApiError(403, "forbidden")
        label = self._r._extract_magnet_name(links[0]) if len(links) == 1 else f"{len(links)} torrent"
        if not self._r.submit_add_request(0, sess.uid, label, links=links):
            raise ApiError(409, "ask_many")
        self._audit(sess, "ask", detail=label)
        return {"ok": True}

    def _ask_cancel(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if not self._r.cancel_own_request(sess.uid, str(args.get("id") or "")):
            raise ApiError(404, "ask_gone")
        return {"ok": True}

    def _ask_answer(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Reject, or approve: the add dialog opens for the admin, and the person hears of it once it was added."""
        rid, yes = str(args.get("id") or ""), args.get("ok") is True
        entry = add_requests.get(self._r._state, rid)
        if entry is None:
            raise ApiError(404, "ask_gone")
        content = b""
        if yes and entry.get("kind") == "file":   # fetched first: a failure must not lose the request
            content = self._telegram_file(str(entry.get("file_id") or ""))
        req = add_requests.close(self._r._state, rid)
        if req is None:
            raise ApiError(404, "ask_gone")
        uid, label = int(req.get("uid") or 0), str(req.get("label") or "?")
        self._audit(sess, "ask-approved" if yes else "ask-rejected", detail=f"user={uid} {label[:60]}")
        self._r._rq_update_admins(req, "rq_approved_admin" if yes else "rq_rejected_admin", admin=self._r._person(sess.uid))
        if not yes:
            self._r._rq_tell_user(uid, "rq_rejected_user", label)
            return {"ok": True}
        if content:
            pid = self._r._create_pending(user_id=uid, kind="file", label=label, filename=str(req.get("filename") or "file.torrent"), content=content)
        else:
            pid = self._r._create_pending(user_id=uid, kind="links", label=label, links=[str(x) for x in req.get("links") or []])
        self._r._pending_adds[pid].update(approved=True, app_admin=sess.uid, request={"rid": rid, "uid": uid, "label": label})
        return self._describe(pid, sess)

    def _telegram_file(self, file_id: str) -> bytes:
        try:
            path = str(self._r._tg.get_file(file_id).get("file_path") or "")
            content = bytes(self._r._tg.download_file(path, max_size_bytes=2_097_152)) if path else b""
            parse_torrent_bytes(content)
        except (TelegramError, BencodeError) as exc:
            raise ApiError(502, "ask_file") from exc
        return content
