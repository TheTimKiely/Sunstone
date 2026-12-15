"""Reading the HTTP MCP server's log back as calls: the list of recent calls, and one call's
lines found by its request ID or by part of a result ID from a Sunstone source line. The log
below is written by hand in the server's format; its figures and IDs are made up."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from sunstone import cli
from sunstone.mcp_call_history import (
    CallNotFoundError,
    find_calls,
    format_call,
    format_call_list,
    mcp_calls,
    read_log_lines,
)

SPEND_RESULT = "summarize_spend~eyJwZXJpb2QiOiIyMDI2LTExIn0~217376b6797d~b1b82ee26c1d"
FRESHNESS_RESULT = "check_data_freshness~e30~217376b6797d~0a1b2c3d4e5f"
SERVER = "sunstone.adapters.mcp_http_server.logged_call"
SERVICE = "sunstone.services.service_call_log.logged"
READS = "sunstone.data_access.source_reads.record_source_read"


def record(time: str, level: str, request_id: str, source: str, message: str) -> str:
    """One line as MCP_HTTP_LOG_FORMAT writes it."""
    return f"2026-12-15T{time}Z {level:<8} [req={request_id}] {source}: {message}"


SAMPLE_LOG = "\n".join(
    [
        record("18:17:30", "DEBUG", "-", "sunstone.logging_setup.configure_logging", "Ready."),
        record(
            "18:17:31",
            "INFO",
            "cd66b3c6",
            SERVER,
            "Tool summarize_spend started: period='November 2026', group_by='division'",
        ),
        record("18:17:31", "INFO", "ddc90b1c", SERVER, "Tool check_data_freshness started."),
        record(
            "18:17:31",
            "INFO",
            "cd66b3c6",
            READS,
            "Read sunstone.fact_cost into Sunstone's services (in memory): 33 rows, 3.0 KB.",
        ),
        record(
            "18:17:31",
            "INFO",
            "ddc90b1c",
            SERVICE,
            "Service check_data_freshness(): read sunstone.ingestion_batch (4 rows, 224 bytes); "
            f"returned 3 rows, 1.2 KB, as result {FRESHNESS_RESULT}, in 0.33 seconds.",
        ),
        record(
            "18:17:31",
            "INFO",
            "ddc90b1c",
            SERVER,
            "Tool check_data_freshness finished in 0.33 seconds.",
        ),
        record(
            "18:17:32",
            "INFO",
            "cd66b3c6",
            SERVICE,
            "Service summarize_spend(period='November 2026', group_by='division'): read "
            "sunstone.fact_cost (33 rows, 3.0 KB); returned 6 rows, 2.5 KB, as result "
            f"{SPEND_RESULT}, in 1.02 seconds.",
        ),
        record(
            "18:17:32",
            "INFO",
            "cd66b3c6",
            SERVER,
            "Tool summarize_spend finished in 1.03 seconds.",
        ),
        record(
            "18:17:32",
            "INFO",
            "65dce561",
            SERVER,
            "Tool summarize_spend started: period='whenever'",
        ),
        record(
            "18:17:32",
            "WARNING",
            "65dce561",
            SERVICE,
            "Service summarize_spend(period='whenever') failed after 0.00 seconds, having read "
            "no data sources.",
        ),
        record(
            "18:17:32",
            "WARNING",
            "65dce561",
            SERVER,
            "Tool summarize_spend failed after 0.01 seconds: ToolError: Sunstone did not "
            "understand the period 'whenever'.",
        ),
        record("18:20:00", "INFO", "9f00aa11", SERVER, "Prompt ai_spend_last_month started."),
        record(
            "18:20:00",
            "ERROR",
            "9f00aa11",
            "sunstone.adapters.mcp_http_server.call",
            "Sunstone ai_spend_answer failed.",
        ),
        "Traceback (most recent call last):",
        '  File "example.py", line 1, in <module>',
        "ValueError: boom",
        "",
    ]
)


@pytest.fixture
def log_dir(tmp_path: Path) -> Path:
    (tmp_path / "sunstone_mcp_http.log").write_text(SAMPLE_LOG, encoding="utf-8")
    return tmp_path


def test_a_traceback_stays_with_the_line_that_logged_it(log_dir):
    lines = read_log_lines(log_dir)

    assert len(lines) == 13
    assert lines[-1].message.endswith("ValueError: boom")
    assert lines[-1].request_id == "9f00aa11" and lines[-1].level == "ERROR"


def test_each_request_becomes_one_call_with_its_outcome(log_dir):
    calls = {call.request_id: call for call in mcp_calls(read_log_lines(log_dir))}

    assert list(calls) == ["cd66b3c6", "ddc90b1c", "65dce561", "9f00aa11"]  # in order started
    spend = calls["cd66b3c6"]
    assert (spend.kind, spend.name, spend.inputs) == (
        "Tool",
        "summarize_spend",
        "period='November 2026', group_by='division'",
    )
    assert spend.started_at == datetime(2026, 12, 15, 18, 17, 31, tzinfo=UTC)
    assert (spend.outcome, spend.seconds, spend.result_ids) == ("ok", 1.03, [SPEND_RESULT])
    assert len(spend.lines) == 4
    failed = calls["65dce561"]
    assert (failed.outcome, failed.seconds) == ("failed", 0.01)
    assert failed.error == "ToolError: Sunstone did not understand the period 'whenever'."
    assert calls["9f00aa11"].outcome == "no end line"
    assert calls["ddc90b1c"].inputs == ""


@pytest.mark.parametrize(
    ("key", "request_id"),
    [
        ("cd66b3c6", "cd66b3c6"),  # a request ID
        ("b1b82ee26c1d", "cd66b3c6"),  # the end of a result ID
        (SPEND_RESULT, "cd66b3c6"),  # a whole result ID, as copied from a source line
        ("check_data_freshness~e30", "ddc90b1c"),
    ],
)
def test_a_call_is_found_by_its_request_id_or_part_of_its_result_id(log_dir, key, request_id):
    (call,) = find_calls(mcp_calls(read_log_lines(log_dir)), key)

    assert call.request_id == request_id


def test_a_fragment_that_fits_several_calls_returns_them_all(log_dir):
    found = find_calls(mcp_calls(read_log_lines(log_dir)), "217376b6797d")

    assert [call.request_id for call in found] == ["cd66b3c6", "ddc90b1c"]


def test_a_key_that_fits_no_call_says_where_it_looked(log_dir):
    with pytest.raises(CallNotFoundError, match="nothing-like-this"):
        find_calls(mcp_calls(read_log_lines(log_dir)), "nothing-like-this")


def test_rotated_log_files_are_read_oldest_first(tmp_path):
    older = SAMPLE_LOG.replace("2026-12-15T18", "2026-12-14T08")
    for request_id, older_id in [
        ("cd66b3c6", "0000aaaa"),
        ("ddc90b1c", "0000bbbb"),
        ("65dce561", "0000cccc"),
        ("9f00aa11", "0000dddd"),
    ]:
        older = older.replace(request_id, older_id)
    (tmp_path / "sunstone_mcp_http.log.1").write_text(older, encoding="utf-8")
    (tmp_path / "sunstone_mcp_http.log").write_text(SAMPLE_LOG, encoding="utf-8")

    calls = mcp_calls(read_log_lines(tmp_path))

    assert calls[0].request_id == "0000aaaa" and calls[-1].request_id == "9f00aa11"


def test_the_call_list_has_one_aligned_line_per_call(log_dir):
    text = format_call_list(mcp_calls(read_log_lines(log_dir)))

    lines = text.splitlines()
    assert len(lines) == 5  # a header and four calls
    assert lines[1].split() == [
        "2026-12-15",
        "18:17:31",
        "cd66b3c6",
        "Tool",
        "summarize_spend",
        "ok",
        "1.03",
        "s",
        "period='November",
        "2026',",
        "group_by='division'",
    ]
    assert "FAILED" in lines[3] and "no end line" in lines[4]
    assert lines[1].index("  ok  ") == lines[2].index("  ok  ")  # columns line up


def test_one_call_is_shown_with_short_result_ids_and_its_traceback_indented(log_dir):
    calls = {call.request_id: call for call in mcp_calls(read_log_lines(log_dir))}

    spend = format_call(calls["cd66b3c6"])
    assert spend.splitlines()[0] == "Tool summarize_spend, request cd66b3c6"
    assert f"Result:   {SPEND_RESULT}" in spend  # whole, once, for copying
    assert "as result summarize_spend~...~b1b82ee26c1d, in 1.02 seconds." in spend
    assert re.search(r"^  18:17:31  INFO     source_reads +Read sunstone\.fact_cost", spend, re.M)
    failed = format_call(calls["9f00aa11"])
    assert "      ValueError: boom" in failed


def test_the_cli_lists_recent_calls_and_shows_one(log_dir, monkeypatch):
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(log_dir))
    monkeypatch.setattr(cli, "mcp_server_log_format", lambda: "text")  # not the real setting
    runner = CliRunner()

    listed = runner.invoke(cli.app, ["mcp", "calls", "--last", "2"])
    shown = runner.invoke(cli.app, ["mcp", "calls", "b1b82ee26c1d"])
    missing = runner.invoke(cli.app, ["mcp", "calls", "nothing-like-this"])

    assert listed.exit_code == 0, listed.output
    assert "65dce561" in listed.stdout and "cd66b3c6" not in listed.stdout
    assert shown.exit_code == 0 and "Tool summarize_spend, request cd66b3c6" in shown.stdout
    assert missing.exit_code == 1 and "nothing-like-this" in missing.output
