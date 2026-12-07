"""Checks every simulated week must pass before it is kept.

They catch a simulation that has gone wrong, not data that is merely unusual: missing or repeated
IDs, references to things that do not exist, events outside their week, office work on a
weekend or a holiday, costs that do not add up, timesheets missing a person. Each problem is
reported as a plain sentence naming the table, the record and what is wrong.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from sunstone.company_simulation.calendar import Week, is_working_day
from sunstone.company_simulation.company import (
    AI_ENABLEMENT_PROJECT_IDS,
    EMPLOYEES,
    MICRO_USD_PER_USD,
)
from sunstone.company_simulation.state import SimulationState
from sunstone.company_simulation.use_cases import USE_CASE_BY_ID

# The most hours a person logs in a week (timesheets.py draws weeks of 24 to 40 hours).
MAXIMUM_WEEKLY_HOURS = 40.0
# Divisions whose work happens only on working days (Customer Support also works weekends).
OFFICE_DIVISIONS = ("DIV-SALES", "DIV-MKT", "DIV-ENG", "DIV-FINOPS")
# The column each table's records are identified by.
TABLE_KEYS = {
    "tasks": "task_id",
    "ai_usage_events": "usage_event_id",
    "leads": "lead_id",
    "sales_deals": "deal_id",
    "customer_subscriptions": "customer_id",
    "defects": "defect_id",
    "payment_errors": "payment_error_id",
    "timesheet_entries": "timesheet_entry_id",
    "ai_work_items": "work_item_id",
    # Tables without an ID column carry a record_key, not written: day and line for a charge,
    # month and division (and account) for the monthly tables.
    "billing_charges": "record_key",
    "overtime_and_contractor_spend": "record_key",
    "headcount_plan": "record_key",
    "ledger_monthly": "record_key",
}
# The ID kind (state.next_id) behind each prefix, for checking references.
ID_KIND_BY_PREFIX = {"TASK": "task", "DEAL": "deal", "LEAD": "lead"}


def check_week(
    week: Week, rows: dict[str, list[dict[str, Any]]], state: SimulationState
) -> list[str]:
    """Every problem found in a week's rows, as sentences; an empty list means the week is fine."""
    problems: list[str] = []
    in_week = _within(week)
    employee_ids = {employee["employee_id"] for employee in EMPLOYEES}

    for table, key in TABLE_KEYS.items():
        keys = [row[key] for row in rows.get(table, [])]
        if len(keys) != len(set(keys)):
            problems.append(f"{table}: an ID appears more than once in week {week.label}")

    for task in rows.get("tasks", []):
        name = f"tasks {task['task_id']}"
        created, completed = pd.Timestamp(task["created_at"]), pd.Timestamp(task["completed_at"])
        shipped = pd.Timestamp(task["shipped_at"]) if task["shipped_at"] else None
        if not (in_week(completed) or (shipped is not None and in_week(shipped))):
            problems.append(f"{name}: neither completed nor shipped in week {week.label}")
        if completed < created:
            problems.append(f"{name}: completed before it was created")
        if task["hands_on_hours"] <= 0:
            problems.append(f"{name}: hands-on hours {task['hands_on_hours']} must be above 0")
        if task["employee_id"] not in employee_ids:
            problems.append(f"{name}: unknown employee {task['employee_id']}")
        if task["use_case_id"] not in USE_CASE_BY_ID:
            problems.append(f"{name}: unknown use case {task['use_case_id']}")
        if task["division_id"] in OFFICE_DIVISIONS and not is_working_day(created):
            problems.append(f"{name}: office work started on a weekend or holiday, {created}")
        for column in ("rework_of_task_id", "deal_id", "lead_id"):
            problems += _check_reference(name, column, task[column], state)

    for request in rows.get("ai_usage_events", []):
        name = f"ai_usage_events {request['usage_event_id']}"
        if not in_week(pd.Timestamp(request["event_timestamp"])):
            problems.append(f"{name}: made outside week {week.label}")
        if request["input_tokens"] <= 0 or request["output_tokens"] <= 0:
            problems.append(f"{name}: tokens must be above 0")
        exact_cost = (
            request["input_cost_micro_usd"] + request["output_cost_micro_usd"]
        ) / MICRO_USD_PER_USD
        if request["usage_cost_usd"] != exact_cost:
            problems.append(f"{name}: usage cost does not equal its input and output costs")
        problems += _check_reference(name, "task_id", request["task_id"], state)

    for table, column in (("defects", "found_at"), ("payment_errors", "found_at")):
        for row in rows.get(table, []):
            if not in_week(pd.Timestamp(row[column])):
                problems.append(
                    f"{table} {row[TABLE_KEYS[table]]}: found outside week {week.label}"
                )

    for customer in rows.get("customer_subscriptions", []):
        if (
            customer["renewal_outcome"] == "Cancelled"
            and customer["cancellation_date"] != customer["renewal_date"]
        ):
            problems.append(
                f"customer_subscriptions {customer['customer_id']}: cancelled on a day other "
                "than its renewal"
            )

    problems += _check_bill(week, rows)

    for table, columns in (
        ("overtime_and_contractor_spend", ("overtime_hours", "contractor_hours")),
        ("headcount_plan", ("planned_headcount", "actual_headcount")),
    ):
        for row in rows.get(table, []):
            for column in columns:
                if row[column] < 0:
                    problems.append(f"{table} {row['record_key']}: negative {column}")

    problems += _check_timesheets(week, rows.get("timesheet_entries", []), employee_ids)

    for item in rows.get("ai_work_items", []):
        name = f"ai_work_items {item['work_item_id']}"
        if not 0 < item["hours_worked"] <= MAXIMUM_WEEKLY_HOURS:
            problems.append(f"{name}: {item['hours_worked']} hours")
        if item["employee_id"] not in employee_ids:
            problems.append(f"{name}: unknown employee {item['employee_id']}")
        if item["use_case_id"] not in USE_CASE_BY_ID:
            problems.append(f"{name}: unknown use case {item['use_case_id']}")
    return problems


def _check_timesheets(
    week: Week, entries: list[dict[str, Any]], employee_ids: set[str]
) -> list[str]:
    """One entry per person and project; everyone has their usual project's entry (an AI
    enablement entry is an extra one); and nobody's week adds up to more than 40 hours."""
    problems = []
    people_and_projects = [(entry["employee_id"], entry["project_id"]) for entry in entries]
    if len(people_and_projects) != len(set(people_and_projects)):
        problems.append(
            f"timesheet_entries: more than one entry per person and project in week {week.label}"
        )
    usual_entries = [
        entry["employee_id"]
        for entry in entries
        if entry["project_id"] not in AI_ENABLEMENT_PROJECT_IDS
    ]
    if sorted(usual_entries) != sorted(employee_ids):
        problems.append(
            f"timesheet_entries: not one usual-project entry per person in week {week.label}"
        )
    hours_by_person: dict[str, float] = {}
    for entry in entries:
        if entry["hours_worked"] < 0:
            problems.append(
                f"timesheet_entries {entry['timesheet_entry_id']}: {entry['hours_worked']} hours"
            )
        person = entry["employee_id"]
        hours_by_person[person] = hours_by_person.get(person, 0.0) + entry["hours_worked"]
    for person, hours in hours_by_person.items():
        if hours > MAXIMUM_WEEKLY_HOURS:
            problems.append(f"timesheet_entries: {person} logged {hours} hours in {week.label}")
    return problems


def _within(week: Week):
    return lambda moment: week.start <= moment < week.end


def _check_reference(name: str, column: str, value: str, state: SimulationState) -> list[str]:
    """A reference such as TASK-000123 must be to a record already numbered."""
    if not value:
        return []
    prefix, _, number = value.partition("-")
    kind = ID_KIND_BY_PREFIX.get(prefix)
    if kind is None or not number.isdigit() or int(number) >= state.next_id.get(kind, 1):
        return [f"{name}: {column} {value} refers to a record that does not exist"]
    return []


def _check_bill(week: Week, rows: dict[str, list[dict[str, Any]]]) -> list[str]:
    """Every charge falls in the week, costs what it bills, and the AI usage charges add up to
    exactly the week's AI requests."""
    problems = []
    charges = rows.get("billing_charges", [])
    in_week = _within(week)
    for charge in charges:
        name = f"billing_charges {charge['record_key']}"
        if not in_week(pd.Timestamp(charge["ChargePeriodStart"])):
            problems.append(f"{name}: charged outside week {week.label}")
        if charge["EffectiveCost"] != charge["BilledCost"]:
            problems.append(f"{name}: effective cost is not billed cost")
        if charge["BilledCost"] < 0:
            problems.append(f"{name}: negative cost")
    billed_micro_usd = sum(
        round(charge["BilledCost"] * MICRO_USD_PER_USD)
        for charge in charges
        if charge["ServiceName"] == "Model API"
    )
    requested_micro_usd = sum(
        request["input_cost_micro_usd"] + request["output_cost_micro_usd"]
        for request in rows.get("ai_usage_events", [])
    )
    if billed_micro_usd != requested_micro_usd:
        problems.append(
            f"billing_charges: AI usage billed ({billed_micro_usd} micro-USD) differs from the "
            f"week's AI requests ({requested_micro_usd} micro-USD)"
        )
    return problems
