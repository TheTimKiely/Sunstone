"""The source line every Sunstone answer carries, for Claude to copy after each figure."""

from datetime import UTC, date, datetime

from sunstone.logging_setup import log_request_id
from sunstone.metric_core.results import CostBasis, EvidenceGrade, Period, ValueStatus, source_line
from sunstone.services.getting_started import SERVER_INSTRUCTIONS

NOVEMBER = Period(start=date(2026, 11, 1), end=date(2026, 12, 1), label="November 2026")
LOADED = datetime(2026, 12, 7, 1, 39, 52, tzinfo=UTC)


def test_a_spend_answer_names_its_tool_result_period_cost_basis_and_data_time():
    line = source_line(
        "summarize_spend",
        "summarize_spend~abc",
        period=NOVEMBER,
        as_of=LOADED,
        cost_basis=CostBasis.EFFECTIVE_COST,
    )

    assert line == (
        "Source: Sunstone summarize_spend, result summarize_spend~abc; November 2026; "
        "cost basis EffectiveCost; data as of 2026-12-07 01:39 UTC."
    )


def test_a_value_answer_names_its_evidence_grade_and_whether_it_is_realized():
    line = source_line(
        "quantify_value",
        "quantify_value~xyz",
        period=Period(start=date(2026, 5, 1), end=date(2026, 12, 1), label="May to November 2026"),
        as_of=LOADED,
        evidence_grade=EvidenceGrade.MEASURED,
        value_status=ValueStatus.REALIZED,
    )

    assert line == (
        "Source: Sunstone quantify_value, result quantify_value~xyz; May to November 2026; "
        "evidence measured, realized; data as of 2026-12-07 01:39 UTC."
    )


def test_reference_answers_name_only_their_tool_and_result():
    line = source_line("get_metric_definition", "get_metric_definition~roi")

    assert line == "Source: Sunstone get_metric_definition, result get_metric_definition~roi."


def test_inside_an_mcp_call_the_line_ends_with_the_call_s_request_id():
    with log_request_id("0652787d"):
        line = source_line("get_metric_definition", "get_metric_definition~roi")

    assert line == (
        "Source: Sunstone get_metric_definition, result get_metric_definition~roi; "
        "request 0652787d."
    )


def test_the_instructions_require_a_source_line_after_every_figure():
    words = " ".join(SERVER_INSTRUCTIONS.split())  # the wording, whatever the line breaks

    assert "follow it with the result's source line, copied as written" in words
    assert "as your own reasoning" in words
