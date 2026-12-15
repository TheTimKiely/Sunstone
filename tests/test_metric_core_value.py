"""Holdout comparison and value capture on small hand-worked examples."""

import pandas as pd
import pytest

from sunstone.metric_core.holdout_comparison import (
    PieceOfWorkMeasure,
    compare_to_holdout,
    work_finished_in,
)
from sunstone.metric_core.value_capture import capture_rate, compare_created_to_captured

# Use case UC-X. With AI: 8 hands-on hours over 3 finished pieces (a fourth task was not good
# enough to count, but its hours do) = 2.6667 hours per piece. Without AI: 9 hours over 2
# pieces = 4.5. Lift = 2.6667 - 4.5 = -1.8333 hours; AI saves 1.8333 hours per piece.
WORK = pd.DataFrame(
    {
        "unit_task_id": ["T1", "T2", "T3", "T4", "T5", "T6"],
        "use_case_id": ["UC-X"] * 6,
        "assignment_group": ["ai_supported"] * 4 + ["holdout"] * 2,
        "month": pd.to_datetime(["2026-06-01"] * 3 + ["2026-07-01"] + ["2026-06-01"] * 2),
        "is_piece": [True, True, True, False, True, True],
        "hands_on_hours": [2.0, 3.0, 1.0, 2.0, 5.0, 4.0],
        "staff_cost_usd": [100.0, 150.0, 50.0, 100.0, 250.0, 200.0],
        "caught_usd": [0.0] * 6,
        "ai_usage_cost_usd": [1.0] * 4 + [0.0] * 2,
    }
)


def test_the_lift_is_per_piece_with_ai_minus_per_piece_without():
    comparison = compare_to_holdout(WORK, "UC-X", PieceOfWorkMeasure.HOURS)

    assert comparison.per_piece_with_ai == pytest.approx(8 / 3)
    assert comparison.per_piece_without_ai == pytest.approx(4.5)
    assert comparison.lift == pytest.approx(8 / 3 - 4.5)
    assert comparison.improvement_per_piece == pytest.approx(4.5 - 8 / 3)
    assert (comparison.pieces_with_ai, comparison.pieces_without_ai) == (3, 2)
    assert comparison.lift_low <= comparison.lift_high


def test_the_comparison_is_the_same_every_time():
    first = compare_to_holdout(WORK, "UC-X", PieceOfWorkMeasure.STAFF_COST)
    second = compare_to_holdout(WORK, "UC-X", PieceOfWorkMeasure.STAFF_COST)

    assert first == second


def test_work_finished_in_a_month_leaves_out_other_months():
    june = work_finished_in(WORK, pd.Timestamp("2026-06-01"), pd.Timestamp("2026-07-01"))

    assert list(june["unit_task_id"]) == ["T1", "T2", "T3", "T5", "T6"]


def test_a_group_with_no_finished_work_cannot_be_compared():
    with pytest.raises(ValueError, match="no finished pieces of work"):
        compare_to_holdout(
            WORK[WORK["assignment_group"] == "ai_supported"], "UC-X", PieceOfWorkMeasure.HOURS
        )


# Team DIV-1: created 1,200 (A: 1,000 staff time + 200 other) + 300 (B) = 1,500; captured 900;
# gap 600; capture rate 0.6. Team DIV-2: created 500, no overtime or headcount data.
SAVINGS = pd.DataFrame(
    {
        "use_case_id": ["A", "B", "C"],
        "division_id": ["DIV-1", "DIV-1", "DIV-2"],
        "staff_time_saved_usd": [1_000.0, 300.0, 500.0],
        "other_savings_usd": [200.0, 0.0, 0.0],
    }
)
CASH = pd.DataFrame({"cash_saved_usd": [900.0]}, index=pd.Index(["DIV-1"], name="division_id"))


def test_created_against_captured_by_team():
    teams = compare_created_to_captured(SAVINGS, CASH)

    assert [
        (t.division_id, t.value_created_usd, t.value_captured_usd, t.value_gap_usd, t.capture_rate)
        for t in teams
    ] == [("DIV-1", 1_500.0, 900.0, 600.0, 0.6), ("DIV-2", 500.0, None, None, None)]


def test_no_capture_rate_when_nothing_was_created():
    assert capture_rate(100.0, 0.0) is None
    assert capture_rate(None, 100.0) is None
    assert capture_rate(-50.0, 100.0) == -0.5  # spending rose: captured less than nothing
