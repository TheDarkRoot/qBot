"""One TLS context for the whole bot, and answers that survive a repeated request."""

from __future__ import annotations

import ssl
import threading
import time
from collections.abc import Callable
from functools import cache
from typing import Any

_FIRST = threading.Lock()


def tls() -> ssl.SSLContext:
    """The context every outgoing HTTPS request shares. Reading the certificates again for each request costs
    a router a second of work and close to a megabyte each, and a search asks several sites at once."""
    with _FIRST:   # several threads may ask at once before the first one is ready
        return _context()


@cache
def _context() -> ssl.SSLContext:
    return ssl.create_default_context()


class Once:
    """Carries out a request that arrives twice only once.

    A page behind a proxy (KeenDNS) cannot know whether a request that got no answer was carried out, so it
    sends it again with the same key and gets the answer of the first one."""

    KEEP, KEEP_SEC, WAIT_SEC = 48, 180.0, 45.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, tuple[float, threading.Event, list[Any]]] = {}

    def run(self, key: str, work: Callable[[], Any]) -> Any:
        """The answer of `work`, or None while the first request with this key is still being worked on."""
        if not key:
            return work()
        now = time.monotonic()
        with self._lock:
            found = self._runs.get(key)
            if found is None:
                kept = [(k, v) for k, v in self._runs.items() if now - v[0] < self.KEEP_SEC][-self.KEEP:]
                mine: tuple[float, threading.Event, list[Any]] = (now, threading.Event(), [])
                self._runs = {**dict(kept), key: mine}
        if found is not None:
            found[1].wait(self.WAIT_SEC)
            return found[2][0] if found[2] else None
        try:
            mine[2].append(work())
            return mine[2][0]
        finally:
            mine[1].set()
