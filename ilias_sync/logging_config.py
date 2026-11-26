"""Quiet application logging with defensive redaction."""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from rich.logging import RichHandler

from ilias_sync.utils import ensure_private_directory, sanitize_url


_URL = re.compile(r"https?://[^\s<>\"']+")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|cookie|authorization|auth[_-]?header|"
    r"access[_-]?token|refresh[_-]?token|session[_-]?id|csrf)\b"
    r"(\s*[:=]\s*)([^\s,;]+)"
)
_AUXILIARY_LOG_NAMES = (
    "menubar-launch.log",
    "menubar.stdout.log",
    "menubar.stderr.log",
)


def sanitize_log_message(message: str) -> str:
    message = _URL.sub(lambda match: sanitize_url(match.group(0)), message)
    return _SECRET_ASSIGNMENT.sub(r"\1\2[REDACTED]", message)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = sanitize_log_message(record.getMessage())
        record.args = ()
        # Avoid an unredacted exception representation being appended by a formatter.
        record.exc_info = None
        record.exc_text = None
        return True


def rotate_auxiliary_logs(
    log_dir: Path,
    *,
    max_bytes: int = 1_000_000,
    backup_count: int = 2,
) -> None:
    """Bound plain launcher logs that are not managed by logging handlers."""

    if max_bytes < 1 or backup_count < 1:
        raise ValueError("Log-Grenzen müssen positiv sein")
    for name in _AUXILIARY_LOG_NAMES:
        path = log_dir / name
        try:
            if path.is_file() and path.stat().st_size > max_bytes:
                for index in range(backup_count, 0, -1):
                    source = (
                        path
                        if index == 1
                        else path.with_name(f"{path.name}.{index - 1}")
                    )
                    destination = path.with_name(f"{path.name}.{index}")
                    if source.is_file():
                        os.replace(source, destination)
            for index in range(1, backup_count + 1):
                backup = path.with_name(f"{path.name}.{index}")
                if backup.is_file() and backup.stat().st_size > max_bytes:
                    with backup.open("rb") as handle:
                        handle.seek(-max_bytes, os.SEEK_END)
                        tail = handle.read()
                    with backup.open("wb") as handle:
                        handle.write(tail)
                    os.chmod(backup, 0o600)
        except OSError:
            # Logging must never prevent the app from starting.
            continue


def configure_logging(log_dir: Path, *, verbose: bool) -> Path:
    ensure_private_directory(log_dir.parent)
    ensure_private_directory(log_dir)
    rotate_auxiliary_logs(log_dir)
    log_path = log_dir / "ilias-sync.log"

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)

    redactor = RedactingFilter()
    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    file_handler.addFilter(redactor)
    root.addHandler(file_handler)

    console_handler = RichHandler(
        level=logging.DEBUG if verbose else logging.WARNING,
        show_path=False,
        show_time=False,
        rich_tracebacks=False,
        markup=False,
    )
    console_handler.addFilter(redactor)
    root.addHandler(console_handler)

    logging.getLogger("asyncio").setLevel(logging.WARNING)
    return log_path
