"""From weeks to the company's tables: the 18 files the loader and the value calculations read.

1. Each table's weekly files are put together, keeping the latest version of each record (a deal
   written when it opened and again when it closed keeps its closed version).
2. The warm-up is left out: records from before the first day of data, except what the data
   carries in from it (deals still open on that day and their leads, customers still subscribed).
3. Which units lost their value is derived from how things turned out, as in the history the
   company always had (decision 2): work on a lead that was not qualified is abandoned; work on a
   deal that was lost, and support for a customer who later cancelled, lost its value. Their cost
   stays in.
4. Work in progress at the cut-off (the end of the last week) is added as open work items:
   started, with the AI requests made so far, but with no completion date, hours or quality yet,
   and quality_status in_progress. A real work system's export has open tickets too; this keeps
   the usage log and the bill, which include their requests, in step with the tasks.
5. The reference tables (divisions, projects, people, use cases, agency prices) are added.

Everything is handled as text, exactly as the files hold it, so nothing is reformatted.
"""

from __future__ import annotations

import pandas as pd

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.ai_effects import UseCaseDrivers
from sunstone.company_simulation.checks import TABLE_KEYS
from sunstone.company_simulation.company import (
    AI_ENABLEMENT_PROJECTS,
    DIVISIONS,
    EMPLOYEES,
    PROJECTS,
)
from sunstone.company_simulation.files import as_text_table
from sunstone.company_simulation.use_cases import use_cases_table

UNIT_STATUSES = ("first_time", "after_rework")
IN_PROGRESS = "in_progress"
# What is not known about a task until it is completed.
OUTCOME_COLUMNS = (
    "completed_at",
    "hands_on_hours",
    "needed_rework",
    "quality_score",
    "shipped_at",
)
# The tables the assembly produces, in the order the company's files have always been listed.
COMPANY_TABLE_NAMES = (
    "use_cases",
    "leads",
    "content_agency_prices",
    "defects",
    "payment_errors",
    "divisions",
    "projects",
    "employees",
    "timesheet_entries",
    "ai_work_items",
    "tasks",
    "ai_usage_events",
    "billing_charges",
    "sales_deals",
    "customer_subscriptions",
    "overtime_and_contractor_spend",
    "headcount_plan",
    "ledger_monthly",
)
SIMULATED_TABLES = tuple(
    name
    for name in COMPANY_TABLE_NAMES
    if name not in ("use_cases", "content_agency_prices", "divisions", "projects", "employees")
)


def assemble_company(
    weekly_tables: list[dict[str, pd.DataFrame]],
    drivers: dict[str, UseCaseDrivers],
    first_day_of_data: str,
    ai_period_start: str,
    open_tasks: list[dict] | None = None,
) -> dict[str, pd.DataFrame]:
    """The company's tables from its weeks' text tables, oldest week first. open_tasks are
    the tasks started but not completed by the cut-off, as the simulation holds them."""
    combined = {}
    for name in SIMULATED_TABLES:
        frames = [week[name] for week in weekly_tables if name in week and len(week[name])]
        table = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        key = TABLE_KEYS[name]
        if len(table) and key in table:  # tables without an ID are never written twice
            table = table.drop_duplicates(subset=key, keep="last").reset_index(drop=True)
        combined[name] = table
    combined["tasks"] = _with_open_tasks(
        combined["tasks"], combined["ai_usage_events"], open_tasks or []
    )
    tables = _without_warm_up(combined, first_day_of_data)
    tables["tasks"] = _record_lost_value(tables)
    # Every record in ID order: the order it was created in, and the order the database returns.
    for name, key in TABLE_KEYS.items():
        if key != "record_key" and len(tables[name]):
            tables[name] = tables[name].sort_values(key, kind="stable").reset_index(drop=True)
    return {**_reference_tables(drivers, ai_period_start), **tables}


def _with_open_tasks(
    tasks: pd.DataFrame, requests: pd.DataFrame, open_tasks: list[dict]
) -> pd.DataFrame:
    """Add the open work items: what is known about them at the cut-off, nothing more."""
    completed = set(tasks["task_id"])
    rows = [task for task in open_tasks if task["task_id"] not in completed]
    if not rows:
        return tasks
    requests_so_far = requests["task_id"].value_counts() if len(requests) else pd.Series(dtype=int)
    open_rows = pd.DataFrame(rows).reindex(columns=tasks.columns)
    open_rows = open_rows.astype(object).where(open_rows.notna(), "").astype(str)
    for column in OUTCOME_COLUMNS:
        open_rows[column] = ""
    counts = open_rows["task_id"].map(requests_so_far).fillna(0).astype(int)
    open_rows["ai_request_count"] = counts.astype(str)
    open_rows["ai_was_used"] = (counts > 0).map({True: "True", False: "False"})
    # A rework record stays a cost row; an original is an open unit.
    open_rows["quality_status"] = open_rows["rework_of_task_id"].map(
        lambda rework_of: "" if rework_of else IN_PROGRESS
    )
    return pd.concat([tasks, open_rows.drop_duplicates("task_id")], ignore_index=True)


def _without_warm_up(tables: dict[str, pd.DataFrame], first_day: str) -> dict[str, pd.DataFrame]:
    first_month = first_day[:7] + "-01"
    tasks = tables["tasks"]
    originals = tasks[(tasks["rework_of_task_id"] == "") & (tasks["created_at"] >= first_day)]
    kept_task_ids = set(originals["task_id"])
    rework = tasks[tasks["rework_of_task_id"].isin(kept_task_ids)]
    tasks = tasks[tasks["task_id"].isin(kept_task_ids | set(rework["task_id"]))]
    task_ids = set(tasks["task_id"])

    deals = tables["sales_deals"]
    deals = deals[(deals["close_date"] == "") | (deals["close_date"] >= first_day)]
    leads = tables["leads"]
    leads = leads[
        (leads["created_at"] >= first_day) | leads["deal_id"].isin(set(deals["deal_id"]))
    ].copy()
    # A lead carried in from the warm-up was qualified before the data starts.
    leads.loc[~leads["qualification_task_id"].isin(task_ids), "qualification_task_id"] = ""
    customers = tables["customer_subscriptions"]
    customers = customers[
        (customers["cancellation_date"] == "") | (customers["cancellation_date"] >= first_day)
    ]
    charges = tables["billing_charges"]
    return {
        **tables,
        "tasks": tasks.sort_values(["created_at", "task_id"], kind="stable").reset_index(
            drop=True
        ),
        "ai_usage_events": tables["ai_usage_events"][
            tables["ai_usage_events"]["task_id"].isin(task_ids)
        ],
        "defects": tables["defects"][tables["defects"]["code_review_task_id"].isin(task_ids)],
        "payment_errors": tables["payment_errors"][
            tables["payment_errors"]["task_id"].isin(task_ids)
        ],
        "sales_deals": deals.sort_values(["created_date", "deal_id"], kind="stable").reset_index(
            drop=True
        ),
        "leads": leads.sort_values(["created_at", "lead_id"], kind="stable").reset_index(
            drop=True
        ),
        "customer_subscriptions": customers.sort_values("customer_id").reset_index(drop=True),
        "timesheet_entries": tables["timesheet_entries"][
            tables["timesheet_entries"]["week_start_date"] >= first_day
        ],
        # The engineers' AI work starts with the AI period, after the warm-up; an empty
        # table (a history that ends before AI) has no columns to filter on.
        "ai_work_items": tables["ai_work_items"][
            tables["ai_work_items"]["week_start_date"] >= first_day
        ]
        if len(tables["ai_work_items"])
        else tables["ai_work_items"],
        "billing_charges": charges[charges["ChargePeriodStart"].str[:10] >= first_day].reset_index(
            drop=True
        ),
        **{
            name: tables[name][tables[name]["month_start_date"] >= first_month].reset_index(
                drop=True
            )
            for name in ("overtime_and_contractor_spend", "headcount_plan", "ledger_monthly")
        },
    }


def _record_lost_value(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Mark units whose value was lost, and leads that did not qualify, as not counting."""
    tasks = tables["tasks"].copy()
    leads, deals = tables["leads"], tables["sales_deals"]
    is_unit = tasks["quality_status"].isin(UNIT_STATUSES)
    unqualified = set(leads.loc[leads["was_qualified"] == "False", "lead_id"])
    tasks.loc[is_unit & tasks["lead_id"].isin(unqualified), "quality_status"] = "abandoned"

    lost_deals = set(deals.loc[deals["deal_outcome"] == "Lost", "deal_id"])
    deal_of_lead = leads.set_index("lead_id")["deal_id"]
    task_deal = tasks["deal_id"].where(tasks["deal_id"] != "", tasks["lead_id"].map(deal_of_lead))
    is_unit = tasks["quality_status"].isin(UNIT_STATUSES)
    tasks.loc[is_unit & task_deal.isin(lost_deals), "quality_status"] = "value_lost"

    customers = tables["customer_subscriptions"]
    cancellation = customers.set_index("customer_id")["cancellation_date"]
    cancelled_later = tasks["customer_id"].map(cancellation).fillna("")
    is_unit = tasks["quality_status"].isin(UNIT_STATUSES)
    is_support = tasks["division_id"] == "DIV-SUPPORT"
    lost = (
        is_unit & is_support & (cancelled_later != "") & (cancelled_later >= tasks["completed_at"])
    )
    tasks.loc[lost, "quality_status"] = "value_lost"
    return tasks


def _reference_tables(
    drivers: dict[str, UseCaseDrivers], ai_period_start: str
) -> dict[str, pd.DataFrame]:
    employees = pd.DataFrame(EMPLOYEES)
    employees["ai_seat_start_date"] = ai_period_start
    use_cases = use_cases_table()
    use_cases["realization_rate"] = use_cases["use_case_id"].map(
        lambda use_case_id: round(drivers[use_case_id].realization_rate, 3)
    )
    agency_prices = pd.DataFrame(
        [
            {
                "asset_type": asset_type,
                "agency_price_usd": price,
                "price_basis": "Typical outside agency price for one asset",
            }
            for asset_type, price in settings.AGENCY_PRICE_USD.items()
        ]
    )
    return {
        "use_cases": as_text_table(use_cases),
        "content_agency_prices": as_text_table(agency_prices),
        "divisions": as_text_table(pd.DataFrame(DIVISIONS)),
        "projects": as_text_table(pd.DataFrame([*PROJECTS, *AI_ENABLEMENT_PROJECTS])),
        "employees": as_text_table(employees),
    }
