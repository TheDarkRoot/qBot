"""PIN-protected Telegram terminal (v2.18.0): `sh:*` callbacks and command messages."""

from __future__ import annotations

import threading
from typing import Any

from core.config import ConfigError
from core.formatters import fmt_num
from core.terminal import Result, Session, classify
from handlers.router_parts.base import RouterContext
from telegram.client import TelegramError, escape_html

_IDLE_STEPS = (5, 10, 15)
_TIMEOUT_STEPS = (30, 60, 120, 300)
_EXIT_WORDS = ("/exit", "/quit", "/kapat", "exit", "logout")
_INLINE_LIMIT = 3300


def _next_step(steps: tuple[int, ...] | list[int], current: int, fallback: int) -> int:
    """The value after `current` in a cycle of steps (or `fallback` when current is off the cycle)."""
    return steps[(steps.index(current) + 1) % len(steps)] if current in steps else fallback


class TerminalMixin(RouterContext):
    """Terminal panel, PIN-gated sessions, running commands and closing when idle."""

    def _term(self) -> Any:
        return getattr(self, "_terminal", None)

    # ---- status panel line ----
    def _dash_terminal_line(self) -> str | None:
        term = self._term()
        if term is None:
            return None
        if not term.enabled:
            return self._tr.t("sh_dash_disabled")
        sessions = term.open_sessions()
        if not sessions:
            return self._tr.t("sh_dash_closed")
        mins = max(1, term.remaining_sec(sessions[0]) // 60)
        return self._tr.t("sh_dash_open", minutes=mins)

    # ---- panels ----
    def _sh_kb_session(self) -> dict[str, Any]:
        t = self._tr.t
        return {"inline_keyboard": [[
            {"text": f"🔚 {t('btn_sh_close')}", "callback_data": "sh:x"},
            {"text": f"⌨️ {t('btn_terminal')}", "callback_data": "sh:m"},
        ]]}

    def _render_terminal_panel(self, chat_id: int, user_id: int, banner: str = "") -> tuple[str, dict[str, Any]]:
        t = self._tr.t
        term = self._term()
        home = [self._btn_home()]
        rows: list[list[dict[str, str]]] = []
        sess = term.get(chat_id, user_id)
        if sess is not None and term.expired(sess):
            term.close(chat_id, user_id)
            sess = None
        if not term.enabled:
            text = t("sh_panel_disabled")
            if not self._pin.asks(user_id):
                text += "\n\n" + t("sh_need_pin")
                rows.append([{"text": f"🔐 {t('btn_pin')}", "callback_data": "cf:pin:sh"}])
            else:
                rows.append([{"text": f"✅ {t('btn_sh_enable')}", "callback_data": "sh:en"}])
        elif sess is not None:
            text = t("sh_panel_open", minutes=max(1, term.remaining_sec(sess) // 60), count=sess.count,
                     cwd=escape_html(sess.cwd), timeout=term.timeout)
            if sess.busy:
                rows.append([{"text": f"⛔ {t('btn_sh_stop')}", "callback_data": "sh:k"}])
            rows.append([{"text": f"🔚 {t('btn_sh_close')}", "callback_data": "sh:x"}])
        else:
            text = t("sh_panel_closed", idle=term.idle_sec // 60, timeout=term.timeout)
            if self._pin.by_password(user_id):
                text += "\n\n" + t("pw_panel_on")
            rows.append([
                {"text": f"🔓 {t('btn_sh_open')}", "callback_data": "sh:o"},
                {"text": f"⛔ {t('btn_sh_disable')}", "callback_data": "sh:dis"},
            ])
            rows.append([
                {"text": f"⏱ {t('btn_sh_idle', minutes=term.idle_sec // 60)}", "callback_data": "sh:id"},
                {"text": f"⌛ {t('btn_sh_timeout', secs=term.timeout)}", "callback_data": "sh:tm"},
            ])
        if banner:
            text = f"{banner}\n\n{text}"
        rows.append([self._btn_refresh("sh:m")] + home)
        return text, {"inline_keyboard": rows}

    def _save_terminal(self, key: str, value: Any) -> str:
        try:
            self._settings.save({("terminal", key): value})
        except ConfigError as exc:
            return self._tr.t("settings_save_fail", error=escape_html(str(exc)[:180]))
        return self._tr.t("settings_saved")

    # ---- callback ----
    # Panel buttons that change a setting or the session and then redraw the panel with a banner.
    _SH_PANEL_ACTIONS: dict[str, str] = {
        "m": "_sh_act_show",
        "en": "_sh_act_enable",
        "dis": "_sh_act_disable",
        "id": "_sh_act_idle_step",
        "tm": "_sh_act_timeout_step",
        "x": "_sh_act_close",
    }

    def _handle_terminal_callback(self, cb: dict[str, Any], cb_id: str, chat_id: int, msg_id: int, user_id: int, parts: list[str]) -> None:
        term = self._term()
        if term is None:
            self._ack(cb_id)
            return
        sub = parts[1]
        chat_type = str(((cb.get("message") or {}).get("chat") or {}).get("type") or "private")
        if sub in ("o", "y") and chat_type != "private":
            self._ack(cb_id, self._tr.t("sh_private_only"), alert=True)
            return
        if sub == "o":
            self._sh_ask_pin(cb_id, chat_id, msg_id, user_id, term)
        elif sub == "k":
            self._sh_kill(cb_id, chat_id, user_id, term)
        elif sub in ("y", "n") and len(parts) >= 3:
            self._sh_confirm(cb_id, chat_id, msg_id, user_id, term, sub == "y", parts[2])
        elif sub in self._SH_PANEL_ACTIONS:
            banner = getattr(self, self._SH_PANEL_ACTIONS[sub])(cb_id, term, chat_id, user_id)
            if banner is None:  # refused: the query was already answered with an alert
                return
            text, markup = self._render_terminal_panel(chat_id, user_id, banner)
            self._update_msg(chat_id, msg_id, text, reply_markup=markup)
            self._ack(cb_id)
        else:
            self._ack(cb_id)

    def _sh_act_show(self, cb_id: str, term: Any, chat_id: int, user_id: int) -> str | None:
        return ""

    def _sh_act_enable(self, cb_id: str, term: Any, chat_id: int, user_id: int) -> str | None:
        if not self._pin.asks(user_id):  # the terminal is only offered behind a PIN or a password
            self._ack(cb_id, self._tr.t("sh_need_pin_short"), alert=True)
            return None
        banner = self._save_terminal("enabled", True)
        self._audit.record(user_id, "sh:enable", "ok")
        return banner

    def _sh_act_disable(self, cb_id: str, term: Any, chat_id: int, user_id: int) -> str | None:
        closed = term.close_all()
        banner = self._save_terminal("enabled", False)
        self._audit.record(user_id, "sh:disable", "ok", f"closed={closed}")
        return banner

    def _sh_act_idle_step(self, cb_id: str, term: Any, chat_id: int, user_id: int) -> str | None:
        return self._save_terminal("idle_minutes", _next_step(_IDLE_STEPS, term.idle_sec // 60, _IDLE_STEPS[0]))

    def _sh_act_timeout_step(self, cb_id: str, term: Any, chat_id: int, user_id: int) -> str | None:
        return self._save_terminal("command_timeout", _next_step(_TIMEOUT_STEPS, term.timeout, 60))

    def _sh_act_close(self, cb_id: str, term: Any, chat_id: int, user_id: int) -> str | None:
        if term.close(chat_id, user_id) is None:
            return ""
        self._audit.record(user_id, "sh:close", "manual")
        return self._tr.t("sh_closed")

    def _sh_ask_pin(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, term: Any) -> None:
        if not term.enabled or not self._pin.asks(user_id):
            self._ack(cb_id, self._tr.t("sh_need_pin_short"), alert=True)
            return
        locked = self._pin.locked_remaining_min(user_id)
        if locked:
            self._ack(cb_id, self._tr.t("pin_locked", minutes=locked), alert=True)
            return
        if self._confirm_in_app(chat_id, msg_id, user_id, f"⌨️ {self._tr.t('btn_terminal')}", "sh:m", lambda prompt: self._sh_open_here(chat_id, user_id, prompt)):
            self._ack(cb_id)
            return
        prompt_id = self._update_msg(chat_id, msg_id, self._tr.t("sh_pin_prompt"), reply_markup={"inline_keyboard": [[self._btn_cancel("sh:m")]]})
        self._arm_input(chat_id, user_id, "sh_pin", int(prompt_id or msg_id), {})   # the prompt may be a new message
        self._ack(cb_id)

    def _sh_kill(self, cb_id: str, chat_id: int, user_id: int, term: Any) -> None:
        sess = term.get(chat_id, user_id)
        stopped = bool(sess and term.kill(sess))
        self._ack(cb_id, self._tr.t("sh_stopped") if stopped else self._tr.t("sh_nothing_running"))
        if stopped:
            self._audit.record(user_id, "sh:kill", "ok")

    def _sh_confirm(self, cb_id: str, chat_id: int, msg_id: int, user_id: int, term: Any, run: bool, token: str) -> None:
        """Answer to the "dangerous command" question: run it (y) or drop it (n)."""
        sess = term.get(chat_id, user_id)
        cmd = None if sess is None or term.expired(sess) else term.pop_pending(sess, token)
        if cmd is None:
            self._ack(cb_id, self._tr.t("sh_session_gone"), alert=True)
            return
        if not run:
            self._audit.record(user_id, "sh:danger", "cancelled", cmd[:200])
            self._update_msg(chat_id, msg_id, self._tr.t("sh_cancelled", cmd=escape_html(cmd[:300])), reply_markup=self._sh_kb_session())
            self._ack(cb_id)
            return
        self._audit.record(user_id, "sh:danger", "confirmed", cmd[:200])
        self._ack(cb_id)
        self._sh_start(sess, cmd, msg_id)

    # ---- PIN ----
    def _sh_open_here(self, chat_id: int, user_id: int, panel_msg_id: int) -> None:
        """The person has just proved themselves: start a session and show its panel."""
        term = self._term()
        banner = ""
        if term.enabled:   # it may have been switched off while the prompt was open
            sess = term.open(chat_id, user_id)
            self._audit.record(user_id, "sh:open", "ok")
            self._sh_watch_start(sess)
            banner = self._tr.t("sh_opened")
        text, markup = self._render_terminal_panel(chat_id, user_id, banner)
        self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)

    def _consume_terminal_pin(self, chat_id: int, user_id: int, panel_msg_id: int, val: str) -> bool:
        t = self._tr.t
        term = self._term()
        if val.lower() in ("/cancel", "/iptal", "-"):
            text, markup = self._render_terminal_panel(chat_id, user_id)
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return True
        if not term.enabled:   # switched off while the prompt was open: show the panel, not the prompt
            text, markup = self._render_terminal_panel(chat_id, user_id)
            self._update_msg(chat_id, panel_msg_id, text, reply_markup=markup)
            return True
        status, num = self._pin.check(user_id, val, chat=True)
        if status == "ok":
            self._sh_open_here(chat_id, user_id, panel_msg_id)
            self._note_pin_length(chat_id, val)   # after the panel, so the panel stays where the prompt was
            return True
        cancel_mk = {"inline_keyboard": [[self._btn_cancel("sh:m")]]}
        if status == "wrong":
            self._audit.record(user_id, "sh:open", "wrong_pin", f"left={num}")
            new_id = self._update_msg(chat_id, panel_msg_id, f"{t('pin_wrong', left=num)}\n\n{t('sh_pin_prompt')}", reply_markup=cancel_mk)
            self._arm_input(chat_id, user_id, "sh_pin", int(new_id or panel_msg_id), {})
            return True
        self._audit.record(user_id, "sh:open", "locked", f"min={num}")
        self._alert_pin_lockout(user_id, num)
        mk = {"inline_keyboard": [[self._btn_home()]]}
        self._update_msg(chat_id, panel_msg_id, t("pin_locked", minutes=num), reply_markup=mk)
        return True

    def _sh_spawn(self, fn: Any, *args: Any) -> None:
        """Commands and the idle watcher can take long: a separate thread so the worker pool is not blocked."""
        def _safe() -> None:
            try:
                fn(*args)
            except Exception as exc:  # is parcacigi sessizce olmesin
                self._logger.exception("Terminal task %s failed: %s", fn.__name__, exc)
        threading.Thread(target=self._lang_bound(_safe), name=f"qbot-{fn.__name__}", daemon=True).start()

    # ---- idle shutdown ----
    def _sh_watch_start(self, sess: Session) -> None:
        self._sh_spawn(self._sh_watch, sess)

    def _sh_watch(self, sess: Session) -> None:
        term = self._term()
        stop = getattr(self, "_shutdown_event", None) or threading.Event()
        while not stop.wait(min(20.0, max(1.0, term.remaining_sec(sess) + 1.0))):
            if term.get(sess.chat_id, sess.user_id) is not sess:
                return
            if term.expired(sess):
                term.close(sess.chat_id, sess.user_id)
                self._audit.record(sess.user_id, "sh:close", "idle")
                try:
                    self._send_msg(sess.chat_id, self._tr.t("sh_idle_closed", minutes=term.idle_sec // 60),
                                   reply_markup={"inline_keyboard": [[{"text": f"⌨️ {self._tr.t('btn_terminal')}", "callback_data": "sh:m"}]]})
                except TelegramError:
                    pass
                return

    # ---- command messages ----
    def _terminal_take_message(self, msg: dict[str, Any], chat_id: int, user_id: int, msg_id: Any, text: str) -> bool:
        """Treat the text as a command when a session is open. True: the message belonged to the terminal."""
        term = self._term()
        if term is None:
            return False
        sess = term.get(chat_id, user_id)
        if sess is None:
            return False
        t = self._tr.t
        chat_type = str((msg.get("chat") or {}).get("type") or "private")
        first = text.split()[0] if text.split() else ""
        is_bot_cmd = first.startswith("/") and "/" not in first[1:]
        if chat_type != "private" or not term.enabled:
            term.close(chat_id, user_id)
            return False
        if is_bot_cmd and first.split("@")[0].lower() not in _EXIT_WORDS:
            return False  # /menu, /status ... work as usual; the session stays open
        self._sh_delete(chat_id, msg_id)
        if term.expired(sess):
            term.close(chat_id, user_id)
            self._audit.record(user_id, "sh:close", "idle")
            self._send_msg(chat_id, t("sh_expired_not_run"), reply_markup={"inline_keyboard": [[{"text": f"⌨️ {t('btn_terminal')}", "callback_data": "sh:m"}]]})
            return True
        if first.split("@")[0].lower() in _EXIT_WORDS:
            term.close(chat_id, user_id)
            self._audit.record(user_id, "sh:close", "manual")
            self._send_msg(chat_id, t("sh_closed"))
            return True
        if sess.busy:
            self._send_msg(chat_id, t("sh_busy"), reply_markup={"inline_keyboard": [[{"text": f"⛔ {t('btn_sh_stop')}", "callback_data": "sh:k"}]]})
            return True
        kind, hint = classify(text)
        if kind == "empty":
            return True
        if kind == "interactive":
            self._audit.record(user_id, "sh:blocked", "interactive", text[:200])
            msg_text = t("sh_interactive", cmd=escape_html(text[:200]))
            if hint:
                msg_text += "\n" + t("sh_try_instead", cmd=escape_html(hint))
            self._send_msg(chat_id, msg_text, reply_markup=self._sh_kb_session())
            term.touch(sess)
            return True
        if kind == "danger":
            token = term.add_pending(sess, text)
            term.touch(sess)
            markup = {"inline_keyboard": [
                [{"text": f"⚠️ {t('btn_sh_run_anyway')}", "callback_data": f"sh:y:{token}"}],
                [{"text": "❌", "callback_data": f"sh:n:{token}"}],
            ]}
            self._send_msg(chat_id, t("sh_danger_confirm", cmd=escape_html(text[:500])), reply_markup=markup)
            return True
        self._sh_start(sess, text, None)
        return True

    def _sh_delete(self, chat_id: int, msg_id: Any) -> None:
        if not msg_id:
            return
        try:
            self._tg.delete_message(chat_id, int(msg_id))
        except (TelegramError, ValueError):
            pass

    def _sh_start(self, sess: Session, cmd: str, msg_id: int | None) -> None:
        t = self._tr.t
        header = self._sh_header(sess.cwd, cmd)
        running_kb = {"inline_keyboard": [[{"text": f"⛔ {t('btn_sh_stop')}", "callback_data": "sh:k"}]]}
        running = f"{header}\n⏳ {t('sh_running')}"
        if msg_id:
            self._update_msg(sess.chat_id, msg_id, running, reply_markup=running_kb)
        else:
            msg_id = self._send_msg(sess.chat_id, running, reply_markup=running_kb)
        self._sh_spawn(self._sh_run_bg, sess, cmd, msg_id, header)

    @staticmethod
    def _sh_header(cwd: str, cmd: str) -> str:
        return f"<b>{escape_html(cwd)} $</b> <code>{escape_html(cmd[:500])}</code>"

    def _sh_run_bg(self, sess: Session, cmd: str, msg_id: int, header: str) -> None:
        term = self._term()
        try:
            res = term.run(sess, cmd)
        except OSError as exc:
            res = Result(127, str(exc), 0.0, cwd=sess.cwd)
        self._audit.record(sess.user_id, "sh:run", f"rc={res.rc}{' timeout' if res.timed_out else ''}{' killed' if res.killed else ''}", cmd[:200])
        self._sh_deliver(sess.chat_id, msg_id, header, cmd, res)

    def _sh_deliver(self, chat_id: int, msg_id: int, header: str, cmd: str, res: Result) -> None:
        t = self._tr.t
        out = res.output.rstrip("\n")
        notes: list[str] = []
        if res.timed_out:
            notes.append(t("sh_timed_out", secs=self._term().timeout))
        if res.killed:
            notes.append(t("sh_was_stopped"))
        if res.truncated:
            notes.append(t("sh_read_cap"))
        escaped = escape_html(out)
        send_file = len(escaped) > _INLINE_LIMIT
        if send_file:
            tail = out[-2500:]
            body = f"<pre>…\n{escape_html(tail)}</pre>"
            notes.append(t("sh_full_as_file"))
        elif out:
            body = f"<pre>{escaped}</pre>"
        else:
            body = f"<i>{t('sh_no_output')}</i>"
        icon = "✅" if res.rc == 0 and not res.timed_out else "⚠️"
        footer = f"{icon} " + t("sh_footer", rc=res.rc, secs=fmt_num(res.secs, 1), cwd=escape_html(res.cwd))
        text = "\n".join([header, body, footer] + [f"<i>{n}</i>" for n in notes])
        try:
            self._update_msg(chat_id, msg_id, text, reply_markup=self._sh_kb_session())
        except TelegramError:
            self._send_msg(chat_id, text, reply_markup=self._sh_kb_session())
        if send_file:
            content = f"$ {cmd}\n\n{out}\n\n[rc={res.rc}]\n".encode()
            res_doc = self._tg.send_document(chat_id=chat_id, filename="qbot_terminal.txt", content=content,
                                             caption=escape_html(f"$ {cmd[:150]}"))
            if isinstance(res_doc, dict) and res_doc.get("message_id"):
                self._track_msg(chat_id, int(res_doc["message_id"]))
