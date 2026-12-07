"""Simulate the example company one week at a time.

    state = start_simulation(company_seed)        # the company before the first week
    result, state = simulate_week(state)          # one week: its tables, and the state after
    ...                                           # and the next week, from that state

A week is simulated in a fixed order: release what was held for this week; place customers in
their AI groups when the AI period starts; renewals; sales and marketing; the divisions' own work;
timesheets; the engineers' Jira issues for AI work; the bill; and, in a week a month ends, the
month close. Then the week's checks run
(checks.py); a week with any problem is refused with every problem named.

The simulation starts warm_up_weeks before the first day of data (parameters.toml), so the first
real week already has open deals, open tickets and customers part-way through their year. The
warm-up weeks are simulated like any other; leaving their records out is up to the caller.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass
from typing import Any

import pandas as pd

from sunstone.company_simulation.ai_effects import UseCaseDrivers, draw_value_drivers
from sunstone.company_simulation.bill import COLUMNS as BILL_COLUMNS
from sunstone.company_simulation.bill import simulate_bill
from sunstone.company_simulation.calendar import Week
from sunstone.company_simulation.checks import TABLE_KEYS, check_week
from sunstone.company_simulation.context import PENDING, WeekContext, date_text
from sunstone.company_simulation.customers import (
    CUSTOMERS,
    existing_customers,
    place_customers_in_ai_groups,
    renew_customers,
    write_customer,
)
from sunstone.company_simulation.month_close import close_months, record_monthly_totals
from sunstone.company_simulation.office_work import simulate_office_work
from sunstone.company_simulation.parameters import Parameters, load_parameters
from sunstone.company_simulation.randomness import company_stream
from sunstone.company_simulation.sales import DEAL_COLUMNS, LEAD_COLUMNS, simulate_sales
from sunstone.company_simulation.staff_time_on_ai import AI_WORK_ITEMS, simulate_ai_work_items
from sunstone.company_simulation.state import SimulationState
from sunstone.company_simulation.timesheets import simulate_timesheets

logger = logging.getLogger(__name__)

VALUE_DRIVERS = "value_drivers"
CUSTOMERS_NOT_YET_WRITTEN = "customers_not_yet_written"
# The columns of each table, in the order the company's files have always had.
TABLE_COLUMNS = {
    "tasks": (
        "task_id",
        "source_system",
        "source_record_id",
        "division_id",
        "project_id",
        "employee_id",
        "task_type",
        "use_case_id",
        "complexity",
        "created_at",
        "completed_at",
        "hands_on_hours",
        "needed_rework",
        "quality_score",
        "measurement_period",
        "assignment_group",
        "ai_was_used",
        "customer_id",
        "deal_id",
        "lead_id",
        "quality_status",
        "rework_of_task_id",
        "shipped_at",
        "ai_request_count",
    ),
    "ai_usage_events": (
        "usage_event_id",
        "task_id",
        "employee_id",
        "event_timestamp",
        "ai_tool_name",
        "model_name",
        "input_tokens",
        "output_tokens",
        "usage_cost_usd",
    ),
    "leads": LEAD_COLUMNS,
    "sales_deals": DEAL_COLUMNS,
    "customer_subscriptions": (
        "customer_id",
        "subscription_start_date",
        "monthly_recurring_revenue_usd",
        "renewal_date",
        "renewal_outcome",
        "cancellation_date",
        "cancellation_reason",
        "assignment_group",
        "annual_margin_usd",
    ),
    "defects": (
        "defect_id",
        "code_review_task_id",
        "was_caught_in_review",
        "rework_hours_if_not_caught",
        "found_at",
    ),
    "payment_errors": (
        "payment_error_id",
        "task_id",
        "error_amount_usd",
        "was_caught",
        "found_at",
    ),
    "timesheet_entries": (
        "timesheet_entry_id",
        "employee_id",
        "project_id",
        "week_start_date",
        "hours_worked",
    ),
    AI_WORK_ITEMS: (
        "work_item_id",
        "source_system",
        "source_record_id",
        "division_id",
        "project_id",
        "employee_id",
        "use_case_id",
        "work_type",
        "week_start_date",
        "hours_worked",
    ),
    "billing_charges": BILL_COLUMNS,
    "overtime_and_contractor_spend": (
        "month_start_date",
        "division_id",
        "overtime_hours",
        "overtime_cost_usd",
        "contractor_hours",
        "contractor_cost_usd",
    ),
    "headcount_plan": (
        "month_start_date",
        "division_id",
        "planned_headcount",
        "actual_headcount",
        "planned_hire_annual_cost_usd",
    ),
    "ledger_monthly": (
        "month_start_date",
        "division_id",
        "account_category",
        "actual_amount_usd",
        "budget_amount_usd",
    ),
}


class WeekCheckError(Exception):
    """A simulated week did not pass its checks; the message lists every problem."""


@dataclass(frozen=True)
class WeekResult:
    week: Week
    tables: dict[str, pd.DataFrame]  # what was created or changed this week, latest version
    rows: dict[str, list[dict[str, Any]]]  # the same rows with their working fields


def start_simulation(company_seed: int, parameters: Parameters | None = None) -> SimulationState:
    """The company before its first simulated week: drivers drawn, customers in place."""
    parameters = parameters or load_parameters()
    first_week = Week.containing(pd.Timestamp(parameters.simulation.first_day_of_data))
    for _ in range(parameters.simulation.warm_up_weeks):
        first_week = first_week.previous()
    drivers = draw_value_drivers(company_stream(company_seed, "value drivers"))
    customers = existing_customers(company_stream(company_seed, "customers"), first_week.start)
    return SimulationState(
        company_seed=company_seed,
        next_week_start=date_text(first_week.start),
        records={
            VALUE_DRIVERS: [asdict(driver) for driver in drivers.values()],
            CUSTOMERS: customers,
            CUSTOMERS_NOT_YET_WRITTEN: [True],
            PENDING: [],
        },
    )


def simulate_week(
    state: SimulationState, parameters: Parameters | None = None
) -> tuple[WeekResult, SimulationState]:
    """Simulate the state's next week. Returns the week's result and the state after it; the
    state passed in is not changed. Raises WeekCheckError if the week fails its checks."""
    started = time.perf_counter()
    parameters = parameters or load_parameters()
    state = SimulationState(**json.loads(state.to_json()))  # work on a copy
    week = Week(pd.Timestamp(state.next_week_start))
    drivers = {
        driver["use_case_id"]: UseCaseDrivers(**driver) for driver in state.records[VALUE_DRIVERS]
    }
    context = WeekContext(week=week, state=state, drivers=drivers, parameters=parameters)

    context.release_pending()
    if state.records.pop(CUSTOMERS_NOT_YET_WRITTEN, None):
        for customer in state.records[CUSTOMERS]:
            write_customer(context, customer)
    place_customers_in_ai_groups(context)
    renew_customers(context)
    simulate_sales(context)
    simulate_office_work(context)
    simulate_timesheets(context)
    simulate_ai_work_items(context)
    simulate_bill(context)
    record_monthly_totals(context, _latest(context.rows))
    close_months(context)

    rows = _latest(context.rows)
    problems = check_week(week, rows, state)
    if problems:
        raise WeekCheckError(
            f"Week {week.label} failed {len(problems)} checks: " + "; ".join(problems[:20])
        )
    state.next_week_start = date_text(week.end)
    tables = {table: _table(table, rows.get(table, [])) for table in TABLE_COLUMNS}
    logger.info(
        "Simulated week %s (%s to %s): %s, in %.1f seconds.",
        week.label,
        week.start.date(),
        (week.end - pd.Timedelta(days=1)).date(),
        ", ".join(f"{len(table)} {name}" for name, table in tables.items()),
        time.perf_counter() - started,
    )
    return WeekResult(week=week, tables=tables, rows=rows), state


def _latest(rows: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    return {table: _latest_versions(table, table_rows) for table, table_rows in rows.items()}


def _latest_versions(table: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per record: the last version written this week."""
    key = TABLE_KEYS[table]
    latest = {row[key]: row for row in rows}
    return list(latest.values())


def _table(name: str, rows: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=list(TABLE_COLUMNS[name]))
