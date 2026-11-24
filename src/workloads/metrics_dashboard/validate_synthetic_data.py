"""Check the synthetic CSV files and summarise the AI effect each project shows.

Reads only the CSV files, so it is an independent check on the generator.

Usage:
    python validate_synthetic_data.py [data_directory]
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import pandas as pd

logger = logging.getLogger("synthetic_data_validator")

TABLE_NAMES = [
    "divisions",
    "projects",
    "employees",
    "timesheet_entries",
    "tasks",
    "ai_usage_events",
    "billing_charges",
    "sales_deals",
    "customer_subscriptions",
    "overtime_and_contractor_spend",
    "headcount_plan",
    "ledger_monthly",
]
AI_PERIOD_START = pd.Timestamp("2026-05-01")
AI_PERIOD_MONTHS = 6
EXPECTED_VALUE_ORDER = [
    "PRJ-SUPPORT-01",
    "PRJ-SALES-01",
    "PRJ-FINOPS-01",
    "PRJ-ENG-01",
]  # great to negative


def load_tables(data_directory: Path) -> dict[str, pd.DataFrame]:
    tables = {}
    for table_name in TABLE_NAMES:
        source = data_directory / f"{table_name}.csv"
        tables[table_name] = pd.read_csv(source, keep_default_na=True)
        logger.info(
            "Read table %-30s <- %s (%d rows, %d columns, %d bytes)",
            table_name,
            source,
            len(tables[table_name]),
            len(tables[table_name].columns),
            source.stat().st_size,
        )
    return tables


def check_keys_join(tables: dict[str, pd.DataFrame]) -> None:
    employees, projects, divisions = tables["employees"], tables["projects"], tables["divisions"]
    tasks, events, deals = tables["tasks"], tables["ai_usage_events"], tables["sales_deals"]
    subscriptions = tables["customer_subscriptions"]

    assert employees.groupby("division_id").size().eq(2).all(), (
        "every division should have 2 employees"
    )
    assert len(divisions) == 5 and len(projects) == 4 and len(employees) == 10
    for table_name in ["timesheet_entries", "tasks", "ai_usage_events", "sales_deals"]:
        assert tables[table_name]["employee_id"].isin(employees["employee_id"]).all(), table_name
    for table_name in ["timesheet_entries", "tasks", "sales_deals"]:
        assert tables[table_name]["project_id"].isin(projects["project_id"]).all(), table_name
    assert tasks["division_id"].isin(divisions["division_id"]).all()
    assert (
        tasks["task_id"].is_unique
        and events["usage_event_id"].is_unique
        and deals["deal_id"].is_unique
    )

    assert tasks["deal_id"].dropna().isin(deals["deal_id"]).all(), (
        "every task deal_id should exist in sales_deals"
    )
    support_tasks = tasks[tasks["division_id"] == "DIV-SUPPORT"]
    assert support_tasks["customer_id"].isin(subscriptions["customer_id"]).all()

    tasks_using_ai = tasks.loc[tasks["ai_was_used"], "task_id"]
    assert events["task_id"].isin(tasks_using_ai).all(), (
        "AI usage events should only exist for tasks that used AI"
    )
    assert tasks_using_ai.isin(events["task_id"]).all(), (
        "every task that used AI should have a usage event"
    )
    assert not tasks.loc[tasks["assignment_group"] != "ai_supported", "ai_was_used"].any()
    logger.info(
        "Keys join: employees, projects, divisions, deals, customers and AI usage events all match"
    )


def check_task_periods(tasks: pd.DataFrame) -> None:
    created_at, completed_at = (
        pd.to_datetime(tasks["created_at"]),
        pd.to_datetime(tasks["completed_at"]),
    )
    assert (completed_at >= created_at).all()
    assert ((created_at < AI_PERIOD_START) == (tasks["measurement_period"] == "baseline")).all()
    assert ((completed_at < AI_PERIOD_START) == (tasks["measurement_period"] == "baseline")).all()
    assert (
        tasks.loc[tasks["measurement_period"] == "baseline", "assignment_group"]
        == "not_applicable"
    ).all()
    ai_period_tasks = tasks[tasks["measurement_period"] == "ai_period"]
    holdout_share = (
        (ai_period_tasks["assignment_group"] == "holdout")
        .groupby(ai_period_tasks["project_id"])
        .mean()
    )
    logger.info(
        "Holdout share of AI-period tasks by project:\n%s", holdout_share.round(3).to_string()
    )
    assert holdout_share.between(0.15, 0.25).all(), (
        "holdout share should be near 20% on every project"
    )


def check_ai_bill_matches_usage_log(tables: dict[str, pd.DataFrame]) -> None:
    charges, events = tables["billing_charges"], tables["ai_usage_events"]
    usage_charges = charges[charges["ServiceName"] == "Model API"]
    billed_by_month = usage_charges.groupby(usage_charges["BillingPeriodStart"].str[:7])[
        "BilledCost"
    ].sum()
    logged_by_month = events.groupby(events["event_timestamp"].str[:7])["usage_cost_usd"].sum()
    comparison = pd.DataFrame({"billed_usd": billed_by_month, "usage_log_usd": logged_by_month})
    logger.info(
        "AI usage charges on the bill versus the usage log, by month:\n%s",
        comparison.round(2).to_string(),
    )
    assert (comparison["billed_usd"] - comparison["usage_log_usd"]).abs().max() < 0.001
    untagged_share = (
        charges.loc[charges["ServiceProviderName"] != "Example AI Vendor", "Tags"] == "{}"
    ).mean()
    logger.info("Untagged share of cloud charges: %.3f", untagged_share)


def summarise_task_effects(tasks: pd.DataFrame) -> pd.DataFrame:
    tasks = tasks.assign(
        elapsed_hours=(
            pd.to_datetime(tasks["completed_at"]) - pd.to_datetime(tasks["created_at"])
        ).dt.total_seconds()
        / 3600
    )
    summary = (
        tasks.groupby(["project_id", "assignment_group"])
        .agg(
            task_count=("task_id", "size"),
            mean_hands_on_hours=("hands_on_hours", "mean"),
            rework_rate=("needed_rework", "mean"),
            mean_quality_score=("quality_score", "mean"),
            mean_elapsed_hours=("elapsed_hours", "mean"),
        )
        .round(3)
    )
    logger.info("Task outcomes by project and group:\n%s", summary.to_string())
    return summary


def estimate_monthly_net_value(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """A rough monthly value estimate per project for the AI period, built only from the CSV files."""
    employees, deals = tables["employees"], tables["sales_deals"]
    subscriptions, charges = tables["customer_subscriptions"], tables["billing_charges"]
    spend, plan = tables["overtime_and_contractor_spend"], tables["headcount_plan"]
    project_by_division = {
        "DIV-SALES": "PRJ-SALES-01",
        "DIV-MKT": "PRJ-SALES-01",
        "DIV-SUPPORT": "PRJ-SUPPORT-01",
        "DIV-ENG": "PRJ-ENG-01",
        "DIV-FINOPS": "PRJ-FINOPS-01",
    }
    assert set(project_by_division) == set(employees["division_id"])

    # Labor: fall in monthly overtime plus contractor cost, baseline average minus AI-period average.
    spend = spend.assign(
        project_id=spend["division_id"].map(project_by_division),
        is_ai_period=pd.to_datetime(spend["month_start_date"]) >= AI_PERIOD_START,
        extra_labor_cost_usd=spend["overtime_cost_usd"] + spend["contractor_cost_usd"],
    )
    monthly_extra_labor = (
        spend.groupby(["project_id", "is_ai_period", "month_start_date"])["extra_labor_cost_usd"]
        .sum()
        .groupby(["project_id", "is_ai_period"])
        .mean()
        .unstack()
    )
    overtime_and_contractor_saving = monthly_extra_labor[False] - monthly_extra_labor[True]

    plan = plan.assign(project_id=plan["division_id"].map(project_by_division))
    avoided_hire_months = plan[plan["planned_headcount"] > plan["actual_headcount"]]
    avoided_hire_saving = (avoided_hire_months["planned_hire_annual_cost_usd"] / 12).groupby(
        avoided_hire_months["project_id"]
    ).sum() / AI_PERIOD_MONTHS

    # Sales: extra wins among AI-supported deals, against the holdout win rate.
    closed = deals[deals["deal_outcome"].isin(["Won", "Lost"])]
    win_rate = (closed["deal_outcome"] == "Won").groupby(closed["assignment_group"]).mean()
    ai_supported_closed = closed[closed["assignment_group"] == "ai_supported"]
    mean_won_margin = (
        ai_supported_closed.loc[ai_supported_closed["deal_outcome"] == "Won", "deal_amount_usd"]
        - ai_supported_closed.loc[
            ai_supported_closed["deal_outcome"] == "Won", "cost_to_deliver_usd"
        ]
    ).mean()
    extra_sales_margin = (
        (win_rate["ai_supported"] - win_rate["holdout"])
        * len(ai_supported_closed)
        * mean_won_margin
        / AI_PERIOD_MONTHS
    )
    logger.info("Win rate by group:\n%s", win_rate.round(3).to_string())

    # Retention: extra renewals among AI-supported customers, against the holdout retention rate.
    renewal_date = pd.to_datetime(subscriptions["renewal_date"])
    decided = subscriptions[subscriptions["renewal_outcome"].isin(["Renewed", "Cancelled"])]
    decided = decided.assign(
        renewal_group=decided["assignment_group"].where(
            renewal_date[decided.index] >= AI_PERIOD_START, "baseline"
        )
    )
    retention_rate = (
        (decided["renewal_outcome"] == "Renewed").groupby(decided["renewal_group"]).mean()
    )
    renewal_counts = decided.groupby("renewal_group").size()
    ai_supported_renewals = decided[decided["renewal_group"] == "ai_supported"]
    retained_annual_revenue = (
        (retention_rate["ai_supported"] - retention_rate["holdout"])
        * len(ai_supported_renewals)
        * ai_supported_renewals["monthly_recurring_revenue_usd"].mean()
        * 12
        / AI_PERIOD_MONTHS
    )
    logger.info(
        "Retention rate by group (renewal counts):\n%s",
        pd.DataFrame(
            {"retention_rate": retention_rate.round(3), "renewals": renewal_counts}
        ).to_string(),
    )

    # AI cost: seats plus usage, from the bill.
    ai_charges = charges[charges["ServiceProviderName"] == "Example AI Vendor"]
    ai_cost = (
        ai_charges["BilledCost"]
        .groupby(ai_charges["Tags"].map(lambda tags: json.loads(tags)["project"]))
        .sum()
        / AI_PERIOD_MONTHS
    )

    estimate = pd.DataFrame(
        {
            "overtime_and_contractor_saving": overtime_and_contractor_saving,
            "avoided_hire_saving": avoided_hire_saving,
            "extra_sales_margin": pd.Series({"PRJ-SALES-01": extra_sales_margin}),
            "retained_annual_revenue": pd.Series({"PRJ-SUPPORT-01": retained_annual_revenue}),
            "ai_cost": -ai_cost,
        }
    ).fillna(0.0)
    estimate["net_monthly_value_usd"] = estimate.sum(axis=1)
    estimate = estimate.loc[EXPECTED_VALUE_ORDER].round(0)
    logger.info(
        "Rough monthly value estimate per project in the AI period (USD):\n%s",
        estimate.to_string(),
    )
    return estimate


def validate_synthetic_data(data_directory: Path) -> None:
    tables = load_tables(data_directory)
    check_keys_join(tables)
    check_task_periods(tables["tasks"])
    check_ai_bill_matches_usage_log(tables)
    summarise_task_effects(tables["tasks"])
    estimate = estimate_monthly_net_value(tables)

    net_value = estimate["net_monthly_value_usd"]
    assert net_value.is_monotonic_decreasing, "projects should rank great, medium, low, negative"
    assert net_value["PRJ-FINOPS-01"] > 0 > net_value["PRJ-ENG-01"], (
        "low should be positive and negative below zero"
    )
    logger.info("All checks passed: the four projects rank great, medium, low, negative")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    default_data_directory = Path(__file__).resolve().parent / "data"
    validate_synthetic_data(Path(sys.argv[1]) if len(sys.argv) > 1 else default_data_directory)
