"""Open an archive on the device: zip, tar and gz with Python itself, rar and 7z with a program from Entware.

An archive is a stranger's file. Nothing in it may land outside its own new folder, links in it are left out, and it
may not fill the disk. Everything is first put into a hidden folder beside it and only then gets its name, so a
stopped or broken one leaves nothing behind.
"""

from __future__ import annotations

import contextlib
import gzip
import os
import re
import secrets
import shutil
import stat
import subprocess
import tarfile
import threading
import time
import zipfile
from collections.abc import Callable
from typing import Any

Tick = Callable[[int], None]
BLOCK = 256 * 1024
SPARE = 200 * 1024 * 1024      # what stays free on the disk
MAX_FILES = 50_000
_TAR = re.compile(r"\.(tar|tgz|tbz2|txz|tar\.(gz|bz2|xz))$", re.I)
PROGRAMS = {"rar": ("unrar", "7zz", "7z"), "7z": ("7zz", "7z", "7za", "7zr")}
PACKAGES = {"rar": ("unrar", "7zip", "p7zip-full", "p7zip"), "7z": ("7zip", "p7zip-full", "p7zip")}


class UnpackError(Exception):
    """The message is a code: tool, locked, broken, no_space, kind."""


def kind_of(name: str) -> str:
    """zip, tar, gz, rar or 7z; "" for anything else and for the later volumes of a split archive."""
    low = name.lower()
    if _TAR.search(low):
        return "tar"
    if re.search(r"\.part0*([2-9]|\d{2,})\.rar$", low) and not re.search(r"\.part0*1\.rar$", low):
        return ""
    ext = low.rsplit(".", 1)[-1]
    return ext if ext in ("zip", "gz", "rar", "7z") else ""


def program(kind: str) -> str:
    return next((found for name in PROGRAMS.get(kind, ()) if (found := shutil.which(name) or shutil.which(name, path="/opt/bin:/opt/sbin"))), "")


def ready() -> dict[str, bool]:
    return {"rar": bool(program("rar")), "7z": bool(program("7z"))}


def _plain_name(name: str) -> str:
    stem = _TAR.sub("", os.path.basename(name))
    return re.sub(r"(\.part0*1)?\.(zip|rar|7z|gz)$", "", stem, flags=re.I) or "archive"


def _free_name(folder: str, name: str) -> str:
    target, n = os.path.join(folder, name), 2
    while os.path.lexists(target):
        target, n = os.path.join(folder, f"{name} ({n})"), n + 1
    return target


def _inside(base: str, name: str) -> str | None:
    """Where an entry goes; None for a name that is not a plain path inside the folder."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts or any("\0" in p or len(p.encode("utf-8", "replace")) > 255 for p in parts):
        return None
    return os.path.join(base, *parts)


def _room(folder: str) -> int:
    return shutil.disk_usage(folder).free - SPARE


def _pour(src: Any, target: str, room: list[int], tick: Tick) -> None:
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "xb") as out:
        while block := src.read(BLOCK):
            room[0] -= len(block)
            if room[0] < 0:
                raise UnpackError("no_space")
            out.write(block)
            tick(len(block))


def size_hint(path: str) -> int:
    """What the progress is measured against; 0 when it is not known beforehand."""
    if kind_of(path) == "zip":
        with contextlib.suppress(OSError, zipfile.BadZipFile), zipfile.ZipFile(path) as z:
            return sum(i.file_size for i in z.infolist())
    return os.path.getsize(path) if kind_of(path) in ("tar", "gz") else 0


def _zip(path: str, base: str, tick: Tick) -> None:
    room = [_room(base)]
    with zipfile.ZipFile(path) as z:
        rows = z.infolist()
        if len(rows) > MAX_FILES or sum(i.file_size for i in rows) > room[0]:
            raise UnpackError("no_space")
        for info in rows:
            if info.flag_bits & 1:
                raise UnpackError("locked")
            target = _inside(base, info.filename)
            if target is None or stat.S_ISLNK(info.external_attr >> 16):
                continue
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            with z.open(info) as src:
                _pour(src, target, room, tick)


def _tar(path: str, base: str, tick: Tick) -> None:
    room, count, at = [_room(base)], 0, 0

    def step(_n: int = 0) -> None:
        nonlocal at
        now = raw.tell()
        tick(max(0, now - at))
        at = max(at, now)
    with open(path, "rb") as raw, tarfile.open(fileobj=raw, mode="r:*") as t:
        for info in t:
            count += 1
            if count > MAX_FILES:
                raise UnpackError("no_space")
            target = _inside(base, info.name)
            if target is None or not (info.isreg() or info.isdir()):
                continue
            if info.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            src = t.extractfile(info)
            if src is not None:
                with src:
                    _pour(src, target, room, step)
            step()


def _gz(path: str, base: str, tick: Tick) -> None:
    target = _inside(base, _plain_name(path))
    if target is None:
        raise UnpackError("broken")
    at = 0

    def step(_n: int) -> None:
        nonlocal at
        now = raw.tell()
        tick(max(0, now - at))
        at = max(at, now)
    with open(path, "rb") as raw, gzip.open(raw) as src:
        _pour(src, target, [_room(base)], step)


def _used(folder: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size
    return total


def _outside(path: str, base: str, tick: Tick, kind: str) -> None:
    """rar and 7z: a program of its own, watched from here, the first to go when memory runs out."""
    tool = program(kind)
    if not tool:
        raise UnpackError("tool")
    args = [tool, "x", "-y", "-p-", "-idq", "--", path, base + "/"] if os.path.basename(tool) == "unrar" else [tool, "x", "-y", "-bd", "-p-", "-mmt1", f"-o{base}", "--", path]
    proc = subprocess.Popen(["/bin/sh", "-c", 'echo 1000 > /proc/self/oom_score_adj 2>/dev/null; exec nice -n 15 "$@"', "sh", *args],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    said: list[str] = []
    err = proc.stderr

    def listen() -> None:   # the pipe is emptied all the time: a full one would stop the program
        for line in err or ():
            if len(said) < 400:
                said.append(line[:300].decode("utf-8", "replace").lower())
    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    try:
        looked, seen = time.monotonic(), 0
        while proc.poll() is None:
            time.sleep(0.5)
            tick(0)
            if time.monotonic() - looked > 3:
                looked = time.monotonic()
                now = _used(base)
                tick(max(0, now - seen))
                seen = max(seen, now)
                if _room(base) < 0:
                    raise UnpackError("no_space")
        listener.join(5)
        text = "".join(said)
        failed = [ln for ln in text.splitlines() if ln.startswith("error") and not ln.startswith("errors:")]
        only_links = bool(failed) and all("link path" in ln for ln in failed)   # 7-Zip leaves a dangerous link out and calls that an error
        if proc.returncode and not only_links:
            raise UnpackError("locked" if "password" in text or "encrypted" in text else "broken")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        listener.join(3)
        if err:
            err.close()
    for root, dirs, files in os.walk(base):   # links and devices are not wanted
        for name in [*dirs, *files]:
            full = os.path.join(root, name)
            if not (stat.S_ISREG(mode := os.lstat(full).st_mode) or stat.S_ISDIR(mode)):
                os.unlink(full)


def unpack(path: str, folder: str, tick: Tick) -> str:
    """Open the archive into a new folder of `folder`; returns it. `tick` hears of progress and may raise to stop."""
    kind = kind_of(path)
    if not kind:
        raise UnpackError("kind")
    base = os.path.join(folder, f".qbot-unpack-{secrets.token_hex(4)}")
    os.mkdir(base)
    try:
        try:
            if kind in ("rar", "7z"):
                _outside(path, base, tick, kind)
            else:
                {"zip": _zip, "tar": _tar, "gz": _gz}[kind](path, base, tick)
        except (zipfile.BadZipFile, tarfile.TarError, EOFError, gzip.BadGzipFile, NotImplementedError, RuntimeError) as exc:
            raise UnpackError("locked" if "password" in str(exc).lower() else "broken") from exc
        inside = os.listdir(base)
        if not inside:
            raise UnpackError("broken")
        if len(inside) == 1:   # the archive has a folder (or a single file) of its own: no second one around it
            target = _free_name(folder, inside[0])
            os.rename(os.path.join(base, inside[0]), target)
        else:
            target = _free_name(folder, _plain_name(path))
            os.rename(base, target)
        return target
    finally:
        shutil.rmtree(base, ignore_errors=True)


def archives(root: str, most: int = 20) -> list[str]:
    """The archives of a finished torrent: a file, or those in a folder."""
    if os.path.isfile(root):
        return [root] if kind_of(root) else []
    found: list[str] = []
    for folder, _dirs, files in os.walk(root):
        found += [os.path.join(folder, f) for f in sorted(files) if kind_of(f)]
        if len(found) >= most:
            break
    return found[:most]
