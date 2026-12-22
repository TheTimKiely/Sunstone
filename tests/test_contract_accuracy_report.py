"""The accuracy report's table, from runs made up here. Expected figures are worked out by hand
in the comments. Reading the runs from PostgreSQL is tested in
test_postgres_contract_evaluation.py."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sunstone.contract_evaluation.accuracy_report import StoredExtraction, accuracy_report
from sunstone.metric_core.contract_accuracy import EvaluatedRun


def extraction(case_id="CASE-001", correct=10, **changes) -> StoredExtraction:
    values = {
        "case_id": case_id,
        "outcome": "accepted",
        "correct_fields": correct,
        "fields": 10,
        "calculated_cost_usd": Decimal("0.002"),
        "not_comparable_because": None,
        "contract_source": "Fictional.",
        "attempts": 1,
        "input_tokens": 1000,
        "output_tokens": 200,
        "model_seconds": Decimal("2"),
        "exact_wording": (correct, 10),
        "when_run": (correct, 10),
        "field_scores": (),
        "evaluated_at": datetime(2026, 12, 21, 12, tzinfo=UTC),
    }
    return StoredExtraction(**(values | changes))


def failed_call(case_id="CASE-001") -> StoredExtraction:
    return extraction(
        case_id,
        None,
        fields=None,
        outcome="call_failed",
        input_tokens=None,
        output_tokens=None,
        exact_wording=None,
        when_run=None,
    )


def run(*extractions: StoredExtraction, model_id="claude-haiku-5-5", repetitions=1):
    return EvaluatedRun(
        run_id=f"run-{model_id}",
        model_id=model_id,
        started_at=datetime(2026, 12, 21, 10, tzinfo=UTC),
        stopped_because=None,
        outside_trend_because=None,
        repetitions=repetitions,
        extractions=extractions,
    )


def table_rows(*runs: EvaluatedRun) -> dict[str, list[str]]:
    """The side-by-side table's cells, by the label of their row."""
    side_by_side = accuracy_report(runs, markdown=True).split("### Every run")[0]
    lines = [line for line in side_by_side.splitlines() if line.startswith("|")]
    cells = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]
    return {row[0]: row[1:] for row in cells}


def test_the_table_says_how_many_times_each_contract_was_read():
    rows = table_rows(run(extraction(), extraction(), extraction(), repetitions=3))

    assert rows["Repetitions per contract"] == ["3"]


def test_the_total_tokens_count_every_extraction_and_skip_a_call_with_no_count():
    refused = extraction(correct=0, outcome="refused", input_tokens=3500, output_tokens=700)

    rows = table_rows(run(extraction(), refused, failed_call(), repetitions=3))

    # 1,000 + 3,500 in, and 200 + 700 out.
    assert rows["Total tokens, input / output"] == ["4,500 / 900"]


def test_total_tokens_nobody_reported_are_not_shown_as_zero():
    unreported = extraction(input_tokens=None, output_tokens=None)

    assert table_rows(run(unreported))["Total tokens, input / output"] == [
        "not reported / not reported"
    ]


def test_each_contract_shows_how_many_of_its_repetitions_were_fully_correct():
    rows = table_rows(
        run(
            extraction("CASE-001"),
            extraction("CASE-001", correct=9),
            extraction("CASE-002", correct=8),
            extraction("CASE-002", correct=9),
            repetitions=2,
        )
    )

    assert rows["Extractions fully correct"] == ["1 of 4"]
    assert rows["- CASE-001"] == ["1 of 2"]
    assert rows["- CASE-002"] == ["0 of 2"]


def test_a_failed_call_is_not_counted_as_an_answer_that_was_wrong():
    rows = table_rows(run(extraction(), failed_call(), repetitions=2))

    assert rows["- CASE-001"] == ["1 of 1"]


def test_runs_that_share_no_contract_still_show_each_contract():
    rows = table_rows(
        run(extraction("CASE-001"), model_id="claude-haiku-5-5"),
        run(extraction("CASE-002", correct=9), model_id="qwen3.5:9b"),
    )

    assert rows["- CASE-001"] == ["1 of 1", "none scored"]
    assert rows["- CASE-002"] == ["none scored", "0 of 1"]
