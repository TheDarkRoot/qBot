"""One switch that stops everything the bot does on its own (/hold, the WebUI and the Mini App).

What it holds back: rules, watch list, scheduled tasks and computers, speed windows, restarts, retries.
What goes on: alerts, reports, backups and Disk Guard, because a full disk loses data. The switch is kept
in state.json, so a restart of the router does not turn anything on again.
"""

from __future__ import annotations

import threading
import time
from typing import Any

STATE_KEY = "held_until"
FOREVER = -1


class Hold:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: Any = None
        self._until = 0

    def attach(self, state: Any) -> None:
        raw = state.get(STATE_KEY)
        with self._lock:
            self._state = state
            self._until = int(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else 0

    def until(self) -> int:
        """0: not held, FOREVER: until somebody turns it off, else the time it ends by itself."""
        with self._lock:
            return self._until if self._until == FOREVER or self._until > time.time() else 0

    @property
    def on(self) -> bool:
        return self.until() != 0

    def set(self, seconds: int | None) -> int:
        """Hold for some seconds, None for as long as nobody turns it off, 0 to go on. Returns until()."""
        with self._lock:
            self._until = FOREVER if seconds is None else int(time.time() + seconds) if seconds > 0 else 0
            if self._state is not None:
                self._state.set(STATE_KEY, self._until, durable=True)
        return self.until()


HOLD = Hold()
