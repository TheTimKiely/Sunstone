"""Sunstone implementer dashboard: runs, usage, billing, and telemetry."""

import sys
from pathlib import Path

import streamlit as st

SRC_ROOT = Path(__file__).resolve().parents[2]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

# DATA FLOW step 9 (both): the dashboard starts here (scripts/run_dashboard.bat). The Billing
# page is app_pages/billing.py, which calls economics_view.load_data.
st.set_page_config(
    page_title="Workload Inspector · Sunstone",
    page_icon=":material/account_tree:",
    layout="wide",
    initial_sidebar_state="expanded",
)
st.navigation(
    [
        st.Page("app_pages/runs.py", title="Runs", icon=":material/account_tree:", default=True),
        st.Page(
            "app_pages/usage.py", title="Usage", icon=":material/query_stats:", url_path="usage"
        ),
        st.Page(
            "app_pages/billing.py", title="Billing", icon=":material/payments:", url_path="billing"
        ),
        st.Page(
            "app_pages/estimates.py",
            title="Cost estimates",
            icon=":material/calculate:",
            url_path="estimates",
        ),
        st.Page(
            "app_pages/allocation.py",
            title="Allocation",
            icon=":material/account_tree:",
            url_path="allocation",
        ),
        st.Page(
            "app_pages/telemetry.py",
            title="Telemetry",
            icon=":material/monitoring:",
            url_path="telemetry",
        ),
    ],
    position="top",
).run()
