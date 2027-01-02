"""qBittorrent category manager."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.formatters import truncate
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class CategoriesMixin(FeatureBase):
    """qBittorrent category manager."""

    def render_categories_panel(self, chat_id: int) -> tuple[str, dict[str, Any]]:
        cats = self._qbt.get_categories()
        names = sorted(cats.keys())[:16]
        with self._lock:
            self._cats_cache[chat_id] = names

        rows: list[list[dict[str, str]]] = [
            [{"text": f"➕ {self._tr.t('btn_ct_add')}", "callback_data": "ct:add"}]
        ]
        if not names:
            text = self._tr.t("ct_empty")
        else:
            lines = [self._tr.t("ct_panel_msg", count=len(cats)), ""]
            for idx, cname in enumerate(names):
                info = cats.get(cname) or {}
                sp = str(info.get("savePath") or "").strip() or self._tr.t("qbt_default_path")
                lines.append(f"• <b>{idx + 1}. {escape_html(cname)}</b>\n  📁 <code>{escape_html(truncate(sp, 44))}</code>")
                rows.append(
                    [
                        {"text": f"✏️ {idx + 1}. {truncate(cname, 18)}", "callback_data": f"ct:ed:{idx}"},
                        {"text": f"🗑 {self._tr.t('btn_delete')}", "callback_data": f"ct:dl:{idx}"},
                    ]
                )
            text = "\n".join(lines)
        rows.append(
            [
                self._btn_back("hb:tr"),
                self._btn_refresh("ct:m"),
                self._btn_home(),
            ]
        )
        return text, {"inline_keyboard": rows}

    def _cb_ct(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            t, mk = self.render_categories_panel(chat_id)
            self._update_msg(chat_id, msg_id, t, reply_markup=mk)
            self._ack(cb_id)
        elif sub == "add":
            self._set_pending(chat_id, user_id, "ct:add", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("ct:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("ct_prompt_add"), reply_markup=mk)
            self._ack(cb_id)
        elif sub in ("ed", "dl") and len(parts) >= 3 and parts[2].isdigit():
            idx = int(parts[2])
            with self._lock:
                names = list(self._cats_cache.get(chat_id, []))
            if not (0 <= idx < len(names)):
                self._ack(cb_id)
                return
            cname = names[idx]
            if sub == "dl":
                self._qbt.remove_categories([cname])
                t, mk = self.render_categories_panel(chat_id)
                self._update_msg(chat_id, msg_id, t, reply_markup=mk)
                self._ack(cb_id, self._tr.t("ct_deleted", name=cname))
            else:
                self._set_pending(chat_id, user_id, "ct:edit", msg_id, {"name": cname})
                mk = {"inline_keyboard": [[self._btn_cancel("ct:m")]]}
                self._update_msg(chat_id, msg_id, self._tr.t("ct_prompt_edit", name=escape_html(cname)), reply_markup=mk)
                self._ack(cb_id)

    def _input_ct(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "ct:add":
            banner = ""
            if not cancelled:
                pts = [p.strip() for p in val.split("|", 1)]
                cname = pts[0]
                spath = pts[1] if len(pts) > 1 else ""
                if not cname:
                    raise ValueError(self._tr.t("err_cat_name_required"))
                self._qbt.create_category(cname, spath)
                banner = self._tr.t("ct_added", name=escape_html(cname)) + "\n\n"
            t, mk = self.render_categories_panel(chat_id)
            self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
            return

        if field == "ct:edit":
            banner = ""
            if not cancelled:
                cname = str(meta.get("name") or "")
                spath = "" if val in ("-", "none", "default") else val
                self._qbt.edit_category(cname, spath)
                banner = self._tr.t("ct_edited", name=escape_html(cname)) + "\n\n"
            t, mk = self.render_categories_panel(chat_id)
            self._update_msg(chat_id, panel_msg_id, banner + t, reply_markup=mk)
            return
