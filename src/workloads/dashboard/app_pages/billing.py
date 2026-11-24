import streamlit as st

from workloads.dashboard.economics_data import GOOGLE_CLOUD
from workloads.dashboard.economics_view import (
    add_data,
    billing_scope,
    load_data,
    provider_panel,
    settings,
)
from workloads.dashboard.pricing_view import estimates_panel

st.title("Billing")
project, period, audits = settings("billing")
# Which providers to show (Google Cloud, AWS, or both), and optionally one AWS account.
providers, aws_account_id = billing_scope("billing")
snapshot = load_data("billing", project, period, audits, providers, aws_account_id)
provider_panel(snapshot, "billing")
if GOOGLE_CLOUD in providers:
    # Price estimates use Google Cloud's public price catalogue, so they get only its rows.
    google_cloud_costs = [row for row in snapshot["costs"] if row["provider"] == GOOGLE_CLOUD]
    estimates_panel(
        {**snapshot, "costs": google_cloud_costs}, project, period, "billing", tokens=False
    )
add_data("billing", period)
