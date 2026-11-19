import streamlit as st
from workloads.dashboard.economics_view import (
    settings,
    load_data,
    add_data,
    provider_panel,
    application_panel,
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
