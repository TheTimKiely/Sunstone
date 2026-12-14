"""Where log messages go: INFO to the console, DEBUG to the log file, never third-party detail."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from sunstone.logging_setup import (
    configure_logging,
    configure_logging_for_mcp_server,
    remove_logging_handlers,
)

EXAMPLE_LOGGER_NAME = "sunstone.example_module"


def read_log_file(log_file: Path) -> str:
    """Close the handlers first, so every message has been written to the file."""
    remove_logging_handlers()
    return log_file.read_text(encoding="utf-8")


def test_console_shows_info_and_log_file_keeps_debug(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log_file = configure_logging(tmp_path)
    example_logger = logging.getLogger(EXAMPLE_LOGGER_NAME)

    example_logger.debug("Detail for troubleshooting.")
    example_logger.info("Normal progress.")

    console = capsys.readouterr().err
    assert "Normal progress." in console
    assert "Detail for troubleshooting." not in console
    log_text = read_log_file(log_file)
    assert log_file == tmp_path / "sunstone.log"
    assert "Detail for troubleshooting." in log_text
    assert "Normal progress." in log_text


def test_log_line_has_utc_time_level_module_and_function(tmp_path: Path) -> None:
    log_file = configure_logging(tmp_path)

    logging.getLogger(EXAMPLE_LOGGER_NAME).info("Normal progress.")

    last_line = read_log_file(log_file).splitlines()[-1]
    expected = (
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z INFO     "
        r"sunstone\.example_module\.test_log_line_has_utc_time_level_module_and_function: Normal progress\."
    )
    assert re.fullmatch(expected, last_line)


def test_configuring_twice_does_not_write_messages_twice(tmp_path: Path) -> None:
    configure_logging(tmp_path)
    log_file = configure_logging(tmp_path)

    logging.getLogger(EXAMPLE_LOGGER_NAME).info("Written once.")

    assert len(logging.getLogger("sunstone").handlers) == 2  # one console, one file
    assert read_log_file(log_file).count("Written once.") == 1


def test_third_party_debug_detail_is_not_logged(tmp_path: Path) -> None:
    # boto3 logs HTTP request headers at DEBUG; those must never reach Sunstone's log.
    log_file = configure_logging(tmp_path)

    logging.getLogger("botocore").debug("Request headers would appear here.")

    assert "Request headers" not in read_log_file(log_file)


def test_mcp_server_logging_records_library_warnings_once_and_sunstone_messages_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log_file = configure_logging_for_mcp_server(tmp_path)

    logging.getLogger(EXAMPLE_LOGGER_NAME).info("Sunstone progress.")
    logging.getLogger("mcp.server").warning("Protocol warning.")
    logging.getLogger("mcp.server").info("Library chatter.")
    logging.getLogger("botocore").debug("Request headers would appear here.")

    console = capsys.readouterr()
    assert console.out == ""  # standard output carries the MCP messages; nothing is logged there
    assert console.err.count("Sunstone progress.") == 1
    assert console.err.count("Protocol warning.") == 1
    log_text = read_log_file(log_file)
    assert log_text.count("Sunstone progress.") == 1
    assert log_text.count("Protocol warning.") == 1
    assert "Library chatter." not in log_text
    assert "Request headers" not in log_text
    # remove_logging_handlers (in read_log_file) undid the setup.
    assert "LibraryWarningsHandler" not in str(logging.getLogger().handlers)
    assert logging.getLogger("sunstone").propagate
