"""Prowlarr / Jackett panel (Torrents → Search → Engines): address, API key and a test search."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core import indexers
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class IndexerMixin(FeatureBase):
    """Search through your own Prowlarr or Jackett (also private trackers)."""

    def _ix_cfg(self) -> dict[str, Any]:
        sec = self._cfg_section("search")
        kind = str(sec.get("indexer_kind") or "prowlarr")
        return {"indexer_kind": kind if kind in indexers.KINDS else "prowlarr",
                "indexer_url": str(sec.get("indexer_url") or ""), "indexer_key": str(sec.get("indexer_key") or "")}

    def render_indexer_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        cfg = self._ix_cfg()
        ready = indexers.configured(cfg)
        in_use = "indexer" in (self._cfg_section("search").get("engines") or [])
        text = t("ix_panel_msg", kind=indexers.LABELS[cfg["indexer_kind"]],
                 url=escape_html(cfg["indexer_url"]) if cfg["indexer_url"] else "—",
                 api_key=t("md_token_set") if cfg["indexer_key"] else "—",
                 status=t("on_label" if ready and in_use else "off_label"))
        cats = indexers.normalize_categories(self._cfg_section("search").get("indexer_categories"))
        text += "\n" + t("ix_cats_line", categories=", ".join(t(f"ix_cat_{c}") for c in cats) if cats else t("ix_cats_all"))
        if banner:
            text = f"{banner}\n\n{text}"
        rows: list[list[dict[str, str]]] = [
            [{"text": f"🔁 {indexers.LABELS[cfg['indexer_kind']]}", "callback_data": "ix:kd"},
             {"text": f"🔗 {t('btn_md_url')}", "callback_data": "ix:url"}],
            [{"text": f"🔑 {t('btn_ix_key')}", "callback_data": "ix:key"},
             {"text": f"🗂 {t('menu_btn_categories')}", "callback_data": "ix:cg"}],
        ]
        if ready:
            rows.append([{"text": f"🧪 {t('btn_ix_test')}", "callback_data": "ix:ts"},
                         {"text": f"🗑 {t('btn_hk_clear')}", "callback_data": "ix:cl"}])
        rows.append([self._btn_back("sr:eg"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def render_indexer_categories(self) -> tuple[str, dict[str, Any]]:
        """Which kinds of releases Prowlarr / Jackett search (none chosen = all)."""
        t = self._tr.t
        chosen = indexers.normalize_categories(self._cfg_section("search").get("indexer_categories"))
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for cat in indexers.CATEGORIES:
            row.append({"text": f"{'✅' if cat in chosen else '⬜'} {t(f'ix_cat_{cat}')}", "callback_data": f"ix:ct:{cat}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([{"text": f"{'✅' if not chosen else '⬜'} {t('ix_cats_all')}", "callback_data": "ix:ct:0"}])
        rows.append([self._btn_back("ix:m"), self._btn_home()])
        return t("ix_cats_msg"), {"inline_keyboard": rows}

    def _ix_redraw(self, chat_id: int, msg_id: int, banner: str = "") -> None:
        text, markup = self.render_indexer_panel(banner)
        self._update_msg(chat_id, msg_id, text, reply_markup=markup)

    def _ix_enable_engine(self) -> None:
        """Once the address and the key are there, the engine is switched on for searches."""
        engines = list(self._cfg_section("search").get("engines") or [])
        if indexers.configured(self._ix_cfg()) and "indexer" not in engines:
            self._save_cfg({("search", "engines"): [*engines, "indexer"]})

    def _cb_ix(self, ctx: CallbackCtx) -> None:
        t = self._tr.t
        sub = ctx.parts[1]
        cfg = self._ix_cfg()
        if sub == "kd":
            kinds = indexers.KINDS
            self._save_cfg({("search", "indexer_kind"): kinds[(kinds.index(cfg["indexer_kind"]) + 1) % len(kinds)]})
        elif sub in ("url", "key"):
            self._set_pending(ctx.chat_id, ctx.user_id, f"ix:{sub}", ctx.msg_id)
            prompt = t("ix_prompt_url") if sub == "url" else t("ix_prompt_key", kind=indexers.LABELS[cfg["indexer_kind"]])
            self._update_msg(ctx.chat_id, ctx.msg_id, prompt, reply_markup={"inline_keyboard": [[self._btn_cancel("ix:m")]]})
            self._ack(ctx.cb_id)
            return
        elif sub == "cl":
            engines = [e for e in self._cfg_section("search").get("engines") or [] if e != "indexer"]
            self._save_cfg({("search", "indexer_url"): "", ("search", "indexer_key"): "", ("search", "engines"): engines})
        elif sub in ("cg", "ct"):
            if sub == "ct" and len(ctx.parts) >= 3 and ctx.parts[2].isdigit():
                cat = int(ctx.parts[2])
                chosen = indexers.normalize_categories(self._cfg_section("search").get("indexer_categories"))
                if cat == 0:
                    chosen = []
                elif cat in chosen:
                    chosen.remove(cat)
                elif cat in indexers.CATEGORIES:
                    chosen.append(cat)
                self._save_cfg({("search", "indexer_categories"): sorted(chosen)})
            text, markup = self.render_indexer_categories()
            self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
            self._ack(ctx.cb_id, self._tr.t("settings_saved") if sub == "ct" else None)
            return
        elif sub == "ts":
            self._ack(ctx.cb_id, t("ix_testing"))
            self._run_bg(self._ix_test_bg, ctx.chat_id, ctx.msg_id)
            return
        self._ix_redraw(ctx.chat_id, ctx.msg_id)
        self._ack(ctx.cb_id)

    def _ix_test_bg(self, chat_id: int, msg_id: int) -> None:
        try:
            found = indexers.search(self._ix_cfg(), "ubuntu", limit=50)
            banner = self._tr.t("ix_test_ok", count=len(found))
        except RuntimeError as exc:
            banner = self._tr.t("ix_test_fail", detail=escape_html(str(exc)))
        self._ix_redraw(chat_id, msg_id, banner)

    def _input_ix(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        banner = ""
        if not cancelled:
            if field == "ix:url":
                try:
                    url = indexers.validate_url(val)
                except ValueError as exc:
                    raise ValueError(self._tr.t("md_bad_url")) from exc
                self._save_cfg({("search", "indexer_url"): url})
            else:
                key = val.strip()
                if len(key) < 16 or " " in key:
                    raise ValueError(self._tr.t("md_bad_token"))
                if key not in self._secrets:
                    self._secrets.append(key)   # masked in logs from now on
                self._save_cfg({("search", "indexer_key"): key})
            self._ix_enable_engine()
            banner = self._tr.t("settings_saved")
        self._ix_redraw(chat_id, panel_msg_id, banner)
