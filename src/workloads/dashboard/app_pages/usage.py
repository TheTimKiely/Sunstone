import streamlit as st

from workloads.dashboard.economics_view import (
    add_data,
    application_panel,
    load_data,
    provider_panel,
    settings,
    telemetry_panel,
)

st.title("Usage")
project, period, audits = settings("usage")
snapshot = load_data("usage", project, period, audits)
provider_panel(snapshot, "usage")
st.divider()
application_panel(snapshot)
st.divider()
telemetry_panel(audits, compact=True)
add_data("usage", period)
