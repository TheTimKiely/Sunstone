import streamlit as st

from workloads.dashboard.economics_data import AWS
from workloads.dashboard.economics_view import (
    POSTGRESQL_SOURCE,
    add_data,
    application_panel,
    load_data,
    provider_panel,
    provider_scope,
    provider_usage_metrics_panel,
    settings,
    telemetry_panel,
)

st.title("Usage")
project, period, audits = settings("usage")
# Which providers to show. AWS usage is only in PostgreSQL, so it needs PostgreSQL imports.
providers, aws_account_id = provider_scope("usage")
snapshot = load_data("usage", project, period, audits, providers, aws_account_id)
provider_panel(snapshot, "usage")
if AWS in providers and snapshot["source"] == POSTGRESQL_SOURCE:
    st.divider()
    provider_usage_metrics_panel(period)
st.divider()
application_panel(snapshot)
st.divider()
telemetry_panel(audits, compact=True)
add_data("usage", period)
