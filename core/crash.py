"""How the previous run ended: a marker file exists while qBot runs and is removed on a clean stop.

At the next start a leftover marker means the previous run did not stop cleanly. The details come from
the Entware supervisor (deploy/S99qbot writes .crash_report with the exit code and the last log lines),
from logs/crash.log (uncaught exceptions, written by the hooks below) or, on Linux, from the kernel's
boot id (the router itself restarted: power cut or reboot). The boot id does not depend on the clock,
which is often wrong right after a power cut.
"""

from __future__ import annotations

import faulthandler
import logging
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any

RUN_MARKER = ".qbot_running"
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"
# Exit code of a run that stopped itself because its main loop no longer moved (see main.py).
HANG_EXIT_CODE = 3
CRASH_REPORT = ".crash_report"
CRASH_LOG = Path("logs") / "crash.log"
_CRASH_LOG_MAX = 65_536
_MAX_LINES = 15


def boot_time(proc_stat: str = "/proc/stat") -> float | None:
    """When the system booted (Linux), else None."""
    try:
        with open(proc_stat, encoding="ascii", errors="ignore") as fh:
            for line in fh:
                if line.startswith("btime "):
                    return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def boot_id(path: str = BOOT_ID_FILE) -> str:
    """The kernel's id of this boot (Linux), else ""."""
    try:
        with open(path, encoding="ascii") as fh:
            return fh.read().strip()[:64]
    except OSError:
        return ""


def _marker_boot_id(marker: Path) -> str:
    try:
        parts = marker.read_text(encoding="ascii", errors="ignore").split()
    except OSError:
        return ""
    return parts[2] if len(parts) >= 3 and parts[2] != "-" else ""


def _tail(path: Path, lines: int) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [ln for ln in text.splitlines() if ln.strip()][-lines:]


def previous_exit(base_dir: Path, proc_stat: str = "/proc/stat", boot_id_file: str = BOOT_ID_FILE) -> dict[str, Any] | None:
    """None after a clean stop (or the first run); else what is known about how the last run ended.

    kind: "crash" (exit code and/or last error lines known), "reboot" (the system restarted while qBot
    ran) or "unknown" (stopped without a trace, for example killed when memory ran out).
    """
    marker = base_dir / RUN_MARKER
    report = base_dir / CRASH_REPORT
    if not marker.exists() and not report.exists():
        return None
    try:
        started = marker.stat().st_mtime if marker.exists() else 0.0
    except OSError:
        started = 0.0
    info: dict[str, Any] = {"kind": "unknown", "started": started, "exit_code": None, "lines": [], "boot": None}

    if report.exists():
        info["kind"] = "crash"
        body = _tail(report, 200)
        head, _sep, tail = "\n".join(body).partition("\n---")
        for line in head.splitlines():
            key, _eq, value = line.partition("=")
            if key.strip() == "exit_code" and value.strip().lstrip("-").isdigit():
                info["exit_code"] = int(value.strip())
        info["lines"] = [ln for ln in tail.splitlines() if ln.strip()][-_MAX_LINES:]
        if info["exit_code"] == HANG_EXIT_CODE:
            info["kind"] = "hang"
        try:
            report.unlink()
        except OSError:
            pass
        return info

    then_boot, now_boot = _marker_boot_id(marker), boot_id(boot_id_file)
    if then_boot and now_boot and then_boot != now_boot:
        info["kind"] = "reboot"
        info["boot"] = boot_time(proc_stat)
        return info

    crash_log = base_dir / CRASH_LOG
    try:
        crash_is_new = crash_log.exists() and crash_log.stat().st_mtime >= started - 1
    except OSError:
        crash_is_new = False
    if crash_is_new:
        info["kind"] = "crash"
        info["lines"] = _tail(crash_log, _MAX_LINES)
        return info

    if then_boot and now_boot:
        return info   # same boot: not a reboot
    booted = boot_time(proc_stat)   # older markers have no boot id: compare the times
    if booted is not None and started and booted > started:
        info["kind"] = "reboot"
        info["boot"] = booted
    return info


def dump_threads(base_dir: Path, title: str) -> None:
    """Append the stack of every thread to logs/crash.log (used when qBot is stuck)."""
    path = base_dir / CRASH_LOG
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > _CRASH_LOG_MAX:
            path.write_bytes(path.read_bytes()[-_CRASH_LOG_MAX // 2:])
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {title}\n")
            fh.flush()
            faulthandler.dump_traceback(file=fh, all_threads=True)
    except (OSError, ValueError, RuntimeError):
        pass


def mark_running(base_dir: Path, boot_id_file: str = BOOT_ID_FILE) -> None:
    try:
        (base_dir / RUN_MARKER).write_text(f"{os.getpid()} {int(time.time())} {boot_id(boot_id_file) or '-'}\n", encoding="ascii")
    except OSError:
        pass


def mark_stopped(base_dir: Path) -> None:
    try:
        (base_dir / RUN_MARKER).unlink()
    except OSError:
        pass


def _no_redaction(text: str) -> str:
    return text


def _append_crash(base_dir: Path, title: str, exc_type: type[BaseException], exc: BaseException,
                  tb: TracebackType | None, redact: Callable[[str], str] = _no_redaction) -> str:
    """Append the traceback (secrets masked) to logs/crash.log; returns the masked text."""
    text = redact("".join(traceback.format_exception(exc_type, exc, tb)))
    path = base_dir / CRASH_LOG
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > _CRASH_LOG_MAX:
            keep = path.read_bytes()[-_CRASH_LOG_MAX // 2:]
            path.write_bytes(keep)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)   # private from the first byte
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {title}\n")
            fh.write(text)
        if os.name == "posix":
            os.chmod(path, 0o600)
    except OSError:
        pass
    return text


def install_excepthooks(base_dir: Path, logger: logging.Logger,
                       redact: Callable[[str], str] = _no_redaction) -> None:
    """Uncaught exceptions (main thread and every other thread) go to logs/crash.log and the log.

    The bot token and passwords are masked (`redact`), also in the traceback printed to the console,
    which S99qbot writes to /tmp/qbot.log.
    """
    previous_hook = sys.excepthook

    def _main_hook(exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous_hook(exc_type, exc, tb)
            return
        text = _append_crash(base_dir, "Uncaught exception in the main thread", exc_type, exc, tb, redact)
        logger.critical("Uncaught exception: %s: %s", exc_type.__name__, redact(str(exc)))
        try:
            sys.stderr.write(text)
        except (OSError, ValueError):
            pass

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit or args.exc_value is None:
            return
        name = args.thread.name if args.thread is not None else "?"
        _append_crash(base_dir, f"Uncaught exception in thread {name}", args.exc_type, args.exc_value,
                      args.exc_traceback, redact)
        logger.error("Thread %s stopped by an uncaught exception: %s: %s", name, args.exc_type.__name__,
                     redact(str(args.exc_value)))

    sys.excepthook = _main_hook
    threading.excepthook = _thread_hook
