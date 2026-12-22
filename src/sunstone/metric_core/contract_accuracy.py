"""How accurately a model reads contracts, and how that changes from run to run.

The scoring of one answer, field by field, is contract_evaluation/scoring.py. This module works
out a run's figures from those scores, and which runs can be put in one trend. The metric is
contract_field_accuracy in metric_catalog.toml.

The trend compares like with like:

- Every run is scored under the same reviewed answers and rulings: loading a run scores all the
  stored answers again (contract_evaluation/stored_runs.py).
- It counts only contracts that every run in it answered, so a contract added later cannot
  move it. The first run sets those contracts, and a run that did not answer them all is left out.
- An answer to a contract file that has since changed is not counted.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class MeasuredExtraction:
    """One answer to one contract, with its current score."""

    case_id: str
    outcome: str
    correct_fields: int | None  # None: the model was not measured, such as a failed call
    fields: int | None  # correct, wrong, missing and extra
    calculated_cost_usd: Decimal | None  # None: a token count was not reported
    not_comparable_because: str | None  # None: scored against today's contract

    @property
    def is_scored(self) -> bool:
        return self.fields is not None

    @property
    def is_fully_correct(self) -> bool:
        return self.is_scored and self.correct_fields == self.fields


@dataclass(frozen=True)
class EvaluatedRun:
    run_id: str
    model_id: str
    started_at: datetime
    stopped_because: str | None  # None: the run finished
    outside_trend_because: str | None  # a person's reason to leave it out of the trend
    repetitions: int  # how many times the run was set to read each contract
    extractions: tuple[MeasuredExtraction, ...]

    def of_contracts(self, case_ids: Sequence[str]) -> tuple[MeasuredExtraction, ...]:
        """The comparable answers to these contracts, failed calls included."""
        return tuple(
            each
            for each in self.extractions
            if each.case_id in case_ids and each.not_comparable_because is None
        )

    @property
    def contracts(self) -> tuple[str, ...]:
        """The contracts with an answer scored against today's contract."""
        return tuple(
            sorted(
                {
                    each.case_id
                    for each in self.extractions
                    if each.is_scored and each.not_comparable_because is None
                }
            )
        )


@dataclass(frozen=True)
class TrendPoint:
    """One run's accuracy, over the trend's contracts only."""

    run: EvaluatedRun
    extractions: tuple[MeasuredExtraction, ...]

    @property
    def field_accuracy(self) -> Decimal | None:
        return field_accuracy(self.extractions)


@dataclass(frozen=True)
class LeftOutRun:
    run: EvaluatedRun
    reason: str


@dataclass(frozen=True)
class AccuracyTrend:
    contracts: tuple[str, ...]  # the contracts every point counts
    points: tuple[TrendPoint, ...]  # oldest first
    left_out: tuple[LeftOutRun, ...]  # oldest first


def field_accuracy(extractions: Sequence[MeasuredExtraction]) -> Decimal | None:
    """Correct fields divided by all fields, over the scored extractions. None when nothing was
    scored."""
    scored = [each for each in extractions if each.is_scored]
    if not scored:
        return None
    return Decimal(sum(each.correct_fields for each in scored)) / sum(
        each.fields for each in scored
    )


def calculated_cost_usd(extractions: Sequence[MeasuredExtraction]) -> Decimal | None:
    """The extractions' calculated cost, scored or not. None when any is unknown."""
    costs = [each.calculated_cost_usd for each in extractions]
    return None if None in costs else sum(costs, Decimal(0))


def cost_per_fully_correct_extraction_usd(
    extractions: Sequence[MeasuredExtraction],
) -> Decimal | None:
    """The cost of every extraction, divided by the fully correct ones. None when there is none."""
    cost = calculated_cost_usd(extractions)
    fully_correct = sum(each.is_fully_correct for each in extractions)
    return None if cost is None or not fully_correct else cost / fully_correct


def contracts_in_every_run(runs: Sequence[EvaluatedRun]) -> tuple[str, ...]:
    """The contracts all these runs have a comparable answer to."""
    if not runs:
        return ()
    return tuple(sorted(set.intersection(*(set(run.contracts) for run in runs))))


def accuracy_trend(runs: Sequence[EvaluatedRun]) -> AccuracyTrend:
    """The runs that can be compared, over the contracts they share, and why others cannot."""
    points_runs: list[EvaluatedRun] = []
    left_out: list[LeftOutRun] = []
    for run in sorted(runs, key=lambda each: each.started_at):
        reason = _why_left_out(run, first=points_runs[0] if points_runs else None)
        if reason is None:
            points_runs.append(run)
        else:
            left_out.append(LeftOutRun(run, reason))
    contracts = points_runs[0].contracts if points_runs else ()
    return AccuracyTrend(
        contracts,
        tuple(TrendPoint(run, run.of_contracts(contracts)) for run in points_runs),
        tuple(left_out),
    )


def _why_left_out(run: EvaluatedRun, first: EvaluatedRun | None) -> str | None:
    if run.outside_trend_because is not None:
        return run.outside_trend_because
    if run.stopped_because is not None:
        return f"it stopped early: {run.stopped_because}"
    if not run.contracts:
        reasons = sorted(
            {
                f"{each.case_id}: {each.not_comparable_because}"
                for each in run.extractions
                if each.not_comparable_because is not None
            }
        )
        return "; ".join(reasons) or "it has no scored answer to any contract"
    not_answered = sorted(set(first.contracts) - set(run.contracts)) if first else []
    if not_answered:
        return f"it has no scored answer to {', '.join(not_answered)}"
    return None
