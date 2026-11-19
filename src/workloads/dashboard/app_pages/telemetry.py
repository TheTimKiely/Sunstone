import streamlit as st

from workloads.dashboard.economics_view import add_data, audit_panel, settings, telemetry_panel

st.title("Telemetry & audits")
project, period, audits = settings("telemetry")
st.caption(f"{period} · {project} · Downloaded Cloud Monitoring evidence")
telemetry_panel(audits)
audit_panel(audits)
add_data("telemetry", period)
