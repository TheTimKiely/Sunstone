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

# Which charges are AI is defined once, with the total cost of AI.
from total_cost_of_ai import AI_SEAT_SERVICE_NAME, ai_charges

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
    use_case_column: str  # the use_cases column naming each use case's group


GROUP_BY_OPTIONS = {
    "Division": GroupBy("Division", "division_id", "division_name", "divisions", "division"),
    "Project": GroupBy("Project", "project_id", "project_name", "projects", "project"),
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


# Dollar amounts smaller than this round to $0 when shown in whole dollars (half a dollar).
WHOLE_DOLLAR = 0.5


def format_amount(amount: float, is_dollars: bool) -> str:
    """An amount in whole dollars (or a whole number). An amount that rounds to zero has no
    minus sign, so a few cents of credits never read as "-$0"."""
    is_negative = amount < 0 and f"{abs(amount):,.0f}" != "0"
    sign = "-" if is_negative else ""
    return f"{sign}${abs(amount):,.0f}" if is_dollars else f"{sign}{abs(amount):,.0f}"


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
    # The months are in the caption the page puts before this description.
    description = "AI seats are monthly licences; AI usage is billed per token."
    spend = _without_empty_ai_time_codes(spend, tables)
    spend, untagged_left_out = _without_untagged_that_rounds_to_zero(spend, spend_name)
    if untagged_left_out is not None:
        description += (
            f" Untagged spend ({_in_cents(untagged_left_out)}) rounds to $0, so it is not shown."
        )
    return PanelData(
        panel_id="ai_spend",
        title=f"{spend_name} by {group_by.label.lower()}",
        amount_label=f"{spend_name} (USD)",
        amount_is_dollars=True,
        description=description,
        amounts_by_group=spend,
    )


def _without_empty_ai_time_codes(
    spend: pd.DataFrame, tables: dict[str, pd.DataFrame]
) -> pd.DataFrame:
    """The spend panel's groups without the AI time codes (AI training, Looking after the AI
    tools) when no spend is allocated to them. They are projects only on timesheets, so by
    project they would otherwise always show as empty bars. Should a charge ever be allocated to
    one, it stays."""
    time_code_names = tables["projects"].loc[
        tables["projects"]["project_id"].isin(AI_ENABLEMENT_PROJECT_IDS), "project_name"
    ]
    is_empty_time_code = spend["group"].isin(time_code_names) & (spend["amount"] == 0)
    return spend[~is_empty_time_code].reset_index(drop=True)


def _in_cents(amount: float) -> str:
    """A small dollar amount to the cent, such as "-$0.04", or "less than a cent"."""
    if f"{abs(amount):.2f}" == "0.00":
        return "less than a cent"
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


def _without_untagged_that_rounds_to_zero(
    spend: pd.DataFrame, spend_name: str
) -> tuple[pd.DataFrame, float | None]:
    """The spend panel's groups without the Untagged group when its amount rounds to $0, and
    that amount (None when nothing was left out).

    A few cents of credits with no resource ID are often all Untagged holds: they match no
    allocation rule. Drawn, they make an empty "$0" bar and a pie note. The amount is logged and
    named in the panel's description, so nothing disappears silently. Other groups stay even at
    $0, so each keeps its place and colour.
    """
    is_rounding = (spend["group"] == UNTAGGED_GROUP) & (spend["amount"].abs() < WHOLE_DOLLAR)
    if not is_rounding.any():
        return spend, None
    amount = float(spend.loc[is_rounding, "amount"].sum())
    logger.info(
        "Left the Untagged group out of the %s panel: its billed cost, $%.2f, rounds to $0. "
        "Groups shown: %d.",
        spend_name,
        amount,
        int((~is_rounding).sum()),
    )
    return spend[~is_rounding].reset_index(drop=True), amount
