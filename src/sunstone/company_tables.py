"""The company's data from PostgreSQL, shaped as the AI value calculations expect.

The value calculations (src/sunstone/metric_core/value_calculations.py and the dashboard's
ai_value_metrics.py) work on a dictionary of 18 tables, named and laid out like the CSV files
the generator writes. This module reads those tables from the database instead: one query per
table, each renaming the database's columns back to the names the calculations use (for
example person_id AS employee_id, deal_amount AS deal_amount_usd).

Each result is then written to CSV text in memory and parsed with pandas exactly as the files
are, so the calculations receive identical types (floats, booleans, text times) whichever
source the tables came from. tests/test_postgres_company_tables.py checks that the results are
the same.

billing_charges comes from sunstone.v_cost_allocated, so it holds every provider's charges:
the company's generated bill and your real AWS and Google Cloud bills. Each charge's division,
project and use case are its allocation (tag first, then allocation rule); an Untagged charge
has none, so it counts in company totals but in no division's.
"""

from __future__ import annotations

import io
import json
import logging
import time
from pathlib import Path
from typing import Any

import pandas as pd

from sunstone.company_simulation.company import AI_ENABLEMENT_PROJECT_IDS
from sunstone.metric_core import value_calculations

logger = logging.getLogger(__name__)

# Times are written as the generator writes them: UTC, without a zone.
GENERATOR_TIME = "'YYYY-MM-DD HH24:MI:SS'"
# FOCUS times are ISO 8601 in UTC with a trailing Z, as in billing_charges.csv.
FOCUS_TIME = '\'YYYY-MM-DD"T"HH24:MI:SS"Z"\''


def _utc_text(column: str, time_format: str = GENERATOR_TIME) -> str:
    return f"to_char({column} AT TIME ZONE 'UTC', {time_format})"


# The query for each table, in the column order of the generator's CSV file. Every table the
# calculations read is here; measurement_periods is the database's own addition.
COMPANY_TABLE_QUERIES: dict[str, str] = {
    "use_cases": """
SELECT
    use_case_id,
    name,
    division_id AS division,
    project_id AS project,
    ai_tool,
    value_unit,
    other_savings,
    outcome_metric,
    metadata ->> 'outcome_margin_source' AS outcome_margin_source,
    metadata ->> 'outcome_credit_group' AS outcome_credit_group,
    realization_rate
FROM sunstone.dim_use_case
-- Only the company's use cases, which all say whether they have an other saving (if only
-- "none"); not ones added for real resources alone.
WHERE other_savings IS NOT NULL
-- The organization's reporting order, which the results follow.
ORDER BY display_order NULLS LAST, use_case_id
""",
    "leads": f"""
SELECT
    lead_id,
    {_utc_text("created_at")} AS created_at,
    qualification_task_id,
    was_qualified,
    deal_id,
    lead_qualification_assignment_group,
    measurement_period
FROM sunstone.fact_lead
ORDER BY lead_id
""",
    "content_agency_prices": """
SELECT
    asset_type,
    agency_price AS agency_price_usd,
    price_basis
FROM sunstone.ref_agency_price
ORDER BY asset_type
""",
    "defects": f"""
SELECT
    defect_id,
    code_review_task_id,
    was_caught_in_review,
    rework_hours_if_not_caught,
    {_utc_text("found_at")} AS found_at
FROM sunstone.fact_defect
ORDER BY defect_id
""",
    "payment_errors": f"""
SELECT
    payment_error_id,
    task_id,
    error_amount AS error_amount_usd,
    was_caught,
    {_utc_text("found_at")} AS found_at
FROM sunstone.fact_payment_error
ORDER BY payment_error_id
""",
    "divisions": """
SELECT
    division_id,
    division_name,
    work_system,
    primary_value_type
FROM sunstone.dim_division
ORDER BY display_order NULLS LAST, division_id
""",
    "projects": """
SELECT
    project_id,
    project_name,
    division_id
FROM sunstone.dim_project
ORDER BY display_order NULLS LAST, project_id
""",
    "employees": """
SELECT
    person_id AS employee_id,
    person_name AS employee_name,
    division_id,
    job_title,
    loaded_hourly_rate AS loaded_hourly_rate_usd,
    ai_seat_start_date
FROM sunstone.dim_person
ORDER BY person_id
""",
    "timesheet_entries": """
SELECT
    timesheet_entry_id,
    person_id AS employee_id,
    project_id,
    week_start_date,
    hours_worked
FROM sunstone.fact_timesheet
ORDER BY timesheet_entry_id
""",
    "ai_work_items": """
SELECT
    work_item_id,
    source_system,
    source_record_id,
    division_id,
    project_id,
    person_id AS employee_id,
    use_case_id,
    work_type,
    week_start_date,
    hours_worked
FROM sunstone.fact_ai_work_item
ORDER BY work_item_id
""",
    "tasks": f"""
SELECT
    task_id,
    source_system,
    source_record_id,
    division_id,
    project_id,
    person_id AS employee_id,
    task_type,
    use_case_id,
    complexity,
    {_utc_text("started_at")} AS created_at,
    {_utc_text("completed_at")} AS completed_at,
    hands_on_hours,
    needed_rework,
    quality_score,
    measurement_period,
    assignment_group,
    ai_was_used,
    customer_id,
    deal_id,
    lead_id,
    quality_status,
    rework_of_task_id,
    {_utc_text("shipped_at")} AS shipped_at,
    ai_request_count
FROM sunstone.fact_task
-- Tasks from the company's work systems; older sample tasks have no division.
WHERE division_id IS NOT NULL
ORDER BY task_id
""",
    "ai_usage_events": f"""
SELECT
    usage_id AS usage_event_id,
    task_id,
    person_id AS employee_id,
    {_utc_text("occurred_at")} AS event_timestamp,
    operation_name AS ai_tool_name,
    model_id AS model_name,
    input_tokens,
    output_tokens,
    usage_cost AS usage_cost_usd
FROM sunstone.fact_ai_usage
-- Per-request usage with a cost and a person: the company's AI tools.
WHERE usage_cost IS NOT NULL
    AND person_id IS NOT NULL
ORDER BY usage_id
""",
    "billing_charges": f"""
SELECT
    {_utc_text("charge_period_start", FOCUS_TIME)} AS "ChargePeriodStart",
    {_utc_text("charge_period_end", FOCUS_TIME)} AS "ChargePeriodEnd",
    {_utc_text("billing_period_start", FOCUS_TIME)} AS "BillingPeriodStart",
    provider_name AS "ServiceProviderName",
    service_category AS "ServiceCategory",
    service_name AS "ServiceName",
    charge_category AS "ChargeCategory",
    charge_description AS "ChargeDescription",
    consumed_quantity AS "ConsumedQuantity",
    consumed_unit AS "ConsumedUnit",
    billed_cost AS "BilledCost",
    effective_cost AS "EffectiveCost",
    billing_currency AS "BillingCurrency",
    -- The FOCUS extension column x_Model: the model the provider names, or empty when none.
    -- Not in the generator's CSV bill.
    model AS "x_Model",
    -- The charge's own tags, with division, project and use case set to its allocation, so a
    -- charge allocated by rule carries them like a tagged one. Untagged: none.
    (
        coalesce(tags, '{{}}'::jsonb) - 'division' - 'project' - 'use_case'
        || jsonb_strip_nulls(
            jsonb_build_object(
                'division', division_id,
                'project', project_id,
                'use_case', use_case_id
            )
        )
    )::text AS "Tags"
FROM sunstone.v_cost_allocated
ORDER BY charge_period_start, cost_id
""",
    "sales_deals": """
SELECT
    deal_id,
    customer_id,
    lead_id,
    person_id AS employee_id,
    project_id,
    created_date,
    close_date,
    deal_outcome,
    list_price AS list_price_usd,
    discount_percent,
    deal_amount AS deal_amount_usd,
    cost_to_deliver AS cost_to_deliver_usd,
    deal_margin AS deal_margin_usd,
    measurement_period,
    assignment_group,
    lead_qualification_assignment_group,
    proposal_and_quote_assignment_group,
    follow_up_assignment_group
FROM sunstone.fact_sales_deal
ORDER BY deal_id
""",
    "customer_subscriptions": """
SELECT
    customer_id,
    subscription_start_date,
    monthly_recurring_revenue AS monthly_recurring_revenue_usd,
    renewal_date,
    renewal_outcome,
    cancellation_date,
    cancellation_reason,
    assignment_group,
    annual_margin AS annual_margin_usd
FROM sunstone.fact_customer_subscription
ORDER BY customer_id
""",
    "overtime_and_contractor_spend": """
SELECT
    month_start_date,
    division_id,
    overtime_hours,
    overtime_cost AS overtime_cost_usd,
    contractor_hours,
    contractor_cost AS contractor_cost_usd
FROM sunstone.fact_overtime_contractor_month
ORDER BY month_start_date, division_id
""",
    "headcount_plan": """
SELECT
    month_start_date,
    division_id,
    planned_headcount,
    actual_headcount,
    planned_hire_annual_cost AS planned_hire_annual_cost_usd
FROM sunstone.fact_headcount_plan_month
ORDER BY month_start_date, division_id
""",
    "ledger_monthly": """
SELECT
    month_start_date,
    division_id,
    account_category,
    actual_amount AS actual_amount_usd,
    budget_amount AS budget_amount_usd
FROM sunstone.fact_ledger_month
ORDER BY month_start_date, division_id, account_category
""",
    "measurement_periods": """
-- The baseline and AI period per division: start included, end not.
SELECT
    measurement_period_id,
    period_type,
    division_id,
    use_case_id,
    period_start,
    period_end
FROM sunstone.measurement_period
ORDER BY measurement_period_id
""",
}


def read_company_tables(conn: Any) -> dict[str, pd.DataFrame]:
    """Every table the value calculations use, read-only from PostgreSQL.

    The tables come out as load_input_tables reads them from CSV files, before the
    preparation step (prepare_input_tables), which the caller applies.
    """
    conn.execute("SET TRANSACTION READ ONLY")
    tables = {}
    for table_name, query in COMPANY_TABLE_QUERIES.items():
        started = time.perf_counter()
        cursor = conn.execute(query)
        column_names = [column.name for column in cursor.description]
        rows = cursor.fetchall()
        tables[table_name] = parse_like_a_csv_file(column_names, rows)
        logger.info(
            "Read table %s from PostgreSQL for the value calculations (%d rows, %d columns) "
            "in %.2f seconds.",
            table_name,
            len(rows),
            len(column_names),
            time.perf_counter() - started,
        )
    return tables


def parse_like_a_csv_file(column_names: list[str], rows: list[tuple]) -> pd.DataFrame:
    """Rows as pandas parses the same values from a CSV file.

    Writing the rows as CSV text and reading them back gives the types a CSV file gives:
    whole and decimal numbers as numbers, True and False as booleans, empty values as
    missing, and dates and times as text. The calculations were written for those types.
    """
    text = io.StringIO()
    pd.DataFrame(rows, columns=column_names).to_csv(text, index=False)
    text.seek(0)
    return pd.read_csv(text)


# The same tables from the generator's CSV files, and the preparation both sources share.
TABLE_NAMES = [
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
]


def load_input_tables(data_directory: Path) -> dict[str, pd.DataFrame]:
    tables = {}
    for table_name in TABLE_NAMES:
        source = data_directory / f"{table_name}.csv"
        tables[table_name] = pd.read_csv(source)
        logger.info(
            "Read table %-30s <- %s (%d rows, %d columns, %d bytes)",
            table_name,
            source,
            len(tables[table_name]),
            len(tables[table_name].columns),
            source.stat().st_size,
        )
    return prepare_input_tables(tables)


def prepare_input_tables(tables: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Parse dates and add the derived columns the calculations use, changing tables in place.

    Shared by both sources of the tables: the CSV files (load_input_tables) and PostgreSQL
    (read_company_tables). Returns the same dictionary.
    """
    tasks = tables["tasks"]
    for column in ["created_at", "completed_at"]:
        tasks[column] = pd.to_datetime(tasks[column])
    tasks["elapsed_hours"] = (
        tasks["completed_at"] - tasks["created_at"]
    ).dt.total_seconds() / 3600

    charges = tables["billing_charges"]
    charges["charge_period_start"] = pd.to_datetime(
        charges["ChargePeriodStart"], utc=True
    ).dt.tz_localize(None)
    tags = charges["Tags"].map(json.loads)
    charges["division_id"] = tags.map(lambda tag: tag.get("division"))
    charges["project_id"] = tags.map(lambda tag: tag.get("project"))
    charges["use_case_id"] = tags.map(lambda tag: tag.get("use_case"))

    for table_name, date_columns in {
        "sales_deals": ["created_date", "close_date"],
        "customer_subscriptions": ["subscription_start_date", "renewal_date", "cancellation_date"],
        "overtime_and_contractor_spend": ["month_start_date"],
        "headcount_plan": ["month_start_date"],
    }.items():
        for column in date_columns:
            tables[table_name][column] = pd.to_datetime(tables[table_name][column])
    return tables


# Filters --------------------------------------------------------------------------------
#
# Divisions and use cases are filtered on the calculations' results, which carry division_id
# and use_case_id: filtering the inputs would remove the comparison groups (customers and
# deals without AI) that the outcome calculations need. Providers and the date range limit
# spend and usage only, before the calculations.


def with_providers(
    tables: dict[str, pd.DataFrame], providers: list[str]
) -> dict[str, pd.DataFrame]:
    """The tables with billing_charges limited to these providers (FOCUS ProviderName).

    Returns new dictionaries and frames; the tables passed in are not changed.
    """
    charges = tables["billing_charges"]
    kept = charges[charges["ServiceProviderName"].isin(providers)]
    logger.info(
        "Kept billing charges from providers %s: %d of %d rows (the rest are other providers).",
        ", ".join(providers),
        len(kept),
        len(charges),
    )
    return {**tables, "billing_charges": kept}


def with_spend_and_usage_in_range(
    tables: dict[str, pd.DataFrame], range_start: pd.Timestamp, range_end: pd.Timestamp
) -> dict[str, pd.DataFrame]:
    """The tables with charges, AI usage and staff time on AI limited to range_start up to,
    not including, range_end (UTC, without a zone, as the prepared tables hold them).

    Only spend and usage are limited. Staff time on AI counts as spend, because it is part of
    the total cost of AI: the engineers' Jira issues for AI work, and the timesheet lines on the
    AI enablement time codes, each in the range when its week starts in it. Tasks, labor and
    outcomes keep their full history, so each use case is still compared with its whole
    baseline period whatever range is chosen. Takes prepared tables (prepare_input_tables).
    The tables passed in are not changed.
    """
    charges = tables["billing_charges"]
    charges_in_range = charges[
        (charges["charge_period_start"] >= range_start)
        & (charges["charge_period_start"] < range_end)
    ]
    usage = tables["ai_usage_events"]
    usage_time = pd.to_datetime(usage["event_timestamp"])
    usage_in_range = usage[(usage_time >= range_start) & (usage_time < range_end)]
    work_items = tables["ai_work_items"]
    work_week = pd.to_datetime(work_items["week_start_date"])
    work_items_in_range = work_items[(work_week >= range_start) & (work_week < range_end)]
    timesheets = tables["timesheet_entries"]
    timesheet_week = pd.to_datetime(timesheets["week_start_date"])
    is_staff_time_on_ai = timesheets["project_id"].isin(AI_ENABLEMENT_PROJECT_IDS)
    timesheets_kept = timesheets[
        ~is_staff_time_on_ai | ((timesheet_week >= range_start) & (timesheet_week < range_end))
    ]
    logger.info(
        "Limited spend, usage and staff time on AI to %s up to %s: billing charges %d of %d "
        "rows, AI usage events %d of %d rows, Jira AI work items %d of %d rows, timesheet "
        "lines on the AI enablement time codes %d of %d (the rest fall outside the range; "
        "every other timesheet line is kept).",
        range_start.date(),
        range_end.date(),
        len(charges_in_range),
        len(charges),
        len(usage_in_range),
        len(usage),
        len(work_items_in_range),
        len(work_items),
        is_staff_time_on_ai.sum() - (len(timesheets) - len(timesheets_kept)),
        is_staff_time_on_ai.sum(),
    )
    return {
        **tables,
        "billing_charges": charges_in_range,
        "ai_usage_events": usage_in_range,
        "ai_work_items": work_items_in_range,
        "timesheet_entries": timesheets_kept,
    }


def has_operations_data(tables: dict[str, pd.DataFrame]) -> bool:
    """Whether the company's work is loaded (tasks), not only its bills. Without it there is
    no AI start date, no savings and no total cost of AI: only spend."""
    return not tables["tasks"].empty


def months_with_tasks(tables: dict[str, pd.DataFrame]) -> list[pd.Timestamp]:
    """Every month that has operations data (tasks), oldest first."""
    months = tables["tasks"]["created_at"].dt.to_period("M").unique()
    return sorted(month.to_timestamp() for month in months)


def in_ai_period(tables: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Spend and usage limited to the AI period: from its first month to the last month with
    tasks. Later months hold billing data only, and would set spend against no work."""
    return with_spend_and_usage_in_range(
        tables,
        value_calculations.ai_period_start(tables),
        months_with_tasks(tables)[-1] + pd.offsets.MonthBegin(1),
    )
