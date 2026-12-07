"""Loading the company's tables, and AI spend by division or project, for the dashboard.

Reads the input tables (from CSV files or PostgreSQL) and prepares them for the calculations,
and builds the AI spend panel of the Spend page. The rules behind the five answers are in
value_calculations.py. It contains no chart or Streamlit code, so the numbers can be checked
alone.

The spend panel is built in two steps:
1. Work out "contributions": rows that carry a division_id, a project_id and a dollar column
   that can be added up.
2. Add the contributions up by division or by project (total_by_group).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import value_calculations

from sunstone.ai_services import is_ai_service
from sunstone.company_simulation.company import AI_ENABLEMENT_PROJECT_IDS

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

UNTAGGED_GROUP = "Untagged"
AI_SEAT_SERVICE_NAME = "AI Assistant Seats"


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


def project_id_by_division(tables: dict[str, pd.DataFrame]) -> pd.Series:
    """The project each division works on. Division-level money can only be shown by project
    because, in this data, every division works on exactly one project. The AI enablement
    projects, where people from every division log training and looking after the AI tools,
    are no division's own project, so they are left out."""
    timesheets = tables["timesheet_entries"]
    usual_entries = timesheets[~timesheets["project_id"].isin(AI_ENABLEMENT_PROJECT_IDS)]
    staffing = usual_entries.merge(tables["employees"], on="employee_id", validate="m:1")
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


def charges_supporting_ai(charges: pd.DataFrame) -> pd.Series:
    """Whether each charge is for a cloud service that supports AI, as True or False per row.

    A cloud service supports AI when its charge is allocated to an AI use case but the service
    is not an AI service itself: the function that calls the model, the storage, queues and
    logs around it. The FinOps Foundation's total cost of AI counts these as shared or
    use-case infrastructure (docs/total_cost_of_ai_plan.md). Every use case in Sunstone is an
    AI use case, so a charge with a use case (its own use_case tag, or an allocation rule's)
    belongs to one.
    """
    return charges["use_case_id"].notna() & ~ai_charges(charges)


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
