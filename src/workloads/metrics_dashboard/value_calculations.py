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

import numpy as np
import pandas as pd
from use_cases import (
    AGENCY_PRICE,
    COST_AVOIDED,
    COST_AVOIDED_AT_CONTRACTOR_RATE,
    COST_AVOIDED_PLUS_PAYMENT_ERRORS_CAUGHT,
    REWORK_COST_OF_CAUGHT_DEFECTS,
)

logger = logging.getLogger("value_calculations")

AI_PERIOD_START = pd.Timestamp("2026-05-01")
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


def finite(value: float) -> bool:
    return bool(np.isfinite(value))
