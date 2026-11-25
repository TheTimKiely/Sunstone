"""Spend: what we spend on AI, where, and whether it is growing."""

import ai_value_metrics as metrics
import dashboard_data
import plotly.express as px
import streamlit as st
from page_sections import (
    PLOTLY_CHART_CONFIG,
    SINGLE_PANEL_CHART_HEIGHT,
    filters_from_sidebar,
    render_panel,
)

filters = filters_from_sidebar()
spend_tables = dashboard_data.spend_tables(filters)
charges = spend_tables["billing_charges"]

settings_row = st.container(horizontal=True)
group_by_label = (
    settings_row.segmented_control(
        "Group by", list(metrics.GROUP_BY_OPTIONS), default="Division", key="spend-group-by"
    )
    or "Division"
)
spend_scope = (
    settings_row.segmented_control(
        "Spend includes",
        metrics.SPEND_SCOPE_OPTIONS,
        default=metrics.SPEND_SCOPE_OPTIONS[0],
        key="spend-scope",
    )
    or metrics.SPEND_SCOPE_OPTIONS[0]
)
cost_basis = (
    settings_row.segmented_control(
        "Cost basis for the monthly and service views",
        dashboard_data.COST_BASIS_OPTIONS,
        default=dashboard_data.COST_BASIS_OPTIONS[0],
        key="spend-cost-basis",
        help=dashboard_data.COST_BASIS_HELP,
    )
    or dashboard_data.COST_BASIS_OPTIONS[0]
)
group_by = metrics.GROUP_BY_OPTIONS[group_by_label]

# The spend panel counts the months of the AI period that fall in the chosen range.
render_panel(
    metrics.build_ai_spend_panel(spend_tables, group_by, spend_scope),
    location="spend",
    chart_height=SINGLE_PANEL_CHART_HEIGHT,
    scope=f"Billed cost, the AI-period months within {filters.range_label}, "
    f"{filters.providers_label}. Charges with no division tag or allocation rule are Untagged",
)

st.subheader(f"Spend by month: AI and other cloud, {filters.range_label}")
st.caption(f"{cost_basis}, {filters.range_label}, {filters.providers_label}.")
monthly = dashboard_data.monthly_spend(charges, cost_basis)
st.plotly_chart(
    px.bar(
        monthly,
        x="Month",
        y="Amount (USD)",
        color="Provider",
        pattern_shape="Kind",
        height=SINGLE_PANEL_CHART_HEIGHT,
    ).update_layout(xaxis_title=None, yaxis_tickformat="$,.0f", legend_title=None),
    config=PLOTLY_CHART_CONFIG,
    key="spend-monthly",
)

st.subheader(f"Spend by service, {filters.range_label}")
st.caption(
    f"{cost_basis} per FOCUS ProviderName and ServiceName, {filters.range_label}, "
    f"{filters.providers_label}. AI: the service counts as AI (sunstone/ai_services.py)."
)
st.dataframe(
    dashboard_data.spend_by_service(charges, cost_basis),
    hide_index=True,
    column_config={"Amount (USD)": st.column_config.NumberColumn(format="dollar")},
)

with st.expander(f"The charges behind this page ({len(charges):,} rows)"):
    st.dataframe(charges, hide_index=True)
dashboard_data.show_sql("billing_charges")
