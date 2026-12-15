"""Check the synthetic CSV files and summarise the AI effect each use case shows.

Reads only the CSV files (and the generation summary), so it checks the generator from the
outside: keys join, the no-AI groups have the intended size, the AI bill matches the usage log, and
each use case's verdict recomputed from the files matches what the generator recorded.

Usage:
    python validate_synthetic_data.py [data_directory]
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import pandas as pd

from sunstone.company_tables import prepare_input_tables
from sunstone.metric_core.value_calculations import use_case_savings, verdicts_meet_the_rule

logger = logging.getLogger("synthetic_data_validator")

TABLE_NAMES = [
    "use_cases",
    "divisions",
    "projects",
    "employees",
    "timesheet_entries",
    "ai_work_items",
    "tasks",
    "ai_usage_events",
    "billing_charges",
    "leads",
    "sales_deals",
    "customer_subscriptions",
    "content_agency_prices",
    "defects",
    "payment_errors",
    "overtime_and_contractor_spend",
    "headcount_plan",
    "ledger_monthly",
]
AI_PERIOD_START = pd.Timestamp("2026-05-01")
DEAL_WON_USE_CASES = {"UC-MKT-02", "UC-SALES-01", "UC-SALES-02"}
# Expected no-AI share of AI-period tasks: about 20%, and about 50% for the three "deal won" use
# cases. The ranges allow for sampling noise and for baseline deals still worked in the AI period.
NO_AI_SHARE_RANGE = (0.12, 0.28)
DEAL_WON_NO_AI_SHARE_RANGE = (0.35, 0.62)
# in_progress: work started but not completed when the data was cut off.
UNIT_STATUSES = {"first_time", "after_rework", "abandoned", "value_lost", "in_progress"}


def load_tables(data_directory: Path) -> dict[str, pd.DataFrame]:
    tables = {}
    for table_name in TABLE_NAMES:
        source = data_directory / f"{table_name}.csv"
        tables[table_name] = pd.read_csv(source, keep_default_na=False, na_values=[""])
        logger.info(
            "Read table %-30s <- %s (%d rows, %d columns, %d bytes)",
            table_name,
            source,
            len(tables[table_name]),
            len(tables[table_name].columns),
            source.stat().st_size,
        )
    for table_name, column in [
        ("tasks", "rework_of_task_id"),
        ("tasks", "customer_id"),
        ("tasks", "deal_id"),
        ("tasks", "lead_id"),
        ("leads", "deal_id"),
    ]:
        tables[table_name][column] = tables[table_name][column].fillna("")
    # Prepared as the dashboard prepares them (dates parsed; each charge's division, project
    # and use case from its tags), so the verdicts are recomputed exactly as the dashboard does.
    return prepare_input_tables(tables)


def check_keys_join(tables: dict[str, pd.DataFrame]) -> None:
    employees, projects, divisions = tables["employees"], tables["projects"], tables["divisions"]
    tasks, events, deals = tables["tasks"], tables["ai_usage_events"], tables["sales_deals"]
    subscriptions, leads = tables["customer_subscriptions"], tables["leads"]

    assert employees.groupby("division_id").size().eq(2).all(), (
        "every division should have 2 employees"
    )
    # Four division projects, and two AI enablement projects for time spent on AI itself.
    assert len(divisions) == 5 and len(projects) == 6 and len(employees) == 10
    assert len(tables["use_cases"]) == 10
    for table_name in [
        "timesheet_entries",
        "ai_work_items",
        "tasks",
        "ai_usage_events",
        "sales_deals",
    ]:
        assert tables[table_name]["employee_id"].isin(employees["employee_id"]).all(), table_name
    for table_name in ["timesheet_entries", "ai_work_items", "tasks", "sales_deals"]:
        assert tables[table_name]["project_id"].isin(projects["project_id"]).all(), table_name
    assert tasks["division_id"].isin(divisions["division_id"]).all()
    assert tasks["use_case_id"].isin(tables["use_cases"]["use_case_id"]).all()
    for table, key in [
        (tasks, "task_id"),
        (events, "usage_event_id"),
        (deals, "deal_id"),
        (leads, "lead_id"),
    ]:
        assert table[key].is_unique, key

    assert tasks.loc[tasks["deal_id"] != "", "deal_id"].isin(deals["deal_id"]).all()
    assert tasks.loc[tasks["lead_id"] != "", "lead_id"].isin(leads["lead_id"]).all()
    assert deals["lead_id"].isin(leads["lead_id"]).all(), "every deal should carry its lead ID"
    assert leads.loc[leads["deal_id"] != "", "deal_id"].isin(deals["deal_id"]).all()
    support_tasks = tasks[tasks["division_id"] == "DIV-SUPPORT"]
    assert support_tasks["customer_id"].isin(subscriptions["customer_id"]).all()

    rework = tasks[tasks["rework_of_task_id"] != ""]
    originals = tasks[tasks["rework_of_task_id"] == ""].set_index("task_id")
    assert rework["rework_of_task_id"].isin(originals.index).all(), (
        "rework must point to an original task"
    )
    assert rework["quality_status"].isna().all(), "rework records are cost rows, not units"
    assert (
        rework["use_case_id"].values
        == originals.loc[rework["rework_of_task_id"], "use_case_id"].values
    ).all()
    assert set(originals["quality_status"]) <= UNIT_STATUSES

    assert (
        tables["defects"]["code_review_task_id"]
        .isin(tasks.loc[tasks["task_type"] == "Code review", "task_id"])
        .all()
    )
    assert (
        tables["payment_errors"]["task_id"]
        .isin(tasks.loc[tasks["use_case_id"] == "UC-FIN-01", "task_id"])
        .all()
    )

    tasks_using_ai = tasks.loc[tasks["ai_was_used"], "task_id"]
    assert events["task_id"].isin(tasks_using_ai).all(), (
        "AI usage events only for tasks that used AI"
    )
    assert tasks_using_ai.isin(events["task_id"]).all(), (
        "every task that used AI has a usage event"
    )
    assert (
        tasks["ai_request_count"]
        == tasks["task_id"].map(events["task_id"].value_counts()).fillna(0)
    ).all()
    assert not tasks.loc[tasks["assignment_group"] != "ai_supported", "ai_was_used"].any()
    logger.info(
        "Keys join: use cases, leads, deals, customers, rework, defects, payment errors and AI usage all match"
    )


def check_no_ai_groups(tasks: pd.DataFrame) -> None:
    originals = tasks[tasks["rework_of_task_id"] == ""]
    created_at = pd.to_datetime(originals["created_at"])
    assert (
        (created_at < AI_PERIOD_START) == (originals["measurement_period"] == "baseline")
    ).all()
    assert (
        originals.loc[originals["measurement_period"] == "baseline", "assignment_group"]
        == "not_applicable"
    ).all()
    ai_period = originals[originals["measurement_period"] == "ai_period"]
    no_ai_share = (
        (ai_period["assignment_group"] == "holdout").groupby(ai_period["use_case_id"]).mean()
    )
    logger.info(
        "No-AI share of AI-period tasks by use case:\n%s", no_ai_share.round(3).to_string()
    )
    for use_case_id, share in no_ai_share.items():
        low, high = (
            DEAL_WON_NO_AI_SHARE_RANGE if use_case_id in DEAL_WON_USE_CASES else NO_AI_SHARE_RANGE
        )
        assert low <= share <= high, (
            f"{use_case_id}: no-AI share {share:.2f} is outside {low}-{high}"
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


def summarise_task_effects(tasks: pd.DataFrame) -> None:
    originals = tasks[
        (tasks["rework_of_task_id"] == "") & (tasks["measurement_period"] == "ai_period")
    ]
    summary = originals.groupby(["use_case_id", "assignment_group"]).agg(
        task_count=("task_id", "size"),
        mean_hands_on_hours=("hands_on_hours", "mean"),
        rework_rate=("needed_rework", "mean"),
        mean_quality_score=("quality_score", "mean"),
    )
    logger.info("AI-period task outcomes by use case and group:\n%s", summary.round(3).to_string())


def check_verdicts_match_the_generation_summary(
    tables: dict[str, pd.DataFrame], data_directory: Path
) -> None:
    """Each use case's verdict, recomputed from the files, is the one the generator recorded."""
    summary = json.loads((data_directory / "generation_summary.json").read_text(encoding="utf-8"))
    savings = use_case_savings(tables).set_index("use_case_id")
    logger.info(
        "Savings minus AI cost, how sure, and the verdict for each use case, seed %d:\n%s",
        summary["seed"],
        savings[["division_id", "savings_minus_ai_cost_usd", "how_sure", "verdict"]]
        .round(2)
        .to_string(),
    )
    for use_case_id, recorded in summary["use_cases"].items():
        assert savings.loc[use_case_id, "verdict"] == recorded["verdict"], (
            f"{use_case_id}: verdict {savings.loc[use_case_id, 'verdict']!r} from the files, "
            f"{recorded['verdict']!r} recorded by the generator"
        )
    if not verdicts_meet_the_rule(savings.reset_index()):
        # The seed of a company chosen before the verdict rule was chosen by an older rule, so
        # this is reported, not failed.
        logger.warning(
            "The verdicts do not meet the verdict rule (at least two use cases pay for themselves "
            "and two cost more than they save, each pair in different divisions). The seed was "
            "chosen by: %s",
            summary["seed_rule"],
        )


def validate_synthetic_data(data_directory: Path) -> None:
    tables = load_tables(data_directory)
    check_keys_join(tables)
    check_no_ai_groups(tables["tasks"])
    check_ai_bill_matches_usage_log(tables)
    summarise_task_effects(tables["tasks"])
    check_verdicts_match_the_generation_summary(tables, data_directory)
    logger.info("All checks passed.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # By default, check the latest company assembled by `sunstone example advance`.
    from sunstone.company_simulation.advance import latest_company_directory
    from sunstone.config import Settings

    validate_synthetic_data(
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else latest_company_directory(Settings.from_env().prepared_data_dir)
    )
