"""The AI value explorer's view of your own cloud accounts, read from PostgreSQL.

The example company in data/ is synthetic. This view shows only what real data can answer
today: AI spend and other cloud spend, from the charges `sunstone billing download` loaded into
sunstone.fact_cost. The value panels need real business data (tasks, labor hours, deals,
renewals) that Sunstone does not collect yet, so they say so rather than set real spend
against synthetic value.

Which services count as AI comes from sunstone/ai_services.py, and the spend figures from
sunstone.metrics.ai_and_cloud_spend_by_group, so this module only shapes them for the charts.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

import pandas as pd
from ai_value_metrics import UNTAGGED_GROUP, PanelData

from sunstone import metrics
from sunstone.ai_services import AI_SERVICE_CATEGORY, AI_SERVICE_NAME_PARTS

DATA_EXAMPLE = "Example company (synthetic)"
DATA_REAL = "Your cloud accounts (PostgreSQL)"
DATA_OPTIONS = [DATA_EXAMPLE, DATA_REAL]
GROUP_BY_PROVIDER = "Provider"
GROUP_BY_SERVICE = "Service"
GROUP_BY_DIVISION = "Division"
GROUP_BY_PROJECT = "Project"
REAL_GROUP_BY_OPTIONS = [GROUP_BY_PROVIDER, GROUP_BY_SERVICE, GROUP_BY_DIVISION, GROUP_BY_PROJECT]
# The tag key that names a charge's group, as the example company's charges use them.
TAG_KEY_BY_GROUP = {GROUP_BY_DIVISION: "division", GROUP_BY_PROJECT: "project"}
REAL_SPEND_AI_ONLY = "AI only"
REAL_SPEND_CLOUD_AND_AI = "Cloud and AI"
REAL_SPEND_SCOPE_OPTIONS = [REAL_SPEND_AI_ONLY, REAL_SPEND_CLOUD_AND_AI]
COST_BASIS_OPTIONS = [metrics.COST_BASIS_USAGE_BEFORE_CREDITS, metrics.COST_BASIS_BILLED]
COST_BASIS_MEANING = {
    metrics.COST_BASIS_USAGE_BEFORE_CREDITS: (
        "effective cost of Usage charges, before credits: what it costs once credits run out"
    ),
    metrics.COST_BASIS_BILLED: "billed cost, credits included: what is paid",
}
# The bar chart has 10 colours (GROUP_COLOURS in ai_value_charts.py). The 9 largest groups
# keep their own bar; the rest are combined into one.
MAXIMUM_GROUPS_SHOWN = 9
OTHER_GROUPS = "All others"
# Real charges here can be fractions of a cent; "~" drops trailing zeros.
REAL_AXIS_TICK_FORMAT = "$,.6~f"
NEEDS_BUSINESS_DATA = (
    "This panel needs real business data: tasks and labor hours, deals and renewals. Sunstone "
    "does not collect those from your accounts yet, so nothing is shown rather than set your "
    "real spend against synthetic value. Choose Example company (synthetic) in the sidebar to "
    "see how the panel works."
)


def group_of(group_by: str) -> Callable[[dict], str]:
    """How to name a charge's group: its provider, its service, or its division or project tag."""
    if group_by == GROUP_BY_PROVIDER:
        return lambda row: row["provider_label"]
    if group_by == GROUP_BY_SERVICE:
        return lambda row: row.get("service_name") or metrics.NOT_REPORTED
    tag_key = TAG_KEY_BY_GROUP[group_by]
    return lambda row: (row.get("tags") or {}).get(tag_key) or UNTAGGED_GROUP


def dollars_text(amount: float) -> str:
    """An amount in dollars, keeping the cents and fractions of a cent that real charges have."""
    if amount == 0:
        return "$0"
    if abs(amount) >= 1:
        return f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"
    return f"{'-' if amount < 0 else ''}${abs(amount):.6f}".rstrip("0")


def build_real_spend_panel(
    rows: list[dict],
    group_by: str,
    cost_basis: str,
    spend_scope: str,
    billing_period: str,
    currency: str,
) -> PanelData:
    """AI spend (or cloud and AI spend) by provider, service, division or project, from real charges.

    rows are one currency's charges for one billing month, from
    sunstone.reporting.read_provider_charges.
    """
    totals = metrics.ai_and_cloud_spend_by_group(rows, group_of(group_by), cost_basis)
    amounts = pd.DataFrame(
        {
            "group": [row["Group"] for row in totals],
            "ai_usd": [float(row["AI spend"] or Decimal(0)) for row in totals],
            "cloud_usd": [float(row["Other cloud spend"] or Decimal(0)) for row in totals],
            "records": [row["Records"] for row in totals],
        }
    )
    includes_cloud = spend_scope == REAL_SPEND_CLOUD_AND_AI
    amounts["amount"] = amounts["ai_usd"] + (amounts["cloud_usd"] if includes_cloud else 0.0)
    amounts = amounts.sort_values("amount", ascending=False, ignore_index=True)
    if len(amounts) > MAXIMUM_GROUPS_SHOWN:
        shown, rest = (
            amounts.iloc[: MAXIMUM_GROUPS_SHOWN - 1],
            amounts.iloc[MAXIMUM_GROUPS_SHOWN - 1 :],
        )
        combined = rest[["ai_usd", "cloud_usd", "records", "amount"]].sum().to_frame().T
        combined.insert(0, "group", f"{OTHER_GROUPS} ({len(rest)})")
        amounts = pd.concat([shown, combined], ignore_index=True)
        amounts["records"] = amounts["records"].astype(int)  # concat makes counts decimals
    amounts.insert(2, "bar_label", amounts["amount"].map(dollars_text))
    amounts = amounts[["group", "amount", "bar_label", "ai_usd", "cloud_usd", "records"]]

    spend_name = "Cloud and AI spend" if includes_cloud else "AI spend"
    providers = ", ".join(sorted({row["provider_label"] for row in rows}))
    description = (
        f"{cost_basis}: {COST_BASIS_MEANING[cost_basis]}. Billing period {billing_period}, "
        f"{providers}, {currency}, from the charges loaded into PostgreSQL. AI means "
        f"ServiceCategory '{AI_SERVICE_CATEGORY}' or a service name containing "
        f"{' or '.join(AI_SERVICE_NAME_PARTS)} (sunstone/ai_services.py)."
    )
    if group_by in TAG_KEY_BY_GROUP:
        tag_key = TAG_KEY_BY_GROUP[group_by]
        tagged = sum(1 for row in rows if (row.get("tags") or {}).get(tag_key))
        description += (
            f" {tagged:,} of {len(rows):,} charges have a {tag_key} tag; the rest are Untagged. "
            "Tags are how FinOps attributes cloud cost to teams and projects."
        )
    return PanelData(
        panel_id="ai_spend",
        title=f"{spend_name} by {group_by.lower()}, your cloud accounts",
        amount_label=f"{spend_name}, {cost_basis.lower()} ({currency})",
        amount_is_dollars=True,
        description=description,
        amounts_by_group=amounts,
        axis_tick_format=REAL_AXIS_TICK_FORMAT,
    )
