"""How accurately a model reads contracts, and how that changes from run to run. Expected figures
are worked out by hand in the comments."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sunstone.metric_core.contract_accuracy import (
    EvaluatedRun,
    MeasuredExtraction,
    accuracy_trend,
    calculated_cost_usd,
    contracts_in_every_run,
    cost_per_fully_correct_extraction_usd,
    field_accuracy,
)


def extraction(case_id="CASE-001", correct=90, fields=100, **changes) -> MeasuredExtraction:
    values = {
        "case_id": case_id,
        "outcome": "accepted",
        "correct_fields": correct,
        "fields": fields,
        "calculated_cost_usd": Decimal("0.002"),
        "not_comparable_because": None,
    }
    return MeasuredExtraction(**(values | changes))


def not_scored(case_id="CASE-001") -> MeasuredExtraction:
    return extraction(case_id, None, None, outcome="call_failed")


def run(run_id: str, hour: int, *extractions: MeasuredExtraction, **changes) -> EvaluatedRun:
    values = {
        "run_id": run_id,
        "model_id": "claude-haiku-5-5",
        "started_at": datetime(2026, 12, 21, hour, tzinfo=UTC),
        "stopped_because": None,
        "outside_trend_because": None,
        "repetitions": 1,
        "extractions": extractions,
    }
    return EvaluatedRun(**(values | changes))


def left_out(trend) -> dict[str, str]:
    return {each.run.run_id: each.reason for each in trend.left_out}


def test_accuracy_weighs_every_field_the_same_whatever_contract_it_is_in():
    # 90 of 100 and 10 of 50: 100 of 150 fields, not the mean of 90% and 20%.
    assert field_accuracy([extraction(), extraction(correct=10, fields=50)]) == Decimal(100) / 150


def test_accuracy_of_nothing_scored_is_missing_not_zero():
    assert field_accuracy([not_scored()]) is None


def test_the_cost_counts_every_extraction_and_is_missing_when_one_is_unknown():
    unknown = extraction(calculated_cost_usd=None)

    assert calculated_cost_usd([extraction(), not_scored()]) == Decimal("0.004")
    assert calculated_cost_usd([extraction(), unknown]) is None


def test_the_cost_per_fully_correct_extraction_carries_the_cost_of_the_others():
    right, wrong = extraction(correct=100), extraction()

    # Three extractions of $0.002 for two right ones.
    assert cost_per_fully_correct_extraction_usd([right, right, wrong]) == Decimal("0.003")
    assert cost_per_fully_correct_extraction_usd([wrong]) is None


def test_adding_a_contract_does_not_move_the_trend():
    before = run("before", 1, extraction("CASE-001", 90, 100))
    after = run("after", 2, extraction("CASE-001", 90, 100), extraction("CASE-002", 0, 100))

    trend = accuracy_trend([after, before])

    assert trend.contracts == ("CASE-001",)
    assert [(point.run.run_id, point.field_accuracy) for point in trend.points] == [
        ("before", Decimal("0.9")),
        ("after", Decimal("0.9")),
    ]


def test_a_run_that_did_not_answer_the_trends_contracts_is_left_out_with_the_reason():
    first = run("first", 1, extraction("CASE-001"))
    only_the_new_one = run("only 002", 2, extraction("CASE-002"))
    call_failed = run("failed", 3, not_scored("CASE-001"))

    trend = accuracy_trend([first, only_the_new_one, call_failed])

    assert [point.run.run_id for point in trend.points] == ["first"]
    assert left_out(trend) == {
        "only 002": "it has no scored answer to CASE-001",
        "failed": "it has no scored answer to any contract",
    }


def test_answers_to_a_contract_that_changed_leave_the_trend():
    changed = "order_form.md has changed since this run"
    old = run(
        "old",
        1,
        extraction("CASE-001", not_comparable_because=changed),
        extraction("CASE-002", 80, 100),
    )
    old_only = run("old only", 2, extraction("CASE-001", not_comparable_because=changed))
    new = run("new", 3, extraction("CASE-001"), extraction("CASE-002", 85, 100))

    trend = accuracy_trend([old, old_only, new])

    assert trend.contracts == ("CASE-002",)
    assert [point.field_accuracy for point in trend.points] == [Decimal("0.8"), Decimal("0.85")]
    assert left_out(trend) == {"old only": f"CASE-001: {changed}"}


def test_a_stopped_run_and_one_a_person_left_out_are_not_in_the_trend():
    stopped = run("stopped", 1, extraction(), stopped_because="3 calls in a row failed")
    leaked = run("leaked", 2, extraction(), outside_trend_because="its instructions had answers")
    good = run("good", 3, extraction())

    trend = accuracy_trend([stopped, leaked, good])

    assert [point.run.run_id for point in trend.points] == ["good"]
    assert left_out(trend) == {
        "stopped": "it stopped early: 3 calls in a row failed",
        "leaked": "its instructions had answers",
    }


def test_no_runs_give_an_empty_trend():
    trend = accuracy_trend([])

    assert (trend.contracts, trend.points, trend.left_out) == ((), (), ())


def test_models_are_compared_only_on_the_contracts_they_all_answered():
    one = run("one", 1, extraction("CASE-001"), extraction("CASE-002"))
    two = run("two", 2, extraction("CASE-002"), not_scored("CASE-001"))

    assert contracts_in_every_run([one, two]) == ("CASE-002",)
