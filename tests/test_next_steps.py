"""The next_steps rules: each rule in the build brief's table fires on what a result shows,
every result gets two or three steps, and only tools in this build are suggested."""

import pytest

from sunstone.metric_core.results import EvidenceGrade
from sunstone.services.next_steps import (
    TOOLS_SUGGESTED,
    NameChoiceFacts,
    ResultFacts,
    TeamGap,
    next_steps_for,
)

THRESHOLD = 0.10


def tools(steps):
    return [step.tool for step in steps]


def test_spend_that_rose_beyond_the_threshold_asks_why_and_whether_it_created_value():
    steps = next_steps_for(
        ResultFacts(service="summarize_spend", period="2026-11", spend_change_ratio=0.25),
        THRESHOLD,
    )

    assert tools(steps) == ["get_spend_trend", "summarize_spend", "quantify_value"]
    assert steps[0].inputs == {"granularity": "day", "period": "2026-11"}
    assert "25%" in steps[0].question


def test_spend_within_the_threshold_gets_the_general_follow_ups():
    steps = next_steps_for(
        ResultFacts(service="summarize_spend", spend_change_ratio=0.05), THRESHOLD
    )

    assert tools(steps) == ["get_spend_trend", "quantify_value"]


def test_value_measured_for_a_use_case_asks_about_capture_and_spend():
    steps = next_steps_for(
        ResultFacts(
            service="compare_to_holdout",
            measured_use_case="Code review",
            measured_team="Engineering",
            weakest_evidence=EvidenceGrade.MEASURED,
        ),
        THRESHOLD,
    )

    assert tools(steps) == ["compare_value_created_to_captured", "summarize_spend"]
    assert steps[0].inputs == {"team": "Engineering"}


def test_a_value_gap_points_at_the_largest_gap_and_its_use_cases():
    gaps = (
        TeamGap(team="Sales", use_cases=("Proposals",), gap_usd=1_000.0),
        TeamGap(
            team="Customer Support", use_cases=("Ticket replies", "Onboarding"), gap_usd=9_000.0
        ),
    )

    steps = next_steps_for(
        ResultFacts(
            service="compare_value_created_to_captured",
            teams_with_gap=gaps,
            weakest_evidence=EvidenceGrade.ESTIMATED,
            result_id="compare_value_created_to_captured~e30~abc~123",
        ),
        THRESHOLD,
    )

    assert tools(steps) == ["quantify_value", "compare_to_holdout", "trace_result"]
    assert steps[0].inputs == {"team": "Customer Support"}
    assert steps[1].inputs == {"use_case": "Ticket replies", "measure": "staff_cost_per_piece"}


@pytest.mark.parametrize(
    "facts",
    [
        ResultFacts(
            service="quantify_value",
            small_sample=True,
            result_id="x~e30~abc~123",
            main_metric="savings_minus_total_cost_of_ai",
        ),
        ResultFacts(
            service="quantify_value",
            weakest_evidence=EvidenceGrade.ESTIMATED,
            result_id="x~e30~abc~123",
            main_metric="capture_rate",
        ),
    ],
)
def test_a_small_sample_or_estimated_evidence_asks_how_the_number_was_made(facts):
    steps = next_steps_for(facts, THRESHOLD)

    assert tools(steps) == ["trace_result", "get_metric_definition", "check_data_freshness"]
    assert steps[0].inputs == {"result_id": "x~e30~abc~123"}


def test_a_name_that_fits_several_things_offers_each_option():
    steps = next_steps_for(
        ResultFacts(
            service="compare_to_holdout",
            name_choice=NameChoiceFacts(
                input_name="use_case",
                options=("Support reply drafting", "Support onboarding summaries"),
                other_inputs=(("measure", "hours_per_piece"),),
            ),
        ),
        THRESHOLD,
    )

    assert [step.inputs for step in steps] == [
        {"measure": "hours_per_piece", "use_case": "Support reply drafting"},
        {"measure": "hours_per_piece", "use_case": "Support onboarding summaries"},
    ]


@pytest.mark.parametrize(
    "service",
    [
        "get_started",
        "summarize_spend",
        "get_spend_trend",
        "compare_to_holdout",
        "quantify_value",
        "compare_value_created_to_captured",
        "check_data_freshness",
        "trace_result",
        "get_metric_definition",
        "get_reference_document",
    ],
)
def test_every_service_gets_two_or_three_steps_naming_only_tools_that_exist(service):
    steps = next_steps_for(ResultFacts(service=service), THRESHOLD)

    assert 2 <= len(steps) <= 3
    assert set(tools(steps)) <= TOOLS_SUGGESTED


def test_the_spend_rise_threshold_comes_from_the_settings_file():
    from sunstone.services.next_steps import spend_rise_threshold

    assert spend_rise_threshold() == pytest.approx(0.10)
