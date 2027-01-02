"""Critical buttons of the chat for people who confirm with their password ("one password", core/security.py).

A password does not belong in a chat. The button is answered with one that opens the Mini App; there the finger or
the password is checked and the action goes on in the chat, on the message that asked for it."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from core.notify_buttons import app_url
from handlers.router_parts.base import RouterContext
from telegram.client import escape_html

WAIT_SEC = 600.0


@dataclass
class Waiting:
    user_id: int
    prompt_id: int
    what: str                       # the button that was pressed, as plain text
    run: Callable[[int], None]      # gets the message the prompt is on
    token: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    until: float = field(default_factory=lambda: time.monotonic() + WAIT_SEC)


def label_of(cb: dict[str, Any]) -> str:
    """The text of the button that was pressed."""
    markup = (cb.get("message") or {}).get("reply_markup") or {}
    return next((str(b.get("text") or "") for row in markup.get("inline_keyboard") or [] for b in row if b.get("callback_data") == cb.get("data")), "")


class ConfirmMixin(RouterContext):
    """At most one action per chat waits; any other button there drops it, as it drops a PIN prompt."""

    def _waits(self) -> dict[int, Waiting]:
        found: dict[int, Waiting] = self.__dict__.setdefault("_waiting", {})
        return found

    def _confirm_in_app(self, chat_id: int, msg_id: int, user_id: int, what: str, cancel: str, run: Callable[[int], None]) -> bool:
        """Ask in the Mini App. False when this chat has to ask for the PIN itself."""
        if not self._pin.by_password(user_id):
            return False
        url = app_url() if chat_id > 0 else ""   # Telegram allows Mini App buttons in private chats only
        if not url:
            if self._pin.enabled:
                return False
            self._update_msg(chat_id, msg_id, self._tr.t("pw_no_app"), reply_markup={"inline_keyboard": [[self._btn_cancel(cancel)]]})
            return True
        row = Waiting(user_id, msg_id, what, run)
        text = self._tr.t("pw_prompt", what=escape_html(what) or "?")
        markup = {"inline_keyboard": [[{"text": f"🔓 {self._tr.t('btn_pw_confirm')}", "web_app": {"url": f"{url}?p=ok-{row.token}"}, "style": "success"}],
                                      [self._btn_cancel(cancel)]]}
        row.prompt_id = int(self._update_msg(chat_id, msg_id, text, reply_markup=markup) or msg_id)
        with self._lock:
            self._waits()[chat_id] = row
        self._arm_input(chat_id, user_id, "pw_app", row.prompt_id, {})   # a password typed here anyway is deleted
        return True

    def _waiting_for(self, user_id: int, token: str) -> tuple[int, Waiting] | None:
        with self._lock:
            return next(((chat, w) for chat, w in self._waits().items()
                         if w.user_id == user_id and secrets.compare_digest(w.token.encode(), token.encode("utf-8", "replace")) and w.until > time.monotonic()), None)

    def _confirmed(self, user_id: int, token: str) -> Callable[[], None] | None:
        """The action behind the confirmation, which is used up by this; None when it has gone."""
        found = self._waiting_for(user_id, token)
        if found is None:
            return None
        chat_id, row = found
        with self._lock:
            if self._waits().get(chat_id) is not row:
                return None
            del self._waits()[chat_id]
            if (self._pending_inputs.get(chat_id) or {}).get("field") == "pw_app":
                del self._pending_inputs[chat_id]
        return lambda: row.run(row.prompt_id)

    def _drop_waiting(self, chat_id: int) -> None:
        with self._lock:
            self._waits().pop(chat_id, None)

    def _consume_password(self, chat_id: int, user_id: int, panel_msg_id: int, val: str) -> bool:
        """Something was written while the Mini App was to be opened. It has been deleted already."""
        if val.lower() in ("/cancel", "/iptal", "-"):
            self._drop_waiting(chat_id)
            text, markup = self._render_menu(is_admin=True)
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return True
        self._arm_input(chat_id, user_id, "pw_app", panel_msg_id, {})
        self._send_msg(chat_id, self._tr.t("pw_not_here"))
        return True
