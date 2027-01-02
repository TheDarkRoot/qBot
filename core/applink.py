"""The Android app (android/): how it is known again, asks for alerts and moves between the home and the outside address.

The page runs inside the app and pairs it once somebody has signed in: the app gets a key of its own, bound to that
session. With it the app
* makes sure that the plain-http address at home really is this qBot before it opens it (another network can have
  a device under the same address),
* asks for new alerts while it is closed, without a cookie, and
* signs in at the other address, so nobody has to do that twice.
The key itself never travels again; each question carries a number that only grows, so an overheard one is worth nothing.
Ending one of the app's sessions, or signing out in it, ends the key and its other sessions too.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from collections.abc import Callable
from typing import Any

WAIT_MAX = 45         # seconds an answer may be held back until there is something new; proxies cut at 60
WAITERS_MAX = 6       # each one keeps a thread
ROWS = 20


def mac(key: str, text: str) -> str:
    return hmac.new(bytes.fromhex(key), text.encode("utf-8"), hashlib.sha256).hexdigest()


class AppLinks:
    """`store` keeps the apps; `news(uid, after)` gives the alerts an account would be shown."""

    def __init__(self, store: Any, news: Callable[[int, int], list[dict[str, Any]]], quiet: Callable[[], bool],
                 stopped: Callable[[], bool]) -> None:
        self._store, self._news, self._quiet, self._stopped = store, news, quiet, stopped
        self._cond = threading.Condition()
        self._numbers: dict[str, int] = {}
        self._waiting = 0

    def wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _fresh(self, app: str, number: int) -> bool:
        with self._cond:
            if number <= self._numbers.get(app, 0):
                return False
            self._numbers[app] = number
            return True

    def _wait(self, uid: int, after: int, seconds: float) -> list[dict[str, Any]]:
        end = time.monotonic() + seconds
        rows = self._news(uid, after)
        with self._cond:
            if rows or seconds <= 0 or self._waiting >= WAITERS_MAX:
                return rows
            self._waiting += 1
        try:
            while not rows and (left := end - time.monotonic()) > 0 and not self._stopped():
                with self._cond:
                    self._cond.wait(min(left, 5.0))
                rows = self._news(uid, after)
        finally:
            with self._cond:
                self._waiting -= 1
        return rows

    def ask(self, query: dict[str, str], host: str, agent: str, addr: str) -> tuple[int, dict[str, Any]]:
        """i: the app, n: a growing number, a: the last alert it knows, w: seconds to wait, e: 1 to sign in, s: the proof."""
        i, n, a, w, e = (query.get(k, "") for k in "inawe")
        app = self._store.app(i)
        if app is None:
            return 404, {"error": "gone"}
        if not (n.isdigit() and a.isdigit() and w.isdigit() and e in ("0", "1") and len(n) < 17 and len(a) < 17 and len(w) < 4):
            return 400, {"error": "bad_request"}
        if not hmac.compare_digest(mac(app["key"], f"app|{i}|{n}|{a}|{w}|{e}"), query.get("s", "").lower()) or not self._fresh(i, int(n)):
            return 403, {"error": "forbidden"}
        out: dict[str, Any] = {"p": mac(app["key"], f"qbot|{n}|{host.lower()}")}
        if e == "1":
            return 200, {**out, "token": self._store.app_session(i, agent, addr)}
        rows, quiet = self._wait(app["uid"], int(a), min(int(w), WAIT_MAX))[-ROWS:], self._quiet()
        return 200, {**out, "list": [{**r, "q": quiet and not r["c"]} for r in rows]}
