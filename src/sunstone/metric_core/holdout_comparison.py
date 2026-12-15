"""One measure of one use case, with AI against the comparison group (holdout).

Built from value_calculations' own pieces of work, per-piece averages and re-runs, so a
comparison over the whole AI period gives exactly the per-piece figures behind the dashboard's
savings. Lift is the measure per piece with AI minus the same measure without AI; for hours
and staff cost a negative lift is an improvement, for other savings a positive one.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import numpy as np
import pandas as pd

from sunstone.metric_core import value_calculations as vc


class PieceOfWorkMeasure(StrEnum):
    HOURS = "hours_per_piece"
    STAFF_COST = "staff_cost_per_piece"
    OTHER_SAVINGS = "other_savings_per_piece"


# The pieces_of_work column each measure adds up (value_calculations.PIECE_OF_WORK_MEASURES).
MEASURE_COLUMN = {
    PieceOfWorkMeasure.HOURS: "hands_on_hours",
    PieceOfWorkMeasure.STAFF_COST: "staff_cost_usd",
    PieceOfWorkMeasure.OTHER_SAVINGS: "caught_usd",
}
MEASURE_UNIT = {
    PieceOfWorkMeasure.HOURS: "hours per piece of work",
    PieceOfWorkMeasure.STAFF_COST: "USD per piece of work",
    PieceOfWorkMeasure.OTHER_SAVINGS: "USD per piece of work",
}
# The metric catalog's entry for each measure.
MEASURE_METRIC = {
    PieceOfWorkMeasure.HOURS: "hours_per_piece_of_work",
    PieceOfWorkMeasure.STAFF_COST: "staff_cost_per_piece_of_work",
    PieceOfWorkMeasure.OTHER_SAVINGS: "other_savings_per_piece_of_work",
}
# Fewer hours and less staff cost per piece are better; more caught per piece is better.
LOWER_IS_BETTER = {
    PieceOfWorkMeasure.HOURS: True,
    PieceOfWorkMeasure.STAFF_COST: True,
    PieceOfWorkMeasure.OTHER_SAVINGS: False,
}


@dataclass(frozen=True)
class HoldoutComparison:
    use_case_id: str
    measure: PieceOfWorkMeasure
    pieces_with_ai: int
    pieces_without_ai: int
    per_piece_with_ai: float
    per_piece_without_ai: float
    lift: float  # per piece with AI minus per piece without AI
    improvement_per_piece: float  # positive when AI does better on this measure
    lift_low: float  # the middle 9 in 10 re-runs of the lift fall between low and high
    lift_high: float
    share_of_reruns_agreeing: float
    how_sure: str  # Clear, Likely or Too early to tell


def work_finished_in(work: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Pieces of work finished from start up to end. Work still in progress has no month and
    is left out."""
    return work[(work["month"] >= start) & (work["month"] < end)]


def compare_to_holdout(
    work: pd.DataFrame, use_case_id: str, measure: PieceOfWorkMeasure
) -> HoldoutComparison:
    """The measure per piece of work with AI and without, its lift, and how sure we are.

    work: value_calculations.pieces_of_work, or part of it. Raises ValueError when either group
    has no finished piece of work. The re-runs start from value_calculations' fixed seed, so
    the range is the same every time.
    """
    with_ai = vc._work_of_group(work, use_case_id, vc.WITH_AI)
    without_ai = vc._work_of_group(work, use_case_id, vc.WITHOUT_AI)
    column = MEASURE_COLUMN[measure]
    per_piece_with_ai = float(vc._per_piece(with_ai)[column])
    per_piece_without_ai = float(vc._per_piece(without_ai)[column])
    lift = per_piece_with_ai - per_piece_without_ai

    rng = np.random.default_rng(vc.BOOTSTRAP_SEED)
    lift_reruns = (
        vc._per_piece_in_reruns(with_ai, rng)[column]
        - vc._per_piece_in_reruns(without_ai, rng)[column]
    )
    lift_low, lift_high = vc.range_of_reruns(lift_reruns)
    share = vc.share_of_reruns_agreeing(lift, lift_reruns)
    return HoldoutComparison(
        use_case_id=use_case_id,
        measure=measure,
        pieces_with_ai=int(with_ai["is_piece"].sum()),
        pieces_without_ai=int(without_ai["is_piece"].sum()),
        per_piece_with_ai=per_piece_with_ai,
        per_piece_without_ai=per_piece_without_ai,
        lift=lift,
        improvement_per_piece=-lift if LOWER_IS_BETTER[measure] else lift,
        lift_low=lift_low,
        lift_high=lift_high,
        share_of_reruns_agreeing=share,
        how_sure=vc.how_sure(share),
    )
