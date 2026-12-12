"""Security UI: private-chat filter, PIN gate and audit log panels."""

from __future__ import annotations

import time
from typing import Any

from core.config import ConfigError
from core.security import hash_pin, is_valid_pin_format
from handlers.router_parts.base import RouterContext
from telegram.client import TelegramError, escape_html


class SecurityUIMixin(RouterContext):
    """Security UI: private-chat filter, PIN gate and audit log panels."""


    def _chat_allowed(self, chat: Any) -> bool:
        """Default: private chats only. Groups are enabled with telegram.allow_groups in the config."""
        if self._allow_groups:
            return True
        chat_type = str((chat or {}).get("type") or "private") if isinstance(chat, dict) else "private"
        return chat_type == "private"

    # ---- PIN and audit log (v2.8.0) ----

    def _arm_input(self, chat_id: int, user_id: int, field: str, msg_id: int, meta: dict[str, Any]) -> None:
        with self._lock:
            self._pending_inputs[chat_id] = {
                "user_id": user_id,
                "field": field,
                "msg_id": msg_id,
                "meta": meta,
                "created_at": time.monotonic(),
            }

    def _ask_pin(self, cb: dict[str, Any], cb_id: str, chat_id: int, msg_id: int, user_id: int) -> None:
        locked = self._pin.locked_remaining_min(user_id)
        if locked:
            self._ack(cb_id, self._tr.t("pin_locked", minutes=locked), alert=True)
            return
        self._arm_input(chat_id, user_id, "pin", msg_id, {"cb": cb})
        markup = {"inline_keyboard": [[self._btn_cancel("mn:home")]]}
        self._update_msg(chat_id, msg_id, self._tr.t("pin_prompt"), reply_markup=markup)
        self._ack(cb_id)

    def _consume_pin_input(
        self, chat_id: int, user_id: int, field: str, panel_msg_id: int, val: str, meta: dict[str, Any]
    ) -> bool:
        cancel_mk = {"inline_keyboard": [[self._btn_cancel("mn:home" if field == "pin" else "cf:pin")]]}
        if val.lower() in ("/cancel", "/iptal", "-"):
            if field == "pin":
                text, markup = self._render_menu(is_admin=True)
            else:
                text, markup = self._render_pin_panel()
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return True

        if field == "pinset":
            if not is_valid_pin_format(val):
                self._arm_input(chat_id, user_id, "pinset", panel_msg_id, meta)
                self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('pin_invalid_format')}\n\n{self._tr.t('pin_set_prompt')}", reply_markup=cancel_mk)
                return True
            new_hash = hash_pin(val)
            try:
                self._settings.save({("security", "pin_hash"): new_hash})
            except ConfigError as exc:
                self._send_msg(chat_id, self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180])))
                return True
            self._pin.check(user_id, val)  # the admin who sets the PIN stays unlocked right away
            if self._state is not None:
                self._state.set("pin_is_short", False)
            self._audit.record(user_id, "pin", "set")
            text, markup = self._render_pin_panel(self._tr.t("pin_set_ok"))
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return True

        status, num = self._pin.check(user_id, val)
        if status == "ok":
            self._audit.record(user_id, "pin", "ok")
            self._note_pin_length(chat_id, val)
            cb = meta.get("cb")
            if isinstance(cb, dict):
                self._handle_callback(cb)
            return True
        if status == "wrong":
            self._audit.record(user_id, "pin", "wrong", f"left={num}")
            self._arm_input(chat_id, user_id, "pin", panel_msg_id, meta)
            self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('pin_wrong', left=num)}\n\n{self._tr.t('pin_prompt')}", reply_markup=cancel_mk)
            return True
        self._audit.record(user_id, "pin", "locked", f"min={num}")
        self._alert_pin_lockout(user_id, num)
        mk = {"inline_keyboard": [[self._btn_home()]]}
        self._update_msg(chat_id, panel_msg_id, self._tr.t("pin_locked", minutes=num), reply_markup=mk)
        return True

    # A PIN saved by a version before 2.29 may be 4-5 digits long; it keeps working, but the owner is
    # reminded (at most once a week) and the PIN panel shows a warning until a longer one is set.
    PIN_SHORT_HINT_EVERY_SEC = 7 * 86400

    def _note_pin_length(self, chat_id: int, pin: str) -> None:
        if self._state is None or len(str(pin)) >= 6:
            return
        self._state.set("pin_is_short", True)
        last = float(self._state.get("pin_short_hint_at") or 0)
        if time.time() - last < self.PIN_SHORT_HINT_EVERY_SEC:
            return
        self._state.set("pin_short_hint_at", time.time())
        try:
            self._send_msg(chat_id, self._tr.t("pin_short_hint", digits=len(str(pin))))
        except TelegramError as exc:
            self._logger.warning("Could not send the short PIN hint: %s", exc)

    def _alert_pin_lockout(self, user_id: int, minutes: int) -> None:
        """Security notice to the other admins: someone entered the wrong PIN too often."""
        prof = self.__dict__.get("_profiles", {}).get(int(user_id), {})
        name = " ".join(x for x in (prof.get("first_name"), prof.get("last_name")) if x)
        who = f"{escape_html(name)} (<code>{int(user_id)}</code>)" if name else f"<code>{int(user_id)}</code>"
        for admin_id in self._auth.list_admins():
            if int(admin_id) == int(user_id):
                continue
            with self._tr.for_user(admin_id):
                try:
                    self._send_msg(admin_id, self._tr.t("pin_lockout_alert", who=who, minutes=minutes))
                except TelegramError as exc:
                    self._logger.warning("Could not send the PIN lock-out alert to %s: %s", admin_id, exc)

    def _render_pin_panel(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        text = self._tr.t(
            "pin_panel_msg",
            status=self._tr.t("on_label" if self._pin.enabled else "off_label"),
            grace=self._pin.grace_minutes,
        )
        if self._pin.enabled and self._state is not None and self._state.get("pin_is_short"):
            text += "\n\n" + self._tr.t("pin_short_warning")
        if banner:
            text = f"{banner}\n\n{text}"
        rows: list[list[dict[str, str]]] = [[{"text": f"🔐 {self._tr.t('btn_pin_set')}", "callback_data": "cf:pin:set"}]]
        if self._pin.enabled:
            rows.append([{"text": f"🗑 {self._tr.t('btn_pin_remove')}", "callback_data": "cf:pin:rm"}])
        rows.append([{"text": f"📜 {self._tr.t('btn_audit')}", "callback_data": "cf:aud"}])
        rows.append([self._btn_back("cf:c:sec"), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _render_audit_panel(self) -> tuple[str, dict[str, Any]]:
        lines = self._audit.tail(15)
        if lines:
            compact = []
            for ln in reversed(lines):
                parts = [x.strip() for x in ln.split("|")]
                if len(parts) >= 4:
                    ts = parts[0][5:16] if len(parts[0]) >= 16 else parts[0]
                    compact.append(" ".join([ts] + parts[1:]))
                else:
                    compact.append(ln)
            body = "<pre>" + escape_html("\n".join(compact))[:3500] + "</pre>"
            text = f"{self._tr.t('audit_title', count=len(lines))}\n\n{body}"
        else:
            text = f"{self._tr.t('audit_title', count=0)}\n\n{self._tr.t('audit_empty')}"
        rows = [[
            self._btn_back("cf:c:sec"),
            self._btn_refresh("cf:aud:r"),
            self._btn_home(),
        ]]
        return text, {"inline_keyboard": rows}
