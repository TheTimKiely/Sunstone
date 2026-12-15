"""The rules behind the dashboard's five answers about AI spend, each calculated once.

The dashboard and the simulation's seed search both use these functions; neither recalculates
anything itself. The rules, in plain words, are in docs/dashboard_five_questions_plan.md
(sections 3 and 4) and on the dashboard's "How we worked this out" page.

Terms:
- A **piece of work** is one task of a use case that was finished and met the quality bar
  (quality_status first_time or after_rework); the code calls it a unit (unit_task_id,
  is_unit). Abandoned and value-lost tasks are not pieces of work, but their hours stay in.
  Redoing records are not pieces either; their hours are added to the original task.
- **With AI** means the AI-supported group; **without AI** means the comparison group (the
  holdout) of the same task types and months, in the AI period.
- **AI spend** is billed cost (FOCUS BilledCost) of AI usage and AI seats.
- **AI cost**, in "savings minus AI cost", is the **total cost of AI**: AI spend, cloud services
  that support AI (billed cost) and staff time on AI (staff cost), as total_cost_of_ai.py
  defines it.

Money is float64 here, rounded to whole dollars only for display.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from itertools import permutations, product

import numpy as np
import pandas as pd

from sunstone.company_simulation.use_cases import (
    CUSTOMER_RENEWAL_GROUP,
    PAYMENT_ERRORS_CAUGHT,
    REWORK_AVOIDED,
)
from sunstone.metric_core import total_cost_of_ai as tca

logger = logging.getLogger("value_calculations")

# The tasks' measurement_period value for work done once AI was available.
AI_PERIOD = "ai_period"
WITH_AI = "ai_supported"
WITHOUT_AI = "holdout"
UNIT_STATUSES = ("first_time", "after_rework")

SEAT_SPLIT_BY_REQUESTS = "by AI requests"
SEAT_SPLIT_EQUAL = "equal split"
SEAT_SPLIT_EQUAL_FALLBACK = "equal split (request counts missing)"


# --------------------------------------------------------------------------
# AI usage per task
# --------------------------------------------------------------------------
def task_costs(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per AI-period task (originals and redoing records) with its AI usage cost.

    Each row is keyed to the piece of work it belongs to (unit_task_id): a redoing record
    belongs to the original task, takes the original's use case, group and month, and adds to
    its hours and cost. pieces_of_work adds the staff cost of each row's hours.
    """
    tasks = tables["tasks"].copy()
    tasks["completed_at"] = pd.to_datetime(tasks["completed_at"])
    tasks["rework_of_task_id"] = tasks["rework_of_task_id"].fillna("")
    is_rework = tasks["rework_of_task_id"] != ""
    originals = tasks[~is_rework].set_index("task_id")
    tasks["unit_task_id"] = tasks["rework_of_task_id"].where(is_rework, tasks["task_id"])
    for column in ["use_case_id", "assignment_group", "measurement_period", "quality_status"]:
        tasks[column] = tasks["unit_task_id"].map(originals[column])
    tasks["month"] = (
        tasks["unit_task_id"].map(originals["completed_at"]).dt.to_period("M").dt.start_time
    )
    tasks = tasks[tasks["measurement_period"] == "ai_period"].copy()

    usage = tables["ai_usage_events"].groupby("task_id")["usage_cost_usd"].sum()
    tasks["ai_usage_cost_usd"] = tasks["task_id"].map(usage).fillna(0.0)
    tasks["is_unit"] = ~tasks["task_id"].isin(
        tasks.loc[tasks["rework_of_task_id"] != "", "task_id"]
    )
    tasks["is_unit"] &= tasks["quality_status"].isin(UNIT_STATUSES)
    return tasks


# --------------------------------------------------------------------------
# Seat cost split (decision 5)
# --------------------------------------------------------------------------
def seat_costs(tables: dict[str, pd.DataFrame], method: str) -> pd.DataFrame:
    """Each employee's monthly seat charge split between the use cases that share the seat.

    By AI requests, a use case gets the seat in proportion to the employee's requests for it that
    month; with the equal split, each use case of the employee's division gets the same share. The
    equal split is used automatically for any employee-month whose request counts are missing or
    zero, and the method_used column says which method produced each figure.
    """
    charges = tables["billing_charges"]
    seats = charges[charges["ServiceName"] == tca.AI_SEAT_SERVICE_NAME].copy()
    seats["employee_id"] = seats["Tags"].map(lambda tags: json.loads(tags)["employee"])
    seats["month"] = pd.to_datetime(seats["BillingPeriodStart"]).dt.tz_localize(None)
    seats = seats.groupby(["employee_id", "month"], as_index=False)["BilledCost"].sum()

    employees = tables["employees"].set_index("employee_id")["division_id"]
    use_cases = tables["use_cases"]
    tasks = tables["tasks"].copy()
    tasks["month"] = pd.to_datetime(tasks["completed_at"]).dt.to_period("M").dt.start_time
    requests = tasks.groupby(["employee_id", "month", "use_case_id"])["ai_request_count"].agg(
        total="sum", has_missing=lambda counts: counts.isna().any()
    )

    rows = []
    for seat in seats.itertuples(index=False):
        division_use_cases = use_cases.loc[
            use_cases["division"] == employees[seat.employee_id], "use_case_id"
        ].tolist()
        try:
            employee_requests = requests.loc[(seat.employee_id, seat.month)]
        except KeyError:
            employee_requests = pd.DataFrame(columns=["total", "has_missing"])
        total_requests = float(employee_requests["total"].sum())
        counts_usable = total_requests > 0 and not bool(employee_requests["has_missing"].any())
        if method == SEAT_SPLIT_BY_REQUESTS and counts_usable:
            for use_case_id in division_use_cases:
                use_case_requests = (
                    float(employee_requests.loc[use_case_id, "total"])
                    if use_case_id in employee_requests.index
                    else 0.0
                )
                rows.append(
                    (
                        seat.employee_id,
                        seat.month,
                        use_case_id,
                        seat.BilledCost * use_case_requests / total_requests,
                        SEAT_SPLIT_BY_REQUESTS,
                    )
                )
        else:
            method_used = (
                SEAT_SPLIT_EQUAL if method == SEAT_SPLIT_EQUAL else SEAT_SPLIT_EQUAL_FALLBACK
            )
            for use_case_id in division_use_cases:
                rows.append(
                    (
                        seat.employee_id,
                        seat.month,
                        use_case_id,
                        seat.BilledCost / len(division_use_cases),
                        method_used,
                    )
                )
    return pd.DataFrame(
        rows, columns=["employee_id", "month", "use_case_id", "seat_cost_usd", "method_used"]
    )


# --------------------------------------------------------------------------
# Re-runs (a bootstrap), deals by combination of AI tools, and the AI period
# --------------------------------------------------------------------------
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261123  # fixed, so the ranges are the same every time
# The three "deal won" use cases, in the order of their on/off flags on each opportunity.
DEAL_WON_PLAYERS = ("UC-MKT-02", "UC-SALES-01", "UC-SALES-02")
DEAL_WON_FLAG_COLUMNS = (
    "lead_qualification_assignment_group",
    "proposal_and_quote_assignment_group",
    "follow_up_assignment_group",
)


def shapley_credits(
    cell_means: dict[tuple[bool, ...], np.ndarray | float], players: tuple[str, ...]
) -> dict[str, np.ndarray | float]:
    """Split the total lift between players by Shapley values.

    cell_means maps each on/off combination (one flag per player, in player order) to its mean
    outcome. The lift of a set of players is its cell mean minus the all-off cell mean. A player's
    credit is the lift it adds, averaged over every order in which the players could be switched
    on, so the credits add up to the lift with all players on. Works on single numbers, or on
    arrays of bootstrap resamples element by element.
    """
    base = cell_means[tuple(False for _ in players)]

    def lift(switched_on: frozenset[int]) -> np.ndarray | float:
        return cell_means[tuple(index in switched_on for index in range(len(players)))] - base

    orders = list(permutations(range(len(players))))
    credits: dict[str, np.ndarray | float] = {player: 0.0 for player in players}
    for order in orders:
        switched_on: frozenset[int] = frozenset()
        for index in order:
            added_lift = lift(switched_on | {index}) - lift(switched_on)
            credits[players[index]] = credits[players[index]] + added_lift
            switched_on = switched_on | {index}
    return {player: credit / len(orders) for player, credit in credits.items()}


def resampled_means(rng: np.random.Generator, values: np.ndarray, resamples: int) -> np.ndarray:
    """Means of `resamples` samples, each drawn with replacement from values."""
    return values[rng.integers(0, len(values), size=(resamples, len(values)))].mean(axis=1)


def ai_period_start(tables: dict[str, pd.DataFrame]) -> pd.Timestamp:
    """The first day of the AI period: the months compared with the baseline before AI.

    Read from the data, not fixed in code. From the database, it is the AI measurement period
    (the measurement_periods table); from the generator's files, which have no such table, it
    is the first month in which each division has AI-period tasks, which is how the database's
    measurement periods are derived when the files are loaded. The calculations compare one
    AI period for the whole company, so divisions with different starts are an error.
    """
    periods = tables.get("measurement_periods")
    if periods is not None:
        starts = set(pd.to_datetime(periods.loc[periods["period_type"] == "ai", "period_start"]))
    else:
        tasks = tables["tasks"]
        ai_tasks = tasks[tasks["measurement_period"] == AI_PERIOD]
        first_task_by_division = (
            pd.to_datetime(ai_tasks["created_at"]).groupby(ai_tasks["division_id"]).min()
        )
        starts = set(first_task_by_division.dt.to_period("M").dt.to_timestamp())
    if len(starts) != 1:
        raise ValueError(
            f"Expected one AI period start for every division, found {sorted(starts)}"
        )
    return starts.pop()


def ai_period_label(tables: dict[str, pd.DataFrame]) -> str:
    """The AI period in words, such as "May to October 2026": from its first month to the
    last month with tasks. Shown in the panels' descriptions."""
    start = ai_period_start(tables)
    last_month = pd.to_datetime(tables["tasks"]["created_at"]).max().to_period("M")
    if start.year == last_month.year:
        return f"{start:%B} to {last_month.strftime('%B %Y')}"
    return f"{start:%B %Y} to {last_month.strftime('%B %Y')}"


def deal_won_cells(tables: dict[str, pd.DataFrame]) -> dict[tuple[bool, ...], np.ndarray]:
    """Won (1) or lost (0) for each closed AI-period opportunity, by its on/off combination.

    Open deals have no outcome yet, and deals whose lead came before AI have no lead flag; both
    are left out.
    """
    deals = tables["sales_deals"]
    flags = list(DEAL_WON_FLAG_COLUMNS)
    in_experiment = deals[flags].isin([WITH_AI, WITHOUT_AI]).all(axis=1)
    is_closed = deals["deal_outcome"].isin(["Won", "Lost"])
    left_open = int((in_experiment & ~is_closed).sum())
    cells = {}
    for combination, group in deals[in_experiment & is_closed].groupby(flags):
        key = tuple(flag == WITH_AI for flag in combination)
        cells[key] = (group["deal_outcome"] == "Won").to_numpy(dtype=float)
    every_combination = {tuple(bit == "1" for bit in format(number, "03b")) for number in range(8)}
    missing = sorted(every_combination - set(cells))
    if missing:
        raise ValueError(
            f"No closed deals in on/off combination(s) {missing}: Shapley credits need all eight"
        )
    logger.info(
        "Deal won: %d closed AI-period opportunities in 8 combinations (%s deals each); "
        "%d still open, left out",
        sum(len(values) for values in cells.values()),
        ", ".join(str(len(values)) for values in cells.values()),
        left_open,
    )
    return cells


def margin_per_won_deal_usd(tables: dict[str, pd.DataFrame]) -> float:
    """The mean margin of a won AI-period opportunity, one whose three AI flags are all set."""
    deals = tables["sales_deals"]
    in_experiment = deals[list(DEAL_WON_FLAG_COLUMNS)].isin([WITH_AI, WITHOUT_AI]).all(axis=1)
    won = deals[in_experiment & (deals["deal_outcome"] == "Won")]
    return float(won["deal_margin_usd"].mean())


# --------------------------------------------------------------------------
# The five questions (docs/dashboard_five_questions_plan.md)
# --------------------------------------------------------------------------
# The rules behind the dashboard's five answers, in the plan's words (its section 3):
# - A piece of work is a finished task that met the quality bar (a unit, above). Work that was
#   abandoned or not good enough is not a piece, but its hours still count, as does any redoing.
# - The comparison group is the same kind of work, in the same months, done without AI (the
#   holdout).
# - Hours saved: hours per piece of work in the comparison group, minus hours per piece with
#   AI, times the pieces done with AI. Staff time saved is the same in dollars, at the hourly
#   cost (pay, benefits and overhead) of each person who did the work.
# - Other savings: money a use case saves directly, apart from time: payment errors caught on
#   invoice and expense checks, or rework avoided by catching defects in code review. More
#   caught per piece of work with AI is a saving.
# - Savings minus AI cost: staff time saved plus other savings, minus AI spend (billed cost of
#   AI usage and AI seats; seats are split between use cases by AI requests).
# - How sure: the comparison is re-run 2,000 times, each time drawing the work at random, with
#   replacement, from the work we have (a bootstrap). The more re-runs give the same answer as
#   the data itself, the surer we are.


CLEAR = "Clear"
LIKELY = "Likely"
TOO_EARLY_TO_TELL = "Too early to tell"
# The share of re-runs that must give the same answer (plan, section 4, decision 1).
CLEAR_SHARE_OF_RERUNS = 0.95  # 19 in 20
LIKELY_SHARE_OF_RERUNS = 0.75  # 3 in 4

PAYS_FOR_ITSELF = "Pays for itself"
COSTS_MORE_THAN_IT_SAVES = "Costs more than it saves"

# What is added up for each piece of work, per group, to compare the groups.
PIECE_OF_WORK_MEASURES = ("hands_on_hours", "staff_cost_usd", "caught_usd")


def how_sure(share_of_reruns_agreeing: float) -> str:
    """Clear when at least 19 in 20 re-runs give the same answer, likely at 3 in 4, and
    otherwise too early to tell."""
    if share_of_reruns_agreeing >= CLEAR_SHARE_OF_RERUNS:
        return CLEAR
    if share_of_reruns_agreeing >= LIKELY_SHARE_OF_RERUNS:
        return LIKELY
    return TOO_EARLY_TO_TELL


def share_of_reruns_agreeing(answer: float, reruns: np.ndarray) -> float:
    """The share of re-runs on the same side of zero as the answer.

    An answer of exactly zero is on neither side, so no re-run agrees with it. A re-run that
    drew no finished pieces of work has no answer (NaN) and does not agree either.
    """
    if answer == 0 or np.isnan(answer):
        return 0.0
    return float(np.mean(np.sign(reruns) == np.sign(answer)))


def verdict(savings_minus_ai_cost_usd: float, how_sure_label: str) -> str:
    """Pays for itself, or costs more than it saves; too early to tell when the re-runs disagree
    too often to say which."""
    if how_sure_label == TOO_EARLY_TO_TELL:
        return TOO_EARLY_TO_TELL
    return PAYS_FOR_ITSELF if savings_minus_ai_cost_usd > 0 else COSTS_MORE_THAN_IT_SAVES


def verdicts_meet_the_rule(savings: pd.DataFrame, minimum_per_verdict: int = 2) -> bool:
    """The simulation's seed rule: at least two use cases that pay for themselves and two that
    cost more than they save, each pair in different teams (divisions), so the example company
    shows both outcomes. savings is use_case_savings."""
    teams_per_verdict = savings.groupby("verdict")["division_id"].nunique()
    return all(
        teams_per_verdict.get(verdict_name, 0) >= minimum_per_verdict
        for verdict_name in (PAYS_FOR_ITSELF, COSTS_MORE_THAN_IT_SAVES)
    )


def amount_saved(
    per_piece_without_ai: float | np.ndarray,
    per_piece_with_ai: float | np.ndarray,
    pieces_with_ai: int,
) -> float | np.ndarray:
    """What the comparison group spent per piece of work, minus what AI-supported work spent,
    times the pieces done with AI: hours saved, or staff time saved in dollars.

    Works on single numbers and, element by element, on arrays of re-runs.
    """
    return (per_piece_without_ai - per_piece_with_ai) * pieces_with_ai


def extra_amount_caught(
    per_piece_with_ai: float | np.ndarray,
    per_piece_without_ai: float | np.ndarray,
    pieces_with_ai: int,
) -> float | np.ndarray:
    """What AI-supported work caught per piece of work beyond the comparison group, times the
    pieces done with AI: other savings, such as payment errors caught.

    Works on single numbers and, element by element, on arrays of re-runs.
    """
    return (per_piece_with_ai - per_piece_without_ai) * pieces_with_ai


def other_savings_kind_by_use_case(tables: dict[str, pd.DataFrame]) -> pd.Series:
    """Each use case's other saving, as the use case catalog records it: PAYMENT_ERRORS_CAUGHT,
    REWORK_AVOIDED or NO_OTHER_SAVINGS."""
    return tables["use_cases"].set_index("use_case_id")["other_savings"]


def _caught_by_task(tables: dict[str, pd.DataFrame], costs: pd.DataFrame) -> pd.Series:
    """Each task row's other saving, aligned with costs: payment errors caught on an invoice or
    expense check, or the rework cost of the defects a code review caught, at the average
    hourly cost of the use case's team. Zero for use cases without an other saving."""
    kinds = costs["use_case_id"].map(other_savings_kind_by_use_case(tables))
    caught = pd.Series(0.0, index=costs.index)

    is_payment_check = kinds == PAYMENT_ERRORS_CAUGHT
    if is_payment_check.any():
        errors = tables["payment_errors"]
        errors_caught = (
            errors[errors["was_caught"].astype(bool)].groupby("task_id")["error_amount_usd"].sum()
        )
        caught[is_payment_check] = (
            costs.loc[is_payment_check, "task_id"].map(errors_caught).fillna(0.0)
        )

    is_code_review = kinds == REWORK_AVOIDED
    if is_code_review.any():
        defects = tables["defects"]
        caught_defects = defects[defects["was_caught_in_review"].astype(bool)]
        rework_hours_avoided = caught_defects.groupby("code_review_task_id")[
            "rework_hours_if_not_caught"
        ].sum()
        team_hourly_cost = (
            tables["employees"].groupby("division_id")["loaded_hourly_rate_usd"].mean()
        )
        team = costs.loc[is_code_review, "use_case_id"].map(
            tables["use_cases"].set_index("use_case_id")["division"]
        )
        caught[is_code_review] = costs.loc[is_code_review, "task_id"].map(
            rework_hours_avoided
        ).fillna(0.0) * team.map(team_hourly_cost)
    return caught


def pieces_of_work(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per AI-period task of either group, with its redoing folded in.

    Columns: unit_task_id, use_case_id, assignment_group, month (when the work was finished;
    empty while it is in progress), is_piece (it was finished and met the quality bar),
    hands_on_hours, staff_cost_usd (each person's hours at their own hourly
    cost, so redoing by someone else is costed at their rate), caught_usd (the use case's
    other saving on this task, if it has one) and ai_usage_cost_usd.
    """
    costs = task_costs(tables)
    costs = costs[costs["assignment_group"].isin([WITH_AI, WITHOUT_AI])]
    hourly_cost = costs["employee_id"].map(
        tables["employees"].set_index("employee_id")["loaded_hourly_rate_usd"]
    )
    unpriced = sorted(costs.loc[hourly_cost.isna(), "employee_id"].unique())
    if unpriced:
        raise ValueError(f"No hourly cost in the employees table for employee(s) {unpriced}")
    # Tasks still in progress at the data's cut-off have no hours recorded yet: none so far.
    hands_on_hours = costs["hands_on_hours"].fillna(0.0)
    costs = costs.assign(
        hands_on_hours=hands_on_hours,
        staff_cost_usd=hands_on_hours * hourly_cost,
        caught_usd=_caught_by_task(tables, costs),
    )
    return costs.groupby("unit_task_id", as_index=False).agg(
        use_case_id=("use_case_id", "first"),
        assignment_group=("assignment_group", "first"),
        month=("month", "first"),
        is_piece=("is_unit", "any"),
        hands_on_hours=("hands_on_hours", "sum"),
        staff_cost_usd=("staff_cost_usd", "sum"),
        caught_usd=("caught_usd", "sum"),
        ai_usage_cost_usd=("ai_usage_cost_usd", "sum"),
    )


def _work_of_group(work: pd.DataFrame, use_case_id: str, group: str) -> pd.DataFrame:
    rows = work[(work["use_case_id"] == use_case_id) & (work["assignment_group"] == group)]
    if not rows["is_piece"].any():
        raise ValueError(
            f"Use case {use_case_id} has no finished pieces of work in the {group} group, "
            "so it cannot be compared with and without AI"
        )
    return rows


def _per_piece(rows: pd.DataFrame) -> pd.Series:
    """Each measure added up over the group's work, divided by its finished pieces of work."""
    return rows[list(PIECE_OF_WORK_MEASURES)].sum() / rows["is_piece"].sum()


def _per_piece_in_reruns(rows: pd.DataFrame, rng: np.random.Generator) -> dict[str, np.ndarray]:
    """_per_piece in each re-run, with the group's work drawn at random, with replacement."""
    drawn = rng.integers(0, len(rows), size=(BOOTSTRAP_RESAMPLES, len(rows)))
    pieces = rows["is_piece"].to_numpy(dtype=float)[drawn].sum(axis=1)
    pieces = np.where(pieces > 0, pieces, np.nan)  # a re-run with no pieces has no answer
    return {
        measure: rows[measure].to_numpy(dtype=float)[drawn].sum(axis=1) / pieces
        for measure in PIECE_OF_WORK_MEASURES
    }


def _savings_of_use_case(
    use_case_id: str,
    work: pd.DataFrame,
    cost_of_ai: pd.Series,
    rng: np.random.Generator,
) -> dict:
    """cost_of_ai: the use case's row of total_cost_of_ai_by_use_case."""
    ai_spend_usd = float(cost_of_ai[tca.AI_SEATS] + cost_of_ai[tca.AI_MODEL_USAGE])
    total_cost_of_ai_usd = float(cost_of_ai.sum())
    with_ai = _work_of_group(work, use_case_id, WITH_AI)
    without_ai = _work_of_group(work, use_case_id, WITHOUT_AI)
    pieces_with_ai = int(with_ai["is_piece"].sum())
    with_ai_per_piece, without_ai_per_piece = _per_piece(with_ai), _per_piece(without_ai)

    hours_saved = amount_saved(
        without_ai_per_piece["hands_on_hours"], with_ai_per_piece["hands_on_hours"], pieces_with_ai
    )
    staff_time_saved = amount_saved(
        without_ai_per_piece["staff_cost_usd"], with_ai_per_piece["staff_cost_usd"], pieces_with_ai
    )
    other_savings = extra_amount_caught(
        with_ai_per_piece["caught_usd"], without_ai_per_piece["caught_usd"], pieces_with_ai
    )
    savings_minus_ai_cost = staff_time_saved + other_savings - total_cost_of_ai_usd

    # The total cost of AI comes from the bill, timesheets and Jira, so it stays fixed; only the
    # comparison is re-run.
    with_ai_reruns = _per_piece_in_reruns(with_ai, rng)
    without_ai_reruns = _per_piece_in_reruns(without_ai, rng)
    savings_minus_ai_cost_reruns = (
        amount_saved(
            without_ai_reruns["staff_cost_usd"], with_ai_reruns["staff_cost_usd"], pieces_with_ai
        )
        + extra_amount_caught(
            with_ai_reruns["caught_usd"], without_ai_reruns["caught_usd"], pieces_with_ai
        )
        - total_cost_of_ai_usd
    )
    share = share_of_reruns_agreeing(savings_minus_ai_cost, savings_minus_ai_cost_reruns)
    how_sure_label = how_sure(share)
    return {
        "use_case_id": use_case_id,
        "pieces_with_ai": pieces_with_ai,
        "pieces_without_ai": int(without_ai["is_piece"].sum()),
        "hours_per_piece_with_ai": float(with_ai_per_piece["hands_on_hours"]),
        "hours_per_piece_without_ai": float(without_ai_per_piece["hands_on_hours"]),
        "hours_saved": float(hours_saved),
        "staff_time_saved_usd": float(staff_time_saved),
        "other_savings_usd": float(other_savings),
        "ai_spend_usd": ai_spend_usd,
        "total_cost_of_ai_usd": total_cost_of_ai_usd,
        "savings_minus_ai_cost_usd": float(savings_minus_ai_cost),
        "share_of_reruns_agreeing": share,
        "how_sure": how_sure_label,
        "verdict": verdict(savings_minus_ai_cost, how_sure_label),
    }


def total_cost_of_ai_by_use_case(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Each use case's total cost of AI, one column per cost category
    (total_cost_of_ai.cost_by_use_case): AI seats split by each person's AI requests, AI model
    usage by the AI usage on each use case's tasks, and shared costs by share of AI spend."""
    return _total_cost_of_ai_by_use_case(tables, pieces_of_work(tables))


def _total_cost_of_ai_by_use_case(
    tables: dict[str, pd.DataFrame], work: pd.DataFrame
) -> pd.DataFrame:
    # Usage on every task counts, including tasks still in progress at the data's cut-off.
    seat_split = (
        seat_costs(tables, SEAT_SPLIT_BY_REQUESTS).groupby("use_case_id")["seat_cost_usd"].sum()
    )
    return tca.cost_by_use_case(
        tca.total_cost_of_ai(tables),
        tables["use_cases"]["use_case_id"].tolist(),
        seat_cost_by_use_case=seat_split,
        usage_cost_by_use_case=work.groupby("use_case_id")["ai_usage_cost_usd"].sum(),
    )


def use_case_savings(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Questions 2 and 3, one row per use case over the AI period: hours saved, staff time saved,
    other savings, AI spend, the total cost of AI, savings minus AI cost, how sure we are, and
    the verdict.

    AI spend is the use case's share of the bill's AI seats (split by AI requests) and AI model
    usage (split by the AI usage on its tasks, including tasks still in progress). The total
    cost of AI adds cloud services that support it, staff time on it, and its share of shared
    costs (total_cost_of_ai.py). Savings minus AI cost subtracts the total cost of AI. Every use
    case is measured the same way, against its comparison group.
    """
    started = time.perf_counter()
    work = pieces_of_work(tables)
    cost_of_ai = _total_cost_of_ai_by_use_case(tables, work)
    use_cases = tables["use_cases"]
    other_savings_kind = other_savings_kind_by_use_case(tables)
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    rows = []
    for use_case_id, division_id in zip(
        use_cases["use_case_id"], use_cases["division"], strict=True
    ):
        row = _savings_of_use_case(use_case_id, work, cost_of_ai.loc[use_case_id], rng)
        rows.append(
            {
                "use_case_id": use_case_id,
                "division_id": division_id,
                **row,
                "other_savings_kind": other_savings_kind[use_case_id],
            }
        )
        logger.info(
            "%s: %d pieces of work with AI and %d without; %.0f hours saved; staff time saved "
            "$%.0f, other savings $%.0f, AI spend $%.0f (billed cost), total cost of AI $%.0f "
            "(billed and staff cost): savings minus AI cost $%.0f. %s (%s: %.0f%% of %d "
            "re-runs agree).",
            use_case_id,
            row["pieces_with_ai"],
            row["pieces_without_ai"],
            row["hours_saved"],
            row["staff_time_saved_usd"],
            row["other_savings_usd"],
            row["ai_spend_usd"],
            row["total_cost_of_ai_usd"],
            row["savings_minus_ai_cost_usd"],
            row["verdict"],
            row["how_sure"].lower(),
            row["share_of_reruns_agreeing"] * 100,
            BOOTSTRAP_RESAMPLES,
        )
    result = pd.DataFrame(rows)
    logger.info(
        "Savings for %d use cases in %.1f seconds: %d pay for themselves, %d cost more than "
        "they save, %d too early to tell.",
        len(result),
        time.perf_counter() - started,
        (result["verdict"] == PAYS_FOR_ITSELF).sum(),
        (result["verdict"] == COSTS_MORE_THAN_IT_SAVES).sum(),
        (result["verdict"] == TOO_EARLY_TO_TELL).sum(),
    )
    return result


CASH_SAVED_COLUMNS = [
    "overtime_and_contractor_saving_usd",
    "avoided_hire_saving_usd",
    "cash_saved_usd",
]


def cash_saved_by_month(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Question 4, one row per team (division) and month of the AI period: overtime and
    contractor spend below the team's average month before AI, plus planned hires that were not
    needed (a month of the planned hire's annual cost for each hire not made that month).

    This is what happened to spending, not proof that AI caused it: busy seasons and people
    leaving move overtime too. It is by team because each team has one overtime and contractor
    budget that all its use cases share.
    """
    spend = tables["overtime_and_contractor_spend"]
    spend = spend.assign(
        extra_labor_cost_usd=spend["overtime_cost_usd"] + spend["contractor_cost_usd"]
    )
    first_ai_month = ai_period_start(tables)
    is_ai_period = spend["month_start_date"] >= first_ai_month
    average_month_before_ai = (
        spend[~is_ai_period].groupby("division_id")["extra_labor_cost_usd"].mean()
    )
    ai_period_spend = spend[is_ai_period]
    overtime_and_contractor_saving = (
        ai_period_spend.assign(
            overtime_and_contractor_saving_usd=ai_period_spend["division_id"].map(
                average_month_before_ai
            )
            - ai_period_spend["extra_labor_cost_usd"]
        )
        .groupby(["division_id", "month_start_date"])["overtime_and_contractor_saving_usd"]
        .sum()
    )

    plan = tables["headcount_plan"]
    plan = plan[plan["month_start_date"] >= first_ai_month]
    hires_not_needed = (plan["planned_headcount"] - plan["actual_headcount"]).clip(lower=0)
    avoided_hire_saving = (
        plan.assign(
            avoided_hire_saving_usd=hires_not_needed * plan["planned_hire_annual_cost_usd"] / 12
        )
        .groupby(["division_id", "month_start_date"])["avoided_hire_saving_usd"]
        .sum()
    )

    # A month with no overtime row, or no headcount plan row, saved nothing on that side.
    result = pd.concat([overtime_and_contractor_saving, avoided_hire_saving], axis=1).fillna(0.0)
    result["cash_saved_usd"] = (
        result["overtime_and_contractor_saving_usd"] + result["avoided_hire_saving_usd"]
    )
    return result.reset_index()


def cash_saved(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Question 4, one row per team (division): cash_saved_by_month added up over the AI period."""
    result = cash_saved_by_month(tables).groupby("division_id")[CASH_SAVED_COLUMNS].sum()
    logger.info(
        "Cash saved since %s, by team: %s (overtime and contractor spend below the average month "
        "before AI, plus planned hires not needed).",
        f"{ai_period_start(tables):%B %Y}",
        ", ".join(f"{team} ${amount:,.0f}" for team, amount in result["cash_saved_usd"].items()),
    )
    return result


@dataclass(frozen=True, eq=False)
class RenewalEffect:
    """Question 5, renewals: customers whose support used AI, against the comparison group.

    Counts only renewals decided (renewed or cancelled) in the AI period; pending ones have no
    outcome yet. Extra customers renewed is the change in renewal rate times the customers
    with AI; their margin is a year of it, at the mean annual margin of those customers.
    """

    customers_with_ai: int
    customers_without_ai: int
    pending_renewals: int
    renewal_rate_with_ai: float
    renewal_rate_without_ai: float
    extra_customers_renewed: float
    margin_of_extra_customers_usd: float
    reruns_extra_customers_renewed: np.ndarray
    reruns_margin_of_extra_customers_usd: np.ndarray
    share_of_reruns_agreeing: float
    how_sure: str


def effect_on_renewals(tables: dict[str, pd.DataFrame]) -> RenewalEffect:
    """Question 5 for renewals: see RenewalEffect."""
    subscriptions = tables["customer_subscriptions"]
    renewal_date = pd.to_datetime(subscriptions["renewal_date"])
    in_ai_period = renewal_date >= ai_period_start(tables)
    is_decided = subscriptions["renewal_outcome"].isin(["Renewed", "Cancelled"])
    decided = subscriptions[in_ai_period & is_decided]
    pending = int((in_ai_period & (subscriptions["renewal_outcome"] == "Pending")).sum())
    with_ai = decided[decided["assignment_group"] == WITH_AI]
    without_ai = decided[decided["assignment_group"] == WITHOUT_AI]
    renewed_with = (with_ai["renewal_outcome"] == "Renewed").to_numpy(dtype=float)
    renewed_without = (without_ai["renewal_outcome"] == "Renewed").to_numpy(dtype=float)
    margins = with_ai["annual_margin_usd"].to_numpy(dtype=float)
    customers = len(renewed_with)

    rng = np.random.default_rng(BOOTSTRAP_SEED)
    # Re-run with AI-supported customers drawn as whole rows, so each one's outcome and margin
    # stay together.
    rows = rng.integers(0, customers, size=(BOOTSTRAP_RESAMPLES, customers))
    rate_change_reruns = renewed_with[rows].mean(axis=1) - resampled_means(
        rng, renewed_without, BOOTSTRAP_RESAMPLES
    )
    extra_customers = (renewed_with.mean() - renewed_without.mean()) * customers
    extra_customers_reruns = rate_change_reruns * customers
    share = share_of_reruns_agreeing(extra_customers, extra_customers_reruns)
    effect = RenewalEffect(
        customers_with_ai=customers,
        customers_without_ai=len(renewed_without),
        pending_renewals=pending,
        renewal_rate_with_ai=float(renewed_with.mean()),
        renewal_rate_without_ai=float(renewed_without.mean()),
        extra_customers_renewed=float(extra_customers),
        margin_of_extra_customers_usd=float(extra_customers * margins.mean()),
        reruns_extra_customers_renewed=extra_customers_reruns,
        reruns_margin_of_extra_customers_usd=extra_customers_reruns * margins[rows].mean(axis=1),
        share_of_reruns_agreeing=share,
        how_sure=how_sure(share),
    )
    logger.info(
        "Renewals: %d customers with AI support and %d without renewed or cancelled in the AI "
        "period (%d still pending, left out); renewal rate %.1f%% with AI, %.1f%% without; "
        "%.1f extra customers renewed, a year of their margin $%.0f (%s: %.0f%% of re-runs "
        "agree).",
        effect.customers_with_ai,
        effect.customers_without_ai,
        effect.pending_renewals,
        effect.renewal_rate_with_ai * 100,
        effect.renewal_rate_without_ai * 100,
        effect.extra_customers_renewed,
        effect.margin_of_extra_customers_usd,
        effect.how_sure.lower(),
        share * 100,
    )
    return effect


@dataclass(frozen=True, eq=False)
class DealEffect:
    """Question 5, deals: closed AI-period deals worked with at least one of the three AI tools
    (lead scoring, proposal drafting, follow-up drafting), against deals worked with none.

    Extra deals won are the deals won with AI tools beyond what the no-AI win rate predicts for
    them; their margin is at the mean margin of a won deal.
    """

    deals_with_ai_tools: int
    deals_with_no_ai_tool: int
    win_rate_with_ai_tools: float
    win_rate_with_no_ai_tool: float
    extra_deals_won: float
    margin_per_won_deal_usd: float
    margin_of_extra_deals_usd: float
    reruns_extra_deals_won: np.ndarray
    share_of_reruns_agreeing: float
    how_sure: str


def effect_on_deals(tables: dict[str, pd.DataFrame]) -> DealEffect:
    """Question 5 for deals: see DealEffect."""
    cells = deal_won_cells(tables)
    no_ai_tool = (False,) * len(DEAL_WON_PLAYERS)
    with_ai_tools = {key: won for key, won in cells.items() if key != no_ai_tool}
    deals_with_ai_tools = sum(len(won) for won in with_ai_tools.values())
    won_with_ai_tools = sum(float(won.sum()) for won in with_ai_tools.values())
    win_rate_with_no_ai_tool = float(cells[no_ai_tool].mean())
    extra_deals = won_with_ai_tools - win_rate_with_no_ai_tool * deals_with_ai_tools

    rng = np.random.default_rng(BOOTSTRAP_SEED)
    # Re-run each combination of AI tools separately, so each keeps its number of deals.
    win_rate_reruns = {
        key: resampled_means(rng, won, BOOTSTRAP_RESAMPLES) for key, won in cells.items()
    }
    extra_deals_reruns = sum(
        (win_rate_reruns[key] - win_rate_reruns[no_ai_tool]) * len(won)
        for key, won in with_ai_tools.items()
    )
    share = share_of_reruns_agreeing(extra_deals, extra_deals_reruns)
    margin_per_won_deal = margin_per_won_deal_usd(tables)
    effect = DealEffect(
        deals_with_ai_tools=deals_with_ai_tools,
        deals_with_no_ai_tool=len(cells[no_ai_tool]),
        win_rate_with_ai_tools=won_with_ai_tools / deals_with_ai_tools,
        win_rate_with_no_ai_tool=win_rate_with_no_ai_tool,
        extra_deals_won=float(extra_deals),
        margin_per_won_deal_usd=margin_per_won_deal,
        margin_of_extra_deals_usd=float(extra_deals * margin_per_won_deal),
        reruns_extra_deals_won=extra_deals_reruns,
        share_of_reruns_agreeing=share,
        how_sure=how_sure(share),
    )
    logger.info(
        "Deals: %d closed deals worked with AI tools won %.1f%%, %d with none won %.1f%%; "
        "%.1f extra deals won, margin $%.0f at $%.0f a won deal (%s: %.0f%% of re-runs agree).",
        effect.deals_with_ai_tools,
        effect.win_rate_with_ai_tools * 100,
        effect.deals_with_no_ai_tool,
        effect.win_rate_with_no_ai_tool * 100,
        effect.extra_deals_won,
        effect.margin_of_extra_deals_usd,
        effect.margin_per_won_deal_usd,
        effect.how_sure.lower(),
        share * 100,
    )
    return effect


# --------------------------------------------------------------------------
# The detail behind the answers: the Use cases and Sales and renewals pages
# --------------------------------------------------------------------------
RERUN_RANGE_SHARE = 0.90  # a range holds the middle 9 in 10 re-runs
WITH_AI_LABEL = "With AI"
WITHOUT_AI_LABEL = "Without AI (comparison group)"
SHARED_EQUALLY = "shared equally"
SHARED_BY_SHAPLEY_VALUES = "shared by Shapley values"


def range_of_reruns(reruns: np.ndarray) -> tuple[float, float]:
    """The range the middle 9 in 10 re-runs fall in (the 5th to the 95th percentile): how far
    the answer could move if the work, customers or deals had come out a little differently."""
    tail = (1 - RERUN_RANGE_SHARE) / 2 * 100
    low, high = np.nanpercentile(reruns, [tail, 100 - tail])
    return float(low), float(high)


def cost_per_piece_by_month(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Each use case's cost per piece of work by month, with AI and in the comparison group.

    Cost per piece is the month's staff cost (all the work finished that month, including
    redoing and work that was abandoned or not good enough) plus, with AI, its AI spend (AI
    usage on that work and the month's share of AI seats), divided by the pieces of work
    finished that month. Work still in progress at the data's cut-off has no month yet and is
    left out.

    Columns: use_case_id, month, group (WITH_AI_LABEL or WITHOUT_AI_LABEL), pieces,
    staff_cost_usd, ai_spend_usd and cost_per_piece_usd.
    """
    work = pieces_of_work(tables)
    finished = work[work["month"].notna()]
    left_out = len(work) - len(finished)
    monthly = finished.groupby(["use_case_id", "month", "assignment_group"], as_index=False).agg(
        pieces=("is_piece", "sum"),
        staff_cost_usd=("staff_cost_usd", "sum"),
        ai_usage_cost_usd=("ai_usage_cost_usd", "sum"),
    )
    seats = (
        seat_costs(tables, SEAT_SPLIT_BY_REQUESTS)
        .groupby(["use_case_id", "month"], as_index=False)["seat_cost_usd"]
        .sum()
        .assign(assignment_group=WITH_AI)
    )
    monthly = monthly.merge(
        seats, on=["use_case_id", "month", "assignment_group"], how="left", validate="1:1"
    )
    # Seats serve AI work, so the comparison group has none.
    monthly["ai_spend_usd"] = monthly["ai_usage_cost_usd"] + monthly["seat_cost_usd"].fillna(0.0)
    monthly["cost_per_piece_usd"] = (
        monthly["staff_cost_usd"] + monthly["ai_spend_usd"]
    ) / monthly["pieces"].where(monthly["pieces"] > 0)
    monthly["group"] = monthly["assignment_group"].map(
        {WITH_AI: WITH_AI_LABEL, WITHOUT_AI: WITHOUT_AI_LABEL}
    )
    logger.info(
        "Cost per piece of work by month: %d use case months with and without AI; %d pieces of "
        "work still in progress at the data's cut-off left out.",
        len(monthly),
        left_out,
    )
    return monthly[
        [
            "use_case_id",
            "month",
            "group",
            "pieces",
            "staff_cost_usd",
            "ai_spend_usd",
            "cost_per_piece_usd",
        ]
    ].sort_values(["use_case_id", "month", "group"], ignore_index=True)


def extra_deals_won_by_use_case(tables: dict[str, pd.DataFrame]) -> dict[str, float]:
    """The extra deals won (DealEffect) shared between the three sales use cases.

    Each combination of AI tools has its own extra wins: its win rate minus the no-AI win rate,
    times its deals. They are shared between the tools used in that combination by Shapley
    values (each tool's added win rate, averaged over every order in which the tools could be
    switched on), so the shares add up to the extra deals won.
    """
    cells = deal_won_cells(tables)
    win_rates = {key: float(won.mean()) for key, won in cells.items()}
    no_ai_tool = (False,) * len(DEAL_WON_PLAYERS)
    shares = dict.fromkeys(DEAL_WON_PLAYERS, 0.0)
    for key, won in cells.items():
        if key == no_ai_tool:
            continue
        tools_used = tuple(
            tool for tool, is_on in zip(DEAL_WON_PLAYERS, key, strict=True) if is_on
        )
        # The win rate of each subset of the tools used here, keyed by which of them are on.
        subset_win_rates = {}
        for subset in product((False, True), repeat=len(tools_used)):
            on = {tool for tool, is_on in zip(tools_used, subset, strict=True) if is_on}
            subset_win_rates[subset] = win_rates[tuple(tool in on for tool in DEAL_WON_PLAYERS)]
        for tool, credit in shapley_credits(subset_win_rates, tools_used).items():
            shares[tool] += float(credit) * len(won)
    return shares


def how_outcomes_are_shared(
    tables: dict[str, pd.DataFrame], renewals: RenewalEffect, deals: DealEffect
) -> pd.DataFrame:
    """Each outcome shared between the use cases that fed it: extra customers renewed equally
    between the Support use cases, extra deals won by Shapley values (extra_deals_won_by_use_case).

    Columns: outcome, use_case_id, shared, extra (customers or deals), margin_usd.
    """
    use_cases = tables["use_cases"]
    renewal_use_cases = use_cases.loc[
        use_cases["outcome_credit_group"] == CUSTOMER_RENEWAL_GROUP, "use_case_id"
    ].tolist()
    rows = [
        {
            "outcome": "Customers renewed",
            "use_case_id": use_case_id,
            "shared": SHARED_EQUALLY,
            "extra": renewals.extra_customers_renewed / len(renewal_use_cases),
            "margin_usd": renewals.margin_of_extra_customers_usd / len(renewal_use_cases),
        }
        for use_case_id in renewal_use_cases
    ]
    rows += [
        {
            "outcome": "Deals won",
            "use_case_id": use_case_id,
            "shared": SHARED_BY_SHAPLEY_VALUES,
            "extra": extra_deals,
            "margin_usd": extra_deals * deals.margin_per_won_deal_usd,
        }
        for use_case_id, extra_deals in extra_deals_won_by_use_case(tables).items()
    ]
    return pd.DataFrame(rows)


def seat_cost_by_use_case(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """AI seat cost (billed cost) per use case two ways: split by AI requests, as every answer
    uses, and split equally between the use cases of each person's team, for comparison.

    Columns: use_case_id, by_ai_requests_usd, equal_split_usd.
    """
    by_requests = seat_costs(tables, SEAT_SPLIT_BY_REQUESTS).groupby("use_case_id")[
        "seat_cost_usd"
    ]
    equal_split = seat_costs(tables, SEAT_SPLIT_EQUAL).groupby("use_case_id")["seat_cost_usd"]
    return pd.DataFrame(
        {"by_ai_requests_usd": by_requests.sum(), "equal_split_usd": equal_split.sum()}
    ).reset_index()
