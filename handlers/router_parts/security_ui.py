"""Security UI: private-chat filter, PIN gate and audit log panels."""

from __future__ import annotations

import contextlib
import re
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from core import notices
from core.audit_names import audit_area
from core.config import ConfigError
from core.notify_buttons import app_rows
from core.security import hash_pin, is_valid_pin_format
from handlers.router_parts.base import PIN_REPLAY_PREFIX
from handlers.router_parts.confirm import ConfirmMixin, label_of
from telegram.client import TelegramError, escape_html

# A replay whose background work never ended (a cancelled job) is forgotten after this long.
_REPLAY_MAX_AGE_SEC = 3600.0


class PinReplays:
    """Actions that run again after a correct PIN (v2.32.1).

    The button press was answered when the PIN was asked, so the action's own notices (toasts and
    alerts, including qBittorrent errors) can no longer be shown on it. While the action runs again
    they are kept here, and its message is watched. When the action and the background jobs it started
    are over and the message was left as it was, the message shows the last notice (an alert first),
    or "done", so the PIN prompt never stays on the screen.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.entries: dict[str, dict[str, Any]] = {}
        self.local = threading.local()   # .key: the replay the current thread works for


class SecurityUIMixin(ConfirmMixin):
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

    # The panel each critical action lives on, so cancelling the PIN returns there, not to the main menu.
    _PIN_ORIGIN = {
        "up": "up:ck", "bk": "bk:m", "sv": "sv:ls", "op": "op:ck", "om": "om:m", "us": "us:m",
        "pf": "pf:m", "pc": "pc:m", "ab": "ab:m", "dk": "dk:m", "fm": "fm:rf", "su": "su:r", "fw": "fw:m",
    }

    def _pin_origin(self, parts: list[str] | None) -> str:
        """Where the ❌ on the PIN prompt should return to: the originating panel, else the main menu."""
        if not parts:
            return "mn:home"
        kind = parts[0]
        if kind == "cf":
            return "cf:pin" if len(parts) > 1 and parts[1] == "pin" else "cf:sec"
        return self._PIN_ORIGIN.get(kind, "mn:home")

    def _ask_pin(self, cb: dict[str, Any], cb_id: str, chat_id: int, msg_id: int, user_id: int,
                 parts: list[str] | None = None) -> None:
        locked = self._pin.locked_remaining_min(user_id)
        if locked:
            self._ack(cb_id, self._tr.t("pin_locked", minutes=locked), alert=True)
            return
        origin = self._pin_origin(parts)
        if self._confirm_in_app(chat_id, msg_id, user_id, label_of(cb), origin, lambda prompt: self._replay_after_pin(chat_id, prompt, cb)):
            self._ack(cb_id)
            return
        markup = {"inline_keyboard": [[self._btn_cancel(origin)]]}
        prompt_id = self._update_msg(chat_id, msg_id, self._tr.t("pin_prompt"), reply_markup=markup)
        self._arm_pin(chat_id, user_id, int(prompt_id or msg_id), cb)
        self._ack(cb_id)

    def _arm_pin(self, chat_id: int, user_id: int, prompt_id: int, cb: dict[str, Any]) -> None:
        """Wait for the PIN on the message that shows the prompt. The prompt can be a new message (the
        button was on an older message), so the action runs again on the prompt's message, not the old one."""
        replay = dict(cb, message=dict(cb.get("message") or {}, message_id=int(prompt_id)))
        self._arm_input(chat_id, user_id, "pin", int(prompt_id), {"cb": replay})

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
            self._pin.grant(user_id)  # the admin who sets the PIN stays unlocked right away
            if self._state is not None:
                self._state.set("pin_is_short", False)
            self._audit.record(user_id, "pin", "set")
            text, markup = self._render_pin_panel(self._tr.t("pin_set_ok"))
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return True

        status, num = self._pin.check(user_id, val, chat=True)
        cb = meta.get("cb")
        if status == "ok":
            self._audit.record(user_id, "pin", "ok")
            if isinstance(cb, dict):
                self._replay_after_pin(chat_id, panel_msg_id, cb)
            else:
                self._update_msg(chat_id, panel_msg_id, self._tr.t("pin_action_done"), reply_markup={"inline_keyboard": [[self._btn_home()]]})
            self._note_pin_length(chat_id, val)   # after the action, so its result stays where the prompt was
            return True
        if status == "wrong":
            self._audit.record(user_id, "pin", "wrong", f"left={num}")
            new_id = self._update_msg(chat_id, panel_msg_id, f"{self._tr.t('pin_wrong', left=num)}\n\n{self._tr.t('pin_prompt')}", reply_markup=cancel_mk)
            if isinstance(cb, dict):
                self._arm_pin(chat_id, user_id, int(new_id or panel_msg_id), cb)
            return True
        self._audit.record(user_id, "pin", "locked", f"min={num}")
        self._alert_pin_lockout(user_id, num)
        mk = {"inline_keyboard": [[self._btn_home()]]}
        self._update_msg(chat_id, panel_msg_id, self._tr.t("pin_locked", minutes=num), reply_markup=mk)
        return True

    # ---- Running the action again after a correct PIN (v2.32.1) ----

    def _pin_replays(self) -> PinReplays:
        book = self.__dict__.get("_pin_replay_book")
        if book is None:
            book = self.__dict__.setdefault("_pin_replay_book", PinReplays())
        return book

    def _replay_after_pin(self, chat_id: int, prompt_id: int, cb: dict[str, Any]) -> None:
        """Run the button's action now that the PIN is right, on the prompt's message.

        The prompt is replaced at once ("PIN accepted, working…"), so it disappears even when the action
        is slow or fails. Whatever the action shows next replaces that text; if it shows nothing on the
        message (it only had a notice for the button, or it failed), _replay_release shows the notice.
        """
        target = int(prompt_id)
        try:
            target = int(self._update_msg(chat_id, prompt_id, self._tr.t("pin_ok_working")) or prompt_id)
        except TelegramError as exc:
            self._logger.warning("Could not replace the PIN prompt: %s", exc)
        key = self._replay_begin(chat_id, target, "pin")
        replay = dict(cb, id=key, message=dict(cb.get("message") or {}, message_id=target))
        with self._replay_scope(key):
            try:
                self._handle_callback(replay)
            except Exception as exc:   # shown on the message instead of being lost with the answered button
                self._logger.exception("The action confirmed with the PIN failed: %s", exc)
                error = escape_html(str(exc)[:200] or type(exc).__name__)
                # shown even if the action had already edited the message (that edit may be what failed)
                self._replay_note(key, self._tr.t("bg_failed", error=error), alert=True, is_html=True, failed=True)

    def _replay_begin(self, chat_id: int, msg_id: int, mode: str) -> str:
        """Start watching a message. mode "pin": an action running again after the PIN (its key is also
        its callback id); "nw": a notification button that opened a new "⏳" message; "watch": only note
        whether the message is changed (see _replay_forget)."""
        key = f"{PIN_REPLAY_PREFIX if mode == 'pin' else mode + ':'}{uuid.uuid4().hex[:12]}"
        book = self._pin_replays()
        now = time.monotonic()
        with book.lock:
            for old in [k for k, e in book.entries.items() if now - e["at"] > _REPLAY_MAX_AGE_SEC]:
                book.entries.pop(old, None)
            book.entries[key] = {"chat": int(chat_id), "msg": int(msg_id), "mode": mode, "touched": False,
                                 "notes": [], "pending": 1, "at": now}
        return key

    def _replay_forget(self, key: str) -> bool:
        """Stop watching a message started with mode "watch"; True if it was edited, replaced or deleted."""
        book = self._pin_replays()
        with book.lock:
            entry = book.entries.pop(key, None)
        return bool(entry and entry["touched"])

    def _replay_note(self, cb_id: str, text: str | None, alert: bool = False, is_html: bool = False, failed: bool = False) -> None:
        """Keep a notice the action meant for its (already answered) button."""
        if not text:
            return
        book = self._pin_replays()
        with book.lock:
            entry = book.entries.get(cb_id)
            if entry is not None:
                entry["notes"].append((str(text) if is_html else escape_html(str(text)), bool(alert)))
                if failed:
                    entry["touched"] = False
                    entry["failed"] = True

    def _replay_touch(self, chat_id: int, msg_id: int) -> None:
        """The message was edited, replaced or deleted: the action showed its own result there."""
        book = self._pin_replays()
        if not book.entries:
            return
        with book.lock:
            for entry in book.entries.values():
                if entry["chat"] == chat_id and entry["msg"] == msg_id and not entry.get("failed"):
                    entry["touched"] = True

    def _replay_hold(self) -> str | None:
        """Called when a background job is prepared: the replay waits for the job as well."""
        book = self._pin_replays()
        key = getattr(book.local, "key", None)
        if key is None:
            return None
        with book.lock:
            entry = book.entries.get(key)
            if entry is None:
                return None
            entry["pending"] += 1
        return str(key)

    @contextlib.contextmanager
    def _replay_scope(self, key: str | None) -> Iterator[None]:
        """Run a part of a replay (the action itself or one of its background jobs) on this thread."""
        if key is None:
            yield
            return
        book = self._pin_replays()
        prev = getattr(book.local, "key", None)
        book.local.key = key
        try:
            yield
        finally:
            book.local.key = prev
            self._replay_release(key)

    def _replay_release(self, key: str) -> None:
        book = self._pin_replays()
        with book.lock:
            entry = book.entries.get(key)
            if entry is None:
                return
            entry["pending"] -= 1
            if entry["pending"] > 0:
                return
            book.entries.pop(key, None)
        if entry["touched"]:
            return
        if entry["mode"] == "nw":
            # The button's own answer (a notice or an alert) was shown on the button; the empty "⏳" goes.
            self._delete_or_clear(entry["chat"], entry["msg"])
            return
        notes = entry["notes"]
        alerts = [text for text, alert in notes if alert]
        text = (alerts or [text for text, _ in notes])[-1] if notes else self._tr.t("pin_action_done")
        try:
            self._update_msg(entry["chat"], entry["msg"], text, reply_markup={"inline_keyboard": [[self._btn_home()]]})
        except TelegramError as exc:
            self._logger.warning("Could not show the result of the action confirmed with the PIN: %s", exc)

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
        key = "pw_lockout_alert" if self._pin.by_password(user_id) else "pin_lockout_alert"
        notices.LOG.add(self._tr.t(key, who=who, minutes=minutes), True, "audit")
        for admin_id in self._auth.list_admins():
            if int(admin_id) == int(user_id):
                continue
            with self._tr.for_user(admin_id):
                try:
                    self._send_msg(admin_id, self._tr.t(key, who=who, minutes=minutes))
                except TelegramError as exc:
                    self._logger.warning("Could not send the PIN lock-out alert to %s: %s", admin_id, exc)

    def _render_pin_panel(self, banner: str = "", back: str = "cf:sec") -> tuple[str, dict[str, Any]]:
        text = self._tr.t(
            "pin_panel_msg",
            status=self._tr.t("on_label" if self._pin.enabled else "off_label"),
            grace=self._pin.grace_minutes,
        )
        if self._pin.one:
            text += "\n\n" + self._tr.t("pw_panel_on")
        if self._pin.enabled and self._state is not None and self._state.get("pin_is_short"):
            text += "\n\n" + self._tr.t("pin_short_warning")
        if banner:
            text = f"{banner}\n\n{text}"
        rows: list[list[dict[str, str]]] = [[{"text": f"🔐 {self._tr.t('btn_pin_set')}", "callback_data": "cf:pin:set"}]]
        if self._pin.enabled:
            rows.append([{"text": f"🗑 {self._tr.t('btn_pin_remove')}", "callback_data": "cf:pin:rm"}])
        rows += app_rows(self._tr, "secure")
        rows.append([self._btn_back(back), self._btn_home()])
        return text, {"inline_keyboard": rows}

    def _person_name(self, uid: str) -> str:
        known = self.__dict__.get("_profiles", {}).get(int(uid), {}) if uid.lstrip("-").isdigit() else {}
        return str(known.get("first_name") or uid)

    def _render_audit_panel(self, back: str = "cf:c:sec") -> tuple[str, dict[str, Any]]:
        lines = self._audit.tail(15)
        if lines:
            compact = []
            for ln in reversed(lines):
                parts = [x.strip() for x in ln.split(" | ")]
                if len(parts) >= 4:
                    when = f"{parts[0][8:10]}.{parts[0][5:7]} {parts[0][11:16]}" if len(parts[0]) >= 16 else parts[0]
                    mark = "⚠️" if re.search(r"wrong|lock|block|unauth|den|refus|fail|error|reject", parts[3]) else "✅"
                    what = audit_area(self._tr, parts[2])
                    extra = " ".join(p for p in (parts[2].rsplit(":", 1)[-1] if ":" in parts[2] else parts[2], *parts[4:]) if p)
                    compact.append(f"{mark} <b>{escape_html(what)}</b> · {escape_html(self._person_name(parts[1].removeprefix('uid=')))} · {when}\n    <code>{escape_html(extra[:70])}</code>")
                else:
                    compact.append(escape_html(ln[:120]))
            body = "\n".join(compact)
            while len(body) > 3500:
                compact.pop()
                body = "\n".join(compact)
            text = f"{self._tr.t('audit_title', count=len(lines))}\n\n{body}"
        else:
            text = f"{self._tr.t('audit_title', count=0)}\n\n{self._tr.t('audit_empty')}"
        rows = [
            [{"text": f"⬇️ {self._tr.t('btn_audit_download')}", "callback_data": "cf:aud:dl"}],
            [self._btn_back(back), self._btn_refresh("cf:aud:rs" if back == "cf:sec" else "cf:aud:r"), self._btn_home()],
        ]
        return text, {"inline_keyboard": rows}

    def _send_audit_file(self, chat_id: int, cb_id: str) -> None:
        """Send the full audit log as a dated .log file (v2.36)."""
        text = self._audit.everything()   # tail() only reads the end of the file
        lines = [ln for ln in text.splitlines() if ln.strip()]
        content = text.encode("utf-8") or b"(empty)\n"
        fname = f"qBot_audit_{datetime.now().strftime('%Y-%m-%d_%H-%M')}.log"
        try:
            self._tg.send_document(chat_id=chat_id, filename=fname, content=content,
                                   caption=self._tr.t("audit_file_caption", count=len(lines)))
            self._ack(cb_id, self._tr.t("fm_sending"))
        except TelegramError as exc:
            self._ack(cb_id, str(exc)[:180], alert=True)
