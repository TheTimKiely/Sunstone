"""Unit economics and value of the ten AI use cases, calculated once.

The dashboard and the generator's seed search both use these functions; neither recalculates
anything itself. The rules come from docs/decisions/use_cases_and_value_rules.md.

Terms:
- A **unit** is one task of a use case that met the quality bar (quality_status first_time or
  after_rework). Abandoned and value-lost tasks are not units, but their costs stay in. Rework
  records are not units either; their cost is charged to the original task and its month.
- **With AI** means the AI-supported group; **without AI** means the no-AI (holdout) group of the
  same task types and months. Both are in the AI period, May to October 2026.
- **Cost per unit** is labor cost plus AI cost (usage and the seat share) divided by units. Labor
  cost is hands-on hours times the employee's loaded hourly rate.
- **Cost avoided** per unit is the cost per unit without AI minus the cost per unit with AI.
- The **unit economics view** counts saved hours at full hourly cost. The **value view**
  multiplies saved labor by the use case's realization rate, the share of saved time that became
  money. Extra hours (negative savings) are counted in full in both views.
- **Headline return per dollar of AI cost** is the value-view headline value divided by the AI
  cost. Headline values are already net of AI cost.

Money is float64 here, rounded to cents only for display (resolution 4).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from itertools import permutations

import numpy as np
import pandas as pd

from sunstone.company_simulation.use_cases import (
    AGENCY_PRICE,
    COST_AVOIDED,
    COST_AVOIDED_AT_CONTRACTOR_RATE,
    COST_AVOIDED_PLUS_PAYMENT_ERRORS_CAUGHT,
    CUSTOMER_RENEWAL_GROUP,
    DEAL_WON_GROUP,
    REWORK_COST_OF_CAUGHT_DEFECTS,
)

logger = logging.getLogger("value_calculations")

# The tasks' measurement_period value for work done once AI was available.
AI_PERIOD = "ai_period"
WITH_AI = "ai_supported"
WITHOUT_AI = "holdout"
UNIT_STATUSES = ("first_time", "after_rework")
AI_SEAT_SERVICE_NAME = "AI Assistant Seats"

SEAT_SPLIT_BY_REQUESTS = "by AI requests"
SEAT_SPLIT_EQUAL = "equal split"
SEAT_SPLIT_EQUAL_FALLBACK = "equal split (request counts missing)"

# Headline return per dollar of AI cost, and the level it falls in (decision 7).
GREAT, MEDIUM, LOW, NEGATIVE = "great", "medium", "low", "negative"
LEVEL_THRESHOLDS = ((3.0, GREAT), (1.0, MEDIUM), (0.0, LOW))  # at or above the number


def return_level(return_per_ai_dollar: float) -> str:
    """Great at 3 or more, medium from 1 to 3, low from 0 to 1, negative below 0."""
    for threshold, level in LEVEL_THRESHOLDS:
        if return_per_ai_dollar >= threshold:
            return level
    return NEGATIVE


# --------------------------------------------------------------------------
# Costs per task
# --------------------------------------------------------------------------
def contractor_hourly_rate(overtime_and_contractor_spend: pd.DataFrame, division_id: str) -> float:
    """A division's contractor rate: its contractor cost divided by its contractor hours."""
    rows = overtime_and_contractor_spend[
        overtime_and_contractor_spend["division_id"] == division_id
    ]
    return float(rows["contractor_cost_usd"].sum() / rows["contractor_hours"].sum())


def task_costs(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per AI-period task (originals and rework records) with its labor and AI usage cost.

    Each row is keyed to the unit it belongs to (unit_task_id): a rework record belongs to the
    original task, takes the original's use case, group and month, and adds to its cost.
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

    rates = tables["employees"].set_index("employee_id")["loaded_hourly_rate_usd"]
    tasks["hourly_rate_usd"] = tasks["employee_id"].map(rates)
    contractor_rate_use_cases = tables["use_cases"].loc[
        tables["use_cases"]["headline_value_rule"] == COST_AVOIDED_AT_CONTRACTOR_RATE,
        ["use_case_id", "division"],
    ]
    for use_case in contractor_rate_use_cases.itertuples(index=False):
        rate = contractor_hourly_rate(tables["overtime_and_contractor_spend"], use_case.division)
        tasks.loc[tasks["use_case_id"] == use_case.use_case_id, "hourly_rate_usd"] = rate
    tasks["labor_cost_usd"] = tasks["hands_on_hours"] * tasks["hourly_rate_usd"]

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
    seats = charges[charges["ServiceName"] == AI_SEAT_SERVICE_NAME].copy()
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
# Units and costs per use case and month
# --------------------------------------------------------------------------
def monthly_unit_costs(tables: dict[str, pd.DataFrame], seat_split_method: str) -> pd.DataFrame:
    """Units, first-time units and costs per use case, month and group (with or without AI).

    Seat costs belong to the AI-supported group: the seat serves AI work.
    """
    costs = task_costs(tables)
    costs = costs[costs["assignment_group"].isin([WITH_AI, WITHOUT_AI])]
    costs["is_first_time_unit"] = costs["is_unit"] & (costs["quality_status"] == "first_time")
    grouped = costs.groupby(["use_case_id", "month", "assignment_group"], as_index=False).agg(
        units=("is_unit", "sum"),
        first_time_units=("is_first_time_unit", "sum"),
        labor_cost_usd=("labor_cost_usd", "sum"),
        ai_usage_cost_usd=("ai_usage_cost_usd", "sum"),
    )
    seats = (
        seat_costs(tables, seat_split_method)
        .groupby(["use_case_id", "month"], as_index=False)
        .agg(
            seat_cost_usd=("seat_cost_usd", "sum"),
            seat_split_method=("method_used", lambda methods: "; ".join(sorted(set(methods)))),
        )
        .assign(assignment_group=WITH_AI)
    )
    grouped = grouped.merge(
        seats, on=["use_case_id", "month", "assignment_group"], how="left", validate="1:1"
    )
    grouped["seat_cost_usd"] = grouped["seat_cost_usd"].fillna(0.0)
    grouped["seat_split_method"] = grouped["seat_split_method"].fillna("")
    grouped["ai_cost_usd"] = grouped["ai_usage_cost_usd"] + grouped["seat_cost_usd"]
    grouped["total_cost_usd"] = grouped["labor_cost_usd"] + grouped["ai_cost_usd"]
    return grouped


def first_pass_rate(first_time_units: float, units: float) -> float:
    """The share of units right the first time: first-time units divided by all units."""
    return first_time_units / units if units else float("nan")


def apply_realization(labor_saved_usd: float, realization_rate: float) -> float:
    """The value view of saved labor: only the realized share of saved hours became money.

    Extra hours (a negative saving) are a real cost, so they are counted in full.
    """
    return labor_saved_usd * realization_rate if labor_saved_usd > 0 else labor_saved_usd


# --------------------------------------------------------------------------
# Headline value per use case
# --------------------------------------------------------------------------
def _per_unit(totals: pd.DataFrame, use_case_id: str, group: str, column: str) -> float:
    row = totals.loc[(use_case_id, group)]
    return float(row[column] / row["units"]) if row["units"] else float("nan")


def caught_defect_rework_cost_per_review(
    tables: dict[str, pd.DataFrame], costs: pd.DataFrame
) -> dict:
    """Rework cost of the defects each code review caught, per review unit, by group."""
    defects = tables["defects"]
    engineering_rate = (
        tables["employees"]
        .loc[tables["employees"]["division_id"] == "DIV-ENG", "loaded_hourly_rate_usd"]
        .mean()
    )
    caught = defects[defects["was_caught_in_review"].astype(bool)]
    caught_cost = (
        (caught["rework_hours_if_not_caught"] * engineering_rate)
        .groupby(caught["code_review_task_id"])
        .sum()
    )
    reviews = costs[costs["is_unit"] & costs["use_case_id"].eq("UC-ENG-02")]
    reviews = reviews.assign(caught_cost=reviews["task_id"].map(caught_cost).fillna(0.0))
    return reviews.groupby("assignment_group")["caught_cost"].mean().to_dict()


def payment_errors_caught_per_unit(tables: dict[str, pd.DataFrame], costs: pd.DataFrame) -> dict:
    """Dollar amount of payment errors caught, per invoice or expense report unit, by group."""
    errors = tables["payment_errors"]
    caught = errors[errors["was_caught"].astype(bool)]
    caught_amount = caught.groupby("task_id")["error_amount_usd"].sum()
    checks = costs[costs["is_unit"] & costs["use_case_id"].eq("UC-FIN-01")]
    checks = checks.assign(caught=checks["task_id"].map(caught_amount).fillna(0.0))
    return checks.groupby("assignment_group")["caught"].mean().to_dict()


def agency_price_per_unit(tables: dict[str, pd.DataFrame], costs: pd.DataFrame) -> float:
    """The average agency price of the content assets published with AI."""
    prices = tables["content_agency_prices"].set_index("asset_type")["agency_price_usd"]
    published = costs[
        costs["is_unit"]
        & costs["use_case_id"].eq("UC-MKT-01")
        & costs["assignment_group"].eq(WITH_AI)
    ]
    return float(published["task_type"].map(prices).mean())


def headline_values(tables: dict[str, pd.DataFrame], seat_split_method: str) -> pd.DataFrame:
    """Headline value per unit and in total, for every use case, in both views.

    unit_economics_value_usd counts saved hours at full cost; value_view_usd applies the
    realization rate. return_per_ai_dollar uses the value view and decides the level.
    """
    monthly = monthly_unit_costs(tables, seat_split_method)
    totals = monthly.groupby(["use_case_id", "assignment_group"]).sum(numeric_only=True)
    costs = task_costs(tables)
    use_cases = tables["use_cases"].set_index("use_case_id")
    defect_costs = caught_defect_rework_cost_per_review(tables, costs)
    errors_caught = payment_errors_caught_per_unit(tables, costs)

    rows = []
    for use_case_id, use_case in use_cases.iterrows():
        rule = use_case["headline_value_rule"]
        realization_rate = float(use_case["realization_rate"])
        units = float(totals.loc[(use_case_id, WITH_AI), "units"])
        labor_with = _per_unit(totals, use_case_id, WITH_AI, "labor_cost_usd")
        labor_without = _per_unit(totals, use_case_id, WITHOUT_AI, "labor_cost_usd")
        ai_cost_per_unit = _per_unit(totals, use_case_id, WITH_AI, "ai_cost_usd")
        labor_saved = labor_without - labor_with

        if rule in (COST_AVOIDED, COST_AVOIDED_AT_CONTRACTOR_RATE):
            full = labor_saved - ai_cost_per_unit
            realized = apply_realization(labor_saved, realization_rate) - ai_cost_per_unit
        elif rule == AGENCY_PRICE:
            full = realized = agency_price_per_unit(tables, costs) - labor_with - ai_cost_per_unit
        elif rule == REWORK_COST_OF_CAUGHT_DEFECTS:
            extra_caught_cost = defect_costs.get(WITH_AI, 0.0) - defect_costs.get(WITHOUT_AI, 0.0)
            full = extra_caught_cost - ai_cost_per_unit
            realized = apply_realization(extra_caught_cost, realization_rate) - ai_cost_per_unit
        elif rule == COST_AVOIDED_PLUS_PAYMENT_ERRORS_CAUGHT:
            extra_errors_caught = errors_caught.get(WITH_AI, 0.0) - errors_caught.get(
                WITHOUT_AI, 0.0
            )
            full = labor_saved - ai_cost_per_unit + extra_errors_caught
            realized = (
                apply_realization(labor_saved, realization_rate)
                - ai_cost_per_unit
                + extra_errors_caught
            )
        else:
            raise ValueError(f"Unknown headline value rule {rule!r} for {use_case_id}")

        ai_cost_usd = float(totals.loc[(use_case_id, WITH_AI), "ai_cost_usd"])
        value_view_usd = realized * units
        return_per_ai_dollar = value_view_usd / ai_cost_usd if ai_cost_usd else float("nan")
        rows.append(
            {
                "use_case_id": use_case_id,
                "division_id": use_case["division"],
                "units_with_ai": units,
                "cost_per_unit_with_ai_usd": labor_with + ai_cost_per_unit,
                "cost_per_unit_without_ai_usd": labor_without,
                "ai_cost_per_unit_usd": ai_cost_per_unit,
                "cost_avoided_per_unit_usd": labor_without - (labor_with + ai_cost_per_unit),
                "headline_value_per_unit_usd": full,
                "unit_economics_value_usd": full * units,
                "value_view_usd": value_view_usd,
                "ai_cost_usd": ai_cost_usd,
                "return_per_ai_dollar": return_per_ai_dollar,
                "level": return_level(return_per_ai_dollar),
                "seat_split_method": seat_split_method,
            }
        )
    result = pd.DataFrame(rows)
    logger.debug(
        "Headline value for %d use cases, seats split %s:\n%s",
        len(result),
        seat_split_method,
        result[["use_case_id", "value_view_usd", "ai_cost_usd", "return_per_ai_dollar", "level"]]
        .round(2)
        .to_string(index=False),
    )
    return result


def levels_meet_the_rule(headline: pd.DataFrame, minimum_per_level: int = 2) -> bool:
    """Each of the four levels appears at least twice, in different divisions (decision 7)."""
    for level in (GREAT, MEDIUM, LOW, NEGATIVE):
        divisions = headline.loc[headline["level"] == level, "division_id"]
        if divisions.nunique() < minimum_per_level:
            return False
    return True


# --------------------------------------------------------------------------
# Equal-split flag (decision 5)
# --------------------------------------------------------------------------
def unprofitable_only_because_of_equal_split(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Use cases whose return is negative with the equal seat split but not when split by requests."""
    by_requests = headline_values(tables, SEAT_SPLIT_BY_REQUESTS).set_index("use_case_id")
    equal = headline_values(tables, SEAT_SPLIT_EQUAL).set_index("use_case_id")
    flagged = (equal["return_per_ai_dollar"] < 0) & (by_requests["return_per_ai_dollar"] >= 0)
    return pd.DataFrame(
        {
            "return_by_requests": by_requests["return_per_ai_dollar"],
            "return_equal_split": equal["return_per_ai_dollar"],
            "unprofitable_only_because_of_equal_split": flagged,
        }
    ).reset_index()


# --------------------------------------------------------------------------
# Unit economics by month (for the trend chart)
# --------------------------------------------------------------------------
def monthly_unit_economics(
    tables: dict[str, pd.DataFrame], seat_split_method: str
) -> pd.DataFrame:
    """Cost per unit with and without AI, first-pass rate and cost avoided, per use case and month."""
    monthly = monthly_unit_costs(tables, seat_split_method)
    keys = ["use_case_id", "month"]
    with_ai = monthly[monthly["assignment_group"] == WITH_AI].set_index(keys)
    without_ai = monthly[monthly["assignment_group"] == WITHOUT_AI].set_index(keys)
    result = pd.DataFrame(
        {
            "units_with_ai": with_ai["units"],
            "cost_per_unit_with_ai_usd": with_ai["total_cost_usd"] / with_ai["units"],
            "cost_per_unit_without_ai_usd": without_ai["total_cost_usd"] / without_ai["units"],
            "first_pass_rate_with_ai": with_ai["first_time_units"] / with_ai["units"],
            "seat_split_method": with_ai["seat_split_method"],
        }
    )
    result["cost_avoided_per_unit_usd"] = (
        result["cost_per_unit_without_ai_usd"] - result["cost_per_unit_with_ai_usd"]
    )
    return result.reset_index()


# --------------------------------------------------------------------------
# Outcome value, its range, and the headline inclusion rule
# --------------------------------------------------------------------------
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261123  # fixed, so the ranges are the same every time
CREDIT_SHARED_EQUALLY = "shared renewal outcome, split equally"
CREDIT_SHAPLEY = "Shapley split"
# The three "deal won" use cases, in the order of their on/off flags on each opportunity.
DEAL_WON_PLAYERS = ("UC-MKT-02", "UC-SALES-01", "UC-SALES-02")
DEAL_WON_FLAG_COLUMNS = (
    "lead_qualification_assignment_group",
    "proposal_and_quote_assignment_group",
    "follow_up_assignment_group",
)


@dataclass(frozen=True)
class InclusionDecision:
    """Whether an outcome value changes the headline, and why (outcome value rules 3 to 5)."""

    included: bool
    headline_adjustment_usd: float
    warning_flag: bool
    reason: str


def range_for_evidence_level(samples: np.ndarray, evidence_level: float) -> tuple[float, float]:
    """The central range holding evidence_level of the samples: 0.90 gives the 5th to 95th percentile."""
    tail = (1 - evidence_level) / 2 * 100
    low, high = np.percentile(samples, [tail, 100 - tail])
    return float(low), float(high)


def inclusion_decision(likely_usd: float, low_usd: float, high_usd: float) -> InclusionDecision:
    """Apply the headline rule to an outcome value and its range.

    - The whole range above zero: add the likely value to the headline.
    - The whole range below zero: subtract it (add the negative likely value).
    - Likely below zero but the range includes zero: raise a warning flag, headline unchanged.
    - Otherwise: leave the headline unchanged.
    """
    if low_usd > 0:
        return InclusionDecision(True, likely_usd, False, "whole range above zero: added")
    if high_usd < 0:
        return InclusionDecision(True, likely_usd, False, "whole range below zero: subtracted")
    if likely_usd < 0:
        return InclusionDecision(
            False, 0.0, True, "likely negative but the range includes zero: warning flag"
        )
    return InclusionDecision(False, 0.0, False, "range includes zero: not added")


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


def renewal_outcome(tables: dict[str, pd.DataFrame]) -> dict:
    """The renewal outcome value shared by the two Support use cases, with bootstrap resamples.

    Change in renewal rate (AI-supported minus no-AI customers, among renewals decided in the AI
    period) times the AI-supported customers who renewed or cancelled, times their mean annual
    margin. Pending renewals have no outcome yet and are left out.
    """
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
    # Resample AI-supported customers as whole rows, so each one's outcome and margin stay together.
    rows = rng.integers(0, customers, size=(BOOTSTRAP_RESAMPLES, customers))
    rate_change = renewed_with[rows].mean(axis=1) - resampled_means(
        rng, renewed_without, BOOTSTRAP_RESAMPLES
    )
    samples = rate_change * customers * margins[rows].mean(axis=1)
    likely = (renewed_with.mean() - renewed_without.mean()) * customers * margins.mean()
    logger.info(
        "Renewal outcome: %d AI-supported and %d no-AI customers renewed or cancelled in the AI "
        "period (%d still pending, left out); renewal rate %.3f with AI, %.3f without",
        customers,
        len(renewed_without),
        pending,
        renewed_with.mean(),
        renewed_without.mean(),
    )
    return {"likely_usd": float(likely), "samples": samples, "units": customers}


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


def deal_won_outcome(tables: dict[str, pd.DataFrame]) -> dict:
    """The "deal won" outcome value, split between its three use cases by Shapley values and equally.

    A use case's credit in money is its Shapley credit in win-rate points, times the closed
    opportunities, times the mean margin of a won deal. The equal split divides the total by three.
    Ranges come from resampling the opportunities within each of the eight combinations.
    """
    cells = deal_won_cells(tables)
    deals = tables["sales_deals"]
    in_experiment = deals[list(DEAL_WON_FLAG_COLUMNS)].isin([WITH_AI, WITHOUT_AI]).all(axis=1)
    won = deals[in_experiment & (deals["deal_outcome"] == "Won")]
    margin_per_won_deal = float(won["deal_margin_usd"].mean())
    opportunities = sum(len(values) for values in cells.values())
    to_money = opportunities * margin_per_won_deal

    likely = shapley_credits(
        {key: float(values.mean()) for key, values in cells.items()}, DEAL_WON_PLAYERS
    )
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    resampled = {
        key: resampled_means(rng, values, BOOTSTRAP_RESAMPLES) for key, values in cells.items()
    }
    samples = shapley_credits(resampled, DEAL_WON_PLAYERS)
    total_lift = sum(likely.values())
    logger.info(
        "Deal won: total win-rate lift %.3f (all three on versus all off), margin per won deal "
        "$%.0f, Shapley credits %s",
        total_lift,
        margin_per_won_deal,
        {player: round(float(credit), 3) for player, credit in likely.items()},
    )
    return {
        "shapley_likely_usd": {player: credit * to_money for player, credit in likely.items()},
        "shapley_samples": {player: credit * to_money for player, credit in samples.items()},
        "equal_likely_usd": total_lift * to_money / len(DEAL_WON_PLAYERS),
        "equal_samples": sum(samples.values()) * to_money / len(DEAL_WON_PLAYERS),
        "units": opportunities,
    }


def outcome_values(
    tables: dict[str, pd.DataFrame], evidence_level: float | None = None
) -> pd.DataFrame:
    """The outcome value of the five use cases that have one, its range, and the inclusion decision.

    evidence_level overrides each use case's own level from use_cases.csv when given. Every
    decision is logged with the use case, likely value, range, evidence level and reason.
    """
    use_cases = tables["use_cases"].set_index("use_case_id")
    renewal = renewal_outcome(tables)
    deal_won = deal_won_outcome(tables)
    rows = []
    for use_case_id, use_case in use_cases.iterrows():
        level = float(evidence_level if evidence_level is not None else use_case["evidence_level"])
        equal_likely = equal_low = equal_high = float("nan")
        if use_case["outcome_credit_group"] == CUSTOMER_RENEWAL_GROUP:
            credit_method = CREDIT_SHARED_EQUALLY
            likely, samples = renewal["likely_usd"] / 2, renewal["samples"] / 2
        elif use_case["outcome_credit_group"] == DEAL_WON_GROUP:
            credit_method = CREDIT_SHAPLEY
            likely = float(deal_won["shapley_likely_usd"][use_case_id])
            samples = deal_won["shapley_samples"][use_case_id]
            equal_likely = float(deal_won["equal_likely_usd"])
            equal_low, equal_high = range_for_evidence_level(deal_won["equal_samples"], level)
        else:
            continue
        low, high = range_for_evidence_level(samples, level)
        decision = inclusion_decision(likely, low, high)
        logger.info(
            "Outcome value for %s (%s): likely $%.0f, %.0f%% range $%.0f to $%.0f; included: %s (%s)",
            use_case_id,
            credit_method,
            likely,
            level * 100,
            low,
            high,
            decision.included,
            decision.reason,
        )
        rows.append(
            {
                "use_case_id": use_case_id,
                "outcome_metric": use_case["outcome_metric"],
                "credit_method": credit_method,
                "likely_value_usd": likely,
                "range_low_usd": low,
                "range_high_usd": high,
                "evidence_level": level,
                "included_in_headline": decision.included,
                "headline_adjustment_usd": decision.headline_adjustment_usd,
                "warning_flag": decision.warning_flag,
                "decision_reason": decision.reason,
                "equal_split_likely_usd": equal_likely,
                "equal_split_range_low_usd": equal_low,
                "equal_split_range_high_usd": equal_high,
            }
        )
    return pd.DataFrame(rows)


def headline_with_outcomes(headline: pd.DataFrame, outcomes: pd.DataFrame) -> pd.DataFrame:
    """The value-view headline plus any outcome value the inclusion rule admitted."""
    adjustments = outcomes.set_index("use_case_id")["headline_adjustment_usd"]
    result = headline.copy()
    result["outcome_adjustment_usd"] = result["use_case_id"].map(adjustments).fillna(0.0)
    result["headline_with_outcome_usd"] = (
        result["value_view_usd"] + result["outcome_adjustment_usd"]
    )
    return result
