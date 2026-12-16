"""The MCP activity viewer runs on a real server log and shows its questions, newest first,
with the chosen question's calls. Uses Streamlit's AppTest; no browser and no database."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import streamlit as st
from fastmcp import Client
from fastmcp.exceptions import ToolError
from metric_core_baseline import EXAMPLE_COMPANY_DIRECTORY
from streamlit.testing.v1 import AppTest

from sunstone.adapters.mcp_http_server import create_server, question_id_for
from sunstone.config import REPO_ROOT
from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.logging_setup import (
    MCP_HTTP_CLEF_FILE_NAME,
    MCP_HTTP_LOG_FORMAT,
    ClefFormatter,
    configure_logging_for_mcp_server,
    remove_logging_handlers,
)
from sunstone.mcp_call_history import mcp_calls, questions_asked, read_log_lines
from sunstone.mcp_call_results import MCP_HTTP_RESULTS_FILE_NAME, CallResultsFile, kept_results

VIEWER = REPO_ROOT / "src" / "workloads" / "mcp_activity" / "mcp_activity.py"
SPEND_QUESTION = "What did we spend on AI in November, by service?"
FRESHNESS_QUESTION = "How current is the data?"


async def write_server_log(
    log_dir: Path, calls_without_question: int = 0, keep_results: bool = True
) -> None:
    """Two questions, as Claude would ask them: one with two calls, one with a failed call.
    Then calls_without_question calls that give no question, each in a session of its own.
    The server keeps what each call returned, as serve-http does, unless keep_results is
    False."""
    configure_logging_for_mcp_server(
        log_dir,
        file_name=MCP_HTTP_CLEF_FILE_NAME,
        log_format=MCP_HTTP_LOG_FORMAT,
        file_formatter=ClefFormatter(),
    )
    results = CallResultsFile(log_dir / MCP_HTTP_RESULTS_FILE_NAME) if keep_results else None
    server = create_server(
        InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY), results=results
    )
    try:
        async with Client(server, mode="legacy") as client:
            spend = {"period": "2026-11", "question": SPEND_QUESTION}
            await client.call_tool("summarize_spend", {**spend, "group_by": "service"})
            await client.call_tool("get_spend_trend", spend)
            await client.call_tool("check_data_freshness", {"question": FRESHNESS_QUESTION})
            with pytest.raises(ToolError):
                await client.call_tool(
                    "summarize_spend", {"period": "whenever", "question": FRESHNESS_QUESTION}
                )
        for _ in range(calls_without_question):
            async with Client(server, mode="legacy") as client:
                await client.call_tool("check_data_freshness", {})
    finally:
        if results is not None:
            results.close()
        remove_logging_handlers()


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(tmp_path))
    # The viewer reads these settings from mcp_server.toml; the test fixes them.
    monkeypatch.setattr("sunstone.logging_setup.mcp_server_log_format", lambda: "json")
    monkeypatch.setattr("sunstone.tracing.trace_viewer_url", lambda: "http://localhost:16686")
    monkeypatch.setattr("sunstone.logging_setup.mcp_server_keeps_results", lambda: True)
    st.cache_data.clear()
    st.cache_resource.clear()
    yield tmp_path
    remove_logging_handlers()  # the viewer's own log, logs/sunstone.log in tmp_path
    st.cache_data.clear()
    st.cache_resource.clear()


def run_viewer() -> AppTest:
    app = AppTest.from_file(str(VIEWER), default_timeout=60).run()
    assert not app.exception, [exception.value for exception in app.exception]
    return app


@pytest.mark.anyio
async def test_the_viewer_lists_questions_newest_first_and_shows_the_newest(viewer):
    await write_server_log(viewer)

    app = run_viewer()

    (questions,) = app.radio
    newest, oldest = questions.options
    assert FRESHNESS_QUESTION in newest
    assert SPEND_QUESTION in oldest
    # Each row also says when it was asked, such as Today 5:29:26 PM.
    assert all(re.search(r"\b\d{1,2}:\d\d:\d\d [AP]M\b", option) for option in questions.options)
    assert app.subheader[0].value == FRESHNESS_QUESTION
    labels = [expander.label for expander in app.expander]
    assert labels[0].startswith("1. Tool check_data_freshness: ok")
    assert labels[1].startswith("2. Tool summarize_spend: ✕ failed")
    # The one red box is the failed call's own error, as the client got it.
    (error,) = app.error
    assert "did not understand the period 'whenever'" in error.value


@pytest.mark.anyio
async def test_each_question_row_shows_its_question_id(viewer):
    """The ID that the log, Seq and Jaeger carry for the question, on its row in the list."""
    await write_server_log(viewer, calls_without_question=1)

    rows = run_viewer().radio[0].options

    for question in (FRESHNESS_QUESTION, SPEND_QUESTION):
        (row,) = [row for row in rows if question in row]
        assert re.search(rf"\bquestion {question_id_for(question)}\b", row), row
    (no_question,) = [
        row for row in rows if FRESHNESS_QUESTION not in row and SPEND_QUESTION not in row
    ]
    assert not re.search(r"\bquestion [0-9a-f]{8}\b", no_question), no_question


@pytest.mark.anyio
async def test_choosing_a_question_shows_its_calls_in_order(viewer):
    await write_server_log(viewer)
    app = run_viewer()

    # Each option is a question's first request ID, shown as the question's words.
    (spend,) = [
        question
        for question in questions_asked(mcp_calls(read_log_lines(viewer, "json")))
        if question.question == SPEND_QUESTION
    ]
    app.radio[0].set_value(spend.calls[0].request_id)
    app.run()

    assert app.subheader[0].value == SPEND_QUESTION
    labels = [expander.label for expander in app.expander]
    assert [label.split(":")[0] for label in labels] == [
        "1. Tool summarize_spend",
        "2. Tool get_spend_trend",
    ]
    assert not app.error


@pytest.mark.anyio
async def test_each_call_without_a_question_can_be_opened(viewer):
    """Streamlit finds the chosen row by its text, so rows that read the same would all open
    the last of them. The two calls here differ only in their MCP session."""
    await write_server_log(viewer, calls_without_question=2)
    app = run_viewer()

    assert len(set(app.radio[0].options)) == len(app.radio[0].options) == 4
    blanks = [
        question.calls[0].request_id
        for question in questions_asked(mcp_calls(read_log_lines(viewer, "json")))
        if question.question is None
    ]
    assert len(blanks) == 2
    for request_id in blanks:
        app.radio[0].set_value(request_id)
        app.run()
        assert any(request_id in markdown.value for markdown in app.markdown)


@pytest.mark.anyio
async def test_the_chosen_question_stays_chosen_while_its_calls_come_in(viewer):
    """The page refreshes while Claude works. The browser sends the chosen row's text back on
    each refresh, so a row whose text changed with a new call would lose its place."""
    await write_server_log(viewer)
    log = viewer / MCP_HTTP_CLEF_FILE_NAME
    lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
    second_call = next(i for i, line in enumerate(lines) if "Tool get_spend_trend started" in line)
    log.write_text("".join(lines[:second_call]), encoding="utf-8")
    app = run_viewer()
    (row,) = app.radio[0].options
    assert len(app.expander) == 1

    log.write_text("".join(lines), encoding="utf-8")
    app.run()

    assert row in app.radio[0].options
    assert app.subheader[0].value == SPEND_QUESTION
    assert len(app.expander) == 2


def spend_question(log_dir: Path):
    (spend,) = [
        question
        for question in questions_asked(mcp_calls(read_log_lines(log_dir, "json")))
        if question.question == SPEND_QUESTION
    ]
    return spend


@pytest.mark.anyio
async def test_each_call_shows_what_it_returned(viewer):
    """What the server sent back, from the results file: the answer's rows as a table, then
    the whole answer as JSON, as the model read it."""
    await write_server_log(viewer)
    app = run_viewer()
    spend = spend_question(viewer)
    app.radio[0].set_value(spend.calls[0].request_id)
    app.run()

    (text,) = kept_results(viewer)[spend.calls[0].request_id].texts
    answer = json.loads(text)
    assert any(markdown.value == "**What it returned**" for markdown in app.markdown)
    returned_rows = [table.value for table in app.table if "group" in table.value.columns]
    assert list(returned_rows[0]["group"]) == [row["group"] for row in answer["answer"]["rows"]]
    assert json.loads(app.json[0].value) == answer
    assert len(app.json) == len(spend.calls)  # one answer for each call


@pytest.mark.anyio
async def test_a_call_whose_result_was_not_kept_says_so(viewer):
    await write_server_log(viewer, keep_results=False)

    app = run_viewer()

    assert any(markdown.value.startswith("Not recorded") for markdown in app.markdown)
    assert not app.json


def test_the_viewer_says_what_to_do_when_the_server_has_written_no_log(viewer):
    app = run_viewer()

    assert any("sunstone_mcp_http.clef" in info.value for info in app.info)
