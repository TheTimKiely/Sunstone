"""Evidence: can we trust these numbers? Data status, allocation coverage and provenance."""

import dashboard_data
import pandas as pd
import streamlit as st
from evidence_tab import render_evidence_tab
from page_sections import filters_from_sidebar

from sunstone import metrics as sunstone_metrics

filters = filters_from_sidebar()

# --- Data status and where the money went, for one billing month ---------------------------
months_in_range = pd.date_range(filters.first_month, filters.last_month, freq="MS")
billing_month = st.selectbox(
    "Billing month",
    list(months_in_range),
    index=len(months_in_range) - 1,
    format_func=lambda month: month.strftime("%B %Y"),
    key="evidence-billing-month",
    help="The month to check: its data status, its cost by provider and charge category, and "
    "Bedrock usage measured by CloudWatch.",
)
billing_period = billing_month.strftime("%Y-%m")
rows = [
    # Label each charge by its FOCUS ProviderName, which every source has.
    {**row, "provider_label": row["provider_name"]}
    for row in dashboard_data.load_provider_charges(billing_period)
    if row["provider_name"] in filters.providers
]
if rows:
    currencies = sorted({row["billing_currency"] for row in rows})
    currency = (
        currencies[0]
        if len(currencies) == 1
        else st.selectbox("Billing currency", currencies, key="evidence-currency")
    )
    render_evidence_tab(
        [row for row in rows if row["billing_currency"] == currency], billing_period, currency
    )
else:
    st.info(f"No charges from {filters.providers_label} are loaded for {billing_period}.")

# --- Allocation coverage -------------------------------------------------------------------
with st.container(border=True):
    st.markdown(f"#### Allocation coverage · {filters.range_label}")
    st.caption(
        "How much spend is allocated to a division: by its own tags, by an allocation rule "
        "(src/sunstone/config/allocation_rules.toml), or left Untagged. Usage cost before "
        f"credits, {filters.range_label}, {filters.providers_label}. A share is n/a when "
        "credits or discounts make it meaningless."
    )
    st.dataframe(
        dashboard_data.allocation_coverage(filters),
        hide_index=True,
        column_config={
            **{
                f"{label} share": st.column_config.NumberColumn(format="percent")
                for label in ("Allocated by tag", "Allocated by rule", "Untagged")
            },
            **{
                column: st.column_config.NumberColumn(format="dollar")
                for column in (
                    "Total",
                    "Allocated by tag",
                    "Allocated by rule",
                    "Untagged",
                    "Shared platform (part of rule)",
                )
            },
        },
    )
    st.caption(f"Cost type: {sunstone_metrics.COST_BASIS_USAGE_BEFORE_CREDITS.lower()}.")

# --- Provenance ----------------------------------------------------------------------------
with st.container(border=True):
    st.markdown("#### Where each table's data came from")
    st.caption(
        "For each file most recently loaded into a table: when it was loaded, the step that "
        "made the file (downloaded from a provider, transformed, or generated with a seed), "
        "and the step before that. From sunstone.provenance_events: run `sunstone provenance "
        "load` after loading data to bring it up to date."
    )
    trail = dashboard_data.load_provenance_trail()
    if trail.empty:
        st.info("No provenance events are loaded. Run `sunstone provenance load`.")
    else:
        tables = sorted(trail["loaded_into"].unique())
        chosen_table = st.selectbox("Table", tables, key="evidence-provenance-table")
        st.dataframe(
            trail[trail["loaded_into"] == chosen_table].drop(columns=["loaded_into"]),
            hide_index=True,
        )
    data_as_of = dashboard_data.load_data_as_of()
    st.markdown("##### Last load of each kind of data (UTC)")
    st.dataframe(data_as_of, hide_index=True)
