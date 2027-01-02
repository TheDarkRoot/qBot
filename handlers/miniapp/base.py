"""What every Mini App section shares: errors, the short cache, the PIN gate, the audit log and jobs."""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from html import unescape
from pathlib import Path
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
        self._asked: set[int] = set()   # people whose names Telegram was asked for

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

    def _person_label(self, uid: str) -> str:
        p = self._r.__dict__.get("_profiles", {}).get(int(uid), {}) if uid.lstrip("-").isdigit() else {}
        return str(p.get("first_name") or uid)

    def _chat_of(self, sess: AppSession) -> int:
        """The Telegram chat of this person; an account of the WebUI has none, so the first admin's is used."""
        return sess.uid if sess.uid > 0 else (self._r._auth.list_admins() or [0])[0]

    def _links(self, sess: AppSession, real: str) -> Reply:
        """Timed addresses of one file or folder: through the internet and through the home network."""
        from core.webserver import sign_download_token
        web, secret = self._r._cfg_section("web"), self._r._fm_link_secret()
        base, lan = (str(web.get(k) or "").rstrip("/") for k in ("public_url", "lan_url"))
        base = base or sess.base   # the WebUI can always name the address it was opened at
        if not secret or not base:
            raise ApiError(409, "no_link")
        ttl = max(1, int(web.get("link_ttl_min", 60) or 60))
        self._audit(sess, "file-link", detail=Path(real).name)
        rel = f"/d/{sign_download_token(secret, real, int(time.time()) + ttl * 60)}"
        return {"url": base + rel, "lan": lan + rel if lan else "", "rel": rel, "minutes": ttl}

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

    def _check_finger(self, sess: AppSession, args: Args, where: str) -> None:
        raise ApiError(403, "bio_gone")   # phone.py

    def _need_pin(self, sess: AppSession) -> None:
        """The page asks for whatever this person confirms with: the PIN, or ("pw") the password of the account."""
        pin = self._r._pin
        if pin.is_unlocked(sess.uid):
            return
        self._not_locked(sess)
        raise ApiError(423, "pin", **self._pw(pin.by_password(sess.uid)))

    def _not_locked(self, sess: AppSession) -> None:
        minutes = self._r._pin.locked_remaining_min(sess.uid)
        if minutes:
            raise ApiError(423, "pin_locked", minutes=minutes, **self._pw(self._r._pin.by_password(sess.uid)))

    @staticmethod
    def _pw(password: bool) -> dict[str, Any]:
        return {"pw": True} if password else {}

    def _thread(self, fn: Callable[..., Any], *args: Any) -> None:
        bound = self._r._lang_bound(fn)

        def run() -> None:
            try:
                bound(*args)
            except Exception as exc:
                LOG.warning("Mini App job %s failed: %s", getattr(fn, "__name__", "?"), exc)
        threading.Thread(target=run, name="qbot-app-job", daemon=True).start()

    def _check_pin(self, sess: AppSession, args: Args, where: str) -> None:
        """Check a typed PIN or password, or the key a finger has opened (this also opens the short window in
        which nothing is asked); a lock-out is reported as in the chat."""
        if args.get("key"):
            self._check_finger(sess, args, where)
            return
        self._prove(sess, args.get("pin"), where)

    def _prove(self, sess: AppSession, typed: Any, where: str, against: str = "") -> None:
        pin = self._r._pin
        status, num = pin.check(sess.uid, str(typed or "")[:256], against=against)
        pw = bool(against) or pin.by_password(sess.uid)
        self._r._audit.record(sess.uid, "password" if pw else "pin", status, where)
        if status == "locked":
            self._thread(self._r._alert_pin_lockout, sess.uid, num)
            raise ApiError(423, "pin_locked", minutes=num, **self._pw(pw))
        if status != "ok":
            raise ApiError(403, "pin_wrong", left=num, **self._pw(pw))
