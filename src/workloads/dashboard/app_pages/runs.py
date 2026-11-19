"""Recorded run inspector."""

import os
from pathlib import Path

import streamlit as st

from workloads.dashboard.data import DEFAULT_RUNS_ROOT, discover_runs, run_label
from workloads.dashboard.run_view import render_run

with st.sidebar:
    st.title("Workload Inspector")
    with st.expander("Settings"):
        root_value = st.text_input(
            "Runs directory",
            value=os.getenv("SUNSTONE_RUNS_DIR", str(DEFAULT_RUNS_ROOT)),
            key="runs_root",
        )
        auto_refresh = st.toggle("Refresh selected run every 5 s", value=True, key="auto_refresh")
        st.caption("Refresh reads local records. Cloud reads require an explicit button click.")
    root = Path(root_value).expanduser()
    search = st.text_input("Find a run", placeholder="Run ID or status…", key="run_search")
    st.button("Refresh run list", icon=":material/refresh:", width="stretch", key="refresh_runs")
    snapshots = discover_runs(root)
    matching = [
        run
        for run in snapshots
        if search.casefold() in (run.run_id + " " + run.status + " " + run_label(run)).casefold()
    ]
    st.caption(f"{len(matching)} runs · UTC · newest first")
    choices = [run.directory.name for run in matching]
    lookup = {run.directory.name: run for run in matching}
    if choices:
        if st.session_state.get("selected_run") not in choices:
            st.session_state["selected_run"] = choices[0]
        selection = st.radio(
            "Runs",
            choices,
            key="selected_run",
            label_visibility="collapsed",
            format_func=lambda name: run_label(lookup[name]),
        )
    else:
        selection = None

st.title("Document processing")
st.caption("Follow the content, inspect the API calls, and verify the data that reached GCP.")
with st.container(horizontal=True):
    st.page_link(
        "app_pages/usage.py", label="Usage and imported requests", icon=":material/query_stats:"
    )
    st.page_link(
        "app_pages/billing.py", label="Provider costs and billing", icon=":material/payments:"
    )
    st.page_link(
        "app_pages/telemetry.py",
        label="Telemetry and ingestion audits",
        icon=":material/monitoring:",
    )
if selection is None:
    st.info(
        "No runs match your search."
        if snapshots
        else "No recorded runs yet. Run the GCP workload, then refresh the run list."
    )
    st.code(
        "python src/workloads/gcp/gcp_ai_workload.py --execute --documents 1",
        language="powershell",
    )
else:
    selected_directory = lookup[selection].directory

    @st.fragment(run_every=5 if auto_refresh else None)
    def selected_run_view() -> None:
        render_run(selected_directory)

    selected_run_view()
