"""Metric calculations for the AI value dashboard.

This module reads the input CSV files and turns them into the four panels the
dashboard shows: AI spend, operational impact, value captured and net value.
It contains no chart or Streamlit code, so the numbers can be checked alone.

Every panel is built the same way:
1. Work out "contributions": rows that carry a division_id, a project_id and
   one or more dollar or count columns that can be added up.
2. Add the contributions up by division or by project (total_by_group).

All panels cover the AI period, read from the data (value_calculations.ai_period_start).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import value_calculations

from sunstone.ai_services import is_ai_service

logger = logging.getLogger("ai_value_metrics")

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
    "tasks",
    "ai_usage_events",
    "billing_charges",
    "sales_deals",
    "customer_subscriptions",
    "overtime_and_contractor_spend",
    "headcount_plan",
    "ledger_monthly",
]

UNTAGGED_GROUP = "Untagged"
AI_SEAT_SERVICE_NAME = "AI Assistant Seats"

# Divisions that own the two revenue effects. Sales owns the deals; Customer Support owns retention.
SALES_DIVISION_ID = "DIV-SALES"
CUSTOMER_RETENTION_DIVISION_ID = "DIV-SUPPORT"


# --------------------------------------------------------------------------
# Choices the dashboard offers
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class GroupBy:
    """One way of grouping the numbers: by division or by project."""

    label: str
    id_column: str
    name_column: str
    reference_table: str


GROUP_BY_OPTIONS = {
    "Division": GroupBy("Division", "division_id", "division_name", "divisions"),
    "Project": GroupBy("Project", "project_id", "project_name", "projects"),
}

SPEND_SCOPE_AI_ONLY = "AI only (seats and usage)"
SPEND_SCOPE_CLOUD_AND_AI = "Cloud and AI"
SPEND_SCOPE_OPTIONS = [SPEND_SCOPE_AI_ONLY, SPEND_SCOPE_CLOUD_AND_AI]

COMPARE_WITH_HOLDOUT = "Holdout (same months, no AI)"
COMPARE_WITH_BASELINE = "Baseline (six months before AI)"
COMPARISON_BASIS_OPTIONS = [COMPARE_WITH_HOLDOUT, COMPARE_WITH_BASELINE]


@dataclass(frozen=True)
class OperationalMeasure:
    """One way of measuring how AI changed the work."""

    label: str
    task_column: str | None  # the tasks column that is compared; None means count the tasks
    improvement_label: str  # what a positive number means
    lower_is_better: bool


OPERATIONAL_MEASURES = {
    measure.label: measure
    for measure in [
        OperationalMeasure(
            "Hands-on time", "hands_on_hours", "Hands-on hours saved", lower_is_better=True
        ),
        OperationalMeasure(
            "Rework", "needed_rework", "Reworked tasks avoided", lower_is_better=True
        ),
        OperationalMeasure(
            "Elapsed time", "elapsed_hours", "Elapsed hours saved", lower_is_better=True
        ),
        OperationalMeasure("Task volume", None, "Extra tasks completed", lower_is_better=False),
    ]
}


@dataclass(frozen=True)
class PanelData:
    """Everything a dashboard panel needs: one amount per group, plus the wording around it."""

    panel_id: str
    title: str
    amount_label: str
    amount_is_dollars: bool
    description: str
    amounts_by_group: pd.DataFrame  # columns: group, amount, bar_label, then any detail columns
    # Plotly tick format for the amount axis. Empty means whole dollars (or whole numbers);
    # real cloud charges can be fractions of a cent, so their panel sets a finer format.
    axis_tick_format: str = ""


def format_amount(amount: float, is_dollars: bool) -> str:
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.0f}" if is_dollars else f"{amount:,.0f}"


# --------------------------------------------------------------------------
# Loading the CSV files
# --------------------------------------------------------------------------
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
    (sunstone.company_tables.read_company_tables). Returns the same dictionary.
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

    for table_name, date_columns in {
        "sales_deals": ["created_date", "close_date"],
        "customer_subscriptions": ["subscription_start_date", "renewal_date", "cancellation_date"],
        "overtime_and_contractor_spend": ["month_start_date"],
        "headcount_plan": ["month_start_date"],
    }.items():
        for column in date_columns:
            tables[table_name][column] = pd.to_datetime(tables[table_name][column])
    return tables


def project_id_by_division(tables: dict[str, pd.DataFrame]) -> pd.Series:
    """The project each division works on. Division-level money can only be shown by project
    because, in this data, every division works on exactly one project."""
    staffing = tables["timesheet_entries"].merge(
        tables["employees"], on="employee_id", validate="m:1"
    )
    division_projects = staffing[["division_id", "project_id"]].drop_duplicates()
    assert division_projects["division_id"].is_unique, (
        "A division works on more than one project, so division-level savings can no longer be "
        "assigned to a single project. The value calculation needs an allocation rule first."
    )
    return division_projects.set_index("division_id")["project_id"]


# --------------------------------------------------------------------------
# Adding contributions up by division or by project
# --------------------------------------------------------------------------
def total_by_group(
    contributions: pd.DataFrame,
    value_columns: list[str],
    group_by: GroupBy,
    tables: dict[str, pd.DataFrame],
) -> pd.DataFrame:
    """Sum the value columns for each division or project.

    Groups always come back in the order of the reference table, including groups with no
    contributions, so a group keeps its position and its chart colour whatever is selected.
    Contributions with no division or project (untagged cloud charges) form an "Untagged" group.
    """
    group_names = tables[group_by.reference_table].set_index(group_by.id_column)[
        group_by.name_column
    ]
    totals = contributions.groupby(group_by.id_column, dropna=False)[value_columns].sum()
    totals_by_group = totals.reindex(group_names.index, fill_value=0.0).reset_index(drop=True)
    totals_by_group.insert(0, "group", group_names.to_numpy())

    untagged_totals = totals[totals.index.isna()]
    if untagged_totals.to_numpy().any():  # skip the group when nothing untagged is being counted
        untagged_row = untagged_totals.reset_index(drop=True)
        untagged_row.insert(0, "group", UNTAGGED_GROUP)
        totals_by_group = pd.concat([totals_by_group, untagged_row], ignore_index=True)
    return totals_by_group


# --------------------------------------------------------------------------
# Panel 1: AI spend
# --------------------------------------------------------------------------
def ai_charges(charges: pd.DataFrame) -> pd.Series:
    """Whether each charge is for an AI service, as True or False per row.

    What counts as AI is defined once, in sunstone.ai_services: by ServiceCategory, or by
    name for services such as Amazon Bedrock that AWS files under "Other".
    """
    return pd.Series(
        [
            is_ai_service(category, name)
            for category, name in zip(
                charges["ServiceCategory"].where(charges["ServiceCategory"].notna(), None),
                charges["ServiceName"],
                strict=True,
            )
        ],
        index=charges.index,
        dtype=bool,
    )


def calculate_spend_contributions(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """AI-period charges, split into AI seats, AI usage and cloud."""
    charges = tables["billing_charges"]
    charges = charges[charges["charge_period_start"] >= value_calculations.ai_period_start(tables)]
    is_ai_charge = ai_charges(charges)
    is_seat_charge = charges["ServiceName"] == AI_SEAT_SERVICE_NAME
    return pd.DataFrame(
        {
            "division_id": charges["division_id"],
            "project_id": charges["project_id"],
            "ai_seats_usd": charges["BilledCost"].where(is_ai_charge & is_seat_charge, 0.0),
            "ai_usage_usd": charges["BilledCost"].where(is_ai_charge & ~is_seat_charge, 0.0),
            "cloud_usd": charges["BilledCost"].where(~is_ai_charge, 0.0),
        }
    )


def build_ai_spend_panel(
    tables: dict[str, pd.DataFrame], group_by: GroupBy, spend_scope: str
) -> PanelData:
    spend_columns = ["ai_seats_usd", "ai_usage_usd"]
    if spend_scope == SPEND_SCOPE_CLOUD_AND_AI:
        spend_columns.append("cloud_usd")
    spend = total_by_group(calculate_spend_contributions(tables), spend_columns, group_by, tables)
    spend.insert(1, "amount", spend[spend_columns].sum(axis=1))
    spend.insert(
        2, "bar_label", spend["amount"].map(lambda amount: format_amount(amount, is_dollars=True))
    )
    spend_name = "AI spend" if spend_scope == SPEND_SCOPE_AI_ONLY else "Cloud and AI spend"
    return PanelData(
        panel_id="ai_spend",
        title=f"{spend_name} by {group_by.label.lower()}",
        amount_label=f"{spend_name} (USD)",
        amount_is_dollars=True,
        description="Billed cost from the cloud and AI bills, "
        f"{value_calculations.ai_period_label(tables)}. "
        "AI seats are monthly licences; AI usage is billed per token.",
        amounts_by_group=spend,
    )


# --------------------------------------------------------------------------
# Panel 2: operational impact
# --------------------------------------------------------------------------
def tasks_with_rework_folded_in(tasks: pd.DataFrame) -> pd.DataFrame:
    """One row per original task, with its rework records' hands-on hours added to it.

    Rework is recorded as separate rows that point to the original task. For operational measures
    a reworked task is one task whose effort includes its rework, so rework rows are not counted as
    extra tasks.
    """
    rework_of = tasks["rework_of_task_id"].fillna("")
    rework_hours = (
        tasks.loc[rework_of != ""].groupby(rework_of[rework_of != ""])["hands_on_hours"].sum()
    )
    originals = tasks.loc[rework_of == ""].copy()
    originals["hands_on_hours"] = originals["hands_on_hours"] + originals["task_id"].map(
        rework_hours
    ).fillna(0.0)
    return originals


def calculate_task_measure_contributions(
    tasks: pd.DataFrame, measure: OperationalMeasure, comparison_basis: str
) -> pd.DataFrame:
    """For each AI-supported task: what it actually took, and what a task like it took without AI.

    "A task like it" means the same division and task type. Comparing like with like stops a
    change in the mix of work (more small tasks, say) from looking like an AI effect.
    """
    ai_supported_tasks = tasks[tasks["assignment_group"] == "ai_supported"]
    if comparison_basis == COMPARE_WITH_HOLDOUT:
        comparison_tasks = tasks[tasks["assignment_group"] == "holdout"]
    else:
        comparison_tasks = tasks[tasks["measurement_period"] == "baseline"]

    similar_task_columns = ["division_id", "task_type"]
    expected_without_ai = (
        comparison_tasks.groupby(similar_task_columns)[measure.task_column]
        .mean()
        .astype(float)
        .rename("expected_without_ai")
    )
    contributions = ai_supported_tasks.join(expected_without_ai, on=similar_task_columns)
    assert contributions["expected_without_ai"].notna().all(), (
        "Some AI-supported tasks have no comparison task of the same division and task type."
    )
    contributions["actual_with_ai"] = contributions[measure.task_column].astype(float)
    return contributions[["division_id", "project_id", "expected_without_ai", "actual_with_ai"]]


def calculate_task_volume_contributions(tasks: pd.DataFrame) -> pd.DataFrame:
    """Tasks completed in the six baseline months against tasks completed in the six AI months."""
    return pd.DataFrame(
        {
            "division_id": tasks["division_id"],
            "project_id": tasks["project_id"],
            "expected_without_ai": (tasks["measurement_period"] == "baseline").astype(float),
            "actual_with_ai": (tasks["measurement_period"] == "ai_period").astype(float),
        }
    )


def build_operational_impact_panel(
    tables: dict[str, pd.DataFrame], group_by: GroupBy, measure_label: str, comparison_basis: str
) -> PanelData:
    measure = OPERATIONAL_MEASURES[measure_label]
    counts_tasks = measure.task_column is None
    tasks = tasks_with_rework_folded_in(tables["tasks"])
    if counts_tasks:
        # Holdout tasks happen in the same months as AI-supported tasks, so volume has no holdout comparison.
        contributions = calculate_task_volume_contributions(tasks)
        comparison_description = (
            "Tasks completed in the six AI months against the six baseline months. "
            "Task volume can only be compared with the baseline."
        )
    else:
        contributions = calculate_task_measure_contributions(tasks, measure, comparison_basis)
        comparison_description = (
            f"AI-supported tasks against {comparison_basis.lower()}, "
            "comparing tasks of the same division and type."
        )

    impact = total_by_group(
        contributions, ["expected_without_ai", "actual_with_ai"], group_by, tables
    )
    change = impact["actual_with_ai"] - impact["expected_without_ai"]
    impact.insert(1, "amount", -change if measure.lower_is_better else change)
    impact["percent_change"] = change / impact["expected_without_ai"]
    impact.insert(
        2,
        "bar_label",
        [
            f"{format_amount(amount, is_dollars=False)}<br>({percent_change:+.0%})"
            for amount, percent_change in zip(
                impact["amount"], impact["percent_change"], strict=True
            )
        ],
    )
    return PanelData(
        panel_id="operational_impact",
        title=f"Operational impact by {group_by.label.lower()}: {measure.label.lower()}",
        amount_label=measure.improvement_label,
        amount_is_dollars=False,
        description=f"{comparison_description} A positive bar is an improvement. "
        f"The percentage is the change in {measure.label.lower()}. {value_calculations.ai_period_label(tables)}.",
        amounts_by_group=impact,
    )


# --------------------------------------------------------------------------
# Panel 3: value captured (dollars)
# --------------------------------------------------------------------------
def calculate_labor_savings(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Overtime and contractor cost below the baseline run rate, plus planned hires that were not needed."""
    spend = tables["overtime_and_contractor_spend"]
    spend = spend.assign(
        extra_labor_cost_usd=spend["overtime_cost_usd"] + spend["contractor_cost_usd"]
    )
    ai_period_start = value_calculations.ai_period_start(tables)
    is_ai_period = spend["month_start_date"] >= ai_period_start
    baseline_monthly_cost = (
        spend[~is_ai_period].groupby("division_id")["extra_labor_cost_usd"].mean()
    )
    ai_period_spend = spend[is_ai_period]
    overtime_and_contractor_saving = (
        (
            ai_period_spend["division_id"].map(baseline_monthly_cost)
            - ai_period_spend["extra_labor_cost_usd"]
        )
        .groupby(ai_period_spend["division_id"])
        .sum()
    )

    plan = tables["headcount_plan"]
    plan = plan[plan["month_start_date"] >= ai_period_start]
    hires_not_needed = (plan["planned_headcount"] - plan["actual_headcount"]).clip(lower=0)
    avoided_hire_saving = (
        (hires_not_needed * plan["planned_hire_annual_cost_usd"] / 12)
        .groupby(plan["division_id"])
        .sum()
    )

    return pd.DataFrame(
        {
            "overtime_and_contractor_saving_usd": overtime_and_contractor_saving,
            "avoided_hire_saving_usd": avoided_hire_saving,
        }
    )


def calculate_extra_sales_margin(tables: dict[str, pd.DataFrame], comparison_basis: str) -> float:
    """Margin on the extra deals won because the win rate is higher with AI.

    Against the holdout, this is the "deal won" outcome value from value_calculations: the extra
    margin of all three sales use cases together (resolution 3), so this panel and the outcome
    view agree. Against the baseline, deals with all three AI tools are compared with baseline deals.
    """
    if comparison_basis == COMPARE_WITH_HOLDOUT:
        deal_won = value_calculations.deal_won_outcome(tables)
        return float(sum(deal_won["shapley_likely_usd"].values()))
    deals = tables["sales_deals"]
    closed_deals = deals[deals["deal_outcome"].isin(["Won", "Lost"])]
    comparison_group = "holdout" if comparison_basis == COMPARE_WITH_HOLDOUT else "not_applicable"
    win_rate = (
        (closed_deals["deal_outcome"] == "Won").groupby(closed_deals["assignment_group"]).mean()
    )
    ai_supported_deals = closed_deals[closed_deals["assignment_group"] == "ai_supported"]
    won_with_ai = ai_supported_deals[ai_supported_deals["deal_outcome"] == "Won"]
    margin_per_won_deal = (
        won_with_ai["deal_amount_usd"] - won_with_ai["cost_to_deliver_usd"]
    ).mean()
    extra_deals_won = (win_rate["ai_supported"] - win_rate[comparison_group]) * len(
        ai_supported_deals
    )
    return float(extra_deals_won * margin_per_won_deal)


def calculate_retained_annual_margin(
    tables: dict[str, pd.DataFrame], comparison_basis: str
) -> float:
    """A year of margin from the extra customers who renewed because retention is higher with AI.

    Margin, not revenue: value is always margin (resolution 3).
    """
    subscriptions = tables["customer_subscriptions"]
    decided = subscriptions[subscriptions["renewal_outcome"].isin(["Renewed", "Cancelled"])]
    renewed_in_ai_period = decided["renewal_date"] >= value_calculations.ai_period_start(tables)
    ai_supported_renewals = decided[
        renewed_in_ai_period & (decided["assignment_group"] == "ai_supported")
    ]
    if comparison_basis == COMPARE_WITH_HOLDOUT:
        comparison_renewals = decided[
            renewed_in_ai_period & (decided["assignment_group"] == "holdout")
        ]
    else:
        comparison_renewals = decided[~renewed_in_ai_period]

    def retention_rate(renewals: pd.DataFrame) -> float:
        return float((renewals["renewal_outcome"] == "Renewed").mean())

    extra_customers_retained = (
        retention_rate(ai_supported_renewals) - retention_rate(comparison_renewals)
    ) * len(ai_supported_renewals)
    annual_margin_per_customer = ai_supported_renewals["annual_margin_usd"].mean()
    return float(extra_customers_retained * annual_margin_per_customer)


VALUE_COMPONENT_COLUMNS = [
    "overtime_and_contractor_saving_usd",
    "avoided_hire_saving_usd",
    "extra_sales_margin_usd",
    "retained_annual_margin_usd",
]


def calculate_value_contributions(
    tables: dict[str, pd.DataFrame], comparison_basis: str
) -> pd.DataFrame:
    """Dollars of value captured in the AI period, one row per division, one column per source of value."""
    division_ids = tables["divisions"]["division_id"]
    value = calculate_labor_savings(tables).reindex(division_ids).fillna(0.0)
    value["extra_sales_margin_usd"] = 0.0
    value.loc[SALES_DIVISION_ID, "extra_sales_margin_usd"] = calculate_extra_sales_margin(
        tables, comparison_basis
    )
    value["retained_annual_margin_usd"] = 0.0
    value.loc[CUSTOMER_RETENTION_DIVISION_ID, "retained_annual_margin_usd"] = (
        calculate_retained_annual_margin(tables, comparison_basis)
    )
    value = value.reset_index()
    value.insert(1, "project_id", value["division_id"].map(project_id_by_division(tables)))
    return value


VALUE_DESCRIPTION = (
    "Dollars captured: overtime and contractor cost below the baseline run rate, a planned hire "
    "not needed, margin on extra deals won, and a year of margin from extra customers retained."
)


def build_value_captured_panel(
    tables: dict[str, pd.DataFrame], group_by: GroupBy, comparison_basis: str
) -> PanelData:
    value = total_by_group(
        calculate_value_contributions(tables, comparison_basis),
        VALUE_COMPONENT_COLUMNS,
        group_by,
        tables,
    )
    value.insert(1, "amount", value[VALUE_COMPONENT_COLUMNS].sum(axis=1))
    value.insert(
        2, "bar_label", value["amount"].map(lambda amount: format_amount(amount, is_dollars=True))
    )
    return PanelData(
        panel_id="value_captured",
        title=f"Value captured by {group_by.label.lower()}",
        amount_label="Value captured (USD)",
        amount_is_dollars=True,
        description=f"{VALUE_DESCRIPTION} Sales and retention gains are measured against "
        f"{comparison_basis.lower()}. {value_calculations.ai_period_label(tables)}.",
        amounts_by_group=value,
    )


# --------------------------------------------------------------------------
# Panel 4: net value (value captured minus AI spend)
# --------------------------------------------------------------------------
def build_net_value_panel(
    tables: dict[str, pd.DataFrame], group_by: GroupBy, comparison_basis: str
) -> PanelData:
    value = total_by_group(
        calculate_value_contributions(tables, comparison_basis),
        VALUE_COMPONENT_COLUMNS,
        group_by,
        tables,
    )
    ai_spend_columns = ["ai_seats_usd", "ai_usage_usd"]
    spend = total_by_group(
        calculate_spend_contributions(tables), ai_spend_columns, group_by, tables
    )
    net_value = pd.DataFrame(
        {"group": value["group"], "value_captured_usd": value[VALUE_COMPONENT_COLUMNS].sum(axis=1)}
    )
    net_value = net_value.merge(
        pd.DataFrame(
            {"group": spend["group"], "ai_spend_usd": spend[ai_spend_columns].sum(axis=1)}
        ),
        on="group",
        how="left",
        validate="1:1",
    )
    net_value.insert(1, "amount", net_value["value_captured_usd"] - net_value["ai_spend_usd"])
    net_value.insert(
        2,
        "bar_label",
        net_value["amount"].map(lambda amount: format_amount(amount, is_dollars=True)),
    )
    return PanelData(
        panel_id="net_value",
        title=f"Net value by {group_by.label.lower()}",
        amount_label="Net value (USD)",
        amount_is_dollars=True,
        description=f"Value captured minus AI spend (seats and usage). Cloud spend is left out because it "
        f"was there before AI. {value_calculations.ai_period_label(tables)}.",
        amounts_by_group=net_value,
    )
