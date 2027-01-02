"""Who opened the Telegram Mini App: signature check of initData and short-lived sessions.

Telegram signs the data it hands to the page with a key derived from the bot token, so a valid
signature proves which Telegram user opened it. The page trades it once for a random session token that
lives only in memory (here and in the page); there is no cookie, so another site cannot use the session.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

INIT_MAX_AGE_SEC = 3600       # initData older than this must be reopened from Telegram
CLOCK_SKEW_SEC = 600          # a router clock may be a little behind
SESSION_IDLE_SEC = 2 * 3600.0
SESSION_MAX_SEC = 12 * 3600.0
MAX_SESSIONS = 40


def validate_init_data(raw: str, bot_token: str, now: float | None = None) -> dict[str, Any] | None:
    """The Telegram user in a correctly signed, recent initData string; None for anything else."""
    if not raw or not bot_token or len(raw) > 8192:
        return None
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=40)
    except ValueError:
        return None
    data = dict(pairs)
    if len(data) != len(pairs):
        return None
    given = data.pop("hash", "")
    check = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    want = hmac.new(key, check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want.encode("ascii"), given.encode("utf-8", "replace")):
        return None
    now = time.time() if now is None else now
    try:
        age = now - int(data.get("auth_date", ""))
        user = json.loads(data.get("user", ""))
        if not -CLOCK_SKEW_SEC <= age <= INIT_MAX_AGE_SEC or not isinstance(user, dict):
            return None
        user["id"] = int(user["id"])
    except (ValueError, TypeError, KeyError):
        return None
    return user


@dataclass
class AppSession:
    uid: int
    lang: str
    started: float
    seen: float
    base: str = ""          # the address the WebUI was opened at; empty in the Mini App


class AppSessions:
    """Random bearer tokens; idle and very old sessions end, the oldest goes when there are too many."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, AppSession] = {}

    def create(self, uid: int, lang: str) -> str:
        token, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            while len(self._items) >= MAX_SESSIONS:
                self._items.pop(min(self._items, key=lambda k: self._items[k].seen))
            self._items[token] = AppSession(uid, lang, now, now)
        return token

    def get(self, token: str) -> AppSession | None:
        now = time.monotonic()
        with self._lock:
            sess = self._items.get(token) if token else None
            if sess is None:
                return None
            if now - sess.seen > SESSION_IDLE_SEC or now - sess.started > SESSION_MAX_SEC:
                del self._items[token]
                return None
            sess.seen = now
            return sess

    def drop(self, token: str) -> None:
        with self._lock:
            self._items.pop(token, None)
