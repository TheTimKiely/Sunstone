"""One place for Sunstone's logging configuration.

Sunstone logs what it is doing so you can follow a run while it happens and
read it back afterwards:

- The console shows INFO and above: the normal progress of each step.
- logs/sunstone.log keeps everything from DEBUG up, for troubleshooting.

Only loggers inside the ``sunstone`` package are configured. Third-party
libraries such as boto3 and google-cloud-bigquery are deliberately left out:
at DEBUG level they log HTTP request headers, which can include signed
credentials, and Sunstone must never write credentials to a log.

Times are written in UTC, like every other timestamp Sunstone stores.
"""

from __future__ import annotations

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

PACKAGE_LOGGER_NAME = "sunstone"
LOG_FILE_NAME = "sunstone.log"
# Start a new log file after about 5 MB and keep the five most recent
# (sunstone.log.1 to sunstone.log.5), so a DEBUG log of many runs cannot fill the disk.
MAXIMUM_LOG_FILE_BYTES = 5 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 5
# Timestamp, level, logger name (the module path), function name, then the message.
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s.%(funcName)s: %(message)s"
LOG_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"  # ISO 8601; the Z means UTC

logger = logging.getLogger(__name__)


def configure_logging(log_dir: Path) -> Path:
    """Send Sunstone's log messages to the console (INFO) and to a log file (DEBUG).

    Safe to call more than once in one process, as the CLI tests do: handlers
    from an earlier call are removed first, so no message is written twice.
    Returns the path of the log file.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILE_NAME

    formatter = logging.Formatter(LOG_FORMAT, LOG_TIME_FORMAT)
    formatter.converter = time.gmtime  # format times in UTC rather than local time

    # Standard error, so results a command prints on standard output stay separate.
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=MAXIMUM_LOG_FILE_BYTES,
        backupCount=LOG_FILE_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    remove_logging_handlers()
    package_logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    package_logger.setLevel(logging.DEBUG)
    package_logger.addHandler(console_handler)
    package_logger.addHandler(file_handler)
    logger.debug(
        "Logging configured: the console shows INFO and above; %s keeps DEBUG and above.", log_file
    )
    return log_file


def human_size(size_bytes: int) -> str:
    """A size in bytes for a log message, such as 12.4 MB."""
    if size_bytes < 1024:
        return f"{size_bytes:,} bytes"
    size = size_bytes / 1024
    for unit in ("KB", "MB"):
        if size < 1024:
            return f"{size:,.1f} {unit}"
        size /= 1024
    return f"{size:,.1f} GB"


def remove_logging_handlers() -> None:
    """Detach and close the handlers configure_logging added, which also releases the log file."""
    package_logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    for handler in list(package_logger.handlers):
        package_logger.removeHandler(handler)
        handler.close()
