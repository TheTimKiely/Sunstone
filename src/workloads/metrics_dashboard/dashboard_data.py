"""What every page of the AI value explorer reads, and the filters they share.

All data comes from PostgreSQL (sunstone.company_tables); nothing is read from files. The
tables are read once and cached; the sidebar filters are then applied cheaply on each rerun:

- Date range: limits spend and AI usage to the chosen months. Tasks, labor and outcomes keep
  their full history, so each use case is still compared with its whole baseline period.
- Divisions: limits which divisions (and their projects) the panels show. The calculations
  still see every division, so the comparison groups behind the outcome values stay whole.
- Use cases: limits the rows of the unit economics table on the Value page.
- Providers: limits the bill to the chosen providers (FOCUS ProviderName).

The Summary page takes no filters: it always covers the whole company and every provider,
since AI started (five_answers).

The pages only lay out what this module and the calculation modules return.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import ai_value_metrics as metrics
import pandas as pd
import streamlit as st
import summary_answers
import use_case_panels
import value_calculations

from sunstone import company_tables, cost_allocation, db, provenance, reporting
from sunstone import metrics as sunstone_metrics

logger = logging.getLogger("dashboard_data")

# How long a read from PostgreSQL is reused before reading again (seconds). Loads happen a few
# times a day, so a few minutes keeps the pages fast and still current.
CACHE_SECONDS = 300
# The default date range: the latest six months with operations data (tasks).
DEFAULT_RANGE_MONTHS = 6

DATA_AS_OF_SQL = """
-- When data was last loaded, per kind of data: the latest ingestion batch.
SELECT
    domain,
    max(ingested_at) AS last_loaded_at
FROM sunstone.ingestion_batch
GROUP BY domain
ORDER BY domain
"""


@dataclass(frozen=True)
class Filters:
    """The sidebar's choices, shared by every page."""

    first_month: pd.Timestamp  # first day of the first month in the range
    last_month: pd.Timestamp  # first day of the last month in the range (included)
    division_ids: tuple[str, ...]
    use_case_ids: tuple[str, ...]
    providers: tuple[str, ...]  # FOCUS ProviderName

    @property
    def range_end(self) -> pd.Timestamp:
        """The first day after the range: ranges are start-inclusive, end-exclusive."""
        return self.last_month + pd.offsets.MonthBegin(1)

    @property
    def range_label(self) -> str:
        """The range in words, such as "May to October 2026"."""
        if self.first_month == self.last_month:
            return self.first_month.strftime("%B %Y")
        if self.first_month.year == self.last_month.year:
            return f"{self.first_month:%B} to {self.last_month:%B %Y}"
        return f"{self.first_month:%B %Y} to {self.last_month:%B %Y}"

    @property
    def providers_label(self) -> str:
        """The providers in words, such as "AWS, Google Cloud and Example AI Vendor"."""
        names = list(self.providers)
        if len(names) <= 1:
            return names[0] if names else "no providers"
        return ", ".join(names[:-1]) + " and " + names[-1]


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Reading the company's data from PostgreSQL")
def load_company_tables() -> dict[str, pd.DataFrame]:
    """Every table the calculations use, from PostgreSQL, prepared as the calculations expect."""
    with db.connection() as conn:
        tables = company_tables.read_company_tables(conn)
    return metrics.prepare_input_tables(tables)


@st.cache_data(ttl=CACHE_SECONDS)
def load_data_as_of() -> pd.DataFrame:
    """When each kind of data was last loaded (UTC)."""
    with db.connection() as conn:
        cursor = conn.execute(DATA_AS_OF_SQL)
        return pd.DataFrame(
            cursor.fetchall(), columns=[column.name for column in cursor.description]
        )


@st.cache_data(ttl=CACHE_SECONDS)
def load_allocated_charges(range_start: date, range_end: date) -> list[dict]:
    """The range's charges with how each was allocated (tag, rule or Untagged)."""
    with db.connection() as conn:
        return cost_allocation.read_allocated_charges(conn, range_start, range_end)


def months_with_charges(tables: dict[str, pd.DataFrame]) -> list[pd.Timestamp]:
    """Every billing month that has charges, oldest first."""
    months = tables["billing_charges"]["charge_period_start"].dt.to_period("M").unique()
    return sorted(month.to_timestamp() for month in months)


def months_with_tasks(tables: dict[str, pd.DataFrame]) -> list[pd.Timestamp]:
    """Every month that has operations data (tasks), oldest first."""
    months = tables["tasks"]["created_at"].dt.to_period("M").unique()
    return sorted(month.to_timestamp() for month in months)


def default_range(tables: dict[str, pd.DataFrame]) -> tuple[pd.Timestamp, pd.Timestamp]:
    """The latest six months with operations data: later months hold billing data only, and
    would show spend without the work it paid for."""
    task_months = months_with_tasks(tables)
    return task_months[-DEFAULT_RANGE_MONTHS:][0], task_months[-1]


def spend_tables(filters: Filters) -> dict[str, pd.DataFrame]:
    """The tables for spend and usage views: limited to the range, providers and divisions."""
    return company_tables.with_spend_and_usage_in_range(
        _with_providers_and_divisions(filters), filters.first_month, filters.range_end
    )


def value_tables(filters: Filters) -> dict[str, pd.DataFrame]:
    """The tables for impact and value views: providers and divisions, and spend and usage in
    the AI period (in_ai_period).

    Not the sidebar's date range: value is measured over the whole AI period against the whole
    baseline, so AI spend is taken over the same months, or net value and return per AI dollar
    would set one period's value against another period's spend.
    """
    return in_ai_period(_with_providers_and_divisions(filters))


def in_ai_period(tables: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Spend and usage limited to the AI period: from its first month to the last month with
    tasks. Later months hold billing data only, and would set spend against no work."""
    return company_tables.with_spend_and_usage_in_range(
        tables,
        value_calculations.ai_period_start(tables),
        months_with_tasks(tables)[-1] + pd.offsets.MonthBegin(1),
    )


def _with_providers_and_divisions(filters: Filters) -> dict[str, pd.DataFrame]:
    return _with_divisions(
        company_tables.with_providers(load_company_tables(), list(filters.providers)), filters
    )


def _with_divisions(tables: dict[str, pd.DataFrame], filters: Filters) -> dict[str, pd.DataFrame]:
    """Divisions are limited in the two reference tables the panels take their groups from
    (divisions, projects), so only those groups are shown while every calculation still sees
    the whole company. The tables passed in are unchanged."""
    filtered = tables
    divisions = filtered["divisions"]
    projects = filtered["projects"]
    return {
        **filtered,
        "divisions": divisions[divisions["division_id"].isin(filters.division_ids)],
        "projects": projects[projects["division_id"].isin(filters.division_ids)],
    }


def allocation_coverage(filters: Filters) -> list[dict]:
    """Allocation coverage for the range and providers, on usage cost before credits.

    Usage before credits, because credits can cancel a month's billed cost and leave no total
    to take a share of (see sunstone.metrics.allocation_coverage).
    """
    rows = [
        row
        for row in load_allocated_charges(filters.first_month.date(), filters.range_end.date())
        if row["provider_name"] in filters.providers
    ]
    return sunstone_metrics.allocation_coverage(
        rows, sunstone_metrics.COST_BASIS_USAGE_BEFORE_CREDITS
    )


def show_sql(*table_names: str) -> None:
    """An expander with the SQL that read these tables, to learn from and run yourself."""
    with st.expander("SQL behind this view"):
        for table_name in table_names:
            st.caption(f"Table {table_name}")
            st.code(company_tables.COMPANY_TABLE_QUERIES[table_name].strip(), language="sql")


# Spend on a cost basis ------------------------------------------------------------------

# The two cost bases a spend view offers (sunstone.metrics defines them).
COST_BASIS_OPTIONS = [
    sunstone_metrics.COST_BASIS_BILLED,
    sunstone_metrics.COST_BASIS_USAGE_BEFORE_CREDITS,
]
COST_BASIS_HELP = (
    "Billed cost: what is paid, after credits. Usage before credits: the effective cost of "
    "Usage charges only, which is what the usage will cost once credits run out."
)
AI_SPEND = "AI"
OTHER_CLOUD_SPEND = "Other cloud"


def charge_amounts(charges: pd.DataFrame, cost_basis: str) -> pd.Series:
    """Each charge's amount on a cost basis: BilledCost, or EffectiveCost of Usage charges
    (zero for credits, purchases and other categories)."""
    if cost_basis == sunstone_metrics.COST_BASIS_BILLED:
        return charges["BilledCost"]
    if cost_basis == sunstone_metrics.COST_BASIS_USAGE_BEFORE_CREDITS:
        is_usage = charges["ChargeCategory"] == sunstone_metrics.CHARGE_CATEGORY_USAGE
        return charges["EffectiveCost"].where(is_usage, 0.0)
    raise ValueError(f"Unknown cost basis {cost_basis!r}")


def monthly_spend(charges: pd.DataFrame, cost_basis: str) -> pd.DataFrame:
    """Spend per month, provider and kind (AI or other cloud), on a cost basis."""
    spend = pd.DataFrame(
        {
            "Month": charges["charge_period_start"].dt.to_period("M").dt.to_timestamp(),
            "Provider": charges["ServiceProviderName"],
            "Kind": metrics.ai_charges(charges).map({True: AI_SPEND, False: OTHER_CLOUD_SPEND}),
            "Amount (USD)": charge_amounts(charges, cost_basis),
        }
    )
    return spend.groupby(["Month", "Provider", "Kind"], as_index=False)["Amount (USD)"].sum()


def spend_by_service(charges: pd.DataFrame, cost_basis: str) -> pd.DataFrame:
    """Spend per provider and FOCUS ServiceName, on a cost basis, largest first."""
    spend = pd.DataFrame(
        {
            "Provider": charges["ServiceProviderName"],
            "Service": charges["ServiceName"].fillna(sunstone_metrics.NOT_REPORTED),
            "Kind": metrics.ai_charges(charges).map({True: AI_SPEND, False: OTHER_CLOUD_SPEND}),
            "Division": charges["division_id"].fillna(metrics.UNTAGGED_GROUP),
            "Amount (USD)": charge_amounts(charges, cost_basis),
        }
    )
    totals = spend.groupby(["Provider", "Service", "Kind"], as_index=False).agg(
        **{"Amount (USD)": ("Amount (USD)", "sum"), "Charges": ("Amount (USD)", "size")}
    )
    return totals.sort_values("Amount (USD)", ascending=False, ignore_index=True)


# Cached results for the Summary, Value and Evidence pages -------------------------------


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Working out the five answers")
def five_answers() -> summary_answers.FiveAnswers:
    """The Summary's five answers: the whole company and every provider, since AI started.
    No sidebar filter applies to them."""
    return summary_answers.five_answers(in_ai_period(load_company_tables()))


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Calculating unit economics")
def unit_economics(filters: Filters, group_by: str, seat_split_method: str):
    """The unit economics panel and table (use_case_panels.py) under these filters."""
    tables = value_tables(filters)
    return (
        use_case_panels.build_unit_economics_panel(tables, group_by, seat_split_method),
        use_case_panels.unit_economics_table(tables, seat_split_method),
    )


@st.cache_data(ttl=CACHE_SECONDS)
def cost_per_unit_trend(filters: Filters, use_case_id: str, seat_split_method: str):
    """One use case's monthly cost per unit with and without AI (use_case_panels.py)."""
    return use_case_panels.cost_per_unit_trend(
        value_tables(filters), use_case_id, seat_split_method
    )


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Calculating outcome values")
def outcome_values(filters: Filters, evidence_level: float) -> pd.DataFrame:
    """Outcome values with their ranges (use_case_panels.py) under these filters."""
    return use_case_panels.outcome_value_table(value_tables(filters), evidence_level)


@st.cache_data(ttl=CACHE_SECONDS)
def load_provider_charges(billing_period: str) -> list[dict]:
    """Every provider charge loaded for one billing month (sunstone.reporting)."""
    return reporting.read_provider_charges(billing_period)


@st.cache_data(ttl=CACHE_SECONDS)
def load_provenance_trail() -> pd.DataFrame:
    """Where each loaded file came from (sunstone.provenance.read_provenance_trail)."""
    with db.connection() as conn:
        return pd.DataFrame(provenance.read_provenance_trail(conn))
