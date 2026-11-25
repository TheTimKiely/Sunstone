"""Month end: the monthly finance tables, built from what the month's weeks recorded.

As the weeks pass, each records its share of three monthly totals per division (in the state):
- regular labor cost: each timesheet's hours spread over the week's working days, at the
  person's loaded hourly rate;
- cloud and AI cost: the bill's charges, by their division tag (untagged charges are booked to
  UNTAGGED_CLOUD_LEDGER_DIVISION, as the company's ledger does);
- realized saved hours: on tasks completed with AI, the hours AI saved times the use case's
  realization rate (extra hours count in full), by the month the task was completed.

In the week a month ends, the month is closed:
- overtime and contractor spend: each division's usual hours with some noise, Finance's higher
  at quarter end, less the month's realized saved hours (overtime first, then contractors);
- the headcount plan: Customer Support planned a third person from July 2026. Whether the hire is
  needed is decided once, in the first planned month, from the realized hours of the AI months so
  far, and kept;
- the ledger: revenue and cost of sales, and per division labor, contractors, cloud and AI, and
  other expense, each actual against budget. Budgets compare with the baseline months, the
  months before AI was introduced.
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pandas as pd

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.calendar import is_working_day
from sunstone.company_simulation.company import (
    ACTUAL_HEADCOUNT_PER_DIVISION,
    AI_BUDGET_USD_PER_MONTH_BY_DIVISION,
    BUDGET_REVENUE_MONTHLY_GROWTH_RATE,
    COST_OF_SALES_SHARE_OF_REVENUE,
    DIVISIONS,
    EMPLOYEES,
    FINANCE_QUARTER_END_OVERTIME_MULTIPLIER,
    OTHER_OPERATING_EXPENSE_USD_BY_DIVISION,
    OVERTIME_AND_CONTRACTOR_BASELINE_BY_DIVISION,
    OVERTIME_PAY_MULTIPLIER,
    PLANNED_EXTRA_HIRE_START_BY_DIVISION,
    QUARTER_END_MONTHS,
    UNTAGGED_CLOUD_LEDGER_DIVISION,
    WORK_HOURS_PER_YEAR,
    average_loaded_hourly_rate,
)
from sunstone.company_simulation.context import WeekContext, date_text
from sunstone.company_simulation.customers import CUSTOMERS

REGULAR_LABOR = "regular_labor_usd"
CLOUD_AND_AI = "cloud_and_ai_usd"
REALIZED_HOURS = "realized_saved_hours"
OVERTIME_COST = "overtime_cost_usd"
CONTRACTOR_COST = "contractor_cost_usd"
FIRST_MONTH_REVENUE = "first_month_revenue_usd"
HOURS_SPREAD = 0.08  # month-to-month spread in overtime and contractor hours
COST_OF_SALES_SPREAD = 0.02
OTHER_EXPENSE_SPREAD = 0.05
DIVISION_IDS = [division["division_id"] for division in DIVISIONS]


def month_of(moment: Any) -> str:
    return pd.Timestamp(moment).strftime("%Y-%m")


# --- Running totals, recorded every week ----------------------------------------------------


def record_monthly_totals(context: WeekContext, rows: dict[str, list[dict[str, Any]]]) -> None:
    """Add this week's labor, cloud and AI cost, and realized saved hours to the months."""
    state = context.state
    rate_by_employee = {e["employee_id"]: e["loaded_hourly_rate_usd"] for e in EMPLOYEES}
    division_by_employee = {e["employee_id"]: e["division_id"] for e in EMPLOYEES}
    working_days = [day for day in context.week.days if is_working_day(day)]
    for entry in rows.get("timesheet_entries", []):
        if not working_days:
            break
        daily_cost = (
            entry["hours_worked"] / len(working_days) * rate_by_employee[entry["employee_id"]]
        )
        for day in working_days:
            state.add_to_month(
                month_of(day),
                division_by_employee[entry["employee_id"]],
                REGULAR_LABOR,
                daily_cost,
            )

    for charge in rows.get("billing_charges", []):
        division_id = _division_of(charge["Tags"])
        state.add_to_month(
            month_of(charge["BillingPeriodStart"]), division_id, CLOUD_AND_AI, charge["BilledCost"]
        )

    for task in rows.get("tasks", []):
        completed = pd.Timestamp(task["completed_at"])
        is_completed_this_week = context.week.start <= completed < context.week.end
        if not (
            is_completed_this_week and task["ai_was_used"] and task["rework_of_task_id"] == ""
        ):
            continue
        saved = task["hours_without_ai"] - task["hands_on_hours"]
        realized = (
            saved * context.drivers[task["use_case_id"]].realization_rate if saved > 0 else saved
        )
        state.add_to_month(month_of(completed), task["division_id"], REALIZED_HOURS, realized)


def _division_of(tags: str) -> str:
    return json.loads(tags).get("division", UNTAGGED_CLOUD_LEDGER_DIVISION)


# --- Closing a month ------------------------------------------------------------------------


def close_months(context: WeekContext) -> None:
    """Close every month whose last day falls in this week."""
    for day in context.week.days:
        if (day + pd.Timedelta(days=1)).day == 1:
            _close_month(context, day.to_period("M").start_time)


def _close_month(context: WeekContext, month_start: pd.Timestamp) -> None:
    rng = context.rng(f"month close {month_of(month_start)}")
    month = month_of(month_start)
    _close_overtime_and_contractors(context, rng, month_start)
    _close_headcount_plan(context, month_start)
    _close_ledger(context, rng, month_start)
    context.state.decisions.setdefault("closed_months", []).append(month)


def _close_overtime_and_contractors(
    context: WeekContext, rng: np.random.Generator, month_start: pd.Timestamp
) -> None:
    state, month = context.state, month_of(month_start)
    for division_id in DIVISION_IDS:
        usual = OVERTIME_AND_CONTRACTOR_BASELINE_BY_DIVISION[division_id]
        overtime_hours = usual["overtime_hours"] * rng.normal(1.0, HOURS_SPREAD)
        contractor_hours = usual["contractor_hours"] * rng.normal(1.0, HOURS_SPREAD)
        if division_id == "DIV-FINOPS" and month_start.month in QUARTER_END_MONTHS:
            overtime_hours *= FINANCE_QUARTER_END_OVERTIME_MULTIPLIER
        saved_hours = state.month_total(month, division_id, REALIZED_HOURS)
        overtime_cut = min(saved_hours, overtime_hours)
        overtime_hours -= overtime_cut
        contractor_hours = max(0.0, contractor_hours - max(saved_hours - overtime_cut, 0.0))
        overtime_hours = round(max(0.0, overtime_hours), 1)
        contractor_hours = round(contractor_hours, 1)
        overtime_cost = round(
            overtime_hours * average_loaded_hourly_rate(division_id) * OVERTIME_PAY_MULTIPLIER, 2
        )
        contractor_cost = round(contractor_hours * usual["contractor_hourly_rate_usd"], 2)
        state.add_to_month(month, division_id, OVERTIME_COST, overtime_cost)
        state.add_to_month(month, division_id, CONTRACTOR_COST, contractor_cost)
        context.rows.setdefault("overtime_and_contractor_spend", []).append(
            {
                "record_key": f"{month}|{division_id}",
                "month_start_date": date_text(month_start),
                "division_id": division_id,
                "overtime_hours": overtime_hours,
                "overtime_cost_usd": overtime_cost,
                "contractor_hours": contractor_hours,
                "contractor_cost_usd": contractor_cost,
            }
        )


def _close_headcount_plan(context: WeekContext, month_start: pd.Timestamp) -> None:
    for division_id in DIVISION_IDS:
        hire_start = PLANNED_EXTRA_HIRE_START_BY_DIVISION.get(division_id)
        has_planned_hire = hire_start is not None and month_start >= hire_start
        planned = ACTUAL_HEADCOUNT_PER_DIVISION + int(has_planned_hire)
        actual = planned
        if has_planned_hire and _hire_avoided(context, division_id, month_start):
            actual = ACTUAL_HEADCOUNT_PER_DIVISION
        context.rows.setdefault("headcount_plan", []).append(
            {
                "record_key": f"{month_of(month_start)}|{division_id}",
                "month_start_date": date_text(month_start),
                "division_id": division_id,
                "planned_headcount": planned,
                "actual_headcount": actual,
                "planned_hire_annual_cost_usd": round(
                    average_loaded_hourly_rate(division_id) * WORK_HOURS_PER_YEAR, -3
                ),
            }
        )


def _hire_avoided(context: WeekContext, division_id: str, month_start: pd.Timestamp) -> bool:
    """Decided once, in the first planned month: the hire is not needed if the division's
    realized saved hours averaged at least AVOIDED_HIRE_HOURS_PER_MONTH over the AI months so
    far."""
    key = f"hire_avoided|{division_id}"
    if key not in context.state.decisions:
        ai_months = _closed_months_from(context, context.ai_period_start) + [month_of(month_start)]
        hours = [
            context.state.month_total(month, division_id, REALIZED_HOURS) for month in ai_months
        ]
        context.state.decisions[key] = bool(
            np.mean(hours) >= settings.AVOIDED_HIRE_HOURS_PER_MONTH
        )
    return context.state.decisions[key]


def _closed_months_from(context: WeekContext, start: pd.Timestamp) -> list[str]:
    return [
        month
        for month in context.state.decisions.get("closed_months", [])
        if month >= month_of(start)
    ]


def _baseline_months(context: WeekContext, through_month: str) -> list[str]:
    """The closed months of data before AI was introduced, up to through_month; the month
    itself if there are none yet (a warm-up month)."""
    first = month_of(context.parameters.simulation.first_day_of_data)
    ai_start = month_of(context.ai_period_start)
    months = [
        month
        for month in context.state.decisions.get("closed_months", [])
        if first <= month < ai_start and month <= through_month
    ]
    if through_month < ai_start and through_month >= first:
        months.append(through_month)
    return months or [through_month]


def _monthly_revenue(context: WeekContext, month_start: pd.Timestamp) -> float:
    """Subscription revenue: customers subscribed in the middle of the month."""
    middle = date_text(month_start + pd.Timedelta(days=14))
    return float(
        sum(
            customer["monthly_recurring_revenue_usd"]
            for customer in context.state.records[CUSTOMERS]
            if customer["subscription_start_date"] <= middle
            and (customer["cancellation_date"] is None or customer["cancellation_date"] > middle)
        )
    )


def _close_ledger(
    context: WeekContext, rng: np.random.Generator, month_start: pd.Timestamp
) -> None:
    state, month = context.state, month_of(month_start)
    first_month = (
        pd.Timestamp(context.parameters.simulation.first_day_of_data).to_period("M").start_time
    )
    revenue = _monthly_revenue(context, month_start)
    if month_start == first_month:
        state.decisions[FIRST_MONTH_REVENUE] = revenue
    months_since_first = (
        (month_start.year - first_month.year) * 12 + month_start.month - first_month.month
    )
    budget_revenue = (
        state.decisions[FIRST_MONTH_REVENUE]
        * (1 + BUDGET_REVENUE_MONTHLY_GROWTH_RATE) ** months_since_first
        if FIRST_MONTH_REVENUE in state.decisions
        else revenue
    )
    is_ai_period = month_start >= context.ai_period_start.to_period("M").start_time
    baseline_months = _baseline_months(context, month)

    def add(division_id: str, category: str, actual: float, budget: float) -> None:
        context.rows.setdefault("ledger_monthly", []).append(
            {
                "record_key": f"{month}|{division_id}|{category}",
                "month_start_date": date_text(month_start),
                "division_id": division_id,
                "account_category": category,
                "actual_amount_usd": round(float(actual), 2),
                "budget_amount_usd": round(float(budget), 2),
            }
        )

    def baseline_average(division_id: str, *measures: str) -> float:
        return float(
            np.mean(
                [
                    sum(state.month_total(m, division_id, measure) for measure in measures)
                    for m in baseline_months
                ]
            )
        )

    add("DIV-SALES", "Revenue", revenue, budget_revenue)
    add(
        "DIV-SALES",
        "Cost of sales",
        revenue * COST_OF_SALES_SHARE_OF_REVENUE * rng.normal(1.0, COST_OF_SALES_SPREAD),
        budget_revenue * COST_OF_SALES_SHARE_OF_REVENUE,
    )
    for division_id in DIVISION_IDS:
        extra_hires = sum(
            row["planned_headcount"] - ACTUAL_HEADCOUNT_PER_DIVISION
            for row in context.rows.get("headcount_plan", [])
            if row["record_key"] == f"{month}|{division_id}"
        )
        planned_hire_cost = average_loaded_hourly_rate(division_id) * WORK_HOURS_PER_YEAR
        add(
            division_id,
            "Labor expense",
            state.month_total(month, division_id, REGULAR_LABOR)
            + state.month_total(month, division_id, OVERTIME_COST),
            baseline_average(division_id, REGULAR_LABOR, OVERTIME_COST)
            + extra_hires * round(planned_hire_cost, -3) / 12,
        )
        add(
            division_id,
            "Contractor expense",
            state.month_total(month, division_id, CONTRACTOR_COST),
            baseline_average(division_id, CONTRACTOR_COST),
        )
        add(
            division_id,
            "Cloud and AI expense",
            state.month_total(month, division_id, CLOUD_AND_AI),
            baseline_average(division_id, CLOUD_AND_AI)
            + (AI_BUDGET_USD_PER_MONTH_BY_DIVISION[division_id] if is_ai_period else 0),
        )
        other_budget = OTHER_OPERATING_EXPENSE_USD_BY_DIVISION[division_id]
        add(
            division_id,
            "Other operating expense",
            other_budget * rng.normal(1.0, OTHER_EXPENSE_SPREAD),
            other_budget,
        )
