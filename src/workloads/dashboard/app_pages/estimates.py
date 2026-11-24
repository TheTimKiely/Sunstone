import streamlit as st

from workloads.dashboard.economics_view import load_data, settings
from workloads.dashboard.pricing_view import estimates_panel

st.title("Cost estimates")
project, period, audits = settings("estimates")
snapshot = load_data("estimates", project, period, audits)
with st.sidebar:
    scope = st.segmented_control(
        "Estimate scope",
        ["AI model calls", "Provider usage"],
        default="AI model calls",
        key="estimates:scope",
    )
estimates_panel(snapshot, project, period, "estimates", tokens=scope == "AI model calls")
with st.expander("Retrieve or refresh prices", expanded=False):
    st.code(f"sunstone pricing sync gcp --billing-period {period}", language="powershell")
    st.caption(
        "Public GCP rates, not account-specific negotiated prices. After retrieval, click Refresh "
        "data. Tiered meters needing account-level aggregation remain unpriced."
    )
