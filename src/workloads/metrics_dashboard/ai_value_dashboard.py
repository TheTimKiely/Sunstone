"""AI spend: what we get for it. The dashboard that answers five plain questions about AI
spend (docs/dashboard_five_questions_plan.md), and the older pages still to be rebuilt.

Run it with scripts/run_ai_value_explorer.bat, or:
    streamlit run src/workloads/metrics_dashboard/ai_value_dashboard.py

Every figure comes from PostgreSQL. Load the data first:
    sunstone example advance                            (the company, up to last week)
    sunstone billing download aws / gcp                 (your real cloud bills)
    sunstone allocation load-rules                      (which division each charge belongs to)

This file is the entry point: it sets up the pages and the sidebar filters, showing on each
page only the filters it reads, then runs the chosen page from app_pages/.

Where to change things:
- the pages and their order ....................... PAGES below
- which filters each page shows ................... FILTERS_BY_PAGE below
- what the filters do ............................. dashboard_data.py
- what each figure means and how it is calculated . ai_value_metrics.py, value_calculations.py
- chart types and styling ......................... ai_value_charts.py
"""

from __future__ import annotations

import logging

import dashboard_data
import pandas as pd
import streamlit as st

from sunstone.config import Settings
from sunstone.logging_setup import configure_logging

logger = logging.getLogger("ai_value_dashboard")

APP_TITLE = "AI spend: what we get for it"

SUMMARY = st.Page(
    "app_pages/summary.py",
    title="Summary",
    icon=":material/summarize:",
    help="Five questions, each with one sentence and one chart: how much we spend on AI, what "
    "it does for us, whether it pays for itself, whether it has saved real money, and whether "
    "it helps sales and renewals.",
    default=True,
)
SPEND = st.Page(
    "app_pages/spend.py",
    title="Spend",
    icon=":material/payments:",
    help="What we spend on AI, where, and whether it is growing: by division, month, "
    "service and provider, on billed cost or usage before credits.",
)
# The older pages, until phase 3 of the plan replaces them.
OVERVIEW = st.Page(
    "app_pages/overview.py",
    title="Overview",
    icon=":material/dashboard:",
    help="Is AI worth it? AI spend, hours saved, value captured, net value and return per "
    "AI dollar, with how far the data can be trusted.",
)
IMPACT = st.Page(
    "app_pages/impact.py",
    title="Impact",
    icon=":material/trending_up:",
    help="What AI is changing in the work: hands-on time, rework, elapsed time and volume, "
    "against the baseline or the no-AI group.",
)
VALUE = st.Page(
    "app_pages/value.py",
    title="Value",
    icon=":material/savings:",
    help="What AI's effect is worth and whether it beats the cost: value captured, net "
    "value, unit economics and outcome values with their ranges.",
)
EVIDENCE = st.Page(
    "app_pages/evidence.py",
    title="Evidence",
    icon=":material/fact_check:",
    help="Whether the numbers can be trusted: data status per month, allocation coverage, "
    "and where each table's data came from.",
)
PAGES = {
    "": [SUMMARY, SPEND],
    "Older pages": [OVERVIEW, IMPACT, VALUE, EVIDENCE],
}

# The sidebar filters, and which of them each page reads. A page shows only its own filters;
# the ones it does not show keep their defaults (every month in the default range, every
# division, use case and provider), which that page never reads anyway.
MONTHS = "months"
DIVISIONS = "divisions"
USE_CASES = "use cases"
PROVIDERS = "providers"
FILTERS_BY_PAGE = {
    SUMMARY.title: (),  # always the whole company and every provider, since AI started
    SPEND.title: (MONTHS, DIVISIONS, PROVIDERS),
    OVERVIEW.title: (MONTHS, DIVISIONS, PROVIDERS),
    IMPACT.title: (DIVISIONS, PROVIDERS),
    VALUE.title: (DIVISIONS, USE_CASES, PROVIDERS),
    EVIDENCE.title: (MONTHS, PROVIDERS),
}


def choose_filters_in_sidebar(
    tables: dict[str, pd.DataFrame], shown_filters: tuple[str, ...]
) -> dashboard_data.Filters:
    """The sidebar filters this page reads; the others keep their defaults.

    Each filter keeps its choice for the whole session (persist_state), so it is still set when
    you come back from a page that does not show it.
    """
    months = dashboard_data.months_with_charges(tables)
    first_month, last_month = dashboard_data.default_range(tables)
    divisions = tables["divisions"].set_index("division_id")["division_name"]
    division_ids = list(divisions.index)
    use_cases = tables["use_cases"].set_index("use_case_id")["name"]
    use_case_ids = list(use_cases.index)
    providers = sorted(tables["billing_charges"]["ServiceProviderName"].unique())
    chosen_providers = providers
    if shown_filters:
        st.sidebar.header("Filters")

    if MONTHS in shown_filters:
        first_month, last_month = st.sidebar.select_slider(
            "Months",
            options=months,
            value=(first_month, last_month),
            format_func=lambda month: month.strftime("%b %Y"),
            key="filter-months",
            persist_state="session",
            help="Limits spend and usage.",
        )
        last_task_month = dashboard_data.months_with_tasks(tables)[-1]
        if last_month > last_task_month:
            st.sidebar.caption(
                f"Months after {last_task_month:%B %Y} hold billing data only: the company's "
                "operations data ends there."
            )
    if DIVISIONS in shown_filters:
        division_ids = st.sidebar.pills(
            "Divisions",
            division_ids,
            selection_mode="multi",
            default=division_ids,
            format_func=divisions.get,
            key="filter-divisions",
            persist_state="session",
        )
    if USE_CASES in shown_filters:
        use_case_ids = st.sidebar.multiselect(
            "Use cases",
            use_case_ids,
            default=use_case_ids,
            format_func=lambda use_case_id: f"{use_case_id} {use_cases[use_case_id]}",
            key="filter-use-cases",
            persist_state="session",
            help="Limits the unit economics table and trend. Outcome values show every use "
            "case, because deals won are credited across three use cases together.",
        )
    if PROVIDERS in shown_filters:
        chosen_providers = st.sidebar.pills(
            "Providers",
            providers,
            selection_mode="multi",
            default=providers,
            key="filter-providers",
            persist_state="session",
            help="FOCUS ProviderName. Limits the bill: spend, and the AI spend that net value "
            "subtracts.",
        )
    for label, chosen in [
        ("division", division_ids),
        ("use case", use_case_ids),
        ("provider", chosen_providers),
    ]:
        if not chosen:
            st.warning(f"Choose at least one {label} in the sidebar.")
            st.stop()
    return dashboard_data.Filters(
        first_month=first_month,
        last_month=last_month,
        division_ids=tuple(division_ids),
        use_case_ids=tuple(use_case_ids),
        providers=tuple(chosen_providers),
    )


@st.cache_resource
def start_logging() -> None:
    """Log to the console (INFO) and logs/sunstone.log (DEBUG), once per server process."""
    configure_logging(Settings.from_env().log_dir)


start_logging()
st.set_page_config(page_title=APP_TITLE, layout="wide")
page = st.navigation(PAGES, position="top")
st.title(APP_TITLE)
if page.title != SUMMARY.title:
    st.header(page.title)
try:
    company_tables = dashboard_data.load_company_tables()
except Exception as error:  # noqa: BLE001 - shown in full to the person viewing the dashboard
    logger.exception("Could not read the company's data from PostgreSQL.")
    st.error(f"{type(error).__name__}: {error}", title="Could not read the data from PostgreSQL")
    st.caption(
        "Check DATABASE_URL in .env, that `sunstone db init` has run, and that the company is "
        "loaded (`sunstone example advance`)."
    )
    st.stop()
st.session_state["filters"] = choose_filters_in_sidebar(
    company_tables, FILTERS_BY_PAGE[page.title]
)
page.run()
