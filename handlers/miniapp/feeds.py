"""Mini App: categories, RSS feeds and the rules that download from them."""

from __future__ import annotations

from collections import Counter
from typing import Any

from core.auth import Role
from core.miniapp_auth import AppSession
from core.rss_match import collect_article_titles, preview_rule
from handlers.miniapp.base import ApiError, Args, Reply, Routes, SectionBase


class FeedSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "categories"): (Role.ADMIN, "_categories"),
        ("POST", "categories"): (Role.ADMIN, "_category_action"),
        ("GET", "rss"): (Role.ADMIN, "_rss"),
        ("POST", "rss"): (Role.ADMIN, "_rss_action"),
        ("POST", "rsstest"): (Role.ADMIN, "_rss_test"),
    }

    @staticmethod
    def _name(args: Args, key: str, limit: int = 120, need: bool = True) -> str:
        val = args.get(key, "")
        if not isinstance(val, str) or len(val) > limit or any(ord(c) < 32 for c in val) or (need and not val.strip()):
            raise ApiError(400, "field", field=key)
        return val.strip()

    # ---- categories ----

    def _categories(self, sess: AppSession, role: Role, args: Args) -> Reply:
        used = Counter(str(t.get("category") or "") for t in self._r._qbt.get_torrents())
        return {"default": self._r._default_save_path or "",
                "list": [{"n": name, "p": str((info or {}).get("savePath") or ""), "c": used.get(name, 0)}
                         for name, info in sorted(self._r._qbt.get_categories().items(), key=lambda kv: kv[0].lower())]}

    def _category_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        act, qbt = args.get("a"), self._r._qbt
        name, have = self._name(args, "name"), qbt.get_categories()
        if act == "delete":
            qbt.remove_categories([name])
        elif act in ("add", "edit"):
            path = self._name(args, "path", 500, need=False)
            if path and not path.startswith("/"):
                raise ApiError(400, "field", field="path")
            if act == "add":
                if name in have or "\\" in name or name.startswith("/") or name.endswith("/") or "//" in name:
                    raise ApiError(400, "field", field="name")
                qbt.create_category(name, path)
            elif name not in have:
                raise ApiError(404, "bad_category")
            else:
                qbt.edit_category(name, path)
        else:
            raise ApiError(400, "bad_request")
        self._audit(sess, f"category-{act}", detail=name)
        return {"ok": True}

    # ---- RSS ----

    def _feeds(self, items: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []

        def walk(node: Any, path: str) -> None:
            if not isinstance(node, dict):
                return
            for name, value in node.items():
                full = f"{path}\\{name}" if path else str(name)   # qBittorrent's own separator
                if isinstance(value, dict) and isinstance(value.get("url"), str):
                    out.append({"path": full, "n": str(name), "url": value["url"], "c": len(value.get("articles") or []),
                                "bad": bool(value.get("hasError")),
                                "last": [str(a.get("title") or "") for a in (value.get("articles") or [])[:15] if isinstance(a, dict)]})
                else:
                    walk(value, full)
        walk(items, "")
        return out

    def _rss(self, sess: AppSession, role: Role, args: Args) -> Reply:
        rules = self._r._qbt.get_rss_rules()
        prefs = self._r._qbt.get_preferences()
        return {"feeds": self._feeds(self._r._qbt.get_rss_items(with_data=True)),
                "rules": [{"n": name, "on": bool(r.get("enabled", True)), "must": str(r.get("mustContain") or ""),
                           "mnot": str(r.get("mustNotContain") or ""), "cat": str(r.get("assignedCategory") or ""),
                           "feeds": [str(u) for u in r.get("affectedFeeds") or []], "regex": bool(r.get("useRegex"))}
                          for name, r in sorted(rules.items()) if isinstance(r, dict)],
                "cats": sorted(self._r._qbt.get_categories()),
                "fetch": prefs.get("rss_processing_enabled"), "auto": prefs.get("rss_auto_downloading_enabled")}

    def _rss_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        act, qbt = args.get("a"), self._r._qbt
        if act == "feedadd":
            url = self._name(args, "url", 1000)
            if not url.lower().startswith(("http://", "https://")) or " " in url:
                raise ApiError(400, "field", field="url")
            qbt.add_rss_feed(url=url, path=self._name(args, "name", need=False).replace("\\", " "))
        elif act == "feeddel":
            path = self._name(args, "path", 500)
            if path not in {f["path"] for f in self._feeds(qbt.get_rss_items(with_data=False))}:
                raise ApiError(404, "no_record")
            qbt.remove_rss_item(path)
        elif act == "ruledel":
            qbt.remove_rss_rule(self._name(args, "name"))
        elif act == "rule":
            name, old = self._name(args, "name"), self._name(args, "old", need=False)
            rules = qbt.get_rss_rules()
            if name != old and name in rules:
                raise ApiError(400, "field", field="name")
            if old and old not in rules:
                raise ApiError(404, "no_record")
            qbt.set_rss_rule(name, {**(rules.get(old) or {"useRegex": False, "savePath": "", "smartFilter": False}), **self._rule(args),
                                    "enabled": args.get("on") is not False})
            if old and old != name:
                qbt.remove_rss_rule(old)
        elif act == "ruleon":
            name = self._name(args, "name")
            rule = qbt.get_rss_rules().get(name)
            if not isinstance(rule, dict):
                raise ApiError(404, "no_record")
            qbt.set_rss_rule(name, {**rule, "enabled": args.get("on") is True})
        elif act == "engine":   # qBittorrent itself must read feeds and act on the rules
            qbt.set_preferences({"rss_processing_enabled": True, "rss_auto_downloading_enabled": args.get("on") is True})
        else:
            raise ApiError(400, "bad_request")
        self._audit(sess, f"rss-{act}", detail=str(args.get("name") or args.get("path") or args.get("url") or ""))
        return {"ok": True}

    def _rule(self, args: Args) -> dict[str, Any]:
        cat = self._name(args, "cat", need=False)
        if cat and cat not in self._r._qbt.get_categories():
            raise ApiError(400, "bad_category")
        known = [f["url"] for f in self._feeds(self._r._qbt.get_rss_items(with_data=False))]
        feeds = args.get("feeds")
        if not isinstance(feeds, list) or not feeds:
            raise ApiError(400, "field", field="feeds")
        return {"mustContain": self._name(args, "must", 500), "mustNotContain": self._name(args, "mnot", 500, need=False),
                "assignedCategory": cat, "affectedFeeds": [u for u in known if u in feeds]}

    def _rss_test(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """Which of the latest titles would this rule take?"""
        titles = collect_article_titles(self._r._qbt.get_rss_items(with_data=True), limit=300)
        hits, total = preview_rule(titles, {"mustContain": self._name(args, "must", 500), "useRegex": args.get("regex") is True,
                                            "mustNotContain": self._name(args, "mnot", 500, need=False)})
        return {"hits": hits[:30], "count": len(hits), "total": total}
