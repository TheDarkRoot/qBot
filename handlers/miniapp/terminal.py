"""Mini App: the terminal. The rules of the chat terminal hold here too: off by default, a PIN for every
session, a question before dangerous commands, no interactive programs, a time limit and closing when idle.

The page has its own session (chat id 0), so opening it never turns chat messages into commands.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core.auth import Role
from core.miniapp_auth import AppSession
from core.terminal import Result, Session, classify, clean_output, complete
from handlers.miniapp.base import SHARE_TTL_SEC, ApiError, Args, Reply, Routes, SectionBase
from handlers.router_parts.terminal import _IDLE_STEPS, _TIMEOUT_STEPS

if TYPE_CHECKING:
    from core.terminal import TerminalManager
    from handlers.router import BotRouter

APP_CHAT = 0
MAX_CMD = 4000
SHOW_CAP = 60_000         # characters of one answer sent to the page; the rest is behind a link
KEEP_CAP = 400_000        # characters kept for one session (router memory)
MAX_ENTRIES = 60
_EXIT = {"exit", "logout", "quit"}


@dataclass
class Screen:
    """What one terminal session has shown so far."""

    sess: Session
    sid: int
    entries: list[dict[str, Any]] = field(default_factory=list)
    next_id: int = 1
    cmd: str = ""             # the running command, "" when none
    started: float = 0.0


class TerminalSection(SectionBase):
    ROUTES: Routes = {
        ("GET", "term"): (Role.ADMIN, "_term_view"),
        ("GET", "termout"): (Role.ADMIN, "_term_output"),
        ("POST", "term"): (Role.ADMIN, "_term_action"),
    }

    def __init__(self, router: BotRouter) -> None:
        super().__init__(router)
        self._screens: dict[int, Screen] = {}
        self._screen_no = 0

    @property
    def _terminal(self) -> TerminalManager:
        return self._r._terminal

    def _screen(self, uid: int) -> Screen | None:
        """The open session of this person; an idle one is closed here (nothing runs in it by then)."""
        screen = self._screens.get(uid)
        if screen is None:
            return None
        term = self._terminal
        if term.get(APP_CHAT, uid) is not screen.sess or not term.enabled:
            self._screens.pop(uid, None)
            return None
        if not screen.cmd and term.expired(screen.sess):
            term.close(APP_CHAT, uid)
            self._screens.pop(uid, None)
            self._r._audit.record(uid, "sh:close", "idle", "app")
            return None
        return screen

    def _need_screen(self, uid: int) -> Screen:
        screen = self._screen(uid)
        if screen is None:
            raise ApiError(409, "term_closed")
        return screen

    # ---- view ----

    def _term_view(self, sess: AppSession, role: Role, args: Args) -> Reply:
        term, screen = self._terminal, self._screen(sess.uid)
        out: Reply = {"enabled": term.enabled, "pin": self._r._pin.asks(sess.uid), "pw": self._r._pin.by_password(sess.uid), "idle": term.idle_sec // 60, "timeout": term.timeout,
                      "idle_steps": _IDLE_STEPS, "timeout_steps": _TIMEOUT_STEPS, "open": screen is not None}
        if screen is None or args.get("brief"):
            return out
        after = int(args["after"]) if str(args.get("after") or "").isdigit() and args.get("sid") == str(screen.sid) else 0
        with self._lock:
            entries = [self._shown(e) for e in screen.entries if e["id"] > after]
            cmd, started, live = screen.cmd, screen.started, screen.sess.live
            text = clean_output(bytes(live[-SHOW_CAP:])) if live is not None else ""
        return {**out, "sid": screen.sid, "cwd": screen.sess.cwd, "left": term.remaining_sec(screen.sess), "entries": entries,
                "run": {"cmd": cmd, "secs": int(time.monotonic() - started), "out": text} if cmd else None}

    @staticmethod
    def _shown(entry: dict[str, Any]) -> dict[str, Any]:
        out = entry["out"]
        return {**entry, "out": out[-SHOW_CAP:], "cut": len(out) > SHOW_CAP}

    def _term_output(self, sess: AppSession, role: Role, args: Args) -> Reply:
        """A link to the whole output of one command, for saving it as a file."""
        entry = next((e for e in self._need_screen(sess.uid).entries if str(e["id"]) == args.get("id")), None)
        if entry is None:
            raise ApiError(404, "not_found")
        return {"url": self._share(f"$ {entry['cmd']}\n\n{entry['out']}\n\n[rc={entry['rc']}]\n", "qbot_terminal.txt"), "minutes": SHARE_TTL_SEC // 60}

    # ---- actions ----

    def _term_action(self, sess: AppSession, role: Role, args: Args) -> Reply:
        handler = {"enable": self._term_enable, "disable": self._term_disable, "set": self._term_set, "open": self._term_open,
                   "close": self._term_close, "run": self._term_run, "kill": self._term_kill, "tab": self._term_tab,
                   "clear": self._term_clear}.get(str(args.get("op") or ""))
        if handler is None:
            raise ApiError(400, "bad_request")
        return handler(sess, args) or {"ok": True}

    def _term_enable(self, sess: AppSession, args: Args) -> Reply | None:
        if not self._r._pin.asks(sess.uid):
            raise ApiError(409, "need_pin")
        self._need_pin(sess)
        self._store({("terminal", "enabled"): True})
        self._r._audit.record(sess.uid, "sh:enable", "ok", "app")
        return None

    def _term_disable(self, sess: AppSession, args: Args) -> Reply | None:
        closed = self._terminal.close_all()
        self._store({("terminal", "enabled"): False})
        self._r._audit.record(sess.uid, "sh:disable", "ok", f"app closed={closed}")
        return None

    def _term_set(self, sess: AppSession, args: Args) -> Reply | None:
        for key, name, steps in (("idle", "idle_minutes", _IDLE_STEPS), ("timeout", "command_timeout", _TIMEOUT_STEPS)):
            if key in args:
                if type(args[key]) is not int or args[key] not in steps:
                    raise ApiError(400, "bad_request")
                self._store({("terminal", name): args[key]})
        return None

    def _term_open(self, sess: AppSession, args: Args) -> Reply | None:
        """A PIN (or password, or finger) for every session, even inside the short window in which other actions do not ask."""
        if not self._terminal.enabled or not self._r._pin.asks(sess.uid):
            raise ApiError(409, "need_pin")
        self._check_pin(sess, args, "app sh:open")
        self._terminal.close(APP_CHAT, sess.uid)
        with self._lock:
            self._screen_no += 1
            self._screens[sess.uid] = Screen(self._terminal.open(APP_CHAT, sess.uid), self._screen_no)
        self._r._audit.record(sess.uid, "sh:open", "ok", "app")
        return None

    def _term_close(self, sess: AppSession, args: Args) -> Reply | None:
        if self._terminal.close(APP_CHAT, sess.uid) is not None:
            self._r._audit.record(sess.uid, "sh:close", "manual", "app")
        self._screens.pop(sess.uid, None)
        return None

    def _term_clear(self, sess: AppSession, args: Args) -> Reply | None:
        with self._lock:
            self._need_screen(sess.uid).entries.clear()
        return None

    def _term_tab(self, sess: AppSession, args: Args) -> Reply | None:
        screen = self._need_screen(sess.uid)
        self._terminal.touch(screen.sess)
        line, names = complete(str(args.get("cmd") or "")[:MAX_CMD], screen.sess.cwd)
        return {"line": line, "names": names}

    def _term_kill(self, sess: AppSession, args: Args) -> Reply | None:
        if not self._terminal.kill(self._need_screen(sess.uid).sess):
            raise ApiError(409, "nothing_running")
        self._r._audit.record(sess.uid, "sh:kill", "ok", "app")
        return None

    def _term_run(self, sess: AppSession, args: Args) -> Reply | None:
        screen, cmd = self._need_screen(sess.uid), str(args.get("cmd") or "").strip()
        audit = self._r._audit.record
        if not cmd or len(cmd) > MAX_CMD or "\x00" in cmd:
            raise ApiError(400, "bad_request")
        if cmd in _EXIT:
            self._term_close(sess, args)
            return {"st": "closed"}
        self._terminal.touch(screen.sess)
        kind, hint = classify(cmd)
        if kind == "interactive":
            audit(sess.uid, "sh:blocked", "interactive", cmd[:200])
            return {"st": "interactive", "hint": hint}
        if kind == "danger":
            if args.get("sure") is not True:
                return {"st": "danger"}
            audit(sess.uid, "sh:danger", "confirmed", cmd[:200])
        with self._lock:
            if screen.cmd:
                raise ApiError(409, "term_busy")
            screen.cmd, screen.started = cmd, time.monotonic()
        self._thread(self._term_job, screen, cmd)
        return {"st": "run"}

    def _term_job(self, screen: Screen, cmd: str) -> None:
        term, cwd = self._terminal, screen.sess.cwd
        res = Result(1, "", 0.0, cwd=cwd)
        try:
            res = term.run(screen.sess, cmd)
        except OSError as exc:
            res = Result(127, str(exc), 0.0, cwd=cwd)
        finally:
            with self._lock:
                screen.entries.append({"id": screen.next_id, "cwd": cwd, "cmd": cmd, "out": res.output.rstrip("\n"), "rc": res.rc,
                                       "secs": round(res.secs, 1), "timeout": res.timed_out, "killed": res.killed, "capped": res.truncated})
                screen.next_id += 1
                while len(screen.entries) > 1 and (len(screen.entries) > MAX_ENTRIES or sum(len(e["out"]) for e in screen.entries) > KEEP_CAP):
                    screen.entries.pop(0)
                screen.cmd = ""
        flags = f"{' timeout' if res.timed_out else ''}{' killed' if res.killed else ''}"
        self._r._audit.record(screen.sess.user_id, "sh:run", f"rc={res.rc}{flags}", cmd[:200])
