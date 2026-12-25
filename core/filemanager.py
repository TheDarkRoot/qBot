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

import contextlib
import errno
import os
import shutil
import stat
import time
from collections.abc import Callable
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
ERR_INSIDE = "inside_itself"
ERR_NO_SPACE = "no_space"
ERR_CHANGED = "changed"
ERR_NOT_TEXT = "not_text"

Tick = Callable[[int], None]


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


def _touch(path: str) -> None:
    """Create an empty file, failing (not truncating) if one already exists."""
    with open(path, "x"):
        pass


def _same(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def total_size(path: str) -> int:
    """Bytes a copy of this file or folder needs (links are not followed)."""
    try:
        if os.path.islink(path):
            return 0
        if not os.path.isdir(path):
            return os.path.getsize(path)
        total = 0
        for root, _dirs, files in os.walk(path, followlinks=False):
            for name in files:
                full = os.path.join(root, name)
                with contextlib.suppress(OSError):
                    if not os.path.islink(full):
                        total += os.path.getsize(full)
        return total
    except OSError:
        return 0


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

    def item(self, path: str) -> str:
        """Like resolve(), but a symlink stays the link itself: renaming, moving or deleting a link must
        never touch the file it points to (Entware's /opt/bin is full of them)."""
        if not path:
            raise FileManagerError(ERR_INVALID_NAME, "empty path")
        raw = os.path.abspath(path)
        real = os.path.join(os.path.realpath(os.path.dirname(raw)), os.path.basename(raw)) if raw != "/" else raw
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
            if name == self.TRASH_DIR:
                continue   # the trash folder is managed through the trash view, not shown while browsing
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
        real = self.item(path)
        if self._is_root(real):
            raise FileManagerError(ERR_NOT_ALLOWED, "root")
        if not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        target = os.path.join(os.path.dirname(real), new_name)
        if os.path.lexists(target) and not (new_name.lower() == os.path.basename(real).lower() and _same(real, target)):
            raise FileManagerError(ERR_EXISTS, new_name)   # (exFAT finds "A.txt" when only "a.txt" exists)
        self._do(os.rename, real, target)
        return target

    def move(self, path: str, dest_dir: str, tick: Tick | None = None) -> str:
        """Move an item into dest_dir (which must exist and be a directory); refuses to overwrite. Within one
        filesystem it is a rename; to another one the item is copied completely before the original goes."""
        real, target = self._transfer(path, dest_dir)
        if self._is_root(real):
            raise FileManagerError(ERR_NOT_ALLOWED, "root")
        if target == real:
            return real   # moving into its own directory: nothing to do
        try:
            os.rename(real, target)
            return target
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                self._do(os.rename, real, target)   # the same failure again, as a FileManagerError
        self._copy_item(real, target, tick)
        self._do(shutil.rmtree if os.path.isdir(real) and not os.path.islink(real) else os.remove, real)
        return target

    def copy(self, path: str, dest_dir: str, tick: Tick | None = None) -> str:
        """Copy a file or a directory into dest_dir (which must exist); refuses to overwrite. `tick` hears
        of every copied block and may stop the copy by raising; nothing half-copied is left behind."""
        real, target = self._transfer(path, dest_dir)
        if target == real:
            raise FileManagerError(ERR_EXISTS, os.path.basename(real))
        self._copy_item(real, target, tick)
        return target

    def _transfer(self, path: str, dest_dir: str) -> tuple[str, str]:
        """(source, target) of a move or copy, checked."""
        self._require_write()
        real = self.item(path)
        if not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        self.resolve(real)   # what a link points to must be inside the roots too
        dreal = self.resolve(dest_dir)
        if not os.path.isdir(dreal):
            raise FileManagerError(ERR_NOT_DIR, dest_dir)
        if os.path.isdir(real) and not os.path.islink(real) and (dreal + "/").startswith(real.rstrip("/") + "/"):
            raise FileManagerError(ERR_INSIDE, dest_dir)   # a folder into itself would never end
        target = os.path.join(dreal, os.path.basename(real))
        if target != real and os.path.lexists(target):
            raise FileManagerError(ERR_EXISTS, os.path.basename(real))
        return real, target

    def _copy_item(self, real: str, target: str, tick: Tick | None) -> None:
        need = total_size(real)
        try:
            free = shutil.disk_usage(os.path.dirname(target)).free
        except OSError:
            free = need
        if need > free:
            raise FileManagerError(ERR_NO_SPACE, str(need - free))
        try:
            self._do(self._copy_tree, real, target, tick)
        except BaseException:
            with contextlib.suppress(OSError):
                if os.path.isdir(target) and not os.path.islink(target):
                    shutil.rmtree(target)
                else:
                    os.remove(target)
            raise

    def _copy_tree(self, src: str, dst: str, tick: Tick | None) -> None:
        if os.path.islink(src):
            try:
                os.symlink(os.readlink(src), dst)
            except OSError:   # FAT and exFAT know no links: the content instead, when it is a file
                if os.path.isfile(src):
                    self._copy_file(self.resolve(src), dst, tick)
        elif os.path.isdir(src):
            os.mkdir(dst)
            for name in sorted(os.listdir(src)):
                self._copy_tree(os.path.join(src, name), os.path.join(dst, name), tick)
            with contextlib.suppress(OSError):
                shutil.copystat(src, dst)
        elif os.path.isfile(src):   # sockets and pipes are left out
            self._copy_file(src, dst, tick)

    @staticmethod
    def _copy_file(src: str, dst: str, tick: Tick | None) -> None:
        with open(src, "rb") as fin, open(dst, "xb") as fout:
            while chunk := fin.read(1024 * 1024):
                fout.write(chunk)
                if tick is not None:
                    tick(len(chunk))
        with contextlib.suppress(OSError):   # some filesystems keep no permissions
            shutil.copystat(src, dst)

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

    def make_file(self, parent: str, name: str) -> str:
        """Create a new, empty file in parent (v2.42.0, D2). The name is one component; refuses to overwrite
        an existing file. The extension is whatever follows the last dot — purely the user's text."""
        self._require_write()
        if not _is_valid_name(name):
            raise FileManagerError(ERR_INVALID_NAME, name)
        preal = self.resolve(parent)
        if not os.path.isdir(preal):
            raise FileManagerError(ERR_NOT_DIR, parent)
        target = os.path.join(preal, name)
        if os.path.lexists(target):
            raise FileManagerError(ERR_EXISTS, name)
        self._do(_touch, target)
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

    # ---- text files ----

    TEXT_MAX = 256 * 1024

    def read_text(self, path: str) -> tuple[str, int]:
        """(text, change stamp) of a small UTF-8 file."""
        real, _size = self.open_for_download(path, self.TEXT_MAX)
        if not os.path.isfile(real):
            raise FileManagerError(ERR_NOT_ALLOWED, "not a regular file")
        try:
            with open(real, "rb") as fh:
                raw = fh.read(self.TEXT_MAX + 1)
                stamp = os.fstat(fh.fileno()).st_mtime_ns
            if len(raw) > self.TEXT_MAX:   # files under /proc report no size
                raise FileManagerError(ERR_TOO_LARGE, path)
            if b"\x00" in raw:
                raise FileManagerError(ERR_NOT_TEXT, path)
            return raw.decode("utf-8"), stamp
        except UnicodeDecodeError as exc:
            raise FileManagerError(ERR_NOT_TEXT, path) from exc
        except PermissionError as exc:
            raise FileManagerError(ERR_PERMISSION, str(exc)) from exc
        except OSError as exc:
            raise FileManagerError(ERR_IO, str(exc)) from exc

    def write_text(self, path: str, text: str, stamp: int) -> int:
        """Replace a text file that nobody changed since it was read (`stamp`); returns the new stamp. It is
        written next to it first, so a full disk or a power cut never leaves half a file."""
        self._require_write()
        old, now = self.read_text(path)
        if now != stamp:
            raise FileManagerError(ERR_CHANGED, path)
        if "\r\n" in old and "\r\n" not in text:   # a browser hands back plain line ends
            text = text.replace("\n", "\r\n")
        raw = text.encode("utf-8")
        if len(raw) > self.TEXT_MAX:
            raise FileManagerError(ERR_TOO_LARGE, str(len(raw)))
        real = self.resolve(path)
        tmp = f"{real}.qbot-{os.getpid()}.tmp"

        def write() -> None:
            info = os.stat(real)
            try:
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
                    fh.write(raw)
                    fh.flush()
                    os.fsync(fh.fileno())
                with contextlib.suppress(OSError):
                    os.chown(tmp, info.st_uid, info.st_gid)
                with contextlib.suppress(OSError):
                    os.chmod(tmp, stat.S_IMODE(info.st_mode))
                os.replace(tmp, real)
            finally:
                with contextlib.suppress(OSError):
                    os.remove(tmp)
        self._do(write)
        return os.stat(real).st_mtime_ns

    def delete(self, path: str, recursive: bool = False) -> bool:
        """Delete a file, a symlink, or a directory. A non-empty directory needs recursive=True. This is
        irreversible, so the front-ends confirm first. Refuses to delete a root."""
        self._require_write()
        real = self.item(path)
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

    # ---- trash (v2.37): delete moves here first, so it can be restored ----

    TRASH_DIR = ".qbot_trash"

    @staticmethod
    def _fs_root(path: str) -> str:
        """The mount point containing path (walk up while the device id stays the same)."""
        try:
            dev = os.lstat(path).st_dev   # a link lives where it is, not where it points
        except OSError:
            return os.path.dirname(path) or "/"
        cur = path
        while True:
            parent = os.path.dirname(cur) or "/"
            if parent == cur:
                return cur
            try:
                if os.stat(parent).st_dev != dev:
                    return cur
            except OSError:
                return cur
            cur = parent

    def _trash_dir_for(self, real_path: str) -> str:
        """Trash folder for an item: its own mount's `.qbot_trash` when that is inside the roots (so a big
        file on an external disk is a fast same-fs move), otherwise the containing root's `.qbot_trash`."""
        fs = self._fs_root(real_path)
        if self._within_roots(fs):
            return os.path.join(fs, self.TRASH_DIR)
        for root in self._roots:
            if real_path == root or real_path.startswith(root.rstrip("/") + "/"):
                return os.path.join(root, self.TRASH_DIR)
        return os.path.join(self._roots[0], self.TRASH_DIR)

    def trash(self, path: str) -> str:
        """Move an item into a trash folder on its own filesystem (a fast same-fs rename), remembering its
        original location so it can be restored. Raises like delete()."""
        self._require_write()
        real = self.item(path)
        if self._is_root(real):
            raise FileManagerError(ERR_NOT_ALLOWED, "root")
        if not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, path)
        if self.TRASH_DIR in real.split(os.sep):
            raise FileManagerError(ERR_NOT_ALLOWED, "already in trash")
        trash_dir = self._trash_dir_for(real)
        try:
            os.makedirs(trash_dir, exist_ok=True)
        except OSError as exc:
            raise FileManagerError(ERR_IO, str(exc)) from exc
        stamp = int(time.time())
        trashed = os.path.join(trash_dir, f"{stamp}__{os.path.basename(real)}")
        n = 1
        while os.path.lexists(trashed):
            trashed = os.path.join(trash_dir, f"{stamp}_{n}__{os.path.basename(real)}")
            n += 1
        self._do(os.rename, real, trashed)
        try:
            with open(trashed + ".meta", "w", encoding="utf-8") as fh:
                fh.write(real)
        except OSError:
            pass
        return trashed

    def list_trash(self, roots: list[str] | None = None) -> list[dict[str, Any]]:
        """Trashed items across the given storage roots (or the configured roots)."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for base in (roots or self._roots):
            trash_dir = self._trash_dir_for(os.path.realpath(base))
            if trash_dir in seen or not os.path.isdir(trash_dir):
                continue
            seen.add(trash_dir)
            for name in sorted(os.listdir(trash_dir)):
                if name.endswith(".meta"):
                    continue
                full = os.path.join(trash_dir, name)
                original = ""
                try:
                    with open(full + ".meta", encoding="utf-8") as fh:
                        original = fh.read().strip()
                except OSError:
                    pass
                entry = self._entry(name, full)
                out.append({**entry.as_dict(), "original": original,
                            "display": name.split("__", 1)[-1]})
        out.sort(key=lambda e: e["mtime"], reverse=True)
        return out

    def restore(self, trashed_path: str) -> str:
        """Move a trashed item back to where it came from; fails if the target already exists."""
        self._require_write()
        real = self.item(trashed_path)
        if self.TRASH_DIR not in real.split(os.sep) or not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, trashed_path)
        original = ""
        try:
            with open(real + ".meta", encoding="utf-8") as fh:
                original = fh.read().strip()
        except OSError:
            pass
        if not original:
            raise FileManagerError(ERR_IO, "no original path")
        original = self.item(original)
        if os.path.lexists(original):
            raise FileManagerError(ERR_EXISTS, os.path.basename(original))
        self._do(lambda: os.makedirs(os.path.dirname(original), exist_ok=True))
        self._do(os.rename, real, original)
        with contextlib.suppress(OSError):
            os.remove(real + ".meta")
        return original

    def purge(self, trashed_path: str) -> bool:
        """Permanently delete a single trashed item (and its sidecar)."""
        self._require_write()
        real = self.item(trashed_path)
        if self.TRASH_DIR not in real.split(os.sep) or not os.path.lexists(real):
            raise FileManagerError(ERR_NOT_FOUND, trashed_path)
        if os.path.islink(real) or not os.path.isdir(real):
            self._do(os.remove, real)
        else:
            self._do(shutil.rmtree, real)
        with contextlib.suppress(OSError):
            os.remove(real + ".meta")
        return True

    def empty_trash(self, roots: list[str] | None = None) -> int:
        """Permanently delete every trashed item; returns how many were removed."""
        self._require_write()
        count = 0
        for item in self.list_trash(roots):
            with contextlib.suppress(FileManagerError):
                self.purge(item["path"])
                count += 1
        return count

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
