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

The MCP server (`sunstone mcp serve`) uses configure_logging_for_mcp_server instead, which
also records other libraries' warnings and errors, because nobody watches its console.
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


def configure_logging_for_mcp_server(log_dir: Path) -> Path:
    """Logging for the MCP server, which an AI app starts in the background.

    Sunstone's own messages go where configure_logging sends them. In addition, warnings and
    errors from other libraries (the MCP SDK, psycopg) go to the same console and log file, so
    a protocol or connection problem is recorded even though nobody watches the console.
    WARNING and above only: the credential risk described at the top of this module is in
    third-party DEBUG detail, which stays off.

    The console is standard error. Standard output carries the MCP messages themselves, so
    nothing may be logged there.

    Setting up the root logger here also stops the MCP SDK from adding its own console
    handler, which would print every Sunstone message a second time.
    """
    log_file = configure_logging(log_dir)
    package_logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    # Sunstone's messages are handled once, by its own handlers, not again through the root.
    package_logger.propagate = False
    logging.getLogger().addHandler(_LibraryWarningsHandler(package_logger.handlers))
    logger.debug("Other libraries' warnings and errors also go to the console and %s.", log_file)
    return log_file


class _LibraryWarningsHandler(logging.Handler):
    """Passes other libraries' WARNING and higher messages on to Sunstone's own handlers."""

    def __init__(self, sunstone_handlers: list[logging.Handler]) -> None:
        super().__init__(level=logging.WARNING)
        self.sunstone_handlers = list(sunstone_handlers)

    def emit(self, record: logging.LogRecord) -> None:
        for handler in self.sunstone_handlers:
            handler.handle(record)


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
    """Detach and close the handlers configure_logging added, which also releases the log file.

    Also undoes configure_logging_for_mcp_server.
    """
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        if isinstance(handler, _LibraryWarningsHandler):
            root_logger.removeHandler(handler)
    package_logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    for handler in list(package_logger.handlers):
        package_logger.removeHandler(handler)
        handler.close()
    package_logger.propagate = True
