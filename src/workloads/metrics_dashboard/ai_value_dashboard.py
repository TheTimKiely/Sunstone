"""Streamlit dashboard for exploring AI spend, operational impact and value.

Run it with:
    streamlit run ai_value_dashboard.py

Layout: one tab per panel, plus an "All four" tab with the panels in a 2x2 grid.
Each panel is a bar chart by division or project, with a switchable
"share of the total" chart to its right.

Where to change things:
- which panels exist and what they calculate ... build_panels, and ai_value_metrics.py
- chart types and styling ......................... ai_value_charts.py
- the order of the tabs ........................... PANEL_ORDER
- the arrangement of the grid ..................... OVERVIEW_GRID
- the width of the two charts in a panel .......... BAR_TO_SHARE_CHART_WIDTHS
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
import streamlit as st
from ai_value_charts import (
    SHARE_CHART_BUILDERS,
    build_group_bar_chart,
    build_pie_chart,
    describe_groups_left_out_of_pie,
)
from ai_value_metrics import (
    COMPARISON_BASIS_OPTIONS,
    GROUP_BY_OPTIONS,
    OPERATIONAL_MEASURES,
    SPEND_SCOPE_OPTIONS,
    PanelData,
    build_ai_spend_panel,
    build_net_value_panel,
    build_operational_impact_panel,
    build_value_captured_panel,
    load_input_tables,
)

DATA_DIRECTORY = Path(__file__).resolve().parent / "data"

# Tabs appear in this order, followed by the overview tab.
PANEL_ORDER = ["ai_spend", "operational_impact", "value_captured", "net_value"]
PANEL_TAB_LABELS = {
    "ai_spend": "AI spend",
    "operational_impact": "Operational impact",
    "value_captured": "Value captured",
    "net_value": "Net value",
}
OVERVIEW_TAB_LABEL = "All four"
# Rows of the overview grid. Move the names around to rearrange it.
OVERVIEW_GRID = [
    ["ai_spend", "operational_impact"],
    ["value_captured", "net_value"],
]
BAR_TO_SHARE_CHART_WIDTHS = [3, 2]
SINGLE_PANEL_CHART_HEIGHT = 460
# Plotly's own toolbar (zoom, pan, save as image). Set displayModeBar to True to show it on every chart.
PLOTLY_CHART_CONFIG = {"displayModeBar": False}
OVERVIEW_CHART_HEIGHT = 320


@st.cache_data
def load_cached_input_tables(data_directory: Path) -> dict[str, pd.DataFrame]:
    return load_input_tables(data_directory)


def choose_settings_in_sidebar() -> dict[str, str]:
    """The settings that apply to every panel, so the tabs and the overview always agree."""
    st.sidebar.header("View settings")
    settings = {
        "group_by": st.sidebar.radio("Group by", list(GROUP_BY_OPTIONS), horizontal=True),
        "spend_scope": st.sidebar.radio("AI spend includes", SPEND_SCOPE_OPTIONS),
        "operational_measure": st.sidebar.radio("Operational measure", list(OPERATIONAL_MEASURES)),
        "comparison_basis": st.sidebar.radio(
            "Compare AI-supported work with",
            COMPARISON_BASIS_OPTIONS,
            help="Holdout: the 20% of work in the same months that got no AI support. "
            "Baseline: the six months before AI was introduced.",
        ),
    }
    st.sidebar.caption("All panels cover the AI period, May to October 2026.")
    return settings


def build_panels(
    tables: dict[str, pd.DataFrame], settings: dict[str, str]
) -> dict[str, PanelData]:
    group_by = GROUP_BY_OPTIONS[settings["group_by"]]
    panels = [
        build_ai_spend_panel(tables, group_by, settings["spend_scope"]),
        build_operational_impact_panel(
            tables, group_by, settings["operational_measure"], settings["comparison_basis"]
        ),
        build_value_captured_panel(tables, group_by, settings["comparison_basis"]),
        build_net_value_panel(tables, group_by, settings["comparison_basis"]),
    ]
    return {panel.panel_id: panel for panel in panels}


def render_panel(panel: PanelData, location: str, chart_height: int) -> None:
    """Draw one panel: the bar chart, the switchable share chart beside it, and the numbers underneath.

    `location` says where the panel is drawn ("tab" or "overview"). It keeps the controls of the
    same panel in two places independent of each other.
    """
    widget_key = f"{location}-{panel.panel_id}"
    with st.container(border=True):
        st.markdown(f"#### {panel.title}")
        st.caption(panel.description)
        bar_chart_column, share_chart_column = st.columns(BAR_TO_SHARE_CHART_WIDTHS)
        bar_chart_column.plotly_chart(
            build_group_bar_chart(panel, chart_height),
            theme=None,
            config=PLOTLY_CHART_CONFIG,
            key=f"{widget_key}-bar-chart",
        )
        with share_chart_column:
            share_chart_area = st.container()  # reserved so the chart sits above its radio button
            share_chart_type = st.radio(
                "Show the total as",
                list(SHARE_CHART_BUILDERS),
                horizontal=True,
                key=f"{widget_key}-share-chart-type",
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


def render_dashboard() -> None:
    st.set_page_config(page_title="AI value explorer", layout="wide")
    st.title("AI value explorer")
    tables = load_cached_input_tables(DATA_DIRECTORY)
    panels = build_panels(tables, choose_settings_in_sidebar())

    tab_labels = [PANEL_TAB_LABELS[panel_id] for panel_id in PANEL_ORDER] + [OVERVIEW_TAB_LABEL]
    *panel_tabs, overview_tab = st.tabs(tab_labels)
    for panel_tab, panel_id in zip(panel_tabs, PANEL_ORDER, strict=True):
        with panel_tab:
            render_panel(panels[panel_id], location="tab", chart_height=SINGLE_PANEL_CHART_HEIGHT)
    with overview_tab:
        for grid_row in OVERVIEW_GRID:
            for grid_column, panel_id in zip(st.columns(len(grid_row)), grid_row, strict=True):
                with grid_column:
                    render_panel(
                        panels[panel_id], location="overview", chart_height=OVERVIEW_CHART_HEIGHT
                    )


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    render_dashboard()
