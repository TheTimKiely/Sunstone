import streamlit as st

from workloads.dashboard.economics_view import add_data, load_data, provider_panel, settings
from workloads.dashboard.pricing_view import estimates_panel

st.title("Billing")
project, period, audits = settings("billing")
snapshot = load_data("billing", project, period, audits)
provider_panel(snapshot, "billing")
estimates_panel(snapshot, project, period, "billing", tokens=False)
add_data("billing", period)
