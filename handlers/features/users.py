"""Access list: admins (config.json), operators and read-only users."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core import adders
from handlers.features._shared import FeatureBase

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


# Settings → Users switches: callback -> (telegram.<field>, default)
_TOGGLES = {
    "ca": ("users_can_add", True),
    "na": ("notify_adders", True),
    "rq": ("user_requests", True),
    "oo": ("users_see_own_only", False),
}


class UsersMixin(FeatureBase):
    """Access list: admins (config.json), operators and read-only users."""

    def render_users_settings(self) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        admins = self._auth.list_admins()
        operators = self._auth.list_operators()
        users = self._auth.list_users()

        def fmt(ids: list[int]) -> str:
            return ", ".join(f"<code>{i}</code>" for i in ids) or t("us_none")

        text = t("us_panel_msg", admins=fmt(admins), operators=fmt(operators), users=fmt(users))
        tg_cfg = self._cfg_section("telegram")
        can_add = bool(tg_cfg.get("users_can_add", True))
        notify = bool(tg_cfg.get("notify_adders", True))
        requests = bool(tg_cfg.get("user_requests", True))
        own_only = bool(tg_cfg.get("users_see_own_only", False))
        limit = int(tg_cfg.get("user_daily_limit", 0) or 0)

        def onoff(flag: bool) -> str:
            return t("on_label" if flag else "off_label")

        rows: list[list[dict[str, str]]] = [[{"text": f"➕ {t('btn_us_add')}", "callback_data": "us:add"}]]
        rows.append([{"text": f"{'📥' if can_add else '🚫'} {t('btn_us_can_add')}: {onoff(can_add)}", "callback_data": "us:ca"}])
        if not can_add:
            rows.append([{"text": f"{'📨' if requests else '🚫'} {t('btn_us_requests')}: {onoff(requests)}", "callback_data": "us:rq"}])
        rows.append([{"text": f"{'👤' if own_only else '👥'} {t('btn_us_own_only')}: {onoff(own_only)}", "callback_data": "us:oo"}])
        rows.append([{"text": f"🎫 {t('btn_us_daily_limit', limit=limit if limit else t('us_limit_off'))}", "callback_data": "us:ql"}])
        rows.append([{"text": f"{'🔔' if notify else '🔕'} {t('btn_us_notify_adders')}: {onoff(notify)}", "callback_data": "us:na"}])
        for uid in operators[:8]:
            rows.append([{"text": f"⬇️ {t('btn_us_demote', uid=uid)}", "callback_data": f"us:op:{uid}"},
                         {"text": f"🗑 {uid}", "callback_data": f"us:rm:{uid}"}])
        for uid in users[:8]:
            rows.append([{"text": f"⬆️ {t('btn_us_promote', uid=uid)}", "callback_data": f"us:op:{uid}"},
                         {"text": f"🗑 {uid}", "callback_data": f"us:rm:{uid}"}])
        rows.append([self._btn_back("cf:c:sec"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _save_access_lists(self) -> None:
        self._save_cfg({("telegram", "user_ids"): self._auth.list_users(), ("telegram", "operator_ids"): self._auth.list_operators()})
        refresh = getattr(self, "_on_language_change", None)  # re-registers the per-role "/" menus
        if callable(refresh):
            try:
                refresh()
            except Exception as exc:  # the access change itself is already saved
                self._logger.warning("Command menu refresh failed: %s", exc)

    def _cb_us(self, ctx: CallbackCtx) -> None:
        cb_id, chat_id, msg_id, user_id, parts = ctx.cb_id, ctx.chat_id, ctx.msg_id, ctx.user_id, ctx.parts
        sub = parts[1]
        if sub == "m":
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        elif sub in _TOGGLES:
            field, default = _TOGGLES[sub]
            self._save_cfg({("telegram", field): not bool(self._cfg_section("telegram").get(field, default))})
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "ql":
            current = int(self._cfg_section("telegram").get("user_daily_limit", 0) or 0)
            steps = adders.DAILY_LIMITS
            nxt = steps[(steps.index(current) + 1) % len(steps)] if current in steps else steps[0]
            self._save_cfg({("telegram", "user_daily_limit"): nxt})
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub == "add":
            self._set_pending(chat_id, user_id, "us:add", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("us:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("us_prompt_add"), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "rm" and len(parts) >= 3 and parts[2].isdigit():
            uid = int(parts[2])
            if self._auth.remove_user(uid):
                self._save_access_lists()
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("us_removed", uid=uid))
        elif sub == "op" and len(parts) >= 3 and parts[2].isdigit():
            uid = int(parts[2])
            promote = uid in self._auth.list_users()
            if self._auth.set_operator(uid, promote):
                self._save_access_lists()
                self._audit.record(user_id, "us:operator", "promoted" if promote else "demoted", str(uid))
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("us_promoted" if promote else "us_demoted", uid=uid))

    def _input_us(self, chat_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any], cancelled: bool) -> None:
        if field == "us:add":
            banner = ""
            if not cancelled:
                uid = int(val)
                if self._auth.add_user(uid):
                    self._save_access_lists()
                    banner = self._tr.t("us_added", uid=uid) + "\n\n"
                else:
                    banner = self._tr.t("us_exists", uid=uid) + "\n\n"
            text, mk = self.render_users_settings()
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return
