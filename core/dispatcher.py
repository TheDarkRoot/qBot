"""Per-chat update dispatcher: the Telegram poll loop never waits for a handler.

Updates of the same chat are handled strictly in order (one at a time), so a chat's pending text
input, panels and confirmations behave exactly as before. Different chats are handled in parallel
by a small worker pool, so a slow action in one chat (a qBittorrent wait, a S.M.A.R.T. query, a
network test) no longer delays everyone else or the long poll itself.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Hashable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

Handler = Callable[[Any], None]


def update_chat_key(update: dict[str, Any]) -> Hashable:
    """The chat an update belongs to (its ordering key); the sender, or "-" when neither is known."""
    for field in ("message", "edited_message", "channel_post", "my_chat_member", "chat_member"):
        obj = update.get(field)
        if isinstance(obj, dict):
            chat = obj.get("chat") or {}
            if "id" in chat:
                return int(chat["id"])
    cb = update.get("callback_query")
    if isinstance(cb, dict):
        chat = (cb.get("message") or {}).get("chat") or {}
        if "id" in chat:
            return int(chat["id"])
        sender = cb.get("from") or {}
        if "id" in sender:
            return ("user", int(sender["id"]))
    return "-"


class ChatDispatcher:
    """Run `handler(update)` on worker threads, in order per key and in parallel across keys."""

    def __init__(self, handler: Handler, max_workers: int = 4, max_backlog: int = 100) -> None:
        self._handler = handler
        self._max_backlog = max(1, int(max_backlog))
        self._pool = ThreadPoolExecutor(max_workers=max(1, int(max_workers)), thread_name_prefix="qbot-chat")
        self._lock = threading.Lock()
        self._queues: dict[Hashable, deque[Any]] = {}
        self._active: set[Hashable] = set()
        self._idle = threading.Condition(self._lock)
        self._closed = False
        self._running: dict[Hashable, float] = {}   # key -> when its current update started (monotonic)
        self._logger = logging.getLogger("qbot.dispatch")

    def submit(self, key: Hashable, update: Any) -> bool:
        """Queue an update. False when the dispatcher is closed or the chat's backlog is full."""
        with self._lock:
            if self._closed:
                return False
            queue = self._queues.setdefault(key, deque())
            if len(queue) >= self._max_backlog:
                self._logger.warning("Dropping an update for %s: %d updates are already waiting.", key, len(queue))
                return False
            queue.append(update)
            if key in self._active:
                return True  # the worker of this chat picks it up after the current one
            self._active.add(key)
        self._pool.submit(self._drain, key)
        return True

    def _drain(self, key: Hashable) -> None:
        while True:
            with self._lock:
                queue = self._queues.get(key)
                if not queue:
                    self._queues.pop(key, None)
                    self._active.discard(key)
                    self._idle.notify_all()
                    return
                update = queue.popleft()
            self._running[key] = time.monotonic()
            try:
                self._handler(update)
            except Exception:  # one failing update must never stop the chat's queue
                self._logger.exception("Unhandled error while handling an update for %s", key)
            finally:
                self._running.pop(key, None)

    def longest_running(self) -> float:
        """Seconds the oldest update that is being handled right now has taken (0 when idle)."""
        started = list(self._running.values())
        return time.monotonic() - min(started) if started else 0.0

    def pending(self) -> int:
        with self._lock:
            return sum(len(q) for q in self._queues.values()) + len(self._active)

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Block until every queued update was handled (True) or the timeout passed (False)."""
        with self._lock:
            return self._idle.wait_for(lambda: not self._active, timeout=timeout)

    def shutdown(self, timeout: float = 10.0) -> None:
        """Stop accepting updates, give the queued ones `timeout` seconds, then stop the workers."""
        with self._lock:
            self._closed = True
        if not self.wait_idle(timeout):
            self._logger.warning("Shutting down with %d update(s) still queued.", self.pending())
        self._pool.shutdown(wait=False, cancel_futures=True)
