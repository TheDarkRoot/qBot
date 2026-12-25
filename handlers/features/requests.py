"""Torrent requests: read-only users who may not add torrents ask, and an admin approves or rejects.

v2.31: every admin's copy of a request is updated once one admin decides, /requests lists the waiting
ones, the person can cancel their own requests in /me, is told when a request expires, and hears
"approved" only once the torrent was really added (or that it was not, when the admin cancels).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from core import add_requests
from core import notify_buttons as nb
from core.formatters import format_duration, truncate
from handlers.features._shared import FeatureBase
from telegram.client import TelegramError, escape_html

if TYPE_CHECKING:
    from handlers.routing import CallbackCtx

LIST_LIMIT = 8


class RequestsMixin(FeatureBase):
    """Settings → Users: "Users may request torrents" (on by default when users may not add)."""

    def _person(self, uid: int) -> str:
        prof = self.__dict__.get("_profiles", {}).get(int(uid), {})
        name = " ".join(x for x in (prof.get("first_name"), prof.get("last_name")) if x)
        if prof.get("username"):
            name = f"{name} @{prof['username']}".strip()
        return f"{escape_html(name)} (<code>{int(uid)}</code>)" if name else f"<code>{int(uid)}</code>"

    def _rq_buttons(self, rid: str, suffix: str = "") -> list[dict[str, str]]:
        return [{"text": f"✅ {self._tr.t('btn_rq_ok')}", "callback_data": f"rq:ok:{rid}{suffix}"},
                {"text": f"❌ {self._tr.t('btn_rq_no')}", "callback_data": f"rq:no:{rid}{suffix}"}]

    def submit_add_request(self, chat_id: int, user_id: int, label: str,
                           links: list[str] | None = None, document: dict[str, Any] | None = None) -> bool:
        """Store the request and ask every admin, with Approve / Reject buttons. chat_id 0: the Mini App
        tells the person itself. False when too many requests are waiting."""
        label = truncate(str(label or "?"), 80)
        if document is not None:
            rid = add_requests.create(self._state, user_id, "file", label, file_id=str(document.get("file_id") or ""),
                                      filename=str(document.get("file_name") or "file.torrent"))
        else:
            rid = add_requests.create(self._state, user_id, "links", label, links=list(links or []))
        if rid is None:
            if chat_id:
                self._send_msg(chat_id, self._tr.t("rq_too_many", count=add_requests.pending_for(self._state, user_id)))
            return False
        if chat_id:
            self._send_msg(chat_id, self._tr.t("rq_sent"))
        who = self._person(user_id)
        sent: dict[int, int] = {}
        for admin_id in self._auth.list_admins():
            with self._tr.for_user(admin_id):
                try:
                    sent[admin_id] = self._send_msg(admin_id, self._tr.t("rq_admin", who=who, label=escape_html(label)),
                                                    reply_markup=nb.with_app(self._tr, "asks", {"inline_keyboard": [self._rq_buttons(rid)]}))
                except TelegramError as exc:
                    self._logger.warning("Could not send the torrent request to admin %s: %s", admin_id, exc)
        add_requests.set_messages(self._state, rid, sent)
        return True

    def _rq_update_admins(self, entry: dict[str, Any], key: str, skip: tuple[int, int] = (0, 0), **extra: Any) -> None:
        """Replace every admin's copy of the request (buttons removed) with the outcome."""
        uid, label = int(entry.get("uid") or 0), str(entry.get("label") or "?")
        for admin_id, msg_id in add_requests.admin_messages(entry).items():
            if (admin_id, msg_id) == skip:
                continue
            with self._tr.for_user(admin_id):
                text = self._tr.t(key, who=self._person(uid), label=escape_html(label), **extra)
                try:
                    self._tg.edit_message_text(admin_id, msg_id, text)
                except TelegramError as exc:
                    self._logger.debug("Request message %s/%s not updated: %s", admin_id, msg_id, exc)

    def _rq_tell_user(self, uid: int, key: str, label: str) -> None:
        with self._tr.for_user(uid):
            try:
                self._send_msg(uid, self._tr.t(key, label=escape_html(label)))
            except TelegramError as exc:
                self._logger.warning("Could not tell user %s about their request: %s", uid, exc)

    def render_requests_list(self) -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        items = add_requests.pending(self._state)
        if not items:
            text = t("rq_list_empty")
        else:
            now = time.time()
            lines = [f"{i}. 👤 {self._person(int(v.get('uid') or 0))} — 📦 <code>{escape_html(truncate(str(v.get('label') or '?'), 48))}</code>"
                     f" · {format_duration(now - float(v.get('at') or now))}"
                     for i, (_rid, v) in enumerate(items[:LIST_LIMIT], 1)]
            more = "\n" + t("rq_list_more", count=len(items) - LIST_LIMIT) if len(items) > LIST_LIMIT else ""
            text = t("rq_list_msg", count=len(items), items="\n".join(lines)) + more
        rows: list[list[dict[str, str]]] = []
        for i, (rid, _v) in enumerate(items[:LIST_LIMIT], 1):
            rows.append([{"text": f"✅ {i}", "callback_data": f"rq:ok:{rid}:l"}, {"text": f"❌ {i}", "callback_data": f"rq:no:{rid}:l"}])
        rows.append([{"text": "🔄", "callback_data": "rq:ls"}, self._btn_back("us:m"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _cb_rq(self, ctx: CallbackCtx) -> None:
        action = ctx.parts[1]
        if action == "ls":
            text, markup = self.render_requests_list()
            self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
            self._ack(ctx.cb_id)
            return
        if action not in ("ok", "no") or len(ctx.parts) < 3:
            self._ack(ctx.cb_id)
            return
        rid, from_list = ctx.parts[2], ctx.arg(3) == "l"
        req = add_requests.close(self._state, rid)
        if req is None:
            self._ack(ctx.cb_id, self._tr.t("rq_gone"), alert=True)
            if from_list:
                text, markup = self.render_requests_list()
                self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
            else:
                self._update_msg(ctx.chat_id, ctx.msg_id, self._tr.t("rq_gone"))
            return
        uid, label = int(req.get("uid") or 0), str(req.get("label") or "?")
        approved = action == "ok"
        self._audit.record(ctx.user_id, "rq", "approved" if approved else "rejected", f"user={uid} {label[:60]}")
        self._ack(ctx.cb_id)
        key = "rq_approved_admin" if approved else "rq_rejected_admin"
        admin = self._person(ctx.user_id)
        self._rq_update_admins(req, key, skip=(ctx.chat_id, ctx.msg_id), admin=admin)
        if from_list:
            text, markup = self.render_requests_list()
            self._update_msg(ctx.chat_id, ctx.msg_id, text, reply_markup=markup)
        else:
            self._update_msg(ctx.chat_id, ctx.msg_id, self._tr.t(key, admin=admin, who=self._person(uid), label=escape_html(label)))
        if not approved:
            self._rq_tell_user(uid, "rq_rejected_user", label)
            return
        # The person hears "approved" once the admin really added it (preadd: _finish_request).
        request = {"rid": rid, "uid": uid, "label": label}
        if req.get("kind") == "file":
            self._handle_torrent_document(ctx.chat_id, uid, {"file_id": req.get("file_id"),
                                                             "file_name": req.get("filename") or "file.torrent"},
                                          approved=True, request=request)
        elif req.get("links"):
            self._open_preadd_for_links(ctx.chat_id, uid, list(req["links"]), approved=True, request=request)

    def _finish_request(self, item: dict[str, Any], added: bool | None) -> None:
        """Called by the add dialog of an approved request: added (True), failed (False), cancelled (None)."""
        request = item.get("request")
        if not isinstance(request, dict):
            return
        key = {True: "rq_approved_user", False: "rq_failed_user", None: "rq_rejected_user"}[added]
        self._rq_tell_user(int(request.get("uid") or 0), key, str(request.get("label") or "?"))

    def cancel_own_request(self, user_id: int, rid: str) -> bool:
        """The person withdraws a waiting request (/me); the admins' copies say so."""
        req = add_requests.close(self._state, rid, user_id=user_id)
        if req is None:
            return False
        self._rq_update_admins(req, "rq_cancelled_admin")
        return True

    def expire_requests(self) -> int:
        """Requests nobody answered within a week: tell the person and update the admins' copies."""
        old = add_requests.expire(self._state)
        for _rid, req in old:
            self._rq_update_admins(req, "rq_expired_admin")
            self._rq_tell_user(int(req.get("uid") or 0), "rq_expired_user", str(req.get("label") or "?"))
        return len(old)
