from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict


class StateStore:
    """Thread-safe, crash-safe JSON runtime state store (stored next to config.json)."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._logger = logging.getLogger("qbot.state")
        self._data: Dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self._path.exists():
                self._data = {}
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = raw
                else:
                    self._data = {}
            except (OSError, json.JSONDecodeError) as exc:
                self._logger.warning(
                    "State file '%s' could not be read (%s); starting with empty state.",
                    self._path,
                    exc,
                )
                self._data = {}

    def _save_locked(self) -> None:
        tmp_path = self._path.with_name(self._path.name + ".tmp")
        payload = json.dumps(self._data, ensure_ascii=False, indent=2) + "\n"
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with tmp_path.open("w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            if os.name == "posix":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self._path)
        except OSError as exc:
            self._logger.warning("Failed to persist state to '%s': %s", self._path, exc)
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def get_bool(self, key: str, default: bool) -> bool:
        with self._lock:
            val = self._data.get(key)
            if isinstance(val, bool):
                return val
            return bool(default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            if key in self._data and self._data[key] == value:
                return
            self._data[key] = value
            self._save_locked()