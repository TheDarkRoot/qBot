"""Read-only users (access list)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from handlers.features._shared import FeatureBase

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class UsersMixin(FeatureBase):
    """Read-only users (access list)."""

    def render_users_settings(self) -> tuple[str, dict[str, Any]]:
        admins = self._auth.list_admins()
        users = self._auth.list_users()
        text = self._tr.t(
            "us_panel_msg",
            admins=", ".join(f"<code>{a}</code>" for a in admins) or "—",
            users=", ".join(f"<code>{u}</code>" for u in users) if users else self._tr.t("us_none"),
        )
        rows: list[list[dict[str, str]]] = [
            [{"text": f"➕ {self._tr.t('btn_us_add')}", "callback_data": "us:add"}]
        ]
        row: list[dict[str, str]] = []
        for uid in users[:12]:
            row.append({"text": f"🗑 {uid}", "callback_data": f"us:rm:{uid}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([self._btn_back("cf:c:sec"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _cb_us(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub == "add":
            self._set_pending(chat_id, user_id, "us:add", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("us:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("us_prompt_add"), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "rm" and len(parts) >= 3 and parts[2].isdigit():
            uid = int(parts[2])
            if self._auth.remove_user(uid):
                self._save_cfg({("telegram", "user_ids"): self._auth.list_users()})
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("us_removed", uid=uid))

    def _input_us(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "us:add":
            banner = ""
            if not cancelled:
                uid = int(val)
                if self._auth.add_user(uid):
                    self._save_cfg({("telegram", "user_ids"): self._auth.list_users()})
                    banner = self._tr.t("us_added", uid=uid) + "\n\n"
                else:
                    banner = self._tr.t("us_exists", uid=uid) + "\n\n"
            text, mk = self.render_users_settings()
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return
