"""The HTTP MCP server's log in Seq's JSON format (CLEF: one JSON object per line, with @t,
@m, @l and @x), chosen by [logging] format in src/sunstone/config/mcp_server.toml."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from typer.testing import CliRunner

from sunstone import cli
from sunstone.logging_setup import (
    MCP_HTTP_CLEF_FILE_NAME,
    ClefFormatter,
    configure_logging_for_mcp_server,
    log_request_id,
    mcp_server_log_format,
    remove_logging_handlers,
)
from sunstone.mcp_call_history import mcp_calls, read_log_lines

EXAMPLE = logging.getLogger("sunstone.example_module")


def settings_file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "mcp_server.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('[logging]\nformat = "text"\n', "text"),
        ('[logging]\nformat = "json"\n', "json"),
        ("[next_steps]\nspend_rise_threshold = 0.1\n", "text"),  # no [logging]: text
    ],
)
def test_the_log_format_comes_from_the_server_settings(tmp_path, text, expected):
    assert mcp_server_log_format(settings_file(tmp_path, text)) == expected


def test_an_unknown_log_format_is_refused_with_the_choices(tmp_path):
    path = settings_file(tmp_path, '[logging]\nformat = "xml"\n')

    with pytest.raises(ValueError, match="'text' or 'json'"):
        mcp_server_log_format(path)


def clef_events(log_file: Path) -> list[dict]:
    remove_logging_handlers()
    return [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def clef_log(tmp_path):
    log_file = configure_logging_for_mcp_server(
        tmp_path, file_name=MCP_HTTP_CLEF_FILE_NAME, file_formatter=ClefFormatter()
    )
    yield log_file
    remove_logging_handlers()


def test_each_log_record_is_one_clef_event(capsys, tmp_path):
    # Configured here, not in a fixture, so the console handler writes to capsys's stream.
    clef_log = configure_logging_for_mcp_server(
        tmp_path, file_name=MCP_HTTP_CLEF_FILE_NAME, file_formatter=ClefFormatter()
    )
    with log_request_id("0123abcd"):
        EXAMPLE.info("Read %d rows from %s.", 33, "sunstone.fact_cost")
    EXAMPLE.warning("Outside any call.")

    first, second = clef_events(clef_log)[-2:]
    assert clef_log.name == "sunstone_mcp_http.clef"
    assert first["@m"] == "Read 33 rows from sunstone.fact_cost."
    assert first["@l"] == "Information"
    assert first["RequestId"] == "0123abcd"
    assert first["SourceContext"] == "sunstone.example_module"
    assert first["@t"].endswith("Z") and first["@t"][10] == "T"
    assert second["@l"] == "Warning" and "RequestId" not in second
    assert "Read 33 rows" in capsys.readouterr().err  # the console stays plain text


def test_a_traceback_goes_in_the_exception_field(clef_log):
    try:
        raise ValueError("boom")
    except ValueError:
        EXAMPLE.exception("It failed.")

    (event,) = [e for e in clef_events(clef_log) if e["@m"] == "It failed."]
    assert event["@l"] == "Error"
    assert event["@x"].startswith("Traceback") and "ValueError: boom" in event["@x"]


def test_the_call_history_reads_a_clef_log(clef_log):
    with log_request_id("cd66b3c6"):
        logging.getLogger("sunstone.adapters.mcp_http_server").info(
            "Tool summarize_spend started: period='2026-11'"
        )
        logging.getLogger("sunstone.adapters.mcp_http_server").info(
            "Tool summarize_spend finished in 1.03 seconds."
        )
    remove_logging_handlers()

    (call,) = mcp_calls(read_log_lines(clef_log.parent, "json"))
    assert (call.request_id, call.name, call.inputs) == (
        "cd66b3c6",
        "summarize_spend",
        "period='2026-11'",
    )
    assert (call.outcome, call.seconds) == ("ok", 1.03)


def test_serve_http_writes_clef_when_the_setting_says_json(monkeypatch, tmp_path):
    import uvicorn

    import sunstone.adapters.mcp_http_server as mcp_http_server

    monkeypatch.setattr(
        mcp_http_server,
        "serve_http_settings",
        lambda: mcp_http_server.ServeHttpSettings(tmp_path, "json", None),
    )
    monkeypatch.setattr(mcp_http_server, "create_app", lambda **_: "app")
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: None)

    result = CliRunner().invoke(cli.app, ["mcp", "serve-http"])
    remove_logging_handlers()

    assert result.exit_code == 0, result.output
    assert "sunstone_mcp_http.clef" in result.output
    assert (tmp_path / "sunstone_mcp_http.clef").exists()
