"""Mini App: who may use the bot and what they may do, and everyone's own page."""

from __future__ import annotations

from typing import Any

from core import adders, user_prefs
from core.auth import Role
from core.i18n import SUPPORTED_LANGUAGES, is_supported_language
from core.miniapp_auth import AppSession
from handlers.miniapp.base import LOG, ApiError, Args, Reply, Routes, SectionBase, is_bool, is_int
from telegram.client import TelegramError

_FLAGS = {"users_can_add": is_bool, "notify_adders": is_bool, "user_requests": is_bool, "users_see_own_only": is_bool,
          "user_daily_limit": is_int(0, 1000), "user_daily_gb": is_int(0, 100_000)}


class PeopleSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "me"): (Role.USER, "_me"),
        ("POST", "me"): (Role.USER, "_me_set"),
        ("GET", "people"): (Role.ADMIN, "_people"),
        ("POST", "people"): (Role.ADMIN, "_people_set"),
        ("POST", "person"): (Role.ADMIN, "_person_action"),
        ("POST", "commands"): (Role.ADMIN, "_commands"),
    }

    def _names(self, uid: int) -> dict[str, Any]:
        p = self._r.__dict__.get("_profiles", {}).get(int(uid), {})
        return {"id": uid, "n": " ".join(x for x in (p.get("first_name"), p.get("last_name")) if x), "u": str(p.get("username") or "")}

    def _ask_names(self, uids: list[int]) -> None:
        """People who have not written since names are kept: Telegram is asked for them, once."""
        known = self._r.__dict__.get("_profiles", {})
        new = [u for u in uids if u not in known and u not in self._asked]
        if not new:
            return
        self._asked.update(new)

        def work() -> None:
            for uid in new[:40]:
                try:
                    self._r._remember_profile({**self._r._tg.get_chat(uid), "id": uid})
                except TelegramError as exc:   # never wrote to the bot: Telegram does not tell
                    LOG.debug("No name for %s: %s", uid, exc)
        self._thread(work)

    # ---- one's own page ----

    def _me(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r = self._r
        out: Reply = {**self._names(sess.uid), "role": role.value, "notify": bool(user_prefs.notify_done(r._state, sess.uid)),
                      "lang": r._tr.user_language(sess.uid), "langs": [[c, f, n] for c, f, n in SUPPORTED_LANGUAGES]}
        if role is not Role.ADMIN:
            count, gb = r._user_limits(sess.uid)
            out.update(limit=count, gb=gb, today=adders.added_today(r._state, sess.uid), category=r._default_category_for(sess.uid),
                       today_gb=r._bytes_added_today(sess.uid) if gb else 0)
        return out

    def _me_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        if is_bool(args.get("notify")):
            user_prefs.update(self._r._state, sess.uid, notify_done=args["notify"])
        elif isinstance(args.get("lang"), str) and is_supported_language(args["lang"]):
            sess.lang = self._r._choose_language(sess.uid, args["lang"], role is Role.ADMIN)
        else:
            raise ApiError(400, "bad_request")
        return {"ok": True}

    # ---- everyone ----

    def _people(self, sess: AppSession, role: Role, args: Args) -> Reply:
        r = self._r
        tg = r._cfg_section("telegram")
        self._ask_names([*r._auth.list_admins(), *r._auth.list_operators(), *r._auth.list_users()])

        def row(uid: int, kind: str) -> dict[str, Any]:
            prefs = user_prefs.get(r._state, uid)
            return {**self._names(uid), "role": kind, "limit": prefs.get("daily_limit"), "gb": prefs.get("daily_gb"),
                    "cat": str(prefs.get("category") or ""), "today": adders.added_today(r._state, uid)}
        return {"list": [*({**self._names(u), "role": "admin"} for u in r._auth.list_admins()),
                         *(row(u, "operator") for u in r._auth.list_operators()), *(row(u, "user") for u in r._auth.list_users())],
                "set": {k: tg.get(k) for k in _FLAGS}, "cats": r._qbt_category_names(), "me": sess.uid}

    def _people_set(self, sess: AppSession, role: Role, args: Args) -> Reply:
        self._store_checked("telegram", args, dict(_FLAGS))
        self._audit(sess, "people-set", detail=", ".join(k for k in args if k in _FLAGS))
        return {"ok": True}

    def _person_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        auth, act, uid = self._r._auth, args.get("a"), args.get("id")
        if type(uid) is not int or not 0 < uid < 1 << 52:
            raise ApiError(400, "field", field="id")
        known = uid in auth.list_users() or uid in auth.list_operators()
        if act == "limits":   # None: the general limit counts
            if not known:
                raise ApiError(404, "no_person")
            limit, gb, cat = args.get("limit"), args.get("gb"), args.get("cat")
            if (limit is not None and not is_int(0, 1000)(limit)) or (gb is not None and not is_int(0, 100_000)(gb)):
                raise ApiError(400, "field", field="limit")
            if cat and cat not in self._r._qbt.get_categories():
                raise ApiError(400, "bad_category")
            user_prefs.update(self._r._state, uid, daily_limit=limit, daily_gb=gb, category=cat or None)
            self._audit(sess, "person-limits", detail=str(uid))
            return {"ok": True}
        if act not in ("add", "remove", "operator", "user"):
            raise ApiError(400, "bad_request")
        self._need_pin(sess)   # who gets in, and with which rights, is a critical change
        if act == "add":
            done = auth.add_user(uid)
            if done and args.get("operator") is True:
                auth.set_operator(uid, True)
        elif act == "remove":
            done = auth.remove_user(uid)
        else:
            done = auth.set_operator(uid, act == "operator")
        if not done:
            raise ApiError(409, "person_known" if act == "add" else "no_person")
        self._r._save_access_lists()
        self._audit(sess, f"person-{act}", detail=str(uid))
        self._thread(self._after_change, uid, act)
        return {"ok": True}

    def _after_change(self, uid: int, act: str) -> None:
        """The person's "/" commands and Mini App button follow the change."""
        from handlers.miniapp.menu import sync_menu_button
        self._r._refresh_command_menu()
        if act == "add":
            web = self._r._cfg_section("web")
            sync_menu_button(self._r, bool(web.get("mini_app")), str(web.get("public_url") or ""))

    def _commands(self, sess: AppSession, role: Role, args: Args) -> Reply:
        return {"count": self._r._refresh_command_menu(force=True)}
