"""Who may see and add what: languages, "My torrents", users who see only their own torrents, requests
and the daily limits (count and gigabytes). Split out of router.py in v2.31."""

from __future__ import annotations

from typing import Any

from api.qbittorrent import QBittorrentError
from core import adders, user_prefs
from core.auth import Role
from core.formatters import format_size
from core.i18n import is_supported_language
from handlers.router_parts.base import RouterContext

GIB = 1024 ** 3


class AccessMixin(RouterContext):
    """Visibility, language and the add gate for the person behind the current update."""

    # ---- language ----

    def _language_for(self, from_user: Any) -> str:
        """The person's chosen language; a user (not an admin) who has not chosen gets their Telegram language."""
        if not isinstance(from_user, dict) or not isinstance(from_user.get("id"), int):
            return self._tr.default_language
        uid = int(from_user["id"])
        fallback = ""
        if self._auth.get_role(uid) is not Role.ADMIN:
            fallback = str(from_user.get("language_code") or "").split("-")[0].lower()
        return self._tr.user_language(uid, fallback)

    def _adopt_telegram_language(self, from_user: Any) -> None:
        """First contact of an operator or user: keep their Telegram app language as their choice, so
        finish notices and other messages sent later use it too. /lang changes it at any time.
        Admins are left alone: their language is the bot's language chosen at set-up."""
        if not isinstance(from_user, dict) or not isinstance(from_user.get("id"), int):
            return
        uid = int(from_user["id"])
        if self._auth.get_role(uid) not in (Role.USER, Role.OPERATOR) or self._tr.has_user_language(uid):
            return
        code = str(from_user.get("language_code") or "").split("-")[0].lower()
        if not is_supported_language(code):
            return
        self._tr.set_user_language(uid, code)
        if self._state is not None:
            self._state.set("user_languages", self._tr.export_user_languages())
        if self._on_language_change is not None:
            self._run_bg(self._on_language_change, quiet=True)

    # ---- who is looking: "My torrents" and users who see only their own torrents ----

    def _viewer_uid(self) -> int:
        return int(getattr(self._viewer, "uid", 0) or 0)

    def _own_only(self) -> bool:
        """A read-only user who may see only the torrents they added (Settings → Users)."""
        uid = self._viewer_uid()
        return (bool(uid) and self._auth.get_role(uid) is Role.USER
                and bool(self._cfg_section("telegram").get("users_see_own_only", False)))

    def _visible(self, torrents: list[dict[str, Any]], mine: bool = False) -> list[dict[str, Any]]:
        if not (mine or self._own_only()):
            return torrents
        owned = adders.owned_by(self._state, self._viewer_uid())
        return [t for t in torrents if str(t.get("hash", "")).lower() in owned]

    def _may_see(self, info_hash: str) -> bool:
        return not self._own_only() or adders.owner(self._state, info_hash) == self._viewer_uid()

    # ---- adding ----

    def _may_add(self, role: Role) -> bool:
        """Admins and operators always; read-only users unless Settings → Users turned it off."""
        if role.can_control:
            return True
        return role is Role.USER and bool(self._cfg_section("telegram").get("users_can_add", True))

    def _user_limits(self, user_id: int) -> tuple[int, float]:
        """(torrents per day, gigabytes per day) for this person; 0 = no limit. A limit an admin set
        for the person (Settings → Users → person) wins over the global one."""
        tg_cfg = self._cfg_section("telegram")
        prefs = user_prefs.get(self._state, user_id)
        count = prefs.get("daily_limit")
        gb = prefs.get("daily_gb")
        return (int(tg_cfg.get("user_daily_limit", 0) or 0) if count is None else int(count),
                float(tg_cfg.get("user_daily_gb", 0) or 0) if gb is None else float(gb))

    def _bytes_added_today(self, user_id: int) -> int:
        """Size of what this person added through the bot today (known once qBittorrent has the metadata)."""
        hashes = adders.added_since(self._state, user_id, adders.start_of_today())
        if not hashes:
            return 0
        try:
            torrents = self._qbt.get_torrents(hashes=hashes)
        except QBittorrentError:
            return 0
        return sum(int(t.get("size") or t.get("total_size") or 0) for t in torrents)

    def _quota_problem(self, user_id: int, role: Role, adding: int = 1) -> str:
        """Why the daily limits stop this person from adding `adding` more torrents ("" = they may).
        Admins have no limit."""
        if role is Role.ADMIN or not user_id:
            return ""
        count, gb = self._user_limits(user_id)
        if count > 0:
            done = adders.added_today(self._state, user_id)
            if done + max(1, adding) > count:
                left = max(0, count - done)
                if left:
                    return self._tr.t("quota_left", limit=count, count=left)
                return self._tr.t("quota_reached", limit=count)
        if gb > 0:
            used = self._bytes_added_today(user_id)
            if used >= gb * GIB:
                return self._tr.t("quota_gb_reached", limit=f"{gb:g} GB", used=format_size(used))
        return ""

    def _gate_add(self, chat_id: int, user_id: int, role: Role, label: str,
                  links: list[str] | None = None, document: dict[str, Any] | None = None) -> bool:
        """May this person add a torrent now? If not, say why, or pass a request on to the admins."""
        tg_cfg = self._cfg_section("telegram")
        if not self._may_add(role):
            if role is Role.USER and bool(tg_cfg.get("user_requests", True)):
                self.submit_add_request(chat_id, user_id, label, links=links, document=document)
            else:
                self._send_msg(chat_id, self._tr.t("users_cannot_add"))
            return False
        problem = self._quota_problem(user_id, role, len(links) if links else 1)
        if problem:
            self._send_msg(chat_id, problem)
            return False
        return True

    def _default_category_for(self, user_id: int) -> str:
        """The category an admin assigned to this person ("" when none)."""
        return user_prefs.category(self._state, user_id)
