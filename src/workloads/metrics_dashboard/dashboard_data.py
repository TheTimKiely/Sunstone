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

from sunstone import company_tables, cost_allocation, db, provenance, reporting
from sunstone import metrics as sunstone_metrics
from sunstone.metric_core import total_cost_of_ai as tca
from sunstone.metric_core import value_calculations

logger = logging.getLogger("dashboard_data")

# How long a read from PostgreSQL is reused before reading again (seconds). Loads happen a few
# times a day, so a few minutes keeps the pages fast and still current.
CACHE_SECONDS = 300
# The default date range: the latest six months with operations data (tasks), or with bills
# when there is no operations data.
DEFAULT_RANGE_MONTHS = 6

NO_OPERATIONS_DATA = (
    "This needs the company's operations data (its tasks, people and timesheets), and only its "
    "bills are loaded."
)


DATA_AS_OF_SQL = """
-- When data was last loaded, per kind of data: the latest ingestion batch.
SELECT
    domain,
    max(ingested_at) AS last_loaded_at
FROM sunstone.ingestion_batch
GROUP BY domain
ORDER BY domain
"""


# Loads that no spend or value figure comes from. They don't make the figures any newer.
NOT_IN_THE_FIGURES = ("contract", "evaluation")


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
    return company_tables.prepare_input_tables(tables)


@st.cache_data(ttl=CACHE_SECONDS)
def load_data_as_of() -> pd.DataFrame:
    """When each kind of data was last loaded (UTC)."""
    with db.connection() as conn:
        cursor = conn.execute(DATA_AS_OF_SQL)
        return pd.DataFrame(
            cursor.fetchall(), columns=[column.name for column in cursor.description]
        )


def figures_last_loaded(data_as_of: pd.DataFrame) -> pd.Timestamp | None:
    """When the data behind the figures was last loaded (UTC), or None when none is."""
    loads = data_as_of[~data_as_of["domain"].isin(NOT_IN_THE_FIGURES)]
    return loads["last_loaded_at"].max() if len(loads) else None


@st.cache_data(ttl=CACHE_SECONDS)
def load_allocated_charges(range_start: date, range_end: date) -> list[dict]:
    """The range's charges with how each was allocated (tag, rule or Untagged)."""
    with db.connection() as conn:
        return cost_allocation.read_allocated_charges(conn, range_start, range_end)


def months_with_charges(tables: dict[str, pd.DataFrame]) -> list[pd.Timestamp]:
    """Every billing month that has charges, oldest first."""
    months = tables["billing_charges"]["charge_period_start"].dt.to_period("M").unique()
    return sorted(month.to_timestamp() for month in months)


def default_range(tables: dict[str, pd.DataFrame]) -> tuple[pd.Timestamp, pd.Timestamp]:
    """The latest six months with operations data: later months hold billing data only, and
    would show spend without the work it paid for. With no operations data at all, the
    latest six months with bills."""
    if company_tables.has_operations_data(tables):
        months = company_tables.months_with_tasks(tables)
    else:
        months = months_with_charges(tables)
    return months[-DEFAULT_RANGE_MONTHS:][0], months[-1]


def spend_tables(filters: Filters) -> dict[str, pd.DataFrame]:
    """The tables for spend and usage views: limited to the range, providers and divisions."""
    return company_tables.with_spend_and_usage_in_range(
        _with_providers_and_divisions(filters), filters.first_month, filters.range_end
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
OTHER_CLOUD_SPEND = metrics.OTHER_CLOUD_SPEND
# What a provider's drill-down splits its spend by (provider_spend_by_month).
MODEL_OR_SERVICE = "Model or service"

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


def provider_spend_by_month(charges: pd.DataFrame, provider: str, cost_basis: str) -> pd.DataFrame:
    """One provider's spend per month and model or service, on a cost basis: the drill-down
    from that provider's part of the monthly chart (monthly_spend), which it adds up to.

    A charge counts under its model (the FOCUS extension column x_Model, from the Anthropic and
    OpenAI downloads) when it names one, and otherwise under its FOCUS ServiceName: every cloud
    charge, AI charges with no model such as web search, and the generator's bill, which has no
    x_Model column.
    """
    of_provider = charges[charges["ServiceProviderName"] == provider]
    service = of_provider["ServiceName"].fillna(sunstone_metrics.NOT_REPORTED)
    if "x_Model" in of_provider.columns:
        model_or_service = of_provider["x_Model"].fillna(service)
    else:
        model_or_service = service
    spend = pd.DataFrame(
        {
            "Month": of_provider["charge_period_start"].dt.to_period("M").dt.to_timestamp(),
            MODEL_OR_SERVICE: model_or_service,
            "Amount (USD)": charge_amounts(of_provider, cost_basis),
        }
    )
    return spend.groupby(["Month", MODEL_OR_SERVICE], as_index=False)["Amount (USD)"].sum()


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


def total_cost_of_ai_by_team(
    by_use_case: pd.DataFrame, tables: dict[str, pd.DataFrame]
) -> pd.DataFrame:
    """Each chosen team's total cost of AI by cost category: one row per team (by name), one
    column per cost category. A team's figures are the sum of its use cases
    (total_cost_of_ai.cost_by_group). by_use_case: value_calculations.total_cost_of_ai_by_use_case."""
    by_team = tca.cost_by_group(by_use_case, tables["use_cases"], "division")
    team_names = tables["divisions"].set_index("division_id")["division_name"]
    shown = [
        team for team in [*team_names.index, tca.NOT_TIED_TO_A_USE_CASE] if team in by_team.index
    ]
    by_team = by_team.loc[shown].rename(index=team_names.to_dict())
    by_team.index.name = "Team"
    return by_team


def total_cost_of_ai_of_group(
    by_use_case: pd.DataFrame,
    tables: dict[str, pd.DataFrame],
    group_by: metrics.GroupBy,
    group_name: str,
) -> pd.Series:
    """One division's or project's total cost of AI: one amount per cost category, in
    total_cost_of_ai.COST_CATEGORIES order. This is the detail behind one bar of the Spend
    page's AI spend chart.

    A division's or project's figures are the sum of its use cases
    (total_cost_of_ai.cost_by_group), so a project shared by two divisions holds the use cases
    of both. Every amount is zero when no use case belongs to it. Raises ValueError when
    group_name is not exactly one division or project in the reference table.
    by_use_case: value_calculations.total_cost_of_ai_by_use_case.
    """
    names = tables[group_by.reference_table].set_index(group_by.id_column)[group_by.name_column]
    group_ids = names.index[names == group_name]
    if len(group_ids) != 1:
        raise ValueError(
            f"Expected one {group_by.label.lower()} named {group_name!r} in the "
            f"{group_by.reference_table} table, found {len(group_ids)}."
        )
    by_group = tca.cost_by_group(by_use_case, tables["use_cases"], group_by.use_case_column)
    if group_ids[0] not in by_group.index:
        return pd.Series(0.0, index=list(tca.COST_CATEGORIES), name=group_name)
    return by_group.loc[group_ids[0], list(tca.COST_CATEGORIES)].rename(group_name)


def cost_category_by_team(by_team: pd.DataFrame) -> pd.DataFrame:
    """total_cost_of_ai_by_team turned round to read down: one row per cost category, with its
    cost type, one column per team, and the total, ending with a row for the total cost of AI."""
    table = by_team.T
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
    return company_tables.in_ai_period(load_company_tables())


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
