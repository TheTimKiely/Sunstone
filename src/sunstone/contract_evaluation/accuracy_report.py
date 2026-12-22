"""What `sunstone contract eval-report` prints: the latest run of each model side by side, and one
line per run to follow accuracy over time.

Every figure is read from PostgreSQL (sunstone.eval_run and sunstone.fact_evaluation), never from
a run's files. The accuracy, the trend and the costs are worked out in
metric_core/contract_accuracy.py.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sunstone.contract_evaluation.evaluation_run import CASES_FOR_A_COMPARISON, NO_ACCEPTED_ANSWER
from sunstone.contract_evaluation.scoring import FieldType
from sunstone.metric_core.contract_accuracy import (
    AccuracyTrend,
    EvaluatedRun,
    MeasuredExtraction,
    accuracy_trend,
    calculated_cost_usd,
    contracts_in_every_run,
    cost_per_fully_correct_extraction_usd,
    field_accuracy,
)

logger = logging.getLogger(__name__)

RUNS_SQL = """
SELECT eval_run_id, model_id, started_at, stopped_because, outside_trend_because, repetitions
FROM sunstone.eval_run
ORDER BY started_at, eval_run_id
"""
EXTRACTIONS_SQL = """
SELECT
    eval_run_id, case_id, repetition, outcome, contract_source, attempts, input_tokens,
    cache_write_tokens, cache_read_tokens, output_tokens, model_seconds, calculated_cost_usd,
    correct_fields, fields, correct_fields_by_exact_wording, fields_by_exact_wording,
    field_scores, correct_fields_when_run, fields_when_run, not_comparable_because, evaluated_at
FROM sunstone.fact_evaluation
WHERE eval_run_id IS NOT NULL
ORDER BY eval_run_id, case_id, repetition
"""


@dataclass(frozen=True)
class StoredExtraction(MeasuredExtraction):
    """A fact_evaluation row, with what the report shows beyond the accuracy."""

    contract_source: str | None
    attempts: int
    input_tokens: int | None  # new, written to the cache and read from it
    output_tokens: int | None
    model_seconds: Decimal
    exact_wording: tuple[int, int] | None  # correct fields, and fields
    when_run: tuple[int, int] | None
    field_scores: tuple[dict[str, Any], ...]
    evaluated_at: datetime


@dataclass(frozen=True)
class Table:
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def read_evaluated_runs(conn: Any) -> list[EvaluatedRun]:
    """Every stored run with its extractions, oldest first."""
    extractions: dict[str, list[StoredExtraction]] = {}
    for row in _rows(conn, EXTRACTIONS_SQL):
        extractions.setdefault(row["eval_run_id"], []).append(_stored_extraction(row))
    runs = [
        EvaluatedRun(
            run_id=row["eval_run_id"],
            model_id=row["model_id"],
            started_at=row["started_at"],
            stopped_because=row["stopped_because"],
            outside_trend_because=row["outside_trend_because"],
            repetitions=row["repetitions"],
            extractions=tuple(extractions.get(row["eval_run_id"], ())),
        )
        for row in _rows(conn, RUNS_SQL)
    ]
    logger.info(
        "Read %d evaluation run(s) and %d extraction(s) from sunstone.eval_run and "
        "sunstone.fact_evaluation.",
        len(runs),
        sum(len(run.extractions) for run in runs),
    )
    return runs


def _rows(conn: Any, sql: str) -> list[dict[str, Any]]:
    cursor = conn.execute(sql)
    names = [column.name for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _stored_extraction(row: dict[str, Any]) -> StoredExtraction:
    def counts(correct: str, fields: str) -> tuple[int, int] | None:
        return None if row[fields] is None else (row[correct], row[fields])

    input_kinds = [row[f"{kind}_tokens"] for kind in ("input", "cache_write", "cache_read")]
    reported = [count for count in input_kinds if count is not None]
    return StoredExtraction(
        case_id=row["case_id"],
        outcome=row["outcome"],
        correct_fields=row["correct_fields"],
        fields=row["fields"],
        calculated_cost_usd=row["calculated_cost_usd"],
        not_comparable_because=row["not_comparable_because"],
        contract_source=row["contract_source"],
        attempts=row["attempts"],
        input_tokens=sum(reported) if reported else None,
        output_tokens=row["output_tokens"],
        model_seconds=row["model_seconds"],
        exact_wording=counts("correct_fields_by_exact_wording", "fields_by_exact_wording"),
        when_run=counts("correct_fields_when_run", "fields_when_run"),
        field_scores=tuple(row["field_scores"] or ()),
        evaluated_at=row["evaluated_at"],
    )


def accuracy_report(
    runs: Sequence[EvaluatedRun], run_id: str | None = None, *, markdown: bool = False
) -> str:
    """The report as text, or as Markdown. With run_id, that run alone."""
    if not runs:
        return (
            "No evaluation runs are stored in this database. `sunstone contract evaluate` stores "
            "each new run, and `sunstone contract eval-load` stores earlier ones."
        )
    trend = accuracy_trend(runs)
    if run_id is None:
        shown = _latest_of_each_model(runs, trend)
        title = "Latest run of each model"
    else:
        shown = [run for run in runs if run.run_id == run_id]
        if not shown:
            raise ValueError(
                f"There is no stored evaluation run {run_id}. Stored: "
                + ", ".join(run.run_id for run in runs)
            )
        title = f"Run {run_id}"
    contracts = contracts_in_every_run(shown)
    show_table = _as_markdown if markdown else _as_text
    heading = "### {}" if markdown else "{}"
    scored_at = max((each.evaluated_at for run in runs for each in run.extractions), default=None)
    parts = [
        heading.format("How accurately each model reads contracts"),
        f"Data as of {_day_and_time(scored_at)}, scored with the reviewed answers and rulings of "
        "that time. " + _about_the_contracts(shown),
        heading.format(title),
        show_table(_side_by_side(shown, contracts)),
        *_notes_on_side_by_side(shown, contracts),
    ]
    if run_id is None:
        parts += [
            heading.format("Every run, oldest first"),
            *_trend_parts(trend, show_table),
        ]
    parts.append(
        "Costs are calculated from tokens and a price table, never billed amounts. A model on "
        "your own network has no API cost; its hardware and power are not counted."
    )
    return "\n\n".join(parts)


def _latest_of_each_model(
    runs: Sequence[EvaluatedRun], trend: AccuracyTrend
) -> list[EvaluatedRun]:
    """Each model's newest run in the trend, or its newest run when it has none there."""
    latest = {run.model_id: run for run in sorted(runs, key=lambda each: each.started_at)}
    latest |= {point.run.model_id: point.run for point in trend.points}
    return [latest[model_id] for model_id in sorted(latest)]


def _side_by_side(runs: Sequence[EvaluatedRun], contracts: Sequence[str]) -> Table:
    """One column per run, over the contracts they share, or over each run's own when there are
    none."""
    counted = [_counted(run, contracts) for run in runs]
    case_ids = sorted({each.case_id for extractions in counted for each in extractions})
    columns = [
        _figures(run, extractions, case_ids)
        for run, extractions in zip(runs, counted, strict=True)
    ]
    return Table(
        ("", *(run.model_id for run in runs)),
        tuple((label, *(figures[label] for figures in columns)) for label in columns[0]),
    )


def _counted(run: EvaluatedRun, contracts: Sequence[str]) -> tuple[StoredExtraction, ...]:
    return run.of_contracts(contracts) if contracts else run.extractions


def _figures(
    run: EvaluatedRun, extractions: Sequence[StoredExtraction], case_ids: Sequence[str]
) -> dict[str, str]:
    """One run's column. case_ids are the contracts of every column, so that all have the same
    rows."""
    scored = [each for each in extractions if each.is_scored]
    fields = [field for each in scored for field in each.field_scores]
    results = [field["result"] for field in fields]
    decided_by = [field.get("decided_by") for field in fields]
    refused = sum(each.outcome == "refused" for each in scored)
    cut_off_or_declined = sum(each.outcome in NO_ACCEPTED_ANSWER for each in scored) - refused
    not_scored = len(extractions) - len(scored)

    def mean(values: Sequence[int | Decimal | None], places: int) -> str:
        known = [value for value in values if value is not None]
        return f"{Decimal(sum(known)) / len(known):,.{places}f}" if known else "not reported"

    def total(counts: Sequence[int | None]) -> str:
        known = [count for count in counts if count is not None]
        return f"{sum(known):,}" if known else "not reported"

    def fully_correct(of: Sequence[StoredExtraction]) -> str:
        return f"{sum(each.is_fully_correct for each in of)} of {len(of)}"

    figures = {
        "Run": run.run_id,
        "Started": _day_and_time(run.started_at),
        "Contracts": ", ".join(sorted({each.case_id for each in extractions})) or "none",
        "Repetitions per contract": str(run.repetitions),
        "Extractions scored": str(len(scored)),
        "Fields correct": _share([(each.correct_fields, each.fields) for each in scored]),
    }
    for field_type in FieldType:
        of_type = [field["result"] for field in fields if field["field_type"] == field_type]
        figures[f"- {field_type.value.replace('_', ' ')}"] = _percent(
            Decimal(of_type.count("correct")) / len(of_type) if of_type else None
        )
    figures |= {
        "Fields correct when first scored": _share([each.when_run for each in scored]),
        "Fields correct by exact wording": _share([each.exact_wording for each in scored]),
        "Fields wrong / missing / extra": " / ".join(
            str(results.count(result)) for result in ("wrong", "missing", "extra")
        ),
        "Names and units the judge decided": str(decided_by.count("judge")),
        "Names and units you decided": str(decided_by.count("reviewer")),
        "Extractions fully correct": fully_correct(scored),
    }
    for case_id in case_ids:
        of_case = [each for each in scored if each.case_id == case_id]
        figures[f"- {case_id}"] = fully_correct(of_case) if of_case else "none scored"
    return figures | {
        "Refused after the last attempt": f"{refused} of {len(scored)}",
        "Cut off or declined": str(cut_off_or_declined),
        "Failed calls and packets too long (not scored)": str(not_scored),
        "Mean attempts": mean([each.attempts for each in scored], 2),
        "Mean seconds per extraction": mean([each.model_seconds for each in scored], 1),
        "Mean input tokens per extraction": mean([each.input_tokens for each in scored], 0),
        "Mean output tokens per extraction": mean([each.output_tokens for each in scored], 0),
        "Total tokens, input / output": " / ".join(
            total(counts)
            for counts in (
                [each.input_tokens for each in extractions],
                [each.output_tokens for each in extractions],
            )
        ),
        "API cost (calculated)": _usd(calculated_cost_usd(extractions)),
        "Cost per fully correct extraction": _usd(
            cost_per_fully_correct_extraction_usd(extractions)
        ),
    }


def _notes_on_side_by_side(runs: Sequence[EvaluatedRun], contracts: Sequence[str]) -> list[str]:
    notes = []
    if not contracts and len(runs) > 1:
        notes.append(
            "These runs share no contract that can still be compared, so each column covers its "
            "own contracts: do not compare the columns."
        )
    for run in runs:
        reasons = sorted(
            {
                f"{each.case_id}: {each.not_comparable_because}"
                for each in run.extractions
                if each.not_comparable_because
            }
        )
        if reasons:
            about = (
                "Not counted" if contracts else "Shown with the last score from before a change"
            )
            notes.append(f"{about}, run {run.run_id}: {'; '.join(reasons)}.")
        if run.stopped_because:
            notes.append(f"Run {run.run_id} stopped early: {run.stopped_because}.")
        if run.outside_trend_because:
            notes.append(f"Run {run.run_id} is outside the trend: {run.outside_trend_because}.")
    contract_count = len(contracts) or max(len(run.contracts) for run in runs)
    if contract_count < CASES_FOR_A_COMPARISON:
        notes.append(
            f"{contract_count} contract(s) are too few to say that one model is better than "
            f"another, or that a small change is an improvement. About {CASES_FOR_A_COMPARISON} "
            "are needed."
        )
    return notes


def _trend_parts(trend: AccuracyTrend, show_table: Any) -> list[str]:
    parts = []
    if trend.points:
        rows = tuple(
            (
                _day_and_time(point.run.started_at),
                point.run.model_id,
                _share([(e.correct_fields, e.fields) for e in point.extractions if e.is_scored]),
                _percent(_accuracy_when_run(point.extractions)),
                f"{sum(each.is_fully_correct for each in point.extractions)} of "
                f"{sum(each.is_scored for each in point.extractions)}",
                _usd(calculated_cost_usd(point.extractions)),
                point.run.run_id,
            )
            for point in trend.points
        )
        header = (
            "Started",
            "Model",
            "Fields correct",
            "When first scored",
            "Fully correct",
            "API cost",
            "Run",
        )
        parts.append(show_table(Table(header, rows)))
        parts.append(
            f"Every line counts the same contracts: {', '.join(trend.contracts)}. Contracts added "
            "later are left out, so they cannot move the line."
        )
    else:
        parts.append("No run can be put in the trend yet.")
    if trend.left_out:
        parts.append(
            "Left out of the trend:\n\n"
            + "\n".join(
                f"- {each.run.run_id} ({each.run.model_id}, "
                f"{_percent(field_accuracy(each.run.extractions))}): {each.reason}"
                for each in trend.left_out
            )
        )
    return parts


def _accuracy_when_run(extractions: Sequence[StoredExtraction]) -> Decimal | None:
    counts = [each.when_run for each in extractions if each.when_run is not None]
    if not counts:
        return None
    return Decimal(sum(correct for correct, _ in counts)) / sum(fields for _, fields in counts)


def _about_the_contracts(runs: Sequence[EvaluatedRun]) -> str:
    sources = {
        each.case_id: each.contract_source or "its source is not recorded"
        for run in runs
        for each in run.extractions
    }
    return "The measurements are real. The contracts: " + " ".join(
        f"{case_id}: {source.rstrip('.')}." for case_id, source in sorted(sources.items())
    )


def _as_text(table: Table) -> str:
    lines = (table.header, *table.rows)
    widths = [max(len(line[index]) for line in lines) for index in range(len(table.header))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        for line in lines
    )


def _as_markdown(table: Table) -> str:
    def line(cells: Sequence[str]) -> str:
        return "| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |"

    return "\n".join(
        [line(table.header), line(["---"] * len(table.header)), *map(line, table.rows)]
    )


def _share(counts: Sequence[tuple[int, int] | None]) -> str:
    """Correct fields of all fields. An extraction without the figure makes it unavailable, so a
    share never quietly covers only some of them."""
    if not counts or None in counts:
        return "not available"
    correct = sum(each[0] for each in counts)
    fields = sum(each[1] for each in counts)
    return f"{Decimal(correct) / fields:.1%} ({correct:,} of {fields:,})"


def _percent(share: Decimal | None) -> str:
    return "not available" if share is None else f"{share:.1%}"


def _usd(amount: Decimal | None) -> str:
    return "not available" if amount is None else f"${amount:.6f}"


def _day_and_time(moment: datetime | None) -> str:
    return "unknown" if moment is None else f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
