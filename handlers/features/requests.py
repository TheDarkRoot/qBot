"""Torrent requests: read-only users who may not add torrents ask, and an admin approves or rejects."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core import add_requests
from core.formatters import truncate
from handlers.features._shared import FeatureBase
from telegram.client import TelegramError, escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx


class RequestsMixin(FeatureBase):
    """Settings → Users: "Users may request torrents" (on by default when users may not add)."""

    def _person(self, uid: int) -> str:
        prof = self.__dict__.get("_profiles", {}).get(int(uid), {})
        name = " ".join(x for x in (prof.get("first_name"), prof.get("last_name")) if x)
        if prof.get("username"):
            name = f"{name} @{prof['username']}".strip()
        return f"{escape_html(name)} (<code>{int(uid)}</code>)" if name else f"<code>{int(uid)}</code>"

    def submit_add_request(self, chat_id: int, user_id: int, label: str,
                           links: list[str] | None = None, document: dict[str, Any] | None = None) -> None:
        """Store the request and ask every admin, with Approve / Reject buttons."""
        label = truncate(str(label or "?"), 80)
        if document is not None:
            rid = add_requests.create(self._state, user_id, "file", label, file_id=str(document.get("file_id") or ""),
                                      filename=str(document.get("file_name") or "file.torrent"))
        else:
            rid = add_requests.create(self._state, user_id, "links", label, links=list(links or []))
        if rid is None:
            self._send_msg(chat_id, self._tr.t("rq_too_many", count=add_requests.pending_for(self._state, user_id)))
            return
        self._send_msg(chat_id, self._tr.t("rq_sent"))
        who = self._person(user_id)
        for admin_id in self._auth.list_admins():
            with self._tr.for_user(admin_id):
                markup = {"inline_keyboard": [[
                    {"text": f"✅ {self._tr.t('btn_rq_ok')}", "callback_data": f"rq:ok:{rid}"},
                    {"text": f"❌ {self._tr.t('btn_rq_no')}", "callback_data": f"rq:no:{rid}"},
                ]]}
                try:
                    self._send_msg(admin_id, self._tr.t("rq_admin", who=who, label=escape_html(label)), reply_markup=markup)
                except TelegramError as exc:
                    self._logger.warning("Could not send the torrent request to admin %s: %s", admin_id, exc)

    def _cb_rq(self, ctx: CallbackCtx) -> None:
        action, rid = ctx.parts[1], ctx.parts[2]
        if action not in ("ok", "no"):
            self._ack(ctx.cb_id)
            return
        req = add_requests.close(self._state, rid)
        if req is None:
            self._ack(ctx.cb_id, self._tr.t("rq_gone"), alert=True)
            self._update_msg(ctx.chat_id, ctx.msg_id, self._tr.t("rq_gone"))
            return
        uid, label = int(req.get("uid") or 0), str(req.get("label") or "?")
        approved = action == "ok"
        self._audit.record(ctx.user_id, "rq", "approved" if approved else "rejected", f"user={uid} {label[:60]}")
        self._ack(ctx.cb_id)
        key = "rq_approved_admin" if approved else "rq_rejected_admin"
        self._update_msg(ctx.chat_id, ctx.msg_id, self._tr.t(key, admin=self._person(ctx.user_id), who=self._person(uid),
                                                            label=escape_html(label)))
        if approved:
            if req.get("kind") == "file":
                self._handle_torrent_document(ctx.chat_id, uid, {"file_id": req.get("file_id"),
                                                                 "file_name": req.get("filename") or "file.torrent"},
                                              approved=True)
            elif req.get("links"):
                self._open_preadd_for_links(ctx.chat_id, uid, list(req["links"]), approved=True)
        with self._tr.for_user(uid):
            try:
                self._send_msg(uid, self._tr.t("rq_approved_user" if approved else "rq_rejected_user", label=escape_html(label)))
            except TelegramError as exc:
                self._logger.warning("Could not tell user %s about their request: %s", uid, exc)
