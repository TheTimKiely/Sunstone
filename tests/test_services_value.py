"""The value services on the example company (synthetic, tests/data/example_company).

Value created and captured are checked against the figures recorded from the dashboard's own
code before the refactor (tests/data/metric_core_baseline.json); the gap, rate and filters
are checked by arithmetic on those figures.
"""

import json

import pytest
from metric_core_baseline import BASELINE_PATH, EXAMPLE_COMPANY_DIRECTORY

from sunstone.data_access.in_memory_data import InMemorySunstoneData
from sunstone.metric_core.results import EvidenceGrade, ValueStatus
from sunstone.services.everyday_names import NameChoice
from sunstone.services.input_errors import InputNotUnderstoodError
from sunstone.services.value import (
    compare_to_holdout,
    compare_value_created_to_captured,
    quantify_value,
)

BASELINE = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
SAVINGS = {row["use_case_id"]: row for row in BASELINE["use_case_savings"]}
CASH = {row["division_id"]: row for row in BASELINE["cash_saved"]}


@pytest.fixture(scope="module")
def data():
    return InMemorySunstoneData.from_company_files(EXAMPLE_COMPANY_DIRECTORY)


def test_holdout_comparison_matches_the_dashboards_hours_per_piece(data):
    result = compare_to_holdout("ticket replies", data=data)
    answer = result.answer
    recorded = SAVINGS["UC-SUPPORT-01"]

    assert answer.use_case == "Ticket reply drafting"
    assert answer.team == "Customer Support"
    assert answer.with_ai_per_piece == round(recorded["hours_per_piece_with_ai"], 2)
    assert answer.without_ai_per_piece == round(recorded["hours_per_piece_without_ai"], 2)
    assert (answer.pieces_with_ai, answer.pieces_without_ai) == (
        recorded["pieces_with_ai"],
        recorded["pieces_without_ai"],
    )
    assert answer.lift_range_low <= answer.lift_range_high
    assert result.evidence_grade is EvidenceGrade.MEASURED
    assert result.period.label == BASELINE["ai_period_label"]


def test_holdout_for_a_team_name_offers_its_use_cases(data):
    result = compare_to_holdout("support", data=data)

    assert isinstance(result.answer, NameChoice)
    assert [row.name for row in result.answer.rows] == [
        "Ticket reply drafting",
        "Onboarding preparation and summaries",
    ]
    assert [step.inputs["use_case"] for step in result.next_steps] == [
        "Ticket reply drafting",
        "Onboarding preparation and summaries",
    ]


def test_holdout_for_a_narrower_period_says_so(data):
    result = compare_to_holdout("code review", period="Q3 2026", data=data)

    assert result.period.start.isoformat() == "2026-07-01"
    assert any("Only work finished in" in caveat for caveat in result.caveats)


def test_holdout_outside_the_ai_period_is_refused(data):
    with pytest.raises(InputNotUnderstoodError, match="outside the AI period"):
        compare_to_holdout("code review", period="2025", data=data)


def test_value_per_use_case_matches_the_dashboards_value_created(data):
    result = quantify_value(data=data)
    rows = {row.use_case_id: row for row in result.answer.rows}

    assert set(rows) == set(SAVINGS)
    for use_case_id, row in rows.items():
        recorded = SAVINGS[use_case_id]
        created = recorded["staff_time_saved_usd"] + recorded["other_savings_usd"]
        assert row.value_created_usd == pytest.approx(created, abs=0.01)
        assert row.hours_saved == round(recorded["hours_saved"], 1)
        assert row.value_created_usd == pytest.approx(
            row.staff_time_saved_usd + row.other_savings_usd, abs=0.011
        )
    assert result.value_status is ValueStatus.REALIZED


def test_value_counts_each_verdict_once(data):
    answer = quantify_value(data=data).answer

    assert (
        answer.use_cases_that_pay_for_themselves
        + answer.use_cases_that_cost_more_than_they_save
        + answer.use_cases_too_early_to_tell
    ) == len(answer.rows)


def test_value_for_one_team_in_everyday_words(data):
    result = quantify_value(team="help desk", data=data)

    assert {row.team for row in result.answer.rows} == {"Customer Support"}
    assert len(result.answer.rows) == 2


def test_value_for_a_narrower_period_is_refused_for_now(data):
    with pytest.raises(InputNotUnderstoodError, match="narrower periods are planned"):
        quantify_value(period="last month", data=data)


def test_created_against_captured_matches_the_dashboards_cash_saved(data):
    result = compare_value_created_to_captured(data=data)

    for row in result.answer.rows:
        created = sum(
            recorded["staff_time_saved_usd"] + recorded["other_savings_usd"]
            for recorded in SAVINGS.values()
            if recorded["division_id"] == row.team_id
        )
        assert row.value_created_usd == pytest.approx(created, abs=0.01)
        captured = CASH[row.team_id]["cash_saved_usd"]
        assert row.value_captured_usd == pytest.approx(captured, abs=0.01)
        assert row.value_gap_usd == pytest.approx(created - captured, abs=0.02)
        if created > 0:
            assert row.capture_rate_percent == pytest.approx(captured / created * 100, abs=0.05)
        else:
            assert row.capture_rate_percent is None
        assert row.use_cases and row.where_the_chain_stopped


def test_created_against_captured_keeps_projected_margin_out_of_the_comparison(data):
    result = compare_value_created_to_captured(data=data)
    answer = result.answer

    assert answer.value_created_usd == pytest.approx(
        sum(row.value_created_usd for row in answer.rows), abs=0.05
    )
    grades = {grade.figure: grade for grade in answer.figure_grades}
    assert grades["margin_of_extra_customers_renewed_usd"].value_status is ValueStatus.PROJECTED
    assert grades["value_captured_usd"].evidence_grade is EvidenceGrade.ESTIMATED
    assert result.evidence_grade is EvidenceGrade.ESTIMATED


def test_a_capture_gap_points_at_the_team_with_the_largest_gap(data):
    result = compare_value_created_to_captured(data=data)
    gaps = [row for row in result.answer.rows if row.value_gap_usd and row.value_gap_usd > 0]
    largest = max(gaps, key=lambda row: row.value_gap_usd)

    assert result.next_steps[0].tool == "quantify_value"
    assert result.next_steps[0].inputs == {"team": largest.team}


def test_created_against_captured_for_one_team(data):
    result = compare_value_created_to_captured(team="engineering", data=data)

    assert [row.team for row in result.answer.rows] == ["Engineering"]
