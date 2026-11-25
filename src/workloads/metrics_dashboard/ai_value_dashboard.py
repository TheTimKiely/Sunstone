"""The AI value explorer: is AI worth it for the company, and can we trust the numbers?

Run it with scripts/run_ai_value_explorer.bat, or:
    streamlit run src/workloads/metrics_dashboard/ai_value_dashboard.py

Every figure comes from PostgreSQL. Load the data first:
    sunstone example generate, sunstone example load   (the company's operations and bill)
    sunstone billing download aws / gcp                 (your real cloud bills)
    sunstone allocation load-rules                      (which division each charge belongs to)

This file is the entry point: it sets up the five pages and the sidebar filters they share,
then runs the chosen page from app_pages/.

Where to change things:
- the pages and their order ....................... PAGES below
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

PAGES = [
    st.Page(
        "app_pages/overview.py",
        title="Overview",
        icon=":material/dashboard:",
        help="Is AI worth it? AI spend, hours saved, value captured, net value and return per "
        "AI dollar, with how far the data can be trusted.",
        default=True,
    ),
    st.Page(
        "app_pages/spend.py",
        title="Spend",
        icon=":material/payments:",
        help="What we spend on AI, where, and whether it is growing: by division, month, "
        "service and provider, on billed cost or usage before credits.",
    ),
    st.Page(
        "app_pages/impact.py",
        title="Impact",
        icon=":material/trending_up:",
        help="What AI is changing in the work: hands-on time, rework, elapsed time and volume, "
        "against the baseline or the no-AI group.",
    ),
    st.Page(
        "app_pages/value.py",
        title="Value",
        icon=":material/savings:",
        help="What AI's effect is worth and whether it beats the cost: value captured, net "
        "value, unit economics and outcome values with their ranges.",
    ),
    st.Page(
        "app_pages/evidence.py",
        title="Evidence",
        icon=":material/fact_check:",
        help="Whether the numbers can be trusted: data status per month, allocation coverage, "
        "and where each table's data came from.",
    ),
]


def choose_filters_in_sidebar(tables: dict[str, pd.DataFrame]) -> dashboard_data.Filters:
    """The filters every page shares. Their keys keep each choice when the page changes."""
    st.sidebar.header("Filters")
    months = dashboard_data.months_with_charges(tables)
    first_month, last_month = st.sidebar.select_slider(
        "Months",
        options=months,
        value=dashboard_data.default_range(tables),
        format_func=lambda month: month.strftime("%b %Y"),
        key="filter-months",
        help="Limits spend and usage. Value is always measured over the whole AI period "
        "against the whole baseline, so it does not depend on this range.",
    )
    last_task_month = dashboard_data.months_with_tasks(tables)[-1]
    if last_month > last_task_month:
        st.sidebar.caption(
            f"Months after {last_task_month:%B %Y} hold billing data only: the company's "
            "operations data ends there."
        )

    divisions = tables["divisions"].set_index("division_id")["division_name"]
    division_ids = st.sidebar.pills(
        "Divisions",
        list(divisions.index),
        selection_mode="multi",
        default=list(divisions.index),
        format_func=divisions.get,
        key="filter-divisions",
    )
    use_cases = tables["use_cases"].set_index("use_case_id")["name"]
    use_case_ids = st.sidebar.multiselect(
        "Use cases",
        list(use_cases.index),
        default=list(use_cases.index),
        format_func=lambda use_case_id: f"{use_case_id} {use_cases[use_case_id]}",
        key="filter-use-cases",
        help="Limits the unit economics table and trend on the Value page. Outcome values show "
        "every use case, because deals won are credited across three use cases together.",
    )
    providers = sorted(tables["billing_charges"]["ServiceProviderName"].unique())
    chosen_providers = st.sidebar.pills(
        "Providers",
        providers,
        selection_mode="multi",
        default=providers,
        key="filter-providers",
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
st.set_page_config(page_title="AI value explorer", layout="wide")
page = st.navigation(PAGES, position="top")
st.title(f"AI value explorer: {page.title.lower()}")
try:
    company_tables = dashboard_data.load_company_tables()
except Exception as error:  # noqa: BLE001 - shown in full to the person viewing the dashboard
    logger.exception("Could not read the company's data from PostgreSQL.")
    st.error(f"{type(error).__name__}: {error}", title="Could not read the data from PostgreSQL")
    st.caption(
        "Check DATABASE_URL in .env, that `sunstone db init` has run, and that the company is "
        "loaded (`sunstone example load`)."
    )
    st.stop()
st.session_state["filters"] = choose_filters_in_sidebar(company_tables)
page.run()
