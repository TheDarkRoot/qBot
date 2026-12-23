"""Access list: admins (config.json), operators and read-only users."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from api.qbittorrent import QBittorrentError
from core import add_requests, adders, user_prefs
from core.formatters import truncate
from handlers.features._shared import FeatureBase
from telegram.client import escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


# Settings → Users switches: callback -> (telegram.<field>, default)
_TOGGLES = {
    "ca": ("users_can_add", True),
    "na": ("notify_adders", True),
    "rq": ("user_requests", True),
    "oo": ("users_see_own_only", False),
}


DAILY_GB = (0, 5, 10, 25, 50, 100)   # Settings → Users: gigabytes per day (0 = no limit)
_PERSON_LIMITS = (None, 0, 3, 5, 10, 20)         # per person: None = the global limit
_PERSON_GB = (None, 0, 5, 10, 25, 50, 100)


def _next(steps: tuple[Any, ...], current: Any) -> Any:
    return steps[(steps.index(current) + 1) % len(steps)] if current in steps else steps[0]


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
        gb = float(tg_cfg.get("user_daily_gb", 0) or 0)
        waiting = len(add_requests.pending(self._state))

        def onoff(flag: bool) -> str:
            return t("on_label" if flag else "off_label")

        rows: list[list[dict[str, str]]] = [[{"text": f"➕ {t('btn_us_add')}", "callback_data": "us:add"}]]
        rows.append([{"text": f"{'📥' if can_add else '🚫'} {t('btn_us_can_add')}: {onoff(can_add)}", "callback_data": "us:ca"}])
        if not can_add:
            rows.append([{"text": f"{'📨' if requests else '🚫'} {t('btn_us_requests')}: {onoff(requests)}", "callback_data": "us:rq"}])
        rows.append([{"text": f"{'👤' if own_only else '👥'} {t('btn_us_own_only')}: {onoff(own_only)}", "callback_data": "us:oo"}])
        rows.append([{"text": f"🎫 {t('btn_us_daily_limit', limit=limit if limit else t('us_limit_off'))}", "callback_data": "us:ql"},
                     {"text": f"💾 {t('btn_us_daily_gb', limit=f'{gb:g} GB' if gb else t('us_limit_off'))}", "callback_data": "us:qg"}])
        if waiting or not can_add:
            rows.append([{"text": f"📨 {t('btn_us_request_list', count=waiting)}", "callback_data": "rq:ls"}])
        rows.append([{"text": f"{'🔔' if notify else '🔕'} {t('btn_us_notify_adders')}: {onoff(notify)}", "callback_data": "us:na"}])
        rows.append([{"text": f"🔄 {t('btn_us_menu_rescan')}", "callback_data": "us:menu"}])
        for uid in operators[:8]:
            rows.append([{"text": f"⬇️ {t('btn_us_demote', uid=uid)}", "callback_data": f"us:op:{uid}"},
                         {"text": "⚙️", "callback_data": f"us:u:{uid}"},
                         {"text": f"🗑 {uid}", "callback_data": f"us:rm:{uid}"}])
        for uid in users[:8]:
            rows.append([{"text": f"⬆️ {t('btn_us_promote', uid=uid)}", "callback_data": f"us:op:{uid}"},
                         {"text": "⚙️", "callback_data": f"us:u:{uid}"},
                         {"text": f"🗑 {uid}", "callback_data": f"us:rm:{uid}"}])
        rows.append([self._btn_back("cf:c:sec"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    # ---- one person (v2.31): category, own limits ----

    def _qbt_category_names(self) -> list[str]:
        try:
            return sorted(self._qbt.get_categories())[:24]
        except QBittorrentError:
            return []

    def render_person(self, uid: int) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        prefs = user_prefs.get(self._state, uid)
        count, gb = self._user_limits(uid)
        own_limit, own_gb = prefs.get("daily_limit"), prefs.get("daily_gb")

        def limit_label(own: Any, effective: Any, unit: str = "") -> str:
            value = f"{effective:g}{unit}" if effective else t("us_limit_off")
            return value if own is not None else t("us_person_global", value=value)

        cat = str(prefs.get("category") or "")
        text = t("us_person_msg", who=self._person(uid), category=escape_html(cat) if cat else t("cat_none"),
                 limit=limit_label(own_limit, count), gb=limit_label(own_gb, gb, " GB"),
                 today=adders.added_today(self._state, uid))
        rows = [
            [{"text": f"🏷 {t('btn_category')}: {truncate(cat, 24) if cat else '—'}", "callback_data": f"us:uc:{uid}"}],
            [{"text": f"🎫 {limit_label(own_limit, count)}", "callback_data": f"us:ul:{uid}"},
             {"text": f"💾 {limit_label(own_gb, gb, ' GB')}", "callback_data": f"us:ug:{uid}"}],
            [self._btn_back("us:m"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def render_person_categories(self, uid: int) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        current = user_prefs.category(self._state, uid)
        rows: list[list[dict[str, str]]] = [[{"text": f"{'• ' if not current else ''}{t('cat_none')}", "callback_data": f"us:us:{uid}:-1"}]]
        row: list[dict[str, str]] = []
        for idx, name in enumerate(self._qbt_category_names()):
            row.append({"text": f"{'• ' if name == current else ''}{truncate(name, 22)}", "callback_data": f"us:us:{uid}:{idx}"})
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([self._btn_back(f"us:u:{uid}"), self._btn_home()])
        return t("us_person_cat_msg", who=self._person(uid)), {"inline_keyboard": rows}

    def _person_action(self, sub: str, parts: list[str]) -> tuple[str, dict[str, Any]] | None:
        if len(parts) < 3 or not parts[2].isdigit():
            return None
        uid = int(parts[2])
        if uid not in self._auth.list_users() and uid not in self._auth.list_operators():
            return self.render_users_settings()
        prefs = user_prefs.get(self._state, uid)
        if sub == "ul":
            user_prefs.update(self._state, uid, daily_limit=_next(_PERSON_LIMITS, prefs.get("daily_limit")))
        elif sub == "ug":
            user_prefs.update(self._state, uid, daily_gb=_next(_PERSON_GB, prefs.get("daily_gb")))
        elif sub == "uc":
            return self.render_person_categories(uid)
        elif sub == "us" and len(parts) >= 4:
            names = self._qbt_category_names()
            idx = int(parts[3]) if parts[3].lstrip("-").isdigit() else -2
            if idx == -1:
                user_prefs.update(self._state, uid, category=None)
            elif 0 <= idx < len(names):
                user_prefs.update(self._state, uid, category=names[idx])
        return self.render_person(uid)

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
        elif sub == "qg":
            current_gb = float(self._cfg_section("telegram").get("user_daily_gb", 0) or 0)
            self._save_cfg({("telegram", "user_daily_gb"): _next(DAILY_GB, int(current_gb))})
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("settings_saved"))
        elif sub in ("u", "ul", "ug", "uc", "us"):
            view = self._person_action(sub, parts)
            if view is not None:
                self._update_msg(chat_id, msg_id, view[0], reply_markup=view[1])
            self._ack(cb_id, self._tr.t("settings_saved") if sub in ("ul", "ug", "us") else None)
        elif sub == "add":
            self._set_pending(chat_id, user_id, "us:add", msg_id)
            mk = {"inline_keyboard": [[self._btn_cancel("us:m")]]}
            self._update_msg(chat_id, msg_id, self._tr.t("us_prompt_add"), reply_markup=mk)
            self._ack(cb_id)
        elif sub == "menu":   # force-rescan Telegram's "/" shortcut menu (v2.38, bug J)
            done = self._refresh_command_menu(force=True)
            self._ack(cb_id, self._tr.t("us_menu_rescanned", n=done), alert=True)
        elif sub == "rm" and len(parts) >= 3 and parts[2].isdigit():
            uid = int(parts[2])
            if self._auth.remove_user(uid):
                self._save_access_lists()
                self._refresh_command_menu()   # the removed user's scope drops out
            text, markup = self.render_users_settings()
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id, self._tr.t("us_removed", uid=uid))
        elif sub == "op" and len(parts) >= 3 and parts[2].isdigit():
            uid = int(parts[2])
            promote = uid in self._auth.list_users()
            if self._auth.set_operator(uid, promote):
                self._save_access_lists()
                self._audit.record(user_id, "us:operator", "promoted" if promote else "demoted", str(uid))
                self._refresh_command_menu()   # operator ↔ user changes which commands they see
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
                    self._refresh_command_menu()   # the new user gets the "/" menu in their chat
                    banner = self._tr.t("us_added", uid=uid) + "\n\n"
                else:
                    banner = self._tr.t("us_exists", uid=uid) + "\n\n"
            text, mk = self.render_users_settings()
            self._update_msg(chat_id, panel_msg_id, banner + text, reply_markup=mk)
            return
