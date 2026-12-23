"""Main menu shortcuts (pins)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from handlers.features._shared import _MAX_PINNED_SHORTCUTS, PINNABLE_MAP, PINNABLE_SHORTCUTS, FeatureBase

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class PinsMixin(FeatureBase):
    """Main menu shortcuts (pins)."""

    def get_pinned_shortcuts(self) -> list[str]:
        raw = self._cfg_section("menu").get("pinned")
        if not isinstance(raw, list):
            return []
        return [str(x) for x in raw if str(x) in PINNABLE_MAP][:_MAX_PINNED_SHORTCUTS]

    def render_menu_pins_panel(self) -> tuple[str, dict[str, Any]]:
        pinned = self.get_pinned_shortcuts()
        pset = set(pinned)
        text = self._tr.t("mp_panel_msg", count=len(pinned), max_count=_MAX_PINNED_SHORTCUTS)
        # bug J (v2.33): the list is built from the shortcut registry, sorted alphabetically by the
        # translated name, so a menu added to the registry shows up here on its own and the order does
        # not depend on the code. "Rescan" re-reads the registry and drops any pin no longer in it.
        items = sorted(PINNABLE_SHORTCUTS, key=lambda e: self._tr.t(e[2]).lower())
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for code, emoji, lkey, _cb in items:
            on = code in pset
            row.append({"text": f"{'✅' if on else '⬜'} {emoji} {self._tr.t(lkey)}", "callback_data": f"mp:tg:{code}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([
            {"text": f"🔄 {self._tr.t('btn_mp_rescan')}", "callback_data": "mp:rescan"},
            {"text": f"♻️ {self._tr.t('btn_mp_reset')}", "callback_data": "mp:rs"},
        ])
        rows.append(self._nav_row(back="cf:c:mnt"))
        return text, {"inline_keyboard": rows}

    def _cb_mp(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            t, mk = self.render_menu_pins_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "rs":
            self._save_cfg({("menu", "pinned"): []})
            t, mk = self.render_menu_pins_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("mp_updated"))
        elif sub == "rescan":
            # Re-read the registry: newly added shortcuts appear, and pins whose menu no longer exists
            # are pruned (get_pinned_shortcuts already drops codes missing from the registry).
            self._save_cfg({("menu", "pinned"): self.get_pinned_shortcuts()})
            t, mk = self.render_menu_pins_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("mp_rescanned"))
        elif sub == "tg" and len(parts) >= 3:
            code = parts[2]
            cur = list(self.get_pinned_shortcuts())
            if code in cur:
                cur.remove(code)
            elif code in PINNABLE_MAP:
                if len(cur) >= _MAX_PINNED_SHORTCUTS:
                    self._ack(cb_id, self._tr.t("mp_max_warn", max_count=_MAX_PINNED_SHORTCUTS), alert=True)
                    return
                cur.append(code)
            self._save_cfg({("menu", "pinned"): cur})
            t, mk = self.render_menu_pins_panel()
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id, self._tr.t("mp_updated"))
