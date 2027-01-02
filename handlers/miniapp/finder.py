"""Mini App: searching torrents on the web, the engines used for it and Prowlarr / Jackett."""

from __future__ import annotations

import secrets
import threading
from typing import TYPE_CHECKING, Any

from core import indexers
from core.auth import Role
from core.miniapp_auth import AppSession
from core.search_engines import search_torrents
from handlers.miniapp.adding import AddSection
from handlers.miniapp.base import ApiError, Args, Reply, Routes, one_of

if TYPE_CHECKING:
    from handlers.router import BotRouter


class FinderSection(AddSection):
    ROUTES: Routes = {
        ("POST", "search"): (Role.OPERATOR, "_search"),
        ("GET", "search"): (Role.OPERATOR, "_search_wait"),
        ("POST", "pick"): (Role.OPERATOR, "_pick"),
        ("GET", "engines"): (Role.ADMIN, "_engines"),
        ("POST", "engines"): (Role.ADMIN, "_engines_set"),
        ("POST", "indexer"): (Role.ADMIN, "_indexer_set"),
        ("POST", "indextest"): (Role.ADMIN, "_indexer_test"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._hunt: dict[str, Any] = {}   # the search under way or the last one
        self._found: dict[str, list[dict[str, Any]]] = {}

    def _search(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Start a search. It goes on by itself: a slow or broken connection costs nothing, the page asks again."""
        query = str(args.get("q") or "").strip()[:120]
        if len(query) < 2:
            raise ApiError(400, "bad_request")
        with self._lock:
            hunt = self._hunt
            going = bool(hunt) and not hunt["end"].is_set()
            if going and (hunt["q"] != query or hunt["uid"] != sess.uid):
                raise ApiError(409, "busy")
            if not going:
                hunt = self._hunt = {"id": secrets.token_hex(6), "uid": sess.uid, "sess": sess, "q": query, "done": 0, "of": 0, "end": threading.Event(), "out": None}
        if not going:
            self._thread(self._hunting, hunt)
        return self._hunt_state(hunt, 2.0)

    def _search_wait(self, sess: AppSession, role: Role, args: Args) -> Reply:
        with self._lock:
            hunt = self._hunt
        if not hunt or hunt["uid"] != sess.uid or hunt["id"] != args.get("id"):
            raise ApiError(404, "search_gone")
        return self._hunt_state(hunt, 1.0)

    @staticmethod
    def _hunt_state(hunt: dict[str, Any], wait: float) -> Reply:
        if not hunt["end"].wait(wait):
            return {"id": hunt["id"], "running": True, "done": hunt["done"], "of": hunt["of"]}
        if hunt["out"] is None:
            raise ApiError(502, "failed")
        return dict(hunt["out"])

    def _hunting(self, hunt: dict[str, Any]) -> None:
        def told(done: int, of: int) -> None:
            hunt.update(done=done, of=of)
        try:
            res = search_torrents(hunt["q"], engines=self._r._get_enabled_engines(), qbt=self._r._qbt, max_results=50,
                                  indexer=self._r._cfg_section("search"), on_done=told)
            found = [x for x in res["results"] if x.get("magnet") or x.get("link")]
            sid = secrets.token_hex(6)
            with self._lock:
                self._found = {**dict(list(self._found.items())[-7:]), sid: found}
            # An indexer's download address can carry its API key: the page only gets numbers, never the links.
            hunt["out"] = {"sid": sid, "secs": res.get("elapsed_sec") or 0,
                           "list": [{"n": x.get("title"), "z": x.get("size") or 0, "s": x.get("seeders") or 0, "q": x.get("leechers") or 0,
                                     "f": x.get("source") or ""} for x in found]}
        finally:
            hunt["end"].set()
            if hunt["out"] is not None:
                done: Any = self   # TodaySection of the same app
                done._tell(hunt["sess"], "job_search_done", "search", query=hunt["q"], count=len(hunt["out"]["list"]))

    def _pick(self, sess: AppSession, role: Role, args: Args) -> Reply:
        with self._lock:
            found = self._found.get(str(args.get("sid") or ""), [])
        i = args.get("i")
        if type(i) is not int or not 0 <= i < len(found):
            raise ApiError(404, "search_gone")
        self._gate(sess, role, 1)
        hit = found[i]
        return self._open(sess, [str(hit.get("magnet") or hit.get("link"))], str(hit.get("title") or ""))

    # ---- engines (settings of the whole bot: admins) ----

    def _engines(self, sess: AppSession, role: Role, args: Args) -> Reply:
        on, cfg = set(self._r._get_enabled_engines()), self._r._ix_cfg()
        t = self._r._tr.t
        return {"list": [{"c": code, "n": label, "on": code in on} for code, label in self._r._engine_choices()],
                "indexer": {"kind": cfg["indexer_kind"], "url": cfg["indexer_url"], "key": bool(cfg["indexer_key"]),
                            "ready": indexers.configured(cfg), "kinds": dict(indexers.LABELS),
                            "cats": indexers.normalize_categories(self._r._cfg_section("search").get("indexer_categories")),
                            "all": [[c, t(f"ix_cat_{c}")] for c in indexers.CATEGORIES]}}

    def _engines_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        want, usable = args.get("list"), [code for code, _label in self._r._engine_choices()]
        if not isinstance(want, list) or not want or not all(c in usable for c in want):
            raise ApiError(400, "bad_request")
        self._store({("search", "engines"): [c for c in usable if c in want]})
        self._audit(sess, "engines", detail=",".join(want))
        return self._engines(sess, role, args)

    def _indexer_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        engines = [str(e) for e in self._r._cfg_section("search").get("engines") or []]
        if args.get("clear") is True:
            self._store({("search", "indexer_url"): "", ("search", "indexer_key"): "",
                         ("search", "engines"): [e for e in engines if e != "indexer"]})
            self._audit(sess, "indexer-clear")
            return self._engines(sess, role, args)
        cats = args.get("cats")
        if not one_of(*indexers.KINDS)(args.get("kind")) or not isinstance(cats, list) or not all(c in indexers.CATEGORIES for c in cats):
            raise ApiError(400, "bad_request")
        try:
            url = indexers.validate_url(str(args.get("url") or ""))
        except ValueError as exc:
            raise ApiError(400, "field", field="url") from exc
        key = str(args.get("key") or "").strip()   # empty: the stored key stays
        if key and (len(key) < 16 or " " in key) or not key and not self._r._ix_cfg()["indexer_key"]:
            raise ApiError(400, "field", field="key")
        values: dict[tuple[str, str], Any] = {("search", "indexer_kind"): args["kind"], ("search", "indexer_url"): url,
                                              ("search", "indexer_categories"): sorted(set(cats))}
        if key:
            if key not in self._r._secrets:
                self._r._secrets.append(key)   # masked in logs from now on
            values["search", "indexer_key"] = key
        self._store(values)
        self._r._ix_enable_engine()
        self._audit(sess, "indexer-set")
        return self._engines(sess, role, args)

    def _indexer_test(self, sess: AppSession, role: Role, args: Args) -> Reply:
        try:
            return {"count": len(indexers.search(self._r._ix_cfg(), "ubuntu", limit=50))}
        except RuntimeError as exc:
            raise ApiError(502, "failed", msg=str(exc)[:160]) from exc
