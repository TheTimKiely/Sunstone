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

The MCP servers use configure_logging_for_mcp_server instead, which also records other
libraries' warnings and errors, because nobody watches their console. The HTTP MCP server
(`sunstone mcp serve-http`) writes to its own file, logs/sunstone_mcp_http.log, and puts the
request ID of the call that caused it on every line, so one search finds one call's lines.
[logging] format in src/sunstone/config/mcp_server.toml switches that file to JSON for Seq:
logs/sunstone_mcp_http.clef, one CLEF event per line (ClefFormatter). The console stays text.
"""

from __future__ import annotations

import json
import logging
import time
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from sunstone.config import INSTALL_SETTINGS_DIR

PACKAGE_LOGGER_NAME = "sunstone"
LOG_FILE_NAME = "sunstone.log"
# Start a new log file after about 5 MB and keep the five most recent
# (sunstone.log.1 to sunstone.log.5), so a DEBUG log of many runs cannot fill the disk.
MAXIMUM_LOG_FILE_BYTES = 5 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 5
# Timestamp, level, logger name (the module path), function name, then the message.
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s.%(funcName)s: %(message)s"
LOG_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"  # ISO 8601; the Z means UTC
# The HTTP MCP server's own log, kept apart from ingestion and simulation runs. Each line also
# shows the request ID of the MCP call that caused it ("-" outside any call).
MCP_HTTP_LOG_FILE_NAME = "sunstone_mcp_http.log"
MCP_HTTP_LOG_FORMAT = (
    "%(asctime)s %(levelname)-8s [req=%(request_id)s] %(name)s.%(funcName)s: %(message)s"
)
NO_REQUEST_ID = "-"
# In JSON mode the server writes Seq's Compact Log Event Format (CLEF) to this file instead.
MCP_HTTP_CLEF_FILE_NAME = "sunstone_mcp_http.clef"
MCP_SERVER_SETTINGS_PATH = INSTALL_SETTINGS_DIR / "mcp_server.toml"
LOG_FORMATS = ("text", "json")
# Python's level names as Seq names them in CLEF's @l.
SEQ_LEVELS = {
    "DEBUG": "Debug",
    "INFO": "Information",
    "WARNING": "Warning",
    "ERROR": "Error",
    "CRITICAL": "Fatal",
}

# The request ID of the MCP call this code is running for. A ContextVar, so calls served at
# the same time each keep their own, including in the worker threads FastMCP runs tools in.
_request_id: ContextVar[str] = ContextVar("sunstone_request_id", default=NO_REQUEST_ID)
# More fields of that call for the JSON log, such as its QuestionId and SessionId, as pairs.
_call_fields: ContextVar[tuple[tuple[str, str], ...]] = ContextVar(
    "sunstone_call_fields", default=()
)

logger = logging.getLogger(__name__)


@contextmanager
def log_request_id(request_id: str) -> Iterator[None]:
    """Stamp request_id on every log line written inside the block."""
    token = _request_id.set(request_id)
    try:
        yield
    finally:
        _request_id.reset(token)


@contextmanager
def log_call_fields(**fields: str | None) -> Iterator[None]:
    """Add these fields, such as QuestionId and SessionId, to every JSON (CLEF) log line
    written inside the block. A field given as None is left out. The text log does not show
    them: its lines keep the request ID only."""
    token = _call_fields.set(
        tuple((name, value) for name, value in fields.items() if value is not None)
    )
    try:
        yield
    finally:
        _call_fields.reset(token)


def current_request_id() -> str | None:
    """The request ID of the MCP call this code is running for, or None outside any call."""
    request_id = _request_id.get()
    return None if request_id == NO_REQUEST_ID else request_id


def mcp_server_log_format(settings_path: Path = MCP_SERVER_SETTINGS_PATH) -> str:
    """The HTTP MCP server's log format from [logging] format: "text" or "json". "text" when
    the setting is absent; ValueError for any other value."""
    settings = tomllib.loads(settings_path.read_text(encoding="utf-8"))
    log_format = settings.get("logging", {}).get("format", "text")
    if log_format not in LOG_FORMATS:
        raise ValueError(
            f"[logging] format in {settings_path} must be 'text' or 'json'; it is {log_format!r}."
        )
    return log_format


def mcp_server_keeps_results(settings_path: Path = MCP_SERVER_SETTINGS_PATH) -> bool:
    """Whether the HTTP MCP server keeps what each call returned (mcp_call_results), from
    [logging] keep_results. True when the setting is absent; ValueError unless true or false.

    The results file holds the answers as the client got them, billing figures included."""
    settings = tomllib.loads(settings_path.read_text(encoding="utf-8"))
    keep = settings.get("logging", {}).get("keep_results", True)
    if not isinstance(keep, bool):
        raise ValueError(
            f"[logging] keep_results in {settings_path} must be true or false; it is {keep!r}."
        )
    return keep


class ClefFormatter(logging.Formatter):
    """One log record as one line of Seq's Compact Log Event Format (CLEF): @t the UTC time,
    @m the message, @l the level, @x the traceback, @tr and @sp the trace and span (when
    tracing is on), plus RequestId and the call's other fields such as QuestionId and
    SessionId (inside an MCP call), SourceContext (the logger name) and Function. Seq indexes
    the extra fields, so it can filter by RequestId or QuestionId."""

    def format(self, record: logging.LogRecord) -> str:
        moment = datetime.fromtimestamp(record.created, UTC)
        event: dict[str, str] = {
            "@t": moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "@m": record.getMessage(),
            "@l": SEQ_LEVELS.get(record.levelname, record.levelname),
        }
        if record.exc_info:
            event["@x"] = self.formatException(record.exc_info)
        elif record.exc_text:
            event["@x"] = record.exc_text
        if record.stack_info:
            event["@x"] = event.get("@x", "") + self.formatStack(record.stack_info)
        request_id = getattr(record, "request_id", NO_REQUEST_ID)
        if request_id != NO_REQUEST_ID:
            event["RequestId"] = request_id
        event.update(getattr(record, "call_fields", ()))
        event.update(_trace_fields())
        event["SourceContext"] = record.name
        event["Function"] = record.funcName
        return json.dumps(event, ensure_ascii=False)


def _trace_fields() -> dict[str, str]:
    """CLEF's @tr and @sp: the OpenTelemetry trace and span the message was logged in, as
    hex, so Seq can link the event to its trace. Empty outside a recorded span, and when the
    OpenTelemetry API is not installed."""
    try:
        from opentelemetry import trace
    except ImportError:
        return {}
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return {}
    return {"@tr": format(context.trace_id, "032x"), "@sp": format(context.span_id, "016x")}


class _RequestIdFilter(logging.Filter):
    """Adds the current request ID, and the call's other fields, to each record, for formats
    that show them."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id.get()
        record.call_fields = _call_fields.get()
        return True


def configure_logging(
    log_dir: Path,
    *,
    file_name: str = LOG_FILE_NAME,
    log_format: str = LOG_FORMAT,
    file_formatter: logging.Formatter | None = None,
) -> Path:
    """Send Sunstone's log messages to the console (INFO) and to a log file (DEBUG).

    log_format lays out the console's lines, and the file's unless file_formatter is given
    (ClefFormatter, for Seq).

    Safe to call more than once in one process, as the CLI tests do: handlers
    from an earlier call are removed first, so no message is written twice.
    Returns the path of the log file.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / file_name

    formatter = logging.Formatter(log_format, LOG_TIME_FORMAT)
    formatter.converter = time.gmtime  # format times in UTC rather than local time

    # Standard error, so results a command prints on standard output stay separate.
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(_RequestIdFilter())

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=MAXIMUM_LOG_FILE_BYTES,
        backupCount=LOG_FILE_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(file_formatter or formatter)
    file_handler.addFilter(_RequestIdFilter())

    remove_logging_handlers()
    package_logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    package_logger.setLevel(logging.DEBUG)
    package_logger.addHandler(console_handler)
    package_logger.addHandler(file_handler)
    logger.debug(
        "Logging configured: the console shows INFO and above; %s keeps DEBUG and above.", log_file
    )
    return log_file


def configure_logging_for_mcp_server(
    log_dir: Path,
    *,
    file_name: str = LOG_FILE_NAME,
    log_format: str = LOG_FORMAT,
    file_formatter: logging.Formatter | None = None,
) -> Path:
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

    The HTTP server passes MCP_HTTP_LOG_FILE_NAME and MCP_HTTP_LOG_FORMAT, or for Seq
    MCP_HTTP_CLEF_FILE_NAME and a ClefFormatter; the stdio server keeps the defaults.
    """
    log_file = configure_logging(
        log_dir, file_name=file_name, log_format=log_format, file_formatter=file_formatter
    )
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
