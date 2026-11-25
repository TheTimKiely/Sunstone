"""Value: what is AI's effect worth, and does it beat the cost?"""

import ai_value_metrics as metrics
import dashboard_data
import streamlit as st
import value_calculations
from ai_value_charts import (
    build_cost_per_unit_trend_chart,
    build_credit_split_chart,
    build_outcome_range_chart,
)
from page_sections import (
    PLOTLY_CHART_CONFIG,
    SINGLE_PANEL_CHART_HEIGHT,
    filters_from_sidebar,
    render_panel,
)
from use_case_panels import (
    COST_TYPE_LABEL,
    SEAT_SPLIT_OPTIONS,
    UNIT_ECONOMICS_GROUP_BY_OPTIONS,
    use_case_label,
)

# Evidence levels offered for outcome values; 0.90 is the use cases' own default.
EVIDENCE_LEVEL_OPTIONS = [0.80, 0.85, 0.90, 0.95, 0.99]
DEFAULT_EVIDENCE_LEVEL = 0.90

filters = filters_from_sidebar()
value_tables = dashboard_data.value_tables(filters)
ai_period = value_calculations.ai_period_label(value_tables)

st.caption(
    f"Value over the AI period, {ai_period}, against the whole baseline, whatever months are "
    f"chosen in the sidebar. AI cost is billed cost from {filters.providers_label} over the "
    "same period."
)
settings_row = st.container(horizontal=True)
group_by_label = (
    settings_row.segmented_control(
        "Group by", list(metrics.GROUP_BY_OPTIONS), default="Division", key="value-group-by"
    )
    or "Division"
)
comparison_basis = (
    settings_row.segmented_control(
        "Compare AI-supported work with",
        metrics.COMPARISON_BASIS_OPTIONS,
        default=metrics.COMPARISON_BASIS_OPTIONS[0],
        key="value-comparison-basis",
    )
    or metrics.COMPARISON_BASIS_OPTIONS[0]
)
group_by = metrics.GROUP_BY_OPTIONS[group_by_label]
scope = f"Providers: {filters.providers_label}"
for column, panel in zip(
    st.columns(2),
    [
        metrics.build_value_captured_panel(value_tables, group_by, comparison_basis),
        metrics.build_net_value_panel(value_tables, group_by, comparison_basis),
    ],
    strict=True,
):
    with column:
        render_panel(panel, location="value", chart_height=SINGLE_PANEL_CHART_HEIGHT, scope=scope)

st.subheader("Unit economics")
settings_row = st.container(horizontal=True)
unit_group_by = (
    settings_row.segmented_control(
        "Group by",
        UNIT_ECONOMICS_GROUP_BY_OPTIONS,
        default=UNIT_ECONOMICS_GROUP_BY_OPTIONS[0],
        key="unit-economics-group-by",
    )
    or UNIT_ECONOMICS_GROUP_BY_OPTIONS[0]
)
seat_split_label = (
    settings_row.segmented_control(
        "Split each AI seat's cost",
        list(SEAT_SPLIT_OPTIONS),
        default=list(SEAT_SPLIT_OPTIONS)[0],
        key="unit-economics-seat-split",
        help="An employee's seat serves both use cases of their division. Where request "
        "counts are missing, the equal split is used automatically and labelled.",
    )
    or list(SEAT_SPLIT_OPTIONS)[0]
)
seat_split_method = SEAT_SPLIT_OPTIONS[seat_split_label]
unit_panel, unit_table = dashboard_data.unit_economics(filters, unit_group_by, seat_split_method)
render_panel(
    unit_panel, location="unit-economics", chart_height=SINGLE_PANEL_CHART_HEIGHT, scope=scope
)
with st.container(border=True):
    st.markdown("#### Unit economics by use case")
    st.caption(
        f"Cost per unit is {COST_TYPE_LABEL}, divided by units that met the quality bar, "
        f"{ai_period}. Rework, abandoned work and value-lost work stay in the cost. Without AI "
        "means the no-AI group in the same months. Margin per unit is the headline value per "
        "unit, net of AI cost. Return per AI dollar uses the value view (after the realization "
        f"rate). AI seats split {seat_split_method}. Use cases as chosen in the sidebar."
    )
    chosen_use_cases = use_case_label(value_tables["use_cases"])[list(filters.use_case_ids)]
    unit_table = unit_table[unit_table["Use case"].isin(chosen_use_cases)]
    st.dataframe(
        unit_table,
        hide_index=True,
        column_config={
            "First-pass rate with AI": st.column_config.NumberColumn(format="percent"),
            **{
                column: st.column_config.NumberColumn(format="dollar")
                for column in unit_table.columns
                if column.endswith("(USD)")
            },
            "Return per AI dollar (value view)": st.column_config.NumberColumn(format="%.2f"),
        },
    )
    flagged = unit_table.loc[
        unit_table["Unprofitable only because of the equal split"], "Use case"
    ]
    if len(flagged):
        st.warning(
            "Unprofitable only because of the equal seat split: " + ", ".join(flagged) + "."
        )

with st.container(border=True):
    labels = use_case_label(value_tables["use_cases"])
    chosen_labels = labels[labels.index.isin(filters.use_case_ids)]
    use_case_id = st.selectbox(
        "Use case",
        list(chosen_labels.index),
        format_func=chosen_labels.get,
        key="unit-economics-trend",
    )
    st.markdown(f"#### Cost per unit with and without AI: {labels[use_case_id]}")
    st.caption(
        f"Monthly cost per unit, {COST_TYPE_LABEL}, {ai_period}. Rework is charged to the "
        f"month of the original task. AI seats split {seat_split_method}."
    )
    st.plotly_chart(
        build_cost_per_unit_trend_chart(
            dashboard_data.cost_per_unit_trend(filters, use_case_id, seat_split_method),
            chart_height=SINGLE_PANEL_CHART_HEIGHT - 80,
        ),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        key="unit-economics-trend-chart",
    )

st.subheader("Outcome value")
evidence_level = st.select_slider(
    "Evidence level",
    options=EVIDENCE_LEVEL_OPTIONS,
    value=DEFAULT_EVIDENCE_LEVEL,
    format_func=lambda level: f"{level:.0%}",
    key="outcome-evidence-level",
    help="An outcome value changes the headline only when this share of its likely range is "
    "above zero (added) or below zero (subtracted). Higher is stricter in both directions.",
)
outcomes = dashboard_data.outcome_values(filters, evidence_level)
with st.container(border=True):
    st.markdown("#### Outcome value: likely value and range")
    st.caption(
        "Extra margin from a better outcome (renewals or deals won) against the no-AI group, "
        f"{ai_period}: change in the outcome rate times units times margin per outcome. The "
        f"whisker is the {evidence_level:.0%} range from 2,000 bootstrap resamples. Blue: added "
        "to the headline. Red: subtracted. Red outline: warning flag. Grey: not added. At this "
        "company's small volume, wide ranges are expected. All use cases with an outcome are "
        "shown, because deals won are credited across three of them together."
    )
    st.plotly_chart(
        build_outcome_range_chart(outcomes, chart_height=SINGLE_PANEL_CHART_HEIGHT - 60),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        key="outcome-range-chart",
    )
    st.dataframe(
        outcomes[
            [
                "use_case",
                "credit_method",
                "likely_value_usd",
                "range_low_usd",
                "range_high_usd",
                "included_in_headline",
                "warning_flag",
                "decision_reason",
            ]
        ],
        hide_index=True,
        column_config={
            column: st.column_config.NumberColumn(format="dollar")
            for column in ["likely_value_usd", "range_low_usd", "range_high_usd"]
        },
    )
with st.container(border=True):
    st.markdown("#### Deal won: Shapley split next to the equal split")
    st.caption(
        "The extra margin from deals won, credited to lead qualification, proposals and "
        "follow-ups. Shapley: each use case's added win-rate lift, averaged over every order in "
        "which the three could be switched on. Equal: the same total in three equal parts. "
        f"Margin per won deal, {ai_period}."
    )
    st.plotly_chart(
        build_credit_split_chart(
            outcomes[outcomes["credit_method"] == value_calculations.CREDIT_SHAPLEY],
            chart_height=SINGLE_PANEL_CHART_HEIGHT - 120,
        ),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        key="credit-split-chart",
    )
dashboard_data.show_sql("use_cases", "tasks", "sales_deals", "customer_subscriptions")
