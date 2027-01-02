"""Crash-safe file writing for config.json and state.json.

Routers lose power without warning, often with FAT/exFAT USB sticks that are not journaled. Every
write therefore goes to a temporary file created with mode 600 (never readable by others, not even for
a moment), is flushed to disk and then renamed over the target; the directory is synced on POSIX so
the rename itself survives a power cut. A ".bak" copy of the last good version lets the loader recover
when the main file is damaged anyway.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

_logger = logging.getLogger("qbot.fileio")


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def _fsync_dir(directory: Path) -> None:
    if os.name != "posix":
        return
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Write text to path atomically; the file never exists with wider permissions than `mode`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name == "posix":
            os.chmod(tmp, mode)   # O_CREAT keeps the mode of a leftover tmp file: set it explicitly
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def is_valid_json_file(path: Path) -> bool:
    try:
        json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return True


def refresh_backup(path: Path) -> None:
    """Copy the current file to <name>.bak, but only when it is valid JSON (never back up damage)."""
    path = Path(path)
    if not path.exists() or not is_valid_json_file(path):
        return
    try:
        atomic_write_text(backup_path(path), path.read_text(encoding="utf-8"))
    except OSError as exc:
        _logger.warning("Could not refresh the backup of '%s': %s", path, exc)


def load_json_with_backup(path: Path) -> tuple[Any, str]:
    """Read JSON from path, falling back to path.bak when the main file is damaged.

    Returns (data, source) with source "main", "backup" or "missing". A damaged main file is kept as
    <name>.corrupt for inspection. Raises ValueError when both copies are unusable.
    """
    path = Path(path)
    if not path.exists():
        bak = backup_path(path)
        if bak.exists() and is_valid_json_file(bak):
            return json.loads(bak.read_text(encoding="utf-8")), "backup"
        return None, "missing"
    try:
        return json.loads(path.read_text(encoding="utf-8")), "main"
    except (OSError, ValueError) as main_exc:
        bak = backup_path(path)
        try:
            data = json.loads(bak.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError(f"{path} is damaged ({main_exc}) and there is no usable backup") from main_exc
        try:
            os.replace(path, path.with_name(path.name + ".corrupt"))
        except OSError:
            pass
        _logger.warning("'%s' was damaged (%s); using the backup '%s'.", path, main_exc, bak)
        return data, "backup"
