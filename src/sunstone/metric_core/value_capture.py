"""Value created against value captured, per team.

Value created is the operational gain AI produced, in dollars: each use case's staff time saved
plus its other savings, measured against the comparison group (value_calculations
.use_case_savings). Value captured is the part that shows up in the team's spending: cash saved,
which is overtime and contractor spend below the team's average month before AI plus planned
hires not needed (value_calculations.cash_saved). Cash saved is recorded per team, because each
team has one overtime and contractor budget, so the comparison is per team, with each use
case's created value listed under it.

The gap is created minus captured; the capture rate is captured over created, with no rate
when nothing was created. Margin from extra deals won (realized) and a year of margin from
extra customers renewed (projected) are set beside the comparison, never added into it.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

CUSTOMERS_RENEWED = "Customers renewed"  # value_calculations.how_outcomes_are_shared outcomes
DEALS_WON = "Deals won"


@dataclass(frozen=True)
class TeamValueCapture:
    division_id: str
    value_created_usd: float
    value_captured_usd: float | None  # None when the team has no overtime or headcount data
    value_gap_usd: float | None
    capture_rate: float | None


def value_created_by_use_case(savings: pd.DataFrame) -> pd.Series:
    """Each use case's value created: staff time saved plus other savings, by use_case_id.
    savings: value_calculations.use_case_savings."""
    return (savings["staff_time_saved_usd"] + savings["other_savings_usd"]).set_axis(
        savings["use_case_id"]
    )


def capture_rate(value_captured_usd: float | None, value_created_usd: float) -> float | None:
    """Captured over created; None when nothing was created (zero or less) or nothing is known
    about what was captured."""
    if value_captured_usd is None or value_created_usd <= 0:
        return None
    return value_captured_usd / value_created_usd


def compare_created_to_captured(
    savings: pd.DataFrame, cash: pd.DataFrame
) -> list[TeamValueCapture]:
    """One row per team that has use cases, in the order its use cases come.

    savings: value_calculations.use_case_savings. cash: value_calculations.cash_saved (indexed
    by division_id).
    """
    created = value_created_by_use_case(savings).groupby(savings["division_id"].to_numpy()).sum()
    teams = list(dict.fromkeys(savings["division_id"]))
    rows = []
    for division_id in teams:
        value_created = float(created[division_id])
        value_captured = (
            float(cash.loc[division_id, "cash_saved_usd"]) if division_id in cash.index else None
        )
        rows.append(
            TeamValueCapture(
                division_id=division_id,
                value_created_usd=value_created,
                value_captured_usd=value_captured,
                value_gap_usd=None if value_captured is None else value_created - value_captured,
                capture_rate=capture_rate(value_captured, value_created),
            )
        )
    return rows


def outcome_margin_by_team(shares: pd.DataFrame, use_cases: pd.DataFrame) -> pd.DataFrame:
    """Each team's share of the margin from extra deals won and extra customers renewed.

    shares: value_calculations.how_outcomes_are_shared. Columns: division_id, outcome,
    margin_usd.
    """
    team_of_use_case = use_cases.set_index("use_case_id")["division"]
    by_team = shares.assign(division_id=shares["use_case_id"].map(team_of_use_case))
    return by_team.groupby(["division_id", "outcome"], as_index=False)["margin_usd"].sum()
