from __future__ import annotations

import atexit
import copy
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from core.fileio import atomic_write_text, backup_path, load_json_with_backup

# Changes made within this many seconds are written to disk together (USB sticks wear out, and every
# panel the bot opens used to rewrite the whole file). Use set(..., durable=True) or flush() when a
# value must be on disk right away.
FLUSH_DELAY_SEC = 5.0
# How often state.json.bak (the copy used when state.json is damaged) is refreshed.
BACKUP_EVERY_SEC = 3600.0


class StateStore:
    """Thread-safe, crash-safe JSON runtime state store (stored next to config.json).

    Values are deep-copied in and out, so callers can never change the stored data by accident (and
    an edited copy is always detected as a change). Writes are batched; readers never wait for the
    disk, and the file is written compactly with a temporary file + rename (core/fileio.py).
    """

    def __init__(self, path: Path, flush_delay: float | None = None) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._logger = logging.getLogger("qbot.state")
        self._data: dict[str, Any] = {}
        self._flush_delay = max(0.0, float(FLUSH_DELAY_SEC if flush_delay is None else flush_delay))
        self._dirty = False
        self._frozen = False
        self._timer: threading.Timer | None = None
        self._last_backup = 0.0
        self.restored_from_backup = False
        self._load()
        atexit.register(self.flush)

    def _load(self) -> None:
        with self._lock:
            try:
                raw, source = load_json_with_backup(self._path)
            except ValueError as exc:
                self._logger.warning("State file could not be read (%s); starting with empty state.", exc)
                raw, source = {}, "main"
            self._data = raw if isinstance(raw, dict) else {}
            if source == "backup":
                self.restored_from_backup = True
                self._dirty = True
        if self.restored_from_backup:
            self.flush()

    # ---- reading -------------------------------------------------------------------------------

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            if key not in self._data:
                return default
            return copy.deepcopy(self._data[key])

    def get_bool(self, key: str, default: bool) -> bool:
        with self._lock:
            val = self._data.get(key)
            if isinstance(val, bool):
                return val
            return bool(default)

    # ---- writing -------------------------------------------------------------------------------

    def set(self, key: str, value: Any, durable: bool = False) -> None:
        value = copy.deepcopy(value)
        with self._lock:
            if key in self._data and self._data[key] == value:
                return
            self._data[key] = value
            self._dirty = True
            if not durable and self._flush_delay > 0:
                self._schedule_locked()
                return
        self.flush()

    def delete(self, key: str, durable: bool = False) -> None:
        """Remove a key (nothing happens when it is not there)."""
        with self._lock:
            if key not in self._data:
                return
            del self._data[key]
            self._dirty = True
            if not durable and self._flush_delay > 0:
                self._schedule_locked()
                return
        self.flush()

    def _schedule_locked(self) -> None:
        if self._timer is not None:
            return
        timer = threading.Timer(self._flush_delay, self.flush)
        timer.daemon = True
        timer.name = "qbot-state-flush"
        self._timer = timer
        timer.start()

    def freeze(self) -> None:
        """Write nothing more: a backup was restored into the file and counts from the next start."""
        with self._write_lock, self._lock:
            self._frozen = True

    def flush(self) -> None:
        """Write pending changes now (also called at exit and by main.shutdown)."""
        with self._write_lock:
            with self._lock:
                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None
                if not self._dirty or self._frozen:
                    return
                payload = json.dumps(self._data, ensure_ascii=False, separators=(",", ":")) + "\n"
                self._dirty = False
            try:
                atomic_write_text(self._path, payload)
                now = time.monotonic()
                if now - self._last_backup >= BACKUP_EVERY_SEC or not backup_path(self._path).exists():
                    atomic_write_text(backup_path(self._path), payload)
                    self._last_backup = now
            except OSError as exc:
                self._logger.warning("Failed to persist state to '%s': %s", self._path, exc)
                with self._lock:
                    self._dirty = True
