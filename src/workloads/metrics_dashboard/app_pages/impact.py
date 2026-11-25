"""Impact: what is AI changing in the work?"""

import ai_value_metrics as metrics
import dashboard_data
import streamlit as st
import value_calculations
from page_sections import SINGLE_PANEL_CHART_HEIGHT, filters_from_sidebar, render_panel

filters = filters_from_sidebar()
value_tables = dashboard_data.value_tables(filters)
ai_period = value_calculations.ai_period_label(value_tables)

settings_row = st.container(horizontal=True)
group_by_label = (
    settings_row.segmented_control(
        "Group by", list(metrics.GROUP_BY_OPTIONS), default="Division", key="impact-group-by"
    )
    or "Division"
)
measure = settings_row.segmented_control(
    "Measure",
    list(metrics.OPERATIONAL_MEASURES),
    default=next(iter(metrics.OPERATIONAL_MEASURES)),
    key="impact-measure",
) or next(iter(metrics.OPERATIONAL_MEASURES))
comparison_basis = (
    settings_row.segmented_control(
        "Compare AI-supported work with",
        metrics.COMPARISON_BASIS_OPTIONS,
        default=metrics.COMPARISON_BASIS_OPTIONS[0],
        key="impact-comparison-basis",
        help="Holdout: the work in the same months that got no AI support. Baseline: the "
        "months before AI was introduced.",
    )
    or metrics.COMPARISON_BASIS_OPTIONS[0]
)

st.caption(
    f"Measured from the tasks in the company's work systems over the AI period, {ai_period}, "
    "whatever months are chosen in the sidebar: each use case is compared with its whole "
    "baseline. No cost type: these are hours, counts and rates, not money."
)
render_panel(
    metrics.build_operational_impact_panel(
        value_tables, metrics.GROUP_BY_OPTIONS[group_by_label], measure, comparison_basis
    ),
    location="impact",
    chart_height=SINGLE_PANEL_CHART_HEIGHT,
    scope=f"Tasks, AI period {ai_period}",
)
with st.expander(f"The tasks behind this page ({len(value_tables['tasks']):,} rows)"):
    st.dataframe(value_tables["tasks"], hide_index=True)
dashboard_data.show_sql("tasks", "measurement_periods")
