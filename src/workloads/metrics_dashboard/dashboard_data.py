"""What every page of the dashboard reads, cached.

All data comes from PostgreSQL (sunstone.company_tables); nothing is read from files. The
tables are read once and cached.

- The five answers and their detail pages (Summary, Use cases, Sales and renewals, How we
  worked this out) always cover the whole company and every provider, since AI started
  (whole_company_in_ai_period, five_answers).
- The Spend page alone has filters, applied cheaply on each rerun:
  - Months: limits spend, AI usage and staff time on AI to the chosen months.
  - Divisions: limits which divisions (and their projects) the panels show.
  - Providers: limits the bill to the chosen providers (FOCUS ProviderName).

The pages only lay out what this module and the calculation modules return.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import ai_value_metrics as metrics
import answers
import pandas as pd
import streamlit as st
import total_cost_of_ai as tca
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
    """The Spend page's sidebar choices."""

    first_month: pd.Timestamp  # first day of the first month in the range
    last_month: pd.Timestamp  # first day of the last month in the range (included)
    division_ids: tuple[str, ...]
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
    def month_count(self) -> int:
        """How many months the range covers, both ends included."""
        return (
            (self.last_month.year - self.first_month.year) * 12
            + self.last_month.month
            - self.first_month.month
            + 1
        )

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


def allocation_coverage(billing_month: pd.Timestamp) -> list[dict]:
    """Allocation coverage for one billing month, every provider, on usage cost before credits.

    Usage before credits, because credits can cancel a month's billed cost and leave no total
    to take a share of (see sunstone.metrics.allocation_coverage).
    """
    month_end = billing_month + pd.offsets.MonthBegin(1)
    return sunstone_metrics.allocation_coverage(
        load_allocated_charges(billing_month.date(), month_end.date()),
        sunstone_metrics.COST_BASIS_USAGE_BEFORE_CREDITS,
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
CLOUD_SUPPORTING_AI_SPEND = tca.CLOUD_SUPPORTING_AI
OTHER_CLOUD_SPEND = "Other cloud"
# FOCUS ChargeCategory of a credit: a negative charge that pays for usage (free credits).
CHARGE_CATEGORY_CREDIT = "Credit"


def spend_kind(charges: pd.DataFrame) -> pd.Series:
    """Each charge's kind: AI, a cloud service that supports AI, or other cloud.

    The two rules are defined once, in total_cost_of_ai (ai_charges and charges_supporting_ai).
    """
    kinds = pd.Series(OTHER_CLOUD_SPEND, index=charges.index)
    kinds[tca.charges_supporting_ai(charges)] = CLOUD_SUPPORTING_AI_SPEND
    kinds[tca.ai_charges(charges)] = AI_SPEND
    return kinds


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
    """Spend per month, provider and kind (spend_kind), on a cost basis."""
    spend = pd.DataFrame(
        {
            "Month": charges["charge_period_start"].dt.to_period("M").dt.to_timestamp(),
            "Provider": charges["ServiceProviderName"],
            "Kind": spend_kind(charges),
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
            "Kind": spend_kind(charges),
            "Division": charges["division_id"].fillna(metrics.UNTAGGED_GROUP),
            "Amount (USD)": charge_amounts(charges, cost_basis),
        }
    )
    totals = spend.groupby(["Provider", "Service", "Kind"], as_index=False).agg(
        **{"Amount (USD)": ("Amount (USD)", "sum"), "Charges": ("Amount (USD)", "size")}
    )
    return totals.sort_values("Amount (USD)", ascending=False, ignore_index=True)


def cloud_services_supporting_ai(
    charges: pd.DataFrame, use_cases: pd.DataFrame, cost_basis: str
) -> pd.DataFrame:
    """Spend on cloud services that support AI, per use case, provider and FOCUS ServiceName,
    on a cost basis, largest first. A use case missing from the use_cases table (one added
    only for real resources) is shown by its ID."""
    supporting = charges[tca.charges_supporting_ai(charges)]
    use_case_names = use_cases.set_index("use_case_id")["name"]
    spend = pd.DataFrame(
        {
            "Use case": supporting["use_case_id"].map(
                lambda use_case_id: use_case_names.get(use_case_id, use_case_id)
            ),
            "Provider": supporting["ServiceProviderName"],
            "Service": supporting["ServiceName"].fillna(sunstone_metrics.NOT_REPORTED),
            "Amount (USD)": charge_amounts(supporting, cost_basis),
        }
    )
    totals = spend.groupby(["Use case", "Provider", "Service"], as_index=False).agg(
        **{"Amount (USD)": ("Amount (USD)", "sum"), "Charges": ("Amount (USD)", "size")}
    )
    return totals.sort_values("Amount (USD)", ascending=False, ignore_index=True)


def ai_credits_usd(charges: pd.DataFrame) -> float:
    """How much credits took off AI spend, as a positive amount (billed cost of AI charges
    whose FOCUS ChargeCategory is Credit, sign reversed). AI spend is billed cost, so it is
    already after these credits."""
    is_ai_credit = tca.ai_charges(charges) & (charges["ChargeCategory"] == CHARGE_CATEGORY_CREDIT)
    return -float(charges.loc[is_ai_credit, "BilledCost"].sum())


# The total cost of AI, for the Spend page ----------------------------------------------------
TOTAL_COST_OF_AI = "Total cost of AI"


def total_cost_of_ai_by_group(
    by_use_case: pd.DataFrame, tables: dict[str, pd.DataFrame], group_by: metrics.GroupBy
) -> pd.DataFrame:
    """Each chosen division's or project's total cost of AI by cost category: one row per
    division or project (by name, in the reference table's order), one column per cost
    category.

    A division's or project's figures are the sum of its use cases
    (total_cost_of_ai.cost_by_group), so a project shared by two divisions holds the use cases
    of both. The divisions filter decides which rows are shown: the chosen divisions, or the
    projects they own. Divisions and projects with no use case have no row.
    by_use_case: value_calculations.total_cost_of_ai_by_use_case.
    """
    by_group = tca.cost_by_group(by_use_case, tables["use_cases"], group_by.use_case_column)
    group_names = _group_names(tables, group_by)
    shown = [
        group
        for group in [*group_names.index, tca.NOT_TIED_TO_A_USE_CASE]
        if group in by_group.index
    ]
    by_group = by_group.loc[shown].rename(index=group_names.to_dict())
    by_group.index.name = group_by.label
    return by_group


def use_cases_of_group(
    by_use_case: pd.DataFrame,
    tables: dict[str, pd.DataFrame],
    group_by: metrics.GroupBy,
    group_name: str,
) -> pd.DataFrame:
    """One division's or project's use cases, each with its total cost of AI in all (the first
    column, so a narrow window still shows it) and by cost category: one row per use case (by
    name, as the index), in the catalog's order. The rows add up to that division's or
    project's row of total_cost_of_ai_by_group.
    by_use_case: value_calculations.total_cost_of_ai_by_use_case."""
    group_names = _group_names(tables, group_by)
    group_ids = group_names.index[group_names == group_name]
    if len(group_ids) != 1:
        raise ValueError(
            f"Expected one {group_by.label.lower()} named {group_name!r} in the "
            f"{group_by.reference_table} table, found {len(group_ids)}."
        )
    use_cases = tables["use_cases"]
    in_group = use_cases.loc[use_cases[group_by.use_case_column] == group_ids[0], "use_case_id"]
    table = by_use_case[by_use_case.index.isin(in_group)].copy()
    table.insert(0, TOTAL_COST_OF_AI, table.sum(axis=1))
    use_case_names = use_cases.set_index("use_case_id")["name"]
    table.index = pd.Index(
        [use_case_names[use_case_id] for use_case_id in table.index], name="Use case"
    )
    return table


def _group_names(tables: dict[str, pd.DataFrame], group_by: metrics.GroupBy) -> pd.Series:
    """Each chosen division's or project's name, by its ID, in the reference table's order."""
    reference = tables[group_by.reference_table]
    return reference.set_index(group_by.id_column)[group_by.name_column]


def cost_category_by_group(by_group: pd.DataFrame) -> pd.DataFrame:
    """total_cost_of_ai_by_group turned round to read down: one row per cost category, with its
    cost type, one column per division or project, and the total, ending with a row for the
    total cost of AI."""
    table = by_group.T
    table[TOTAL_COST_OF_AI] = table.sum(axis=1)
    table.loc[TOTAL_COST_OF_AI] = table.sum()
    cost_type = [
        tca.COST_TYPE_BY_CATEGORY.get(category, "Billed and staff cost")
        for category in table.index
    ]
    table.insert(0, "Cost type", cost_type)
    table.index.name = "Cost category"
    return table.reset_index()


def total_cost_of_ai_by_use_case(
    by_use_case: pd.DataFrame, tables: dict[str, pd.DataFrame]
) -> pd.DataFrame:
    """The chosen teams' use cases, each with its name, team, total cost of AI by cost category
    and in all. by_use_case: value_calculations.total_cost_of_ai_by_use_case."""
    use_cases = tables["use_cases"].set_index("use_case_id")
    team_names = tables["divisions"].set_index("division_id")["division_name"]
    team_of = by_use_case.index.map(lambda use_case_id: use_cases["division"].get(use_case_id))
    is_shown = team_of.isin(team_names.index) | (by_use_case.index == tca.NOT_TIED_TO_A_USE_CASE)
    table = by_use_case[is_shown].copy()
    table[TOTAL_COST_OF_AI] = table.sum(axis=1)
    table.insert(
        0,
        "Use case",
        [use_cases["name"].get(use_case_id, use_case_id) for use_case_id in table.index],
    )
    table.insert(1, "Team", team_of[is_shown].map(lambda team: team_names.get(team, "")))
    return table.reset_index(drop=True)


# The five answers and their detail, and the evidence behind them -------------------------------


def whole_company_in_ai_period() -> dict[str, pd.DataFrame]:
    """Every team and provider, with spend and usage in the AI period: what the five answers
    and their detail pages cover. No sidebar filter applies to them."""
    return in_ai_period(load_company_tables())


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Working out the five answers")
def five_answers() -> answers.FiveAnswers:
    """The five answers: the whole company and every provider, since AI started."""
    return answers.five_answers(whole_company_in_ai_period())


@st.cache_data(ttl=CACHE_SECONDS, show_spinner="Working out the cost per piece of work")
def cost_per_piece_by_month() -> pd.DataFrame:
    """Each use case's cost per piece of work by month (value_calculations.py)."""
    return value_calculations.cost_per_piece_by_month(whole_company_in_ai_period())


@st.cache_data(ttl=CACHE_SECONDS)
def outcome_shares() -> pd.DataFrame:
    """How the extra customers renewed and deals won are shared between use cases."""
    company_answers = five_answers()
    return value_calculations.how_outcomes_are_shared(
        whole_company_in_ai_period(), company_answers.renewals, company_answers.deals
    )


@st.cache_data(ttl=CACHE_SECONDS)
def seat_cost_by_use_case() -> pd.DataFrame:
    """AI seat cost per use case, split by AI requests and split equally."""
    return value_calculations.seat_cost_by_use_case(whole_company_in_ai_period())


@st.cache_data(ttl=CACHE_SECONDS)
def load_provider_charges(billing_period: str) -> list[dict]:
    """Every provider charge loaded for one billing month (sunstone.reporting)."""
    return reporting.read_provider_charges(billing_period)


@st.cache_data(ttl=CACHE_SECONDS)
def load_provenance_trail() -> pd.DataFrame:
    """Where each loaded file came from (sunstone.provenance.read_provenance_trail)."""
    with db.connection() as conn:
        return pd.DataFrame(provenance.read_provenance_trail(conn))
