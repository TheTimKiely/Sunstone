"""AI spend: what we get for it. The dashboard that answers five plain questions about AI
spend (docs/dashboard_five_questions_plan.md).

Run it with scripts/run_ai_value_explorer.bat, or:
    streamlit run src/workloads/metrics_dashboard/ai_value_dashboard.py

Every figure comes from PostgreSQL. Load the data first:
    sunstone example advance                            (the company, up to last week)
    sunstone billing download aws / gcp                 (your real cloud bills)
    sunstone allocation load-rules                      (which division each charge belongs to)

This file is the entry point: it sets up the pages, checks that the data can be read, then
runs the chosen page from app_pages/.

Where to change things:
- the pages and their order ....................... PAGES below
- the words of each answer ........................ answers.py
- how each figure is calculated ................... src/sunstone/metric_core/value_calculations.py
                                                     (spend: ai_value_metrics.py)
- the words of the Contracts page ................. contracts_in_words.py
- what the Spend page's filters do ................ app_pages/spend.py, dashboard_data.py
- chart types and styling ......................... ai_value_charts.py
"""

from __future__ import annotations

import logging

import dashboard_data
import streamlit as st

from sunstone import company_tables, db
from sunstone.config import Settings, title_for_install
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
# The pages that answer what AI does for the company: they need its operations data.
PAGES_THAT_NEED_OPERATIONS_DATA = ("Summary", "Use cases", "Sales and renewals")
PAGES = [
    SUMMARY,
    st.Page(
        "app_pages/spend.py",
        title="Spend",
        icon=":material/payments:",
        help="Question 1 in detail: what we spend on AI, where, and whether it is growing, by "
        "division, month, service and provider. The only page with filters.",
    ),
    st.Page(
        "app_pages/use_cases.py",
        title="Use cases",
        icon=":material/table_rows:",
        help="Questions 2 and 3 in detail: one row per AI use case, with its savings, AI "
        "spend, verdict and how sure we are, and its cost per piece of work by month.",
    ),
    st.Page(
        "app_pages/sales_and_renewals.py",
        title="Sales and renewals",
        icon=":material/handshake:",
        help="Question 5 in detail: renewals and deals won, each group's size and rate, the "
        "range of the answer, and its margin in dollars.",
    ),
    st.Page(
        "app_pages/contracts.py",
        title="Contracts",
        icon=":material/contract:",
        help="What your vendors' contracts say you pay, and when they end. A model reads each "
        "contract, and you check it against the contract's own words and approve it.",
    ),
    st.Page(
        "app_pages/how_we_worked_this_out.py",
        title="How we worked this out",
        icon=":material/fact_check:",
        help="The rules behind every answer in plain words, and where the data comes from: "
        "data status per billing month, allocation coverage, provenance, tables and SQL.",
    ),
]


@st.cache_resource
def start_logging() -> None:
    """Log to the console (INFO) and logs/sunstone.log (DEBUG), once per server process."""
    configure_logging(Settings.from_env().log_dir)


@st.cache_resource(ttl="5m")
def pending_migrations_warning() -> str | None:
    """A warning naming the SQL files the database has not applied, or None. Checked when
    the dashboard starts, then again at most every five minutes, so it clears soon after
    `sunstone db init`."""
    return db.pending_migrations_warning(db.check_for_pending_migrations())


start_logging()
title = title_for_install(APP_TITLE, Settings.from_env().install_name)
st.set_page_config(page_title=title, layout="wide")
page = st.navigation(PAGES, position="top")
st.title(title)
if page.title != SUMMARY.title:
    st.header(page.title)
try:
    dashboard_data.load_company_tables()
except Exception as error:  # noqa: BLE001 - shown in full to the person viewing the dashboard
    logger.exception("Could not read the company's data from PostgreSQL.")
    st.error(f"{type(error).__name__}: {error}", title="Could not read the data from PostgreSQL")
    st.caption(
        "Check DATABASE_URL in the install's .env, that `sunstone db init` has run, and that "
        "the company is loaded (`sunstone example advance`)."
    )
    st.stop()
if warning := pending_migrations_warning():
    st.warning(warning, icon=":material/database:")
if page.title in PAGES_THAT_NEED_OPERATIONS_DATA and not company_tables.has_operations_data(
    dashboard_data.load_company_tables()
):
    st.info(
        f"{dashboard_data.NO_OPERATIONS_DATA} The Spend page shows what the bills say, and How "
        "we worked this out shows where they come from.",
        icon=":material/info:",
    )
    st.stop()
page.run()
