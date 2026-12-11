from __future__ import annotations

import logging
import os
import re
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

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return self._redact(formatted)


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
            maxBytes=1_048_576,  # En fazla 1 MB
            backupCount=2,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger