"""What every Mini App section shares: errors, the short cache, the PIN gate, the audit log and jobs."""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from html import unescape
from typing import TYPE_CHECKING, Any

from core.auth import Role
from core.config import ConfigError
from core.miniapp_auth import AppSession

if TYPE_CHECKING:
    from handlers.router import BotRouter

SHARE_TTL_SEC = 30 * 60
LOG = logging.getLogger("qbot.miniapp")
Args = dict[str, Any]
Reply = dict[str, Any]
# (method, name) -> (lowest role, name of the MiniApp method that answers)
Routes = dict[tuple[str, str], tuple[Role, str]]


def is_int(low: int, high: int) -> Callable[[Any], bool]:
    return lambda v: type(v) is int and low <= v <= high


def is_bool(value: Any) -> bool:
    return type(value) is bool


def one_of(*allowed: str) -> Callable[[Any], bool]:
    return lambda v: isinstance(v, str) and v in allowed


class ApiError(Exception):
    def __init__(self, status: int, code: str, **extra: Any) -> None:
        super().__init__(code)
        self.status, self.body = status, {"error": code, **extra}


class SectionBase:
    """State shared by the sections; MiniApp puts them together."""

    def __init__(self, router: BotRouter) -> None:
        self._r = router
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, Any]] = {}
        self._shared: dict[str, tuple[float, str | bytes, str]] = {}

    def _store(self, values: dict[tuple[str, str], Any]) -> None:
        """Save settings; every running part of the bot that listens takes them over at once."""
        try:
            self._r._settings.save(values)
        except ConfigError as exc:
            raise ApiError(500, "save_failed") from exc

    def _store_checked(self, section: str, args: Args, rules: dict[str, Callable[[Any], bool]]) -> None:
        """Save the known keys of `args` into one section; an unknown value stops everything."""
        values = {k: args[k] for k in rules if k in args}
        if not values:
            raise ApiError(400, "bad_request")
        for key, value in values.items():
            if not rules[key](value):
                raise ApiError(400, "field", field=key)
        self._store({(section, k): v for k, v in values.items()})

    @staticmethod
    def _plain(html: str) -> str:
        """A chat report without its Telegram markup."""
        return unescape(re.sub(r"<[^>]+>", "", html)).strip()

    def _share(self, text: str | bytes, filename: str) -> str:
        """A link that serves this text for half an hour, for a browser that has no session."""
        token, now = secrets.token_urlsafe(24), time.monotonic()
        with self._lock:
            keep = [(k, v) for k, v in self._shared.items() if v[0] > now][-7:]
            self._shared = {**dict(keep), token: (now + SHARE_TTL_SEC, text, filename)}
        base = str(self._r._cfg_section("web").get("public_url") or "").rstrip("/")
        return f"{base}/app/s/{token}"

    def shared(self, token: str) -> tuple[str | bytes, str] | None:
        """(text, file name) behind a link that has not run out."""
        with self._lock:
            found = self._shared.get(token)
        return found[1:] if found and found[0] > time.monotonic() else None

    def _cached(self, key: str, ttl: float, make: Callable[[], Any]) -> Any:
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        value = make()
        with self._lock:
            self._cache[key] = (time.monotonic(), value)
        return value

    def _stale(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._cache.pop(key, None)

    def _forget(self) -> None:
        with self._lock:
            self._cache.clear()

    def _audit(self, sess: AppSession, action: str, ok: bool = True, detail: str = "") -> None:
        self._r._audit.record(sess.uid, f"app:{action}", "ok" if ok else "fail", detail[:80])

    def _need_pin(self, sess: AppSession) -> None:
        pin = self._r._pin
        if pin.is_unlocked(sess.uid):
            return
        minutes = pin.locked_remaining_min(sess.uid)
        if minutes:
            raise ApiError(423, "pin_locked", minutes=minutes)
        raise ApiError(423, "pin")

    def _thread(self, fn: Callable[..., Any], *args: Any) -> None:
        bound = self._r._lang_bound(fn)

        def run() -> None:
            try:
                bound(*args)
            except Exception as exc:
                LOG.warning("Mini App job %s failed: %s", getattr(fn, "__name__", "?"), exc)
        threading.Thread(target=run, name="qbot-app-job", daemon=True).start()

    def _check_pin(self, sess: AppSession, args: Args, where: str) -> None:
        """Check a typed PIN (also opens the short window without PIN); a lock-out is reported as in the chat."""
        status, num = self._r._pin.check(sess.uid, str(args.get("pin") or "")[:32])
        self._r._audit.record(sess.uid, "pin", status, where)
        if status == "locked":
            self._thread(self._r._alert_pin_lockout, sess.uid, num)
            raise ApiError(423, "pin_locked", minutes=num)
        if status != "ok":
            raise ApiError(403, "pin_wrong", left=num)
