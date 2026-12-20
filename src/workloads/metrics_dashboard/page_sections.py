"""Sections and settings the dashboard's pages share.

render_panel lays out a panel from ai_value_metrics.py with charts from ai_value_charts.py.
Nothing here calculates a figure.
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

BAR_TO_SHARE_CHART_WIDTHS = [3, 2]
SINGLE_PANEL_CHART_HEIGHT = 460
# Plotly's own toolbar (zoom, pan, save as image). Set displayModeBar to True to show it.
PLOTLY_CHART_CONFIG = {"displayModeBar": False}


def render_panel(
    panel: PanelData, location: str, chart_height: int, scope: str, click_hint: str
) -> str | None:
    """One panel: the bar chart, a switchable share chart beside it, and the numbers underneath.
    Returns the group whose bar the user clicked, or None when no bar is selected.

    scope names what the panel covers, such as "Billed cost, May to October 2026, AWS and
    Google Cloud", and is shown under the title. click_hint, shown under the bar chart, says
    what clicking a bar opens. location keeps the controls of the same panel drawn on two
    pages independent of each other.
    """
    widget_key = f"{location}-{panel.panel_id}"
    with st.container(border=True):
        st.markdown(f"#### {panel.title}")
        st.caption(f"{scope}. {panel.description}")
        bar_chart_column, share_chart_column = st.columns(BAR_TO_SHARE_CHART_WIDTHS)
        click = bar_chart_column.plotly_chart(
            build_group_bar_chart(panel, chart_height),
            theme=None,
            config=PLOTLY_CHART_CONFIG,
            key=f"{widget_key}-bar-chart",
            on_select="rerun",
            selection_mode="points",
        )
        bar_chart_column.caption(click_hint)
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
    return clicked_group(click.selection.points, panel)


def clicked_provider(points: list[dict], providers: list[str]) -> str | None:
    """The provider of the clicked bar of a chart whose bars carry their provider as the first
    item of their customdata, such as the Spend page's monthly chart. A click left over from
    before the provider filter changed names a provider no longer shown, so it counts as no
    click."""
    if not points:
        return None
    provider = points[0]["customdata"][0]
    return provider if provider in providers else None


def clicked_group(points: list[dict], panel: PanelData) -> str | None:
    """The group of the clicked bar. Each bar carries its group's name as the first item of its
    customdata (build_group_bar_chart). A click left over from before the groups changed (from
    division to project, or another filter) names a group no longer shown, so it counts as no
    click."""
    if not points:
        return None
    group = points[0]["customdata"][0]
    return group if group in set(panel.amounts_by_group["group"]) else None
