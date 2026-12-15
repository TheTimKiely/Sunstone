"""The HTTP MCP server's own log: a separate file, a start and an end line for every call,
and the call's request ID on every line it causes, so one search shows one call."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from metric_core_baseline import EXAMPLE_COMPANY_DIRECTORY

from sunstone.adapters.mcp_http_server import create_server
from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.logging_setup import (
    MCP_HTTP_LOG_FILE_NAME,
    MCP_HTTP_LOG_FORMAT,
    configure_logging_for_mcp_server,
    log_request_id,
    remove_logging_handlers,
)

REQUEST_ID = re.compile(r"\[req=([0-9a-f]{8})\]")


@pytest.fixture
def mcp_log_file(tmp_path: Path):
    log_file = configure_logging_for_mcp_server(
        tmp_path, file_name=MCP_HTTP_LOG_FILE_NAME, log_format=MCP_HTTP_LOG_FORMAT
    )
    yield log_file
    remove_logging_handlers()


@pytest.fixture(scope="module")
def server():
    return create_server(InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY))


def lines_by_request(log_file: Path) -> dict[str, list[str]]:
    remove_logging_handlers()  # closes the file, so every line has been written
    grouped: dict[str, list[str]] = defaultdict(list)
    for line in log_file.read_text(encoding="utf-8").splitlines():
        found = REQUEST_ID.search(line)
        if found:
            grouped[found.group(1)].append(line)
    return grouped


def test_the_http_server_logs_to_its_own_file_with_the_request_id(mcp_log_file, tmp_path):
    example = logging.getLogger("sunstone.example_module")
    example.info("Outside any call.")
    with log_request_id("0123abcd"):
        example.info("Inside a call.")
    remove_logging_handlers()

    text = mcp_log_file.read_text(encoding="utf-8")
    assert mcp_log_file == tmp_path / MCP_HTTP_LOG_FILE_NAME
    assert not (tmp_path / "sunstone.log").exists()
    assert re.search(r"\[req=-\] sunstone\.example_module\.\S+ Outside any call\.", text)
    assert re.search(r"\[req=0123abcd\] sunstone\.example_module\.\S+ Inside a call\.", text)


@pytest.mark.anyio
async def test_a_call_has_a_start_line_an_end_line_and_one_id_on_every_line(mcp_log_file, server):
    async with Client(server) as client:
        await client.call_tool("summarize_spend", {"period": "2026-11"})

    (calls,) = [lines for lines in lines_by_request(mcp_log_file).values()]
    assert "Tool summarize_spend started: period='2026-11'" in calls[0]
    assert any("Service summarize_spend(period='2026-11'" in line for line in calls)
    assert any("Read " in line for line in calls)  # the data access lines carry it too
    assert re.search(r"Tool summarize_spend finished in \d+\.\d\d seconds\.", calls[-1])


@pytest.mark.anyio
async def test_the_answer_s_source_line_names_the_request_id_in_the_log(mcp_log_file, server):
    async with Client(server) as client:
        result = await client.call_tool("summarize_spend", {"period": "2026-11"})
        prompt = await client.get_prompt("ai_spend_last_month", {"month": "2026-11"})

    tool_id, prompt_id = lines_by_request(mcp_log_file)  # in the order the calls started
    assert result.structured_content["source"].endswith(f"; request {tool_id}.")
    assert f"; request {prompt_id}." in prompt.messages[0].content.text


@pytest.mark.anyio
async def test_calls_at_the_same_time_keep_their_own_ids(mcp_log_file, server):
    async with Client(server) as client:
        await asyncio.gather(
            client.call_tool("summarize_spend", {"period": "2026-10"}),
            client.call_tool("check_data_freshness", {}),
            client.get_prompt("ai_spend_last_month", {"month": "2026-11"}),
        )

    calls = lines_by_request(mcp_log_file).values()
    started = sorted(
        re.search(r"(?:Tool|Prompt) \w+ started", lines[0]).group(0) for lines in calls
    )
    assert started == [
        "Prompt ai_spend_last_month started",
        "Tool check_data_freshness started",
        "Tool summarize_spend started",
    ]
    for lines in calls:
        kind_and_name = lines[0].split("] ", 1)[1].split(": ", 1)[1].split(" started")[0]
        assert f"{kind_and_name} finished" in lines[-1]
        # Each call's service line is under its own ID: October's spend is not in November's.
        if kind_and_name == "Tool summarize_spend":
            assert all("2026-11" not in line for line in lines)


@pytest.mark.anyio
async def test_a_failed_call_logs_its_failure_under_its_id(mcp_log_file, server):
    async with Client(server) as client:
        with pytest.raises(ToolError):
            await client.call_tool("summarize_spend", {"period": "whenever"})

    (calls,) = list(lines_by_request(mcp_log_file).values())
    assert "Tool summarize_spend started: period='whenever'" in calls[0]
    assert re.search(r"Tool summarize_spend failed after \d+\.\d\d seconds: ToolError", calls[-1])
