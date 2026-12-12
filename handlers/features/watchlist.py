"""Watchlist panel: saved searches checked every few hours (core/automation_parts/watchlist.py)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.automation_parts.watchlist import MAX_WATCH_ITEMS, WATCH_INTERVALS
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class WatchlistMixin(FeatureBase):
    """Settings → Automations → Watchlist."""

    def _wl_cfg(self) -> dict[str, Any]:
        auto = self._automation
        if auto is not None:
            return auto.get_watchlist_config()
        sec = self._cfg_section("watchlist")
        return {"enabled": bool(sec.get("enabled")), "interval_h": int(sec.get("interval_h") or 6), "items": list(sec.get("items") or [])}

    def render_watchlist_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        cfg = self._wl_cfg()
        items = cfg["items"]
        listing = "\n".join(
            f"{n}. <b>{escape_html(i['q'])}</b>" + (f" · 🌱 ≥{i['min_seeders']}" if i["min_seeders"] else "")
            for n, i in enumerate(items, start=1)
        ) or t("wl_empty")
        text = t("wl_panel_msg", status=t("on_label" if cfg["enabled"] else "off_label"), hours=cfg["interval_h"],
                 items=listing, max=MAX_WATCH_ITEMS)
        if banner:
            text = f"{banner}\n\n{text}"
        on = bool(cfg["enabled"])
        rows: list[list[dict[str, str]]] = [
            [{"text": f"{'👁' if on else '🙈'} {t('btn_wl_toggle')}: {t('on_label' if on else 'off_label')}", "callback_data": "wl:tg"}],
            [
                {"text": f"➕ {t('btn_wl_add')}", "callback_data": "wl:new"},
                {"text": f"⏱ {t('btn_wl_interval', hours=cfg['interval_h'])}", "callback_data": "wl:iv"},
            ],
        ]
        for n, _item in enumerate(items):
            rows.append([{"text": f"🗑 {n + 1}. {items[n]['q'][:30]}", "callback_data": f"wl:rm:{n}"}])
        if items:
            rows.append([{"text": f"🔍 {t('btn_wl_now')}", "callback_data": "wl:now"}])
        rows.append([self._btn_back("cf:c:aut"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _wl_redraw(self, chat_id: int, msg_id: int, banner: str = "") -> None:
        text, markup = self.render_watchlist_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _cb_wl(self, ctx: CallbackCtx) -> None:
        t = self._tr.t
        parts = ctx.parts
        sub = parts[1]
        cfg = self._wl_cfg()
        if sub == "add" and len(parts) >= 3:
            hit = self._automation.watch_hit(parts[2]) if self._automation is not None else None
            if not hit or not hit.get("magnet"):
                self._ack(ctx.cb_id, t("wl_hit_gone"), alert=True)
                return
            self._ack(ctx.cb_id)
            self._open_preadd_for_links(ctx.chat_id, ctx.user_id, [str(hit["magnet"])], label=str(hit.get("title") or ""))
            return
        if sub == "tg":
            self._save_cfg({("watchlist", "enabled"): not cfg["enabled"]})
        elif sub == "iv":
            cur = cfg["interval_h"]
            nxt = WATCH_INTERVALS[(WATCH_INTERVALS.index(cur) + 1) % len(WATCH_INTERVALS)] if cur in WATCH_INTERVALS else 6
            self._save_cfg({("watchlist", "interval_h"): nxt})
        elif sub == "rm" and len(parts) >= 3 and parts[2].isdigit():
            items = cfg["items"]
            if int(parts[2]) < len(items):
                items.pop(int(parts[2]))
                self._save_cfg({("watchlist", "items"): items})
        elif sub == "new":
            if len(cfg["items"]) >= MAX_WATCH_ITEMS:
                self._ack(ctx.cb_id, t("wl_full", max=MAX_WATCH_ITEMS), alert=True)
                return
            self._set_pending(ctx.chat_id, ctx.user_id, "wl:q", ctx.msg_id)
            self._update_msg(ctx.chat_id, ctx.msg_id, t("wl_prompt"), reply_markup={"inline_keyboard": [[self._btn_cancel("wl:m")]]})
            self._ack(ctx.cb_id)
            return
        elif sub == "now":
            self._ack(ctx.cb_id, t("wl_checking"))
            self._run_bg(self._wl_check_now_bg, ctx.chat_id, ctx.msg_id)
            return
        self._wl_redraw(ctx.chat_id, ctx.msg_id)
        self._ack(ctx.cb_id)

    def _wl_check_now_bg(self, chat_id: int, msg_id: int) -> None:
        found = self._automation.check_watchlist_now(notify=True) if self._automation is not None else {}
        total = sum(found.values())
        self._wl_redraw(chat_id, msg_id, self._tr.t("wl_checked", count=total))

    def _input_wl(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        banner = ""
        if not cancelled:
            term, _sep, min_s = val.partition("|")
            term = term.strip()
            if len(term) < 2:
                raise ValueError(self._tr.t("wl_bad_term"))
            min_seeders = int(min_s.strip()) if min_s.strip().isdigit() else 0
            items = self._wl_cfg()["items"]
            items.append({"q": term, "min_seeders": min_seeders})
            self._save_cfg({("watchlist", "items"): items, ("watchlist", "enabled"): True})
            banner = self._tr.t("wl_added", q=escape_html(term))
        self._wl_redraw(chat_id, panel_msg_id, banner)
