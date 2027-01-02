"""Central runtime-settings store: the single write path for settings changed from Telegram.

Every panel that changes a setting calls :meth:`SettingsStore.save` with ``{(section, field): value}``.
The store then, in this order:

1. checks every key against ``DEFAULT_CONFIG`` (unknown section/field or a wrong value type is a
   programming error and raises :class:`ConfigError` before anything changes);
2. hands the changes of each section to its live listener (scheduler, health watcher, automation,
   notifier, terminal, ...). A listener may return the effective, normalised values (e.g. a clamped
   number); those are what gets persisted;
3. writes the values atomically to ``config.json`` (chmod 600) via :func:`update_config_values`;
4. mirrors them into the in-memory config dict shared with the router.

A failing listener is logged and never blocks persisting the setting: the value is still correct on
disk and takes effect on the next restart at the latest.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from core.config import DEFAULT_CONFIG, ConfigError, _deep_merge, update_config_values

SettingKey = tuple[str, str]
Listener = Callable[[dict[str, Any]], Mapping[str, Any] | None]

_LOGGER = logging.getLogger("qbot.settings")


def _type_ok(default: Any, value: Any) -> bool:
    """Is `value` acceptable for a field whose default is `default`? (bool is not a number here)."""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, str):
        return isinstance(value, str)
    if isinstance(default, list):
        return isinstance(value, list)
    if isinstance(default, dict):
        return isinstance(value, dict)
    return True


def check_setting(section: str, field: str, value: Any) -> None:
    """Raise ConfigError unless (section, field) is a known setting and `value` has a matching type."""
    sec = DEFAULT_CONFIG.get(section)
    if not isinstance(sec, dict):
        raise ConfigError(f"Unknown settings section '{section}'.")
    if field not in sec:
        raise ConfigError(f"Unknown setting '{section}.{field}'.")
    default = sec[field]
    if not _type_ok(default, value):
        raise ConfigError(
            f"'{section}.{field}' expects {type(default).__name__}, got {type(value).__name__}."
        )


class SettingsStore:
    """Validate, live-apply, persist and mirror runtime settings in one place."""

    def __init__(self, config_path: Path | None, data: dict[str, Any] | None = None) -> None:
        self._path = Path(config_path) if config_path is not None else None
        self._data: dict[str, Any] = data if isinstance(data, dict) else {}
        self._listeners: dict[str, list[Listener]] = {}
        self._lock = threading.RLock()

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def data(self) -> dict[str, Any]:
        """The live config dict (shared with the router; mutated only through save())."""
        return self._data

    def section(self, name: str) -> dict[str, Any]:
        """Defaults merged with the live values of one section (a copy, safe to modify)."""
        base = dict(DEFAULT_CONFIG.get(name, {}))
        live = self._data.get(name)
        if isinstance(live, dict):
            base = _deep_merge(base, live)
        return base

    def subscribe(self, section: str, listener: Listener) -> None:
        """Call `listener({field: value})` whenever fields of `section` are saved."""
        if section not in DEFAULT_CONFIG:
            raise ConfigError(f"Unknown settings section '{section}'.")
        with self._lock:
            self._listeners.setdefault(section, []).append(listener)

    def save(self, updates: Mapping[SettingKey, Any], *, apply: bool = True) -> dict[SettingKey, Any]:
        """Validate, apply live (unless apply=False), persist and mirror `updates`.

        Returns the effective values that were persisted. Raises ConfigError for an invalid key or
        value (nothing is changed then) or when config.json cannot be written (the live value is
        already applied and the in-memory copy is left untouched).
        """
        if not updates:
            return {}
        for (section, field), value in updates.items():
            check_setting(section, field, value)

        by_section: dict[str, dict[str, Any]] = {}
        for (section, field), value in updates.items():
            by_section.setdefault(section, {})[field] = value

        with self._lock:
            effective: dict[SettingKey, Any] = {}
            for section, changes in by_section.items():
                applied = self._notify(section, changes) if apply else None
                for field, value in changes.items():
                    candidate = applied.get(field, value) if applied is not None else value
                    ok = _type_ok(DEFAULT_CONFIG[section][field], candidate)
                    effective[(section, field)] = candidate if ok else value

            if self._path is not None:
                update_config_values(self._path, dict(effective))
            for (section, field), value in effective.items():
                sec = self._data.get(section)
                if not isinstance(sec, dict):
                    sec = {}
                    self._data[section] = sec
                sec[field] = value
        return effective

    def _notify(self, section: str, changes: dict[str, Any]) -> Mapping[str, Any] | None:
        merged: dict[str, Any] = {}
        for listener in list(self._listeners.get(section, ())):
            try:
                result = listener(dict(changes))
            except Exception as exc:  # live apply failed; the value is still persisted below
                _LOGGER.warning("Live apply of '%s' settings failed: %s", section, exc)
                continue
            if isinstance(result, Mapping):
                merged.update(result)
        return merged or None
