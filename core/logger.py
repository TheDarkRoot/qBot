from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from collections.abc import Iterable
from logging.handlers import RotatingFileHandler
from pathlib import Path


class RedactingFormatter(logging.Formatter):
    """Mask Telegram tokens and configured secrets across messages and tracebacks."""

    _TOKEN_PATTERN = re.compile(r"(bot\d+:)[A-Za-z0-9_-]+")

    def __init__(
        self,
        fmt: str,
        datefmt: str,
        secrets: Iterable[str],
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        # Keep the list by reference instead of copying it, so passwords added at run time
        # (settings / profiles) are masked automatically as well.
        self._secrets: list[str] = secrets if isinstance(secrets, list) else list(secrets)

    def _redact(self, text: str) -> str:
        masked = self._TOKEN_PATTERN.sub(r"\1[REDACTED]", text)
        for secret in sorted({str(s) for s in list(self._secrets) if s and len(str(s)) >= 4}, key=len, reverse=True):
            if secret in masked:
                masked = masked.replace(secret, "[REDACTED]")
        return masked

    def redact(self, text: str) -> str:
        """The same masking for text that does not go through logging (e.g. sent to Telegram)."""
        return self._redact(text)

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return self._redact(formatted)


class RepeatFilter(logging.Filter):
    """Let one copy of a message through per window; later copies are counted, not written.

    Messages that differ only in numbers count as the same message, so a "network error, retrying"
    line every 5 seconds during a long outage becomes one line every few minutes. Each handler needs
    its own instance (a record passes every handler's filters).
    """

    _MAX_KEYS = 500

    def __init__(self, window_sec: float = 300.0) -> None:
        super().__init__()
        self._window = window_sec
        self._seen: dict[tuple[str, int, str], list[float]] = {}   # key -> [first time, suppressed count]
        self._lock = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            text = record.getMessage()
        except Exception:  # a broken format string is still logged, unfiltered
            return True
        key = (record.name, record.levelno, re.sub(r"\d+", "#", text)[:300])
        now = time.monotonic()
        with self._lock:
            entry = self._seen.get(key)
            if entry is not None and now - entry[0] < self._window:
                entry[1] += 1
                return False
            suppressed = int(entry[1]) if entry is not None else 0
            self._seen[key] = [now, 0]
            if len(self._seen) > self._MAX_KEYS:
                for old_key in sorted(self._seen, key=lambda k: self._seen[k][0])[: len(self._seen) // 2]:
                    del self._seen[old_key]
        if suppressed:
            record.msg = f"{text} [repeated {suppressed} more times in the last {int(self._window // 60)} min]"
            record.args = None
        return True


def setup_logger(
    level_name: str = "INFO",
    secrets: Iterable[str] = (),
    log_to_file: bool = False,
    log_file: Path | None = None,
) -> logging.Logger:
    logger = logging.getLogger("qbot")
    level = getattr(logging, level_name.upper(), logging.INFO)
    logger.setLevel(level)
    logger.handlers.clear()
    logger.propagate = False

    formatter = RedactingFormatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        secrets=secrets,
    )

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(RepeatFilter())
    # As a service the console goes to /tmp/qbot.log, which lives in RAM on routers and is not rotated:
    # there it only gets warnings and errors; the rotated log file below keeps everything.
    if log_to_file and log_file is not None and not _is_tty(sys.stderr):
        stream_handler.setLevel(logging.WARNING)
    logger.addHandler(stream_handler)

    if log_to_file and log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(log_file.parent, 0o700)
                if not log_file.exists():
                    log_file.touch(mode=0o600)
                os.chmod(log_file, 0o600)
            except OSError:
                pass
        file_handler = RotatingFileHandler(
            filename=str(log_file),
            maxBytes=1_048_576,  # 1 MB per file
            backupCount=2,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(RepeatFilter())
        logger.addHandler(file_handler)

    return logger


def _is_tty(stream: object) -> bool:
    try:
        return bool(stream.isatty())  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        return False
