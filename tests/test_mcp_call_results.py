"""What each MCP call returned, kept beside the HTTP MCP server's log (mcp_call_results):
exactly what the client received, one JSON line per call that succeeded, and none of it in
the log itself."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from metric_core_baseline import EXAMPLE_COMPANY_DIRECTORY
from typer.testing import CliRunner

from sunstone import cli
from sunstone.adapters.mcp_http_server import create_server
from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.logging_setup import (
    MCP_HTTP_CLEF_FILE_NAME,
    MCP_HTTP_LOG_FORMAT,
    ClefFormatter,
    configure_logging_for_mcp_server,
    human_size,
    mcp_server_keeps_results,
    remove_logging_handlers,
)
from sunstone.mcp_call_history import mcp_calls, read_log_lines
from sunstone.mcp_call_results import MCP_HTTP_RESULTS_FILE_NAME, CallResultsFile, kept_results

DATA = InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY)


def wire(result) -> dict:
    """A result as the MCP message carries it: JSON, with the protocol's field names."""
    return result.model_dump(mode="json", by_alias=True, exclude_none=True)


@pytest.fixture
def logged(tmp_path):
    """A server that logs as serve-http does in JSON mode and keeps what each call returned."""
    configure_logging_for_mcp_server(
        tmp_path,
        file_name=MCP_HTTP_CLEF_FILE_NAME,
        log_format=MCP_HTTP_LOG_FORMAT,
        file_formatter=ClefFormatter(),
    )
    results = CallResultsFile(tmp_path / MCP_HTTP_RESULTS_FILE_NAME)
    yield tmp_path, create_server(DATA, results=results)
    results.close()
    remove_logging_handlers()


def request_ids(log_dir: Path) -> list[str]:
    return [call.request_id for call in mcp_calls(read_log_lines(log_dir, "json"))]


@pytest.mark.anyio
async def test_a_tool_call_keeps_exactly_what_the_client_received(logged):
    log_dir, server = logged
    async with Client(server, mode="legacy") as client:
        received = await client.call_tool_mcp(
            "summarize_spend", {"period": "2026-11", "group_by": "service"}
        )

    (request_id,) = request_ids(log_dir)
    kept = kept_results(log_dir)[request_id]
    assert (kept.kind, kept.name) == ("Tool", "summarize_spend")
    assert kept.returned == wire(received)
    # The text the model reads is the answer as JSON.
    (text,) = kept.texts
    assert json.loads(text)["answer"]["group_by"] == "service"


@pytest.mark.anyio
async def test_a_prompt_keeps_exactly_the_messages_the_client_received(logged):
    log_dir, server = logged
    async with Client(server, mode="legacy") as client:
        received = await client.get_prompt_mcp("explain_my_ai_bill", {"audience": "finance"})

    (request_id,) = request_ids(log_dir)
    kept = kept_results(log_dir)[request_id]
    assert (kept.kind, kept.name) == ("Prompt", "explain_my_ai_bill")
    assert kept.returned == wire(received)
    assert kept.texts == [message.content.text for message in received.messages]


@pytest.mark.anyio
async def test_a_resource_read_keeps_exactly_the_text_the_client_received(logged):
    log_dir, server = logged
    async with Client(server, mode="legacy") as client:
        received = await client.read_resource_mcp("sunstone://glossary")

    (request_id,) = request_ids(log_dir)
    kept = kept_results(log_dir)[request_id]
    assert (kept.kind, kept.name) == ("Resource", "sunstone://glossary")
    assert kept.returned == wire(received)
    assert kept.texts == [contents.text for contents in received.contents]


@pytest.mark.anyio
async def test_a_failed_call_keeps_nothing(logged):
    log_dir, server = logged
    async with Client(server, mode="legacy") as client:
        with pytest.raises(ToolError):
            await client.call_tool("summarize_spend", {"period": "whenever"})

    assert kept_results(log_dir) == {}


@pytest.mark.anyio
async def test_the_log_says_where_the_result_went_and_its_size_but_holds_none_of_it(logged):
    log_dir, server = logged
    async with Client(server, mode="legacy") as client:
        received = await client.call_tool_mcp(
            "summarize_spend", {"period": "2026-11", "group_by": "service"}
        )

    messages = [line.message for line in read_log_lines(log_dir, "json")]
    (kept_line,) = [message for message in messages if message.startswith("Kept what")]
    (line,) = (log_dir / MCP_HTTP_RESULTS_FILE_NAME).read_text(encoding="utf-8").splitlines()
    size = human_size(len(line.encode("utf-8")))
    assert kept_line == f"Kept what it returned ({size}) in {MCP_HTTP_RESULTS_FILE_NAME}."
    log_text = (log_dir / MCP_HTTP_CLEF_FILE_NAME).read_text(encoding="utf-8")
    assert received.structured_content["answer"]["total"] not in log_text


@pytest.mark.anyio
async def test_a_server_without_a_results_file_keeps_nothing(tmp_path):
    configure_logging_for_mcp_server(
        tmp_path, file_name=MCP_HTTP_CLEF_FILE_NAME, file_formatter=ClefFormatter()
    )
    try:
        async with Client(create_server(DATA), mode="legacy") as client:
            await client.call_tool("check_data_freshness", {})
    finally:
        remove_logging_handlers()

    assert not (tmp_path / MCP_HTTP_RESULTS_FILE_NAME).exists()
    log_text = (tmp_path / MCP_HTTP_CLEF_FILE_NAME).read_text(encoding="utf-8")
    assert "Kept what" not in log_text


def test_kept_results_are_read_from_the_rotated_files_too(tmp_path):
    for suffix, request_id in ((".1", "0000aaaa"), ("", "0000bbbb")):
        results = CallResultsFile(tmp_path / f"{MCP_HTTP_RESULTS_FILE_NAME}{suffix}")
        results.keep(request_id, "Tool", "get_started", {"content": [], "isError": False})
        results.close()

    assert sorted(kept_results(tmp_path)) == ["0000aaaa", "0000bbbb"]


def test_a_line_that_is_not_json_is_skipped_with_a_warning(tmp_path, caplog):
    results = CallResultsFile(tmp_path / MCP_HTTP_RESULTS_FILE_NAME)
    results.keep("0000aaaa", "Tool", "get_started", {"content": [], "isError": False})
    results.close()
    with (tmp_path / MCP_HTTP_RESULTS_FILE_NAME).open("a", encoding="utf-8") as file:
        file.write('{"time": "2026-12-16T22:53:19')  # a line still being written

    with caplog.at_level(logging.WARNING, logger="sunstone"):
        kept = kept_results(tmp_path)

    assert list(kept) == ["0000aaaa"]
    assert re.search(r"Skipped line 2 of .*results\.jsonl: not JSON", caplog.text)


def test_no_results_file_means_no_kept_results(tmp_path):
    assert kept_results(tmp_path) == {}


def settings_file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "mcp_server.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[logging]\nkeep_results = true\n", True),
        ("[logging]\nkeep_results = false\n", False),
        ("[logging]\nformat = 'text'\n", True),
        ("", True),
    ],
)
def test_results_are_kept_unless_the_setting_turns_them_off(tmp_path, text, expected):
    assert mcp_server_keeps_results(settings_file(tmp_path, text)) is expected


def test_a_keep_results_setting_that_is_not_true_or_false_is_refused(tmp_path):
    with pytest.raises(ValueError, match=r"keep_results .* must be true or false"):
        mcp_server_keeps_results(settings_file(tmp_path, '[logging]\nkeep_results = "yes"\n'))


@pytest.mark.parametrize("keep", [True, False])
def test_serve_http_keeps_results_beside_its_log_when_the_setting_says_so(
    monkeypatch, tmp_path, keep
):
    import uvicorn

    import sunstone.adapters.mcp_http_server as mcp_http_server

    given: dict[str, object] = {}
    monkeypatch.setattr(
        mcp_http_server,
        "serve_http_settings",
        lambda: mcp_http_server.ServeHttpSettings(tmp_path, "text", None, keep_results=keep),
    )
    monkeypatch.setattr(
        mcp_http_server, "create_app", lambda **options: given.update(options) or "app"
    )
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: None)
    try:
        result = CliRunner().invoke(cli.app, ["mcp", "serve-http"])
    finally:
        remove_logging_handlers()
        if given.get("results") is not None:
            given["results"].close()

    assert result.exit_code == 0, result.output
    if keep:
        assert given["results"].path == tmp_path / MCP_HTTP_RESULTS_FILE_NAME
    else:
        assert given["results"] is None
