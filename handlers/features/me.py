"""/me: a person's own page (v2.31) — role, language, today's limits, assigned category, finish notices
and their waiting requests (which they can withdraw). Open to everyone the bot knows."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core import add_requests, adders, user_prefs
from core.auth import Role
from core.formatters import format_size, truncate
from core.i18n import SUPPORTED_LANGUAGES
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

_LANG_LABELS = {code: f"{flag} {name}" for code, flag, name in SUPPORTED_LANGUAGES}
_ROLE_KEYS = {Role.ADMIN: "me_role_admin", Role.OPERATOR: "me_role_operator", Role.USER: "me_role_user"}


class MeMixin(FeatureBase):
    """The person's own settings and requests."""

    def render_me(self, user_id: int) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        role = self._auth.get_role(user_id)
        lang = self._tr.user_language(user_id)
        notify = user_prefs.notify_done(self._state, user_id)
        lines = [t("me_title"), "",
                 t("me_role", role=t(_ROLE_KEYS.get(role, "me_role_user"))),
                 t("me_language", language=escape_html(_LANG_LABELS.get(lang, lang)))]
        if role is not Role.ADMIN:
            count, gb = self._user_limits(user_id)
            done = adders.added_today(self._state, user_id)
            lines.append(t("me_today_count", done=done, limit=count if count else "∞"))
            if gb > 0:
                lines.append(t("me_today_gb", used=format_size(self._bytes_added_today(user_id)), limit=f"{gb:g} GB"))
            cat = self._default_category_for(user_id)
            if cat:
                lines.append(t("me_category", category=escape_html(cat)))
        lines.append(t("me_notify", state=t("on_label" if notify else "off_label")))
        waiting = add_requests.pending(self._state, user_id)
        rows: list[list[dict[str, str]]] = [
            [{"text": f"{'🔔' if notify else '🔕'} {t('btn_me_notify')}", "callback_data": "me:nd"}],
            [{"text": f"🌐 {t('menu_btn_lang')}", "callback_data": "ln:open"}],
        ]
        if waiting:
            rows.append([{"text": f"📨 {t('btn_me_requests', count=len(waiting))}", "callback_data": "me:rq"}])
        rows.append([self._btn_home()])
        return "\n".join(lines), {"inline_keyboard": rows}

    def render_my_requests(self, user_id: int) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        waiting = add_requests.pending(self._state, user_id)
        if not waiting:
            text = t("me_requests_empty")
        else:
            text = t("me_requests_msg") + "\n\n" + "\n".join(
                f"{i}. 📦 <code>{escape_html(truncate(str(v.get('label') or '?'), 60))}</code>" for i, (_rid, v) in enumerate(waiting, 1))
        rows = [[{"text": f"✖️ {t('btn_me_cancel_request', n=i)}", "callback_data": f"me:cx:{rid}"}]
                for i, (rid, _v) in enumerate(waiting, 1)]
        rows.append([self._btn_back("me:m"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _cmd_me(self, chat_id: int, user_id: int, is_admin: bool, arg: str) -> None:
        self._panel(chat_id, self.render_me(user_id))

    def _cb_me(self, ctx: CallbackCtx) -> None:
        sub, uid = ctx.sub, ctx.user_id
        toast = None
        if sub == "nd":
            user_prefs.update(self._state, uid, notify_done=not user_prefs.notify_done(self._state, uid))
            toast = self._tr.t("settings_saved")
        elif sub == "cx" and len(ctx.parts) >= 3:
            ok = self.cancel_own_request(uid, ctx.parts[2])
            toast = self._tr.t("me_request_cancelled" if ok else "rq_gone")
        if sub in ("rq", "cx"):
            text, markup = self.render_my_requests(uid)
        else:
            text, markup = self.render_me(uid)
        self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
        self._ack(ctx.cb_id, toast)
