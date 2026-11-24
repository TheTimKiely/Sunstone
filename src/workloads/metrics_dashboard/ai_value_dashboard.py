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

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import streamlit as st
from ai_value_charts import (
    SHARE_CHART_BUILDERS,
    build_cost_per_unit_trend_chart,
    build_credit_split_chart,
    build_group_bar_chart,
    build_outcome_range_chart,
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
from evidence_tab import render_evidence_tab
from real_data_panels import (
    COST_BASIS_OPTIONS,
    DATA_OPTIONS,
    DATA_REAL,
    NEEDS_BUSINESS_DATA,
    REAL_GROUP_BY_OPTIONS,
    REAL_SPEND_SCOPE_OPTIONS,
    build_real_spend_panel,
)
from use_case_panels import (
    AI_PERIOD_LABEL,
    COST_TYPE_LABEL,
    SEAT_SPLIT_OPTIONS,
    UNIT_ECONOMICS_GROUP_BY_OPTIONS,
    build_unit_economics_panel,
    cost_per_unit_trend,
    outcome_value_table,
    unit_economics_table,
    use_case_label,
)
from value_calculations import CREDIT_SHAPLEY

from sunstone import reporting

DATA_DIRECTORY = Path(__file__).resolve().parent / "data"
UNIT_ECONOMICS_TAB_LABEL = "Unit economics"
OUTCOME_VALUE_TAB_LABEL = "Outcome value"
EVIDENCE_TAB_LABEL = "Data and evidence"  # the real-data view's details, beneath the headline
# Evidence levels offered in the outcome value tab; 0.90 is the default from use_cases.csv.
EVIDENCE_LEVEL_OPTIONS = [0.80, 0.85, 0.90, 0.95, 0.99]
DEFAULT_EVIDENCE_LEVEL = 0.90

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


@st.cache_data
def load_generation_summary(data_directory: Path) -> dict:
    return json.loads((data_directory / "generation_summary.json").read_text(encoding="utf-8"))


@st.cache_data
def cached_unit_economics(data_directory: Path, group_by: str, seat_split_method: str):
    tables = load_cached_input_tables(data_directory)
    return (
        build_unit_economics_panel(tables, group_by, seat_split_method),
        unit_economics_table(tables, seat_split_method),
    )


@st.cache_data
def cached_cost_per_unit_trend(
    data_directory: Path, use_case_id: str, seat_split_method: str
) -> pd.DataFrame:
    return cost_per_unit_trend(
        load_cached_input_tables(data_directory), use_case_id, seat_split_method
    )


@st.cache_data
def cached_outcome_values(data_directory: Path, evidence_level: float) -> pd.DataFrame:
    return outcome_value_table(load_cached_input_tables(data_directory), evidence_level)


def render_unit_economics_tab(tables: dict[str, pd.DataFrame]) -> None:
    """Cost per unit with and without AI, first-pass rate, margin per unit and cost avoided."""
    group_column, seat_column = st.columns(2)
    group_by = group_column.radio(
        "Group by", UNIT_ECONOMICS_GROUP_BY_OPTIONS, horizontal=True, key="unit-economics-group-by"
    )
    seat_split_label = seat_column.radio(
        "Split each AI seat's cost",
        list(SEAT_SPLIT_OPTIONS),
        key="unit-economics-seat-split",
        help="An employee's seat serves both use cases of their division. Where request counts "
        "are missing, the equal split is used automatically and labelled.",
    )
    seat_split_method = SEAT_SPLIT_OPTIONS[seat_split_label]
    panel, table = cached_unit_economics(DATA_DIRECTORY, group_by, seat_split_method)
    render_panel(panel, location="unit-economics", chart_height=SINGLE_PANEL_CHART_HEIGHT)

    with st.container(border=True):
        st.markdown("#### Unit economics by use case")
        st.caption(
            f"Cost per unit is {COST_TYPE_LABEL}, divided by units that met the quality bar. "
            "Rework, abandoned work and value-lost work stay in the cost. Without AI means the "
            f"no-AI group in the same months, {AI_PERIOD_LABEL}. Margin per unit is the headline "
            "value per unit, net of AI cost. Return per AI dollar uses the value view (after the "
            f"realization rate). AI seats split {seat_split_method}."
        )
        st.dataframe(
            table,
            hide_index=True,
            column_config={
                "First-pass rate with AI": st.column_config.NumberColumn(format="percent"),
                **{
                    column: st.column_config.NumberColumn(format="dollar")
                    for column in table.columns
                    if column.endswith("(USD)")
                },
                "Return per AI dollar (value view)": st.column_config.NumberColumn(format="%.2f"),
            },
        )
        flagged = table.loc[table["Unprofitable only because of the equal split"], "Use case"]
        if len(flagged):
            st.warning(
                "Unprofitable only because of the equal seat split: " + ", ".join(flagged) + "."
            )

    with st.container(border=True):
        labels = use_case_label(tables["use_cases"])
        use_case_id = st.selectbox(
            "Use case", list(labels.index), format_func=labels.get, key="unit-economics-trend"
        )
        st.markdown(f"#### Cost per unit with and without AI: {labels[use_case_id]}")
        st.caption(
            f"Monthly cost per unit, {COST_TYPE_LABEL}, {AI_PERIOD_LABEL}. Rework is charged to "
            f"the month of the original task. AI seats split {seat_split_method}."
        )
        st.plotly_chart(
            build_cost_per_unit_trend_chart(
                cached_cost_per_unit_trend(DATA_DIRECTORY, use_case_id, seat_split_method),
                chart_height=SINGLE_PANEL_CHART_HEIGHT - 80,
            ),
            theme=None,
            config=PLOTLY_CHART_CONFIG,
            key="unit-economics-trend-chart",
        )


def render_outcome_value_tab() -> None:
    """Outcome values with their ranges, whether each joins the headline, and the deal-won split."""
    evidence_level = st.select_slider(
        "Evidence level",
        options=EVIDENCE_LEVEL_OPTIONS,
        value=DEFAULT_EVIDENCE_LEVEL,
        format_func=lambda level: f"{level:.0%}",
        key="outcome-evidence-level",
        help="An outcome value changes the headline only when this share of its likely range is "
        "above zero (added) or below zero (subtracted). Higher is stricter in both directions.",
    )
    outcomes = cached_outcome_values(DATA_DIRECTORY, evidence_level)
    with st.container(border=True):
        st.markdown("#### Outcome value: likely value and range")
        st.caption(
            "Extra margin from a better outcome (renewals or deals won) against the no-AI group, "
            f"{AI_PERIOD_LABEL}: change in the outcome rate times units times margin per outcome. "
            f"The whisker is the {evidence_level:.0%} range from 2,000 bootstrap resamples. Blue: "
            "added to the headline. Red: subtracted. Red outline: warning flag. Grey: not added. "
            "At this company's small volume, wide ranges are expected."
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
            "follow-ups. Shapley: each use case's added win-rate lift, averaged over every order "
            "in which the three could be switched on. Equal: the same total in three equal parts. "
            f"Margin per won deal, {AI_PERIOD_LABEL}."
        )
        st.plotly_chart(
            build_credit_split_chart(
                outcomes[outcomes["credit_method"] == CREDIT_SHAPLEY],
                chart_height=SINGLE_PANEL_CHART_HEIGHT - 120,
            ),
            theme=None,
            config=PLOTLY_CHART_CONFIG,
            key="credit-split-chart",
        )


@st.cache_data(ttl=60)
def cached_real_charges(billing_period: str) -> list[dict]:
    return reporting.read_provider_charges(billing_period)


def render_real_data_view() -> None:
    """The view of your own cloud accounts: real spend only, with the value panels explained."""
    st.caption(
        "Your cloud accounts: real charges loaded into PostgreSQL by `sunstone billing "
        "download`. The value panels need real business data, so only spend is shown."
    )
    st.sidebar.header("View settings")
    billing_period = st.sidebar.text_input(
        "Billing month",
        datetime.now(UTC).strftime("%Y-%m"),
        help="YYYY-MM, the month the provider bills the charges in.",
    )
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", billing_period):
        st.info("Enter a billing month such as 2026-11.")
        st.stop()
    group_by = st.sidebar.radio("Group by", REAL_GROUP_BY_OPTIONS, horizontal=True)
    spend_scope = st.sidebar.radio("AI spend includes", REAL_SPEND_SCOPE_OPTIONS)
    cost_basis = st.sidebar.radio(
        "Cost basis",
        COST_BASIS_OPTIONS,
        help="Usage before credits: what the usage costs without credits, which is what AI "
        "will cost once credits run out. Billed cost: what is paid, credits included.",
    )
    try:
        rows = cached_real_charges(billing_period)
    except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
        st.error(str(exc), title="Could not read the charges from PostgreSQL")
        st.caption("Check DATABASE_URL in .env, and that `sunstone db init` has run.")
        st.stop()
    if not rows:
        st.info(
            f"No provider charges are loaded for {billing_period}. Run `sunstone billing "
            f"download aws --billing-period {billing_period}` (or gcp), then reload."
        )
        st.stop()
    currencies = sorted({row["billing_currency"] for row in rows})
    currency = (
        currencies[0]
        if len(currencies) == 1
        else st.sidebar.selectbox("Billing currency", currencies)
    )
    currency_rows = [row for row in rows if row["billing_currency"] == currency]
    panel = build_real_spend_panel(
        currency_rows, group_by, cost_basis, spend_scope, billing_period, currency
    )

    tab_labels = [PANEL_TAB_LABELS[panel_id] for panel_id in PANEL_ORDER] + [
        OVERVIEW_TAB_LABEL,
        UNIT_ECONOMICS_TAB_LABEL,
        OUTCOME_VALUE_TAB_LABEL,
    ]
    spend_tab, *other_tabs, evidence_tab = st.tabs([*tab_labels, EVIDENCE_TAB_LABEL])
    with evidence_tab:
        render_evidence_tab(currency_rows, billing_period, currency)
    with spend_tab:
        render_panel(panel, location="real-tab", chart_height=SINGLE_PANEL_CHART_HEIGHT)
    for other_tab, label in zip(other_tabs, tab_labels[1:], strict=True):
        with other_tab:
            if label == OVERVIEW_TAB_LABEL:
                render_panel(panel, location="real-overview", chart_height=OVERVIEW_CHART_HEIGHT)
            st.info(NEEDS_BUSINESS_DATA)


def render_dashboard() -> None:
    st.set_page_config(page_title="AI value explorer", layout="wide")
    st.title("AI value explorer")
    data_source = st.sidebar.radio(
        "Data",
        DATA_OPTIONS,
        key="data-source",
        help="The example company is synthetic and shows every panel. Your cloud accounts "
        "shows the real charges loaded into PostgreSQL.",
    )
    if data_source == DATA_REAL:
        render_real_data_view()
        return
    summary = load_generation_summary(DATA_DIRECTORY)
    st.caption(f"{summary['label']} Seed {summary['seed']}.")
    tables = load_cached_input_tables(DATA_DIRECTORY)
    panels = build_panels(tables, choose_settings_in_sidebar())

    tab_labels = [PANEL_TAB_LABELS[panel_id] for panel_id in PANEL_ORDER] + [
        OVERVIEW_TAB_LABEL,
        UNIT_ECONOMICS_TAB_LABEL,
        OUTCOME_VALUE_TAB_LABEL,
    ]
    *panel_tabs, overview_tab, unit_economics_tab, outcome_value_tab = st.tabs(tab_labels)
    with unit_economics_tab:
        render_unit_economics_tab(tables)
    with outcome_value_tab:
        render_outcome_value_tab()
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
