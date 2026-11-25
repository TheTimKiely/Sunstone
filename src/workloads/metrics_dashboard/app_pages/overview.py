"""Overview: is AI worth it, and how far can the numbers be trusted?"""

import ai_value_metrics as metrics
import dashboard_data
import plotly.express as px
import streamlit as st
import value_calculations
from page_sections import (
    OVERVIEW_CHART_HEIGHT,
    PLOTLY_CHART_CONFIG,
    filters_from_sidebar,
    render_panel,
)

from sunstone import metrics as sunstone_metrics

filters = filters_from_sidebar()
value_tables = dashboard_data.value_tables(filters)
spend_tables = dashboard_data.spend_tables(filters)
ai_period = value_calculations.ai_period_label(value_tables)

settings_row = st.container(horizontal=True)
group_by_label = (
    settings_row.segmented_control(
        "Group by",
        list(metrics.GROUP_BY_OPTIONS),
        default="Division",
        key="overview-group-by",
    )
    or "Division"
)
comparison_basis = (
    settings_row.segmented_control(
        "Compare AI-supported work with",
        metrics.COMPARISON_BASIS_OPTIONS,
        default=metrics.COMPARISON_BASIS_OPTIONS[0],
        key="overview-comparison-basis",
        help="Holdout: the work in the same months that got no AI support. Baseline: the months "
        "before AI was introduced.",
    )
    or metrics.COMPARISON_BASIS_OPTIONS[0]
)
group_by = metrics.GROUP_BY_OPTIONS[group_by_label]
hands_on_time = next(iter(metrics.OPERATIONAL_MEASURES))  # the first measure: hours saved

panels = {
    "ai_spend": metrics.build_ai_spend_panel(value_tables, group_by, metrics.SPEND_SCOPE_AI_ONLY),
    "operational_impact": metrics.build_operational_impact_panel(
        value_tables, group_by, hands_on_time, comparison_basis
    ),
    "value_captured": metrics.build_value_captured_panel(value_tables, group_by, comparison_basis),
    "net_value": metrics.build_net_value_panel(value_tables, group_by, comparison_basis),
}
totals = {panel_id: panel.amounts_by_group["amount"].sum() for panel_id, panel in panels.items()}

st.subheader("The answer, for the AI period")
st.caption(
    f"AI period {ai_period}, for the chosen divisions and {filters.providers_label}. AI spend "
    "is billed cost of AI seats and AI usage. Value is measured against "
    f"{comparison_basis[0].lower() + comparison_basis[1:]}, over the whole AI period whatever months are chosen."
)
with st.container(horizontal=True):
    st.metric("AI spend (billed cost)", f"${totals['ai_spend']:,.0f}", border=True)
    st.metric("Hands-on hours saved", f"{totals['operational_impact']:,.0f}", border=True)
    st.metric("Value captured", f"${totals['value_captured']:,.0f}", border=True)
    st.metric("Net value", f"${totals['net_value']:,.0f}", border=True)
    return_per_ai_dollar = (
        totals["value_captured"] / totals["ai_spend"] if totals["ai_spend"] else None
    )
    st.metric(
        "Value captured per AI dollar",
        f"{return_per_ai_dollar:,.2f}" if return_per_ai_dollar is not None else "n/a",
        border=True,
        help="Value captured divided by AI spend (billed cost of seats and usage).",
    )

st.subheader("Can we trust it?")
data_as_of = dashboard_data.load_data_as_of()
coverage = {row["Provider"]: row for row in dashboard_data.allocation_coverage(filters)}
all_providers = coverage.get(sunstone_metrics.ALL_PROVIDERS)
with st.container(horizontal=True):
    last_loaded = data_as_of["last_loaded_at"].max() if len(data_as_of) else None
    st.metric(
        "Data as of (UTC)",
        last_loaded.strftime("%Y-%m-%d %H:%M") if last_loaded is not None else "Nothing loaded",
        border=True,
        help="The latest load of any data. The Evidence page shows each source.",
    )
    if all_providers is not None:
        for label in ("Allocated by tag", "Allocated by rule", "Untagged"):
            share = all_providers[f"{label} share"]
            st.metric(
                f"{label} ({filters.range_label})",
                f"{share:.1%}" if share is not None else "n/a",
                border=True,
                help="Share of usage cost before credits, so credits do not hide it. n/a "
                "when credits or discounts make a share meaningless.",
            )
    st.metric("Providers", str(len(filters.providers)), border=True, help=filters.providers_label)

st.subheader(f"AI spend by month, {filters.range_label}")
monthly = dashboard_data.monthly_spend(
    spend_tables["billing_charges"], sunstone_metrics.COST_BASIS_BILLED
)
monthly_ai = monthly[monthly["Kind"] == dashboard_data.AI_SPEND]
st.caption(
    f"Billed cost of AI seats and AI usage, {filters.range_label}, {filters.providers_label}."
)
st.plotly_chart(
    px.bar(
        monthly_ai,
        x="Month",
        y="Amount (USD)",
        color="Provider",
        height=OVERVIEW_CHART_HEIGHT,
    ).update_layout(xaxis_title=None, yaxis_tickformat="$,.0f", legend_title=None),
    config=PLOTLY_CHART_CONFIG,
    key="overview-monthly-ai-spend",
)

st.subheader(f"By {group_by.label.lower()}")
scope = f"Providers: {filters.providers_label}"
for row in (["ai_spend", "operational_impact"], ["value_captured", "net_value"]):
    for column, panel_id in zip(st.columns(len(row)), row, strict=True):
        with column:
            render_panel(
                panels[panel_id],
                location="overview",
                chart_height=OVERVIEW_CHART_HEIGHT,
                scope=scope,
            )
dashboard_data.show_sql("billing_charges", "tasks", "measurement_periods")
