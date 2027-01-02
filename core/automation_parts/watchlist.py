"""Watchlist: search for saved terms now and then and tell the admins about new results.

The first check of a term only notes what already exists; later checks report what is new (up to five
results per message, each with an "Add" button that opens the normal add dialog). What has been seen
is kept in state.json ("watchlist_seen"), at most MAX_SEEN keys per term.
"""

from __future__ import annotations

import itertools
import re
import time
from typing import Any

from core import notify_buttons as nb
from core.automation_parts.context import AutomationContext
from core.formatters import format_size, truncate
from core.localize import per_recipient_language
from core.search_engines import search_torrents
from telegram.client import escape_html

WATCH_INTERVALS = (1, 3, 6, 12, 24)
MAX_WATCH_ITEMS = 10
MAX_SEEN = 300
MAX_HITS_KEPT = 100


def clean_watch_items(items: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        q = re.sub(r"\s+", " ", str(item.get("q") or "")).strip()[:80]
        if len(q) < 2 or q.lower() in seen:
            continue
        seen.add(q.lower())
        try:
            min_seeders = max(0, min(10_000, int(item.get("min_seeders") or 0)))
        except (TypeError, ValueError):
            min_seeders = 0
        out.append({"q": q, "min_seeders": min_seeders})
        if len(out) >= MAX_WATCH_ITEMS:
            break
    return out


def result_key(result: dict[str, Any]) -> str:
    h = str(result.get("info_hash") or "").lower()
    return h or re.sub(r"\W+", "", str(result.get("title") or "").lower())[:120]


class WatchlistMixin(AutomationContext):
    """Saved searches checked every few hours."""

    _watch_counter = itertools.count(1)

    def _init_watchlist(self, cfg: dict[str, Any] | None, search_cfg: dict[str, Any] | None) -> None:
        c = cfg or {}
        interval = int(c.get("interval_h") or 6)
        self._watchlist: dict[str, Any] = {
            "enabled": bool(c.get("enabled", False)),
            "interval_h": interval if interval in WATCH_INTERVALS else 6,
            "items": clean_watch_items(c.get("items")),
        }
        self._search_cfg = dict(search_cfg or {})
        self._watch_hits: dict[str, dict[str, Any]] = {}

    def get_watchlist_config(self) -> dict[str, Any]:
        with self._lock:
            return {**self._watchlist, "items": [dict(i) for i in self._watchlist["items"]]}

    def update_watchlist_config(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if "enabled" in kwargs:
                self._watchlist["enabled"] = bool(kwargs["enabled"])
            if "interval_h" in kwargs:
                iv = int(kwargs["interval_h"] or 6)
                self._watchlist["interval_h"] = iv if iv in WATCH_INTERVALS else 6
            if "items" in kwargs:
                self._watchlist["items"] = clean_watch_items(kwargs["items"])
        return self.get_watchlist_config()

    def set_search_engines(self, engines: list[str]) -> None:
        with self._lock:
            self._search_cfg["engines"] = list(engines)

    def update_search_config(self, **changes: Any) -> None:
        """Live settings: engines and the Prowlarr / Jackett address and key."""
        with self._lock:
            self._search_cfg.update(changes)

    def watch_hit(self, hit_id: str) -> dict[str, Any] | None:
        with self._lock:
            hit = self._watch_hits.get(hit_id)
            return dict(hit) if hit else None

    def recent_watch_hits(self) -> list[tuple[str, dict[str, Any]]]:
        """(id, hit) of the new results found lately, newest first (for the Mini App)."""
        with self._lock:
            return [(k, dict(v)) for k, v in reversed(self._watch_hits.items())]

    def _check_watchlist_once(self, now: float | None = None) -> None:
        cfg = self.get_watchlist_config()
        if not cfg["enabled"] or not cfg["items"] or self._state is None:
            return
        now = time.time() if now is None else now
        last = float(self._state.get("watchlist_last_run") or 0)
        if now - last < cfg["interval_h"] * 3600:
            return
        self._state.set("watchlist_last_run", now)
        self.check_watchlist_now(notify=True)

    def check_watchlist_now(self, notify: bool = True) -> dict[str, int]:
        """Search every term; returns {term: number of new results} (0 on the first check of a term)."""
        found: dict[str, int] = {}
        items = self.get_watchlist_config()["items"]
        for item in items:
            found[item["q"]] = len(self._check_watch_item(item, notify))
        self._forget_removed_terms({item["q"].lower() for item in items})
        return found

    def _forget_removed_terms(self, keep: set[str]) -> None:
        """Drop what was seen for searches that are no longer on the list (state.json stays small)."""
        seen_all = self._state.get("watchlist_seen") if self._state is not None else None
        if isinstance(seen_all, dict) and any(k not in keep for k in seen_all):
            self._state.set("watchlist_seen", {k: v for k, v in seen_all.items() if k in keep})

    def find_torrents(self, query: str) -> list[dict[str, Any]]:
        """One search with the person's engines, for the watch list and the automation engine."""
        with self._lock:
            engines = list(self._search_cfg.get("engines") or [])
            search_cfg = dict(self._search_cfg)
        return list(search_torrents(query, engines=engines or None, qbt=self._qbt, max_results=30, indexer=search_cfg).get("results") or [])

    def _check_watch_item(self, item: dict[str, Any], notify: bool) -> list[dict[str, Any]]:
        results = [r for r in self.find_torrents(item["q"]) if int(r.get("seeders") or 0) >= item["min_seeders"]]
        seen_all = self._state.get("watchlist_seen") if self._state is not None else None
        seen_all = seen_all if isinstance(seen_all, dict) else {}
        key = item["q"].lower()
        first = key not in seen_all
        seen = list(seen_all.get(key) or [])
        new = [r for r in results if result_key(r) and result_key(r) not in seen]
        seen = (seen + [result_key(r) for r in new])[-MAX_SEEN:]
        seen_all[key] = seen
        if self._state is not None:
            self._state.set("watchlist_seen", seen_all)
        if first or not new:
            return []
        if notify:
            self._send_watch_alert(item["q"], new[:5], len(new))
        else:   # looked up from the Mini App, which lists them itself
            self._remember_hits(new[:20])
        return new

    def _remember_hits(self, results: list[dict[str, Any]]) -> list[str]:
        ids = []
        with self._lock:
            for r in results:
                hit_id = str(next(self._watch_counter))
                self._watch_hits[hit_id] = {"title": str(r.get("title") or ""),
                                            "magnet": str(r.get("magnet") or r.get("link") or ""),
                                            "size": int(r.get("size") or 0), "seeders": int(r.get("seeders") or 0)}
                ids.append(hit_id)
            for old in list(self._watch_hits)[: max(0, len(self._watch_hits) - MAX_HITS_KEPT)]:
                del self._watch_hits[old]
        return ids

    @per_recipient_language
    def _send_watch_alert(self, query: str, results: list[dict[str, Any]], total: int) -> None:
        t = self._tr.t
        ids = self._remember_hits(results)
        lines = [t("wl_alert", q=escape_html(query), count=total), ""]
        buttons = []
        for n, (r, hit_id) in enumerate(zip(results, ids, strict=True), start=1):
            lines.append(
                f"{n}. {escape_html(truncate(str(r.get('title') or ''), 70))}\n"
                f"   {format_size(int(r.get('size') or 0))} · 🌱 {int(r.get('seeders') or 0)} · "
                f"<i>{escape_html(str(r.get('source') or ''))}</i>"
            )
            if r.get("magnet") or r.get("link"):
                buttons.append({"text": f"➕ {n}", "callback_data": f"wl:add:{hit_id}"})
        rows = [buttons[i:i + 5] for i in range(0, len(buttons), 5)]
        markup = nb.with_nav(self._tr, [("👁", "btn_watchlist", "wl:m")], {"inline_keyboard": rows})
        self._broadcast("\n".join(lines), reply_markup=markup, critical=False)
