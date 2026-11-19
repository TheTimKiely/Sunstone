import streamlit as st

from workloads.dashboard.allocation_example import example
from workloads.dashboard.allocation_view import allocation_panel, sync_controls
from workloads.dashboard.economics_view import add_data, load_data, settings

st.title("Cost allocation")
with st.sidebar:
    dataset = st.selectbox(
        "Allocation dataset",
        ["Imported data", "Five-department example"],
        key="allocation:dataset",
    )
if dataset == "Five-department example":
    st.warning(
        "Synthetic learning example: $20 of illustrative charges and five distinct tasks. These "
        "records are separate from imported data and never enter the database."
    )
    snapshot = example()
    allocation_panel(snapshot)
else:
    project, period, audits = settings("allocation")
    sync_controls(project, period)
    snapshot = load_data("allocation", project, period, audits)
    allocation_panel(snapshot)
    add_data("allocation", period)
