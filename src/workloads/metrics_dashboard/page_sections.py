"""Sections that more than one page of the AI value explorer draws.

Each section lays out results from the calculation modules (ai_value_metrics.py,
use_case_panels.py, value_calculations.py) and draws charts from ai_value_charts.py. Nothing
here calculates a figure.
"""

from __future__ import annotations

import streamlit as st
from ai_value_charts import (
    SHARE_CHART_BUILDERS,
    build_group_bar_chart,
    build_pie_chart,
    describe_groups_left_out_of_pie,
)
from ai_value_metrics import PanelData
from dashboard_data import Filters

BAR_TO_SHARE_CHART_WIDTHS = [3, 2]
SINGLE_PANEL_CHART_HEIGHT = 460
OVERVIEW_CHART_HEIGHT = 320
# Plotly's own toolbar (zoom, pan, save as image). Set displayModeBar to True to show it.
PLOTLY_CHART_CONFIG = {"displayModeBar": False}


def filters_from_sidebar() -> Filters:
    """The filters the sidebar set on this run (see ai_value_dashboard.py)."""
    return st.session_state["filters"]


def render_panel(panel: PanelData, location: str, chart_height: int, scope: str) -> None:
    """One panel: the bar chart, a switchable share chart beside it, and the numbers underneath.

    scope names what the panel covers, such as "Billed cost, May to October 2026, AWS and
    Google Cloud", and is shown under the title. location keeps the controls of the same
    panel drawn on two pages independent of each other.
    """
    widget_key = f"{location}-{panel.panel_id}"
    with st.container(border=True):
        st.markdown(f"#### {panel.title}")
        st.caption(f"{scope}. {panel.description}")
        bar_chart_column, share_chart_column = st.columns(BAR_TO_SHARE_CHART_WIDTHS)
        bar_chart_column.plotly_chart(
            build_group_bar_chart(panel, chart_height),
            theme=None,
            config=PLOTLY_CHART_CONFIG,
            key=f"{widget_key}-bar-chart",
        )
        with share_chart_column:
            share_chart_area = st.container()  # reserved so the chart sits above its control
            share_chart_type = (
                st.segmented_control(
                    "Show the total as",
                    list(SHARE_CHART_BUILDERS),
                    default=list(SHARE_CHART_BUILDERS)[0],
                    key=f"{widget_key}-share-chart-type",
                )
                or list(SHARE_CHART_BUILDERS)[0]
            )
            build_share_chart = SHARE_CHART_BUILDERS[share_chart_type]
            share_chart_area.plotly_chart(
                build_share_chart(panel, chart_height),
                theme=None,
                config=PLOTLY_CHART_CONFIG,
                key=f"{widget_key}-share-chart",
            )
            if build_share_chart is build_pie_chart and (
                left_out := describe_groups_left_out_of_pie(panel)
            ):
                st.caption(left_out)
        with st.expander("Show the numbers"):
            st.dataframe(panel.amounts_by_group.drop(columns=["bar_label"]), hide_index=True)
