"""Each tool call says which question it serves and where it came from.

Every tool takes an optional `question`: the user's question, word for word. It never changes
the answer. The server logs, on the line after a call's start line, the call's MCP session,
the client's name and version, and a question ID made from the question's words, so the calls
made for one question can be found together in the log, in Seq and in Jaeger.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastmcp import Client
from metric_core_baseline import EXAMPLE_COMPANY_DIRECTORY

from sunstone.adapters.mcp_http_server import create_server, question_id_for
from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.logging_setup import (
    MCP_HTTP_CLEF_FILE_NAME,
    MCP_HTTP_LOG_FILE_NAME,
    MCP_HTTP_LOG_FORMAT,
    ClefFormatter,
    configure_logging_for_mcp_server,
    remove_logging_handlers,
)
from sunstone.mcp_call_history import mcp_calls, read_log_lines
from sunstone.services.getting_started import SERVER_INSTRUCTIONS

QUESTION = "What did we spend on AI last month, by service?"
ASKED = re.compile(
    r"Asked in session (?P<session>\S+) by (?P<client>.+?), "
    r"(?:for question (?P<question_id>[0-9a-f]{8}): (?P<question>.*)|with no question given\.)$"
)


@pytest.fixture(scope="module")
def server():
    return create_server(InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY))


@pytest.fixture
def text_log(tmp_path: Path):
    log_file = configure_logging_for_mcp_server(
        tmp_path, file_name=MCP_HTTP_LOG_FILE_NAME, log_format=MCP_HTTP_LOG_FORMAT
    )
    yield log_file
    remove_logging_handlers()


@pytest.fixture
def clef_log(tmp_path: Path):
    log_file = configure_logging_for_mcp_server(
        tmp_path,
        file_name=MCP_HTTP_CLEF_FILE_NAME,
        log_format=MCP_HTTP_LOG_FORMAT,
        file_formatter=ClefFormatter(),
    )
    yield log_file
    remove_logging_handlers()


def asked_lines(log_file: Path) -> list[re.Match[str]]:
    remove_logging_handlers()  # closes the file, so every line has been written
    found = [ASKED.search(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    return [match for match in found if match]


@pytest.mark.anyio
async def test_every_tool_offers_an_optional_question_input(server):
    async with Client(server) as client:
        tools = await client.list_tools()

    assert len(tools) == 10
    for tool in tools:
        schema = tool.input_schema
        assert "question" in schema["properties"], tool.name
        assert "question" not in schema.get("required", []), tool.name
        assert "word for word" in schema["properties"]["question"]["description"], tool.name


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "inputs"),
    [
        ("summarize_spend", {"period": "2026-11", "group_by": "service"}),
        ("get_metric_definition", {"name": "capture rate"}),
    ],
)
async def test_the_question_never_changes_the_answer_or_its_result_id(server, tool, inputs):
    async with Client(server) as client:
        without = await client.call_tool(tool, inputs)
        with_question = await client.call_tool(tool, {**inputs, "question": QUESTION})

    plain, asked = without.structured_content, with_question.structured_content
    assert asked["result_id"] == plain["result_id"]
    assert asked["answer"] == plain["answer"]
    assert asked["next_steps"] == plain["next_steps"]


def test_the_server_instructions_ask_for_the_question_on_every_call():
    assert "question" in SERVER_INSTRUCTIONS
    assert "word for word" in SERVER_INSTRUCTIONS


def test_the_question_id_depends_only_on_the_words_of_the_question():
    assert re.fullmatch(r"[0-9a-f]{8}", question_id_for(QUESTION))
    assert question_id_for("What  did we\nspend? ") == question_id_for("What did we spend?")
    assert question_id_for("What did we spend?") != question_id_for("What did we save?")


@pytest.mark.anyio
async def test_each_call_logs_its_session_client_and_question(server, text_log):
    # The older protocol, which Claude Code uses: one session for the whole connection.
    async with Client(server, mode="legacy") as client:
        await client.call_tool("summarize_spend", {"period": "2026-11", "question": QUESTION})
        await client.call_tool("check_data_freshness", {"question": f"  {QUESTION}\n"})
        await client.call_tool("check_data_freshness", {})

    first, second, third = asked_lines(text_log)
    assert first["session"] == second["session"] == third["session"]
    assert first["client"] == "fastmcp " + first["client"].split()[-1]  # name and version
    assert first["question_id"] == second["question_id"] == question_id_for(QUESTION)
    assert first["question"] == QUESTION
    assert third["question_id"] is None  # "with no question given."


@pytest.mark.anyio
async def test_the_start_line_lists_the_inputs_without_the_question(server, text_log):
    async with Client(server) as client:
        await client.call_tool("summarize_spend", {"period": "2026-11", "question": QUESTION})

    remove_logging_handlers()
    text = text_log.read_text(encoding="utf-8")
    assert re.search(r"Tool summarize_spend started: period='2026-11'$", text, re.MULTILINE)
    assert f"question='{QUESTION}'" not in text


@pytest.mark.anyio
async def test_every_json_line_of_the_call_carries_its_question_and_session(server, clef_log):
    async with Client(server, mode="legacy") as client:
        await client.call_tool("summarize_spend", {"period": "2026-11", "question": QUESTION})

    remove_logging_handlers()
    events = [json.loads(line) for line in clef_log.read_text(encoding="utf-8").splitlines()]
    in_call = [event for event in events if "RequestId" in event]
    assert len(in_call) >= 4  # started, asked, the reads, the service line, finished
    assert {event["QuestionId"] for event in in_call} == {question_id_for(QUESTION)}
    assert len({event["SessionId"] for event in in_call}) == 1
    outside = [event for event in events if "RequestId" not in event]
    assert all("QuestionId" not in event and "SessionId" not in event for event in outside)


@pytest.mark.anyio
@pytest.mark.parametrize("log_format", ["text", "json"])
async def test_the_call_history_reads_the_session_client_and_question(
    server, tmp_path, log_format
):
    configure_logging_for_mcp_server(
        tmp_path,
        file_name=MCP_HTTP_CLEF_FILE_NAME if log_format == "json" else MCP_HTTP_LOG_FILE_NAME,
        log_format=MCP_HTTP_LOG_FORMAT,
        file_formatter=ClefFormatter() if log_format == "json" else None,
    )
    try:
        async with Client(server, mode="legacy") as client:
            await client.call_tool("summarize_spend", {"period": "2026-11", "question": QUESTION})
            await client.call_tool("check_data_freshness", {})
    finally:
        remove_logging_handlers()

    asked, unasked = mcp_calls(read_log_lines(tmp_path, log_format))
    assert asked.question == QUESTION
    assert asked.question_id == question_id_for(QUESTION)
    assert asked.session_id and asked.session_id == unasked.session_id
    assert asked.client and asked.client.startswith("fastmcp ")
    assert asked.inputs == "period='2026-11'"
    assert unasked.question is None and unasked.question_id is None


def test_a_log_written_before_questions_were_logged_still_reads(tmp_path):
    (tmp_path / MCP_HTTP_LOG_FILE_NAME).write_text(
        "2026-12-15T22:09:15Z INFO     [req=a52ec07c] sunstone.adapters.mcp_http_server."
        "logged_call: Tool check_data_freshness started.\n"
        "2026-12-15T22:09:15Z INFO     [req=a52ec07c] sunstone.adapters.mcp_http_server."
        "logged_call: Tool check_data_freshness finished in 0.21 seconds.\n",
        encoding="utf-8",
    )

    (call,) = mcp_calls(read_log_lines(tmp_path, "text"))
    assert call.name == "check_data_freshness" and call.outcome == "ok"
    assert call.session_id is None and call.client is None and call.question_id is None
