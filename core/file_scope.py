"""Which folders belong to the system and to the bot itself.

Accounts of the WebUI other than the owner's only get folders outside of these, and even the owner is
asked for the PIN before the bot's own files are opened: config.json holds the bot token, webui.json the
accounts. Folders are compared by device and inode, not by name, because Keenetic shows the same disk
under two names (/opt and /tmp/mnt/<number>).
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

# Of the system itself, and of Entware on the disk that holds /opt.
_SYSTEM = ("bin", "boot", "dev", "etc", "lib", "lib32", "lib64", "libexec", "proc", "root", "run", "sbin", "share", "srv", "storage", "sys", "usr", "var")
_ENTWARE = ("bin", "etc", "home", "lib", "libexec", "root", "sbin", "share", "tmp", "usr", "var")

Key = tuple[int, int]


def _key(path: str) -> Key | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_dev, info.st_ino


def upwards(path: str) -> list[str]:
    """The path itself and every folder above it."""
    out = [path]
    while path != "/" and os.path.dirname(path) != path:
        path = os.path.dirname(path)
        out.append(path)
    return out


def _real(path: str) -> str:
    return os.path.realpath(path)


def is_inside(path: str, folders: Iterable[str]) -> bool:
    """The path is one of the folders or lies in one, by whatever name the disk is mounted."""
    wanted = {k for f in folders if (k := _key(_real(f)))}
    return any(_key(p) in wanted for p in upwards(_real(path)))


def contains(path: str, folders: Iterable[str]) -> bool:
    """One of the folders lies in the path (or is the path)."""
    mine = _key(_real(path))
    return mine is not None and any(_key(p) == mine for f in folders for p in upwards(_real(f)))


def touches(path: str, folder: str) -> bool:
    return is_inside(path, [folder]) or contains(path, [folder])


def system_folders(bot_dir: str) -> list[str]:
    found = [f"/{n}" for n in _SYSTEM] + [f"/opt/{n}" for n in _ENTWARE] + [bot_dir]
    return [f for f in found if os.path.isdir(f)]


def open_folders(candidates: Iterable[str], bot_dir: str) -> list[str]:
    """Those of the candidates that hold nothing of the system or the bot, without doubles."""
    system, out, seen = system_folders(bot_dir), [], set()
    for raw in candidates:
        path = _real(str(raw or ""))
        key = _key(path)
        if not raw or key is None or key in seen or path == "/" or not Path(path).is_dir() or is_inside(path, system) or contains(path, system):
            continue
        seen.add(key)
        out.append(path)
    return out
