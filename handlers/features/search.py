"""Multi-engine torrent search (/search)."""

from __future__ import annotations

import math
import time
import uuid
from typing import TYPE_CHECKING, Any

from core import indexers
from core.formatters import format_size, truncate
from core.search_engines import ENGINE_CATALOG, ENGINE_LABELS, search_torrents
from handlers.features._shared import _SEARCH_PER_PAGE, FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class SearchMixin(FeatureBase):
    """Multi-engine torrent search (/search)."""

    def _engine_choices(self) -> list[tuple[str, str]]:
        """The engines that can be used now (Prowlarr / Jackett only once it is set up)."""
        ready = indexers.configured(self._cfg_section("search"))
        return [(code, label) for code, label in ENGINE_CATALOG if code != "indexer" or ready]

    def _get_enabled_engines(self) -> list[str]:
        usable = {code for code, _ in self._engine_choices()}
        raw = self._cfg_section("search").get("engines")
        if isinstance(raw, list):
            valid = [str(e) for e in raw if str(e) in usable]
            if valid:
                return valid
        return [code for code, _ in self._engine_choices() if code != "indexer"]

    def render_search_home(self) -> tuple[str, dict[str, Any]]:
        enabled = self._get_enabled_engines()
        labels = ", ".join(ENGINE_LABELS.get(e, e) for e in enabled)
        text = self._tr.t("sr_panel_msg", engines=escape_html(labels), count=len(enabled))
        rows = [
            [{"text": f"🔎 {self._tr.t('btn_sr_new')}", "callback_data": "sr:go"}],
            [{"text": f"⚙️ {self._tr.t('btn_sr_engines')} ({len(enabled)}/{len(self._engine_choices())})", "callback_data": "sr:eg"}],
            [self._btn_back("hb:tr"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _render_search_engines(self, is_admin: bool = True) -> tuple[str, dict[str, Any]]:
        enabled = set(self._get_enabled_engines())
        usable = {code for code, _ in self._engine_choices()}
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for idx, (code, label) in enumerate(ENGINE_CATALOG):
            if code not in usable:
                continue
            on = code in enabled
            row.append({"text": f"{'✅' if on else '⬜'} {label}", "callback_data": f"sr:et:{idx}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        if is_admin:
            rows.append([{"text": f"🔌 {self._tr.t('btn_indexer')}", "callback_data": "ix:m"}])
        rows.append([self._btn_back("sr:m"), self._btn_home()])
        return self._tr.t("sr_engines_title"), {"inline_keyboard": rows}

    def run_search_bg(self, chat_id: int, msg_id: int | None, query: str) -> None:
        cleaned = query.strip()
        if not cleaned:
            return
        engines = self._get_enabled_engines()
        max_res = max(10, min(50, int(self._cfg_section("search").get("max_results", 25) or 25)))
        wait_txt = self._tr.t("sr_searching", query=escape_html(cleaned), count=len(engines))
        if msg_id is not None:
            msg_id = self._update_msg(chat_id, msg_id, wait_txt)
        else:
            msg_id = self._send_panel(chat_id, wait_txt)

        res = search_torrents(cleaned, engines=engines, qbt=self._qbt, max_results=max_res, indexer=self._cfg_section("search"))
        items = res["results"]
        if not items:
            mk = {
                "inline_keyboard": [
                    [{"text": f"🔎 {self._tr.t('btn_sr_new')}", "callback_data": "sr:go"}, {"text": f"⚙️ {self._tr.t('btn_sr_engines')}", "callback_data": "sr:eg"}],
                    [self._btn_home()],
                ]
            }
            self._update_msg(chat_id, msg_id, self._tr.t("sr_no_results", query=escape_html(cleaned)), reply_markup=mk)
            return

        sid = uuid.uuid4().hex[:6]
        with self._lock:
            if len(self._search_cache) >= 8:
                oldest = min(self._search_cache, key=lambda k: self._search_cache[k]["created_at"])
                del self._search_cache[oldest]
            self._search_cache[sid] = {
                "query": cleaned,
                "results": items,
                "elapsed": res["elapsed_sec"],
                "created_at": time.monotonic(),
            }
        text, mk = self._render_search_results(sid, 0)
        self._update_msg(chat_id, msg_id, text, reply_markup=mk)

    def _render_search_results(self, sid: str, page: int) -> tuple[str, dict[str, Any]]:
        with self._lock:
            entry = self._search_cache.get(sid)
        if not entry:
            return self._tr.t("sr_expired"), {"inline_keyboard": [[{"text": f"🔎 {self._tr.t('btn_sr_new')}", "callback_data": "sr:go"}]]}
        items = entry["results"]
        total = len(items)
        tp = max(1, math.ceil(total / _SEARCH_PER_PAGE))
        page = max(0, min(page, tp - 1))
        st = page * _SEARCH_PER_PAGE

        lines = [
            self._tr.t(
                "sr_results_header",
                query=escape_html(entry["query"]),
                total=total,
                elapsed=entry["elapsed"],
                page=page + 1,
                pages=tp,
            ),
            "",
        ]
        rows: list[list[dict[str, str]]] = []
        for idx, it in enumerate(items[st : st + _SEARCH_PER_PAGE], start=st):
            sz = format_size(it["size"]) if it["size"] > 0 else "—"
            src = escape_html(it["source"])
            lines.append(
                f"<b>{idx + 1}.</b> {escape_html(truncate(it['title'], 52))}\n"
                f"   📦 {sz} | 🌱 <b>{it['seeders']}</b> • 🔻 {it['leechers']} | <i>{src}</i>"
            )
            rows.append([{"text": f"➕ {idx + 1}. {truncate(it['title'], 24)} ({sz} • S:{it['seeders']})", "callback_data": f"sr:ad:{sid}:{idx}"}])

        nav: list[dict[str, str]] = []
        if page > 0:
            nav.append({"text": f"⬅️ {self._tr.t('btn_prev')}", "callback_data": f"sr:pg:{sid}:{page - 1}"})
        nav.append({"text": f"🔎 {self._tr.t('btn_sr_new')}", "callback_data": "sr:go"})
        if page + 1 < tp:
            nav.append({"text": f"{self._tr.t('btn_next')} ➡️", "callback_data": f"sr:pg:{sid}:{page + 1}"})
        rows.append(nav)
        rows.append([
            {"text": f"⚙️ {self._tr.t('btn_sr_engines')}", "callback_data": "sr:eg"},
            self._btn_back("hb:tr"),
            self._btn_home(),
        ])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _cb_sr(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            t, mk = self.render_search_home()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "go":
            self._set_pending(chat_id, user_id, "sr:query", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("sr:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("sr_prompt_query"), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "eg":
            t, mk = self._render_search_engines(ctx.is_admin)
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "et" and len(parts) >= 3 and parts[2].isdigit():
            if not ctx.is_admin:  # the engine list is a global setting; operators may only search
                self._deny(cb_id)
                return
            idx = int(parts[2])
            if 0 <= idx < len(ENGINE_CATALOG):
                code = ENGINE_CATALOG[idx][0]
                cur: Any = list(self._get_enabled_engines())
                if code in cur:
                    if len(cur) > 1:
                        cur.remove(code)
                else:
                    cur.append(code)
                self._save_cfg({("search", "engines"): cur})
            t, mk = self._render_search_engines(ctx.is_admin)
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "pg" and len(parts) >= 4:
            t, mk = self._render_search_results(parts[2], int(parts[3]) if parts[3].isdigit() else 0)
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "ad" and len(parts) >= 4 and parts[3].isdigit():
            sid, idx = parts[2], int(parts[3])
            with self._lock:
                entry = self._search_cache.get(sid)
            if not entry or not (0 <= idx < len(entry["results"])):
                self._ack(cb_id, self._tr.t("sr_expired"), alert=True)
                return
            chosen = entry["results"][idx]
            self._ack(cb_id)
            link = str(chosen.get("magnet") or chosen.get("link") or "")
            if link and self._gate_add(chat_id, user_id, ctx.role, str(chosen.get("title") or ""), links=[link]):
                self._open_preadd_for_links(chat_id, user_id, [link], label=str(chosen.get("title") or ""))

    def _input_sr(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "sr:query":
            if cancelled:
                t, mk = self.render_search_home()
                self._update_msg(chat_id, panel_msg_id, t, reply_markup=mk)
            else:
                self._run_bg(self.run_search_bg, chat_id, panel_msg_id, val)
            return
