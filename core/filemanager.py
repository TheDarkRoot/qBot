"""The filesystem operations behind qBot's File Manager (v2.35), shared by the Telegram UI and the web UI.

One tested place for every path-touching action, so both front-ends behave the same and safely:

* every path is resolved (symlinks included) and checked against the configured roots before use, so a
  crafted name or a symlink cannot reach outside them — even when the only root is "/", the check is the
  same code path;
* writes (rename / move / delete / mkdir) go through guarded helpers that refuse to overwrite, refuse to
  touch a root itself, and validate names;
* errors are raised as FileManagerError with a stable ``code`` the front-ends map to a localized message,
  never a raw traceback.
"""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass
from typing import Any

# Stable error codes; the UI maps them to localized text.
ERR_NOT_FOUND = "not_found"
ERR_PERMISSION = "permission"
ERR_EXISTS = "exists"
ERR_NOT_ALLOWED = "not_allowed"
ERR_IS_DIR = "is_dir"
ERR_NOT_DIR = "not_dir"
ERR_INVALID_NAME = "invalid_name"
ERR_TOO_LARGE = "too_large"
ERR_IO = "io_error"


class FileManagerError(Exception):
    """A file operation that failed for a reason worth showing the user."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


@dataclass
class Entry:
    name: str
    path: str
    is_dir: bool
    is_link: bool
    size: int
    mtime: float
    readable: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "path": self.path, "is_dir": self.is_dir, "is_link": self.is_link,
                "size": self.size, "mtime": self.mtime, "readable": self.readable}


def _is_valid_name(name: str) -> bool:
    """A single path component: no separators, no traversal, no NUL, not empty or dot-only."""
    if not name or name in (".", "..") or len(name) > 255:
        return False
    return not any(c in name for c in ("/", "\\", "\x00"))


class FileManager:
    """Filesystem access confined to ``roots`` (default the whole filesystem). ``allow_write`` gates
    rename/move/delete/mkdir; listing and download work regardless."""

    def __init__(self, roots: list[str] | None = None, allow_write: bool = True) -> None:
        raw = roots or ["/"]
        self._roots = []
        for r in raw:
            try:
                self._roots.append(os.path.realpath(r))
            except OSError:
                self._roots.append(os.path.abspath(r))
        self._roots = self._roots or ["/"]
        self.allow_write = allow_write

    @property
    def roots(self) -> list[str]:
        return list(self._roots)

    # ---- resolution & guards ----

    def _within_roots(self, real_path: str) -> bool:
        for root in self._roots:
            if root == "/" or real_path == root:
                return True
            if real_path.startswith(root.rstrip("/") + "/"):
                return True
        return False

    def resolve(self, path: str) -> str:
        """Absolute, symlink-resolved path that is inside the roots, or raise. Used for every access.

        The parent is resolved and the final component re-appended, so a path that does not exist yet
        (a rename/move/mkdir target) still resolves while symlinks in the existing part are followed."""
        if not path:
            raise FileManagerError(ERR_INVALID_NAME, "empty path")
        raw = os.path.abspath(path)
        if os.path.lexists(raw):
            real = os.path.realpath(raw)
        else:
            parent = os.path.realpath(os.path.dirname(raw))
            real = os.path.join(parent, os.path.basename(raw))
        if not self._within_roots(real):
            raise FileManagerError(ERR_NOT_ALLOWED, path)
        return real

    def _is_root(self, real_path: str) -> bool:
        return any(real_path == r for r in self._roots) or real_path == "/"

    def default_dir(self) -> str:
        """Where a browser opens: the only root, or "/" when there are several."""
        return self._roots[0] if len(self._roots) == 1 else "/"

    # ---- reads ----

    def list_dir(self, path: str) -> tuple[str, list[Entry]]:
        """(resolved dir, entries). Dirs first, then files, each case-insensitively by name. Per-entry
        stat errors degrade to size 0 / unreadable rather than failing the whole listing."""
        real = self.resolve(path)
        if not os.path.exists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        if not os.path.isdir(real):
            raise FileManagerError(ERR_NOT_DIR, path)
        try:
            names = os.listdir(real)
        except PermissionError as exc:
            raise FileManagerError(ERR_PERMISSION, str(exc)) from exc
        except OSError as exc:
            raise FileManagerError(ERR_IO, str(exc)) from exc
        entries: list[Entry] = []
        for name in names:
            full = os.path.join(real, name)
            entries.append(self._entry(name, full))
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return real, entries

    @staticmethod
    def _entry(name: str, full: str) -> Entry:
        is_link = os.path.islink(full)
        try:
            st = os.stat(full)   # follow links for type/size; fall back to lstat if the target is gone
            is_dir = stat.S_ISDIR(st.st_mode)
            size, mtime, readable = (0 if is_dir else st.st_size), st.st_mtime, True
        except OSError:
            try:
                lst = os.lstat(full)
                is_dir = stat.S_ISDIR(lst.st_mode)
                size, mtime, readable = 0, lst.st_mtime, False
            except OSError:
                is_dir, size, mtime, readable = False, 0, 0.0, False
        return Entry(name=name, path=full, is_dir=is_dir, is_link=is_link, size=size, mtime=mtime, readable=readable)

    def info(self, path: str) -> Entry:
        real = self.resolve(path)
        if not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        return self._entry(os.path.basename(real) or real, real)

    def parent_of(self, path: str) -> str:
        """The parent directory, but never above the nearest root."""
        real = self.resolve(path)
        if self._is_root(real):
            return real
        parent = os.path.dirname(real)
        return parent if self._within_roots(parent) else real

    def open_for_download(self, path: str, max_bytes: int | None = None) -> tuple[str, int]:
        """Validate a file for sending: (resolved path, size). Raises if missing, a dir, or over max_bytes."""
        real = self.resolve(path)
        if not os.path.exists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        if os.path.isdir(real):
            raise FileManagerError(ERR_IS_DIR, path)
        try:
            size = os.path.getsize(real)
        except OSError as exc:
            raise FileManagerError(ERR_IO, str(exc)) from exc
        if max_bytes is not None and size > max_bytes:
            raise FileManagerError(ERR_TOO_LARGE, str(size))
        return real, size

    # ---- writes (guarded by allow_write) ----

    def _require_write(self) -> None:
        if not self.allow_write:
            raise FileManagerError(ERR_NOT_ALLOWED, "read-only")

    def rename(self, path: str, new_name: str) -> str:
        """Rename within the same directory. new_name is one component; refuses to overwrite."""
        self._require_write()
        if not _is_valid_name(new_name):
            raise FileManagerError(ERR_INVALID_NAME, new_name)
        real = self.resolve(path)
        if self._is_root(real):
            raise FileManagerError(ERR_NOT_ALLOWED, "root")
        if not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        target = os.path.join(os.path.dirname(real), new_name)
        if os.path.lexists(target):
            raise FileManagerError(ERR_EXISTS, new_name)
        self._do(os.rename, real, target)
        return target

    def move(self, path: str, dest_dir: str) -> str:
        """Move an item into dest_dir (which must exist and be a directory); refuses to overwrite."""
        self._require_write()
        real = self.resolve(path)
        if self._is_root(real):
            raise FileManagerError(ERR_NOT_ALLOWED, "root")
        if not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        dreal = self.resolve(dest_dir)
        if not os.path.isdir(dreal):
            raise FileManagerError(ERR_NOT_DIR, dest_dir)
        target = os.path.join(dreal, os.path.basename(real))
        if os.path.realpath(target) == real:
            return real   # moving into its own directory: nothing to do
        if os.path.lexists(target):
            raise FileManagerError(ERR_EXISTS, os.path.basename(real))
        self._do(shutil.move, real, target)
        return target

    def make_dir(self, parent: str, name: str) -> str:
        self._require_write()
        if not _is_valid_name(name):
            raise FileManagerError(ERR_INVALID_NAME, name)
        preal = self.resolve(parent)
        if not os.path.isdir(preal):
            raise FileManagerError(ERR_NOT_DIR, parent)
        target = os.path.join(preal, name)
        if os.path.lexists(target):
            raise FileManagerError(ERR_EXISTS, name)
        self._do(os.mkdir, target)
        return target

    def make_upload_target(self, parent: str, name: str) -> str:
        """Validate an upload: a safe, in-roots path for a new file in parent. Does not create it (the
        caller opens it with 'x' so an existing file is never overwritten)."""
        self._require_write()
        if not _is_valid_name(name):
            raise FileManagerError(ERR_INVALID_NAME, name)
        preal = self.resolve(parent)
        if not os.path.isdir(preal):
            raise FileManagerError(ERR_NOT_DIR, parent)
        return os.path.join(preal, name)

    def delete(self, path: str, recursive: bool = False) -> bool:
        """Delete a file, a symlink, or a directory. A non-empty directory needs recursive=True. This is
        irreversible, so the front-ends confirm first. Refuses to delete a root."""
        self._require_write()
        real = self.resolve(path)
        if self._is_root(real):
            raise FileManagerError(ERR_NOT_ALLOWED, "root")
        if not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        if os.path.islink(real) or not os.path.isdir(real):
            self._do(os.remove, real)
            return True
        if not recursive:
            try:
                os.rmdir(real)   # succeeds only if empty
            except OSError as exc:
                if os.listdir(real):
                    raise FileManagerError(ERR_IS_DIR, "not empty") from exc
                raise FileManagerError(ERR_IO, str(exc)) from exc
            return True
        self._do(shutil.rmtree, real)
        return True

    @staticmethod
    def _do(fn: Any, *args: Any) -> None:
        try:
            fn(*args)
        except PermissionError as exc:
            raise FileManagerError(ERR_PERMISSION, str(exc)) from exc
        except FileExistsError as exc:
            raise FileManagerError(ERR_EXISTS, str(exc)) from exc
        except FileNotFoundError as exc:
            raise FileManagerError(ERR_NOT_FOUND, str(exc)) from exc
        except OSError as exc:
            raise FileManagerError(ERR_IO, str(exc)) from exc
