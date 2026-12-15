"""Plotly chart builders for the dashboard.

- The Summary's five charts, one per question, and the detail charts of the Use cases and
  Sales and renewals pages.
- The Spend page's panel, which shows two charts of the same numbers: a bar chart, one bar per
  division or project (build_group_bar_chart), and a "share of the total" chart that the user
  switches between the types listed in SHARE_CHART_BUILDERS. To try a new chart type there,
  write one function that takes (panel, chart_height) and returns a Plotly figure, then add it
  to SHARE_CHART_BUILDERS.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from ai_value_metrics import OTHER_CLOUD_SPEND, UNTAGGED_GROUP, PanelData, format_amount

from sunstone.metric_core import total_cost_of_ai as tca
from sunstone.metric_core import value_calculations as vc

# --------------------------------------------------------------------------
# Look and feel: change these to restyle every chart at once
# --------------------------------------------------------------------------
SURFACE_COLOUR = "#fcfcfb"
TEXT_PRIMARY_COLOUR = "#0b0b0b"
TEXT_SECONDARY_COLOUR = "#52514e"
GRID_COLOUR = "#e8e7e3"
AXIS_COLOUR = "#b5b4ae"
# One colour per group, always in this order, so a division keeps its colour in every chart.
GROUP_COLOURS = [
    "#2a78d6",
    "#eb6834",
    "#1baf7a",
    "#eda100",
    "#e87ba4",
    "#008300",
    "#6250d6",
    "#e34948",
    # Two more so the unit economics tab can colour all ten use cases.
    "#0f8fa8",
    "#8a5a2b",
]
UNTAGGED_COLOUR = "#b5b4ae"
GAIN_COLOUR = "#2a78d6"
LOSS_COLOUR = "#e34948"
TOTAL_COLOUR = "#52514e"
FONT_FAMILY = "Inter, 'Segoe UI', Helvetica, Arial, sans-serif"
FONT_SIZE = 13
COMPACT_FONT_SIZE = (
    11  # used for labels and legends when a chart is small, as in the overview grid
)
COMPACT_CHART_HEIGHT = 400  # charts shorter than this count as small
GROUP_NAME_WRAP_WIDTH = 12  # characters per line when a group name is wrapped under a bar
COMPACT_GROUP_NAME_ANGLE = (
    -30
)  # slant, in degrees, of the group names under the bars of a small chart
GAP_BETWEEN_SEGMENTS = 2  # pixels of background showing between touching segments
BAR_CORNER_RADIUS = 4
PIE_HOLE_SIZE = 0.5  # 0 gives a full pie; larger values give a ring with the total in the middle
TOTAL_GROUP_LABEL = "Total"
WATERFALL_LABEL_ROOM = 0.6  # extra axis length, as a share of the steps, kept free for labels


def colour_by_group(panel: PanelData) -> dict[str, str]:
    groups = [group for group in panel.amounts_by_group["group"] if group != UNTAGGED_GROUP]
    assert len(groups) <= len(GROUP_COLOURS), (
        "More groups than colours: add colours or combine small groups."
    )
    colours = dict(zip(groups, GROUP_COLOURS, strict=False))  # more colours than groups
    colours[UNTAGGED_GROUP] = UNTAGGED_COLOUR
    return colours


def axis_tick_format(panel: PanelData) -> dict:
    if panel.axis_tick_format:
        return {"tickformat": panel.axis_tick_format}
    return {"tickformat": "$,.0f" if panel.amount_is_dollars else ",.0f"}


def label_font_size(chart_height: int) -> int:
    return COMPACT_FONT_SIZE if is_compact(chart_height) else FONT_SIZE


def is_compact(chart_height: int) -> bool:
    return chart_height < COMPACT_CHART_HEIGHT


def wrap_group_name(group: str) -> str:
    """Break a long group name over several lines so names under the bars stay level."""
    return "<br>".join(textwrap.wrap(group, GROUP_NAME_WRAP_WIDTH))


def apply_shared_layout(figure: go.Figure, chart_height: int, show_legend: bool) -> go.Figure:
    figure.update_layout(
        height=chart_height,
        margin={"l": 8, "r": 8, "t": 40, "b": 8},
        paper_bgcolor=SURFACE_COLOUR,
        plot_bgcolor=SURFACE_COLOUR,
        font={"family": FONT_FAMILY, "size": FONT_SIZE, "color": TEXT_PRIMARY_COLOUR},
        showlegend=show_legend,
        legend={
            "orientation": "h",
            "yanchor": "top",
            "y": -0.08,
            "xanchor": "center",
            "x": 0.5,
            "font": {"color": TEXT_SECONDARY_COLOUR, "size": label_font_size(chart_height)},
            "traceorder": "normal",
        },
        hoverlabel={"font": {"family": FONT_FAMILY, "size": FONT_SIZE}},
    )
    figure.update_xaxes(
        showgrid=False,
        linecolor=AXIS_COLOUR,
        automargin=True,
        tickangle=0,
        tickfont={"color": TEXT_SECONDARY_COLOUR, "size": label_font_size(chart_height)},
    )
    figure.update_yaxes(
        gridcolor=GRID_COLOUR,
        zerolinecolor=AXIS_COLOUR,
        zerolinewidth=1.5,
        tickfont={"color": TEXT_SECONDARY_COLOUR},
        automargin=True,
    )
    return figure


# --------------------------------------------------------------------------
# Left-hand chart: one bar per group
# --------------------------------------------------------------------------
def build_group_bar_chart(panel: PanelData, chart_height: int) -> go.Figure:
    amounts = panel.amounts_by_group
    colours = colour_by_group(panel)
    figure = go.Figure(
        go.Bar(
            # Small charts have no room for level names, so they keep each name on one line and slant it.
            x=amounts["group"]
            if is_compact(chart_height)
            else amounts["group"].map(wrap_group_name),
            y=amounts["amount"],
            marker={
                "color": [colours[group] for group in amounts["group"]],
                "cornerradius": BAR_CORNER_RADIUS,
            },
            text=amounts["bar_label"],
            textposition="outside",
            textfont={"color": TEXT_PRIMARY_COLOUR, "size": label_font_size(chart_height)},
            constraintext="none",  # keep labels at full size instead of shrinking them to the bar width
            cliponaxis=False,
            customdata=amounts[["group", "bar_label"]],
            hovertemplate="<b>%{customdata[0]}</b><br>%{customdata[1]}<extra></extra>",
        )
    )
    figure.update_layout(bargap=0.45)
    figure.update_yaxes(
        title={"text": panel.amount_label, "font": {"color": TEXT_SECONDARY_COLOUR}},
        **axis_tick_format(panel),
    )
    # Leave headroom so the labels above and below the bars are not cut off.
    lowest, highest = min(0.0, amounts["amount"].min()), max(0.0, amounts["amount"].max())
    headroom = (highest - lowest) * 0.2
    figure.update_yaxes(range=[lowest - (headroom if lowest < 0 else 0), highest + headroom])
    apply_shared_layout(figure, chart_height, show_legend=False)
    if is_compact(chart_height):
        figure.update_xaxes(tickangle=COMPACT_GROUP_NAME_ANGLE)
    return figure


# --------------------------------------------------------------------------
# Right-hand chart: the same numbers as a share of the total
# --------------------------------------------------------------------------
def build_pie_chart(panel: PanelData, chart_height: int) -> go.Figure:
    """Each group's share of the total. A pie cannot draw a negative amount, so groups at or
    below zero are left out; describe_groups_left_out_of_pie says which ones."""
    amounts = panel.amounts_by_group
    positive_amounts = amounts[amounts["amount"] > 0]
    colours = colour_by_group(panel)
    figure = go.Figure(
        go.Pie(
            labels=positive_amounts["group"],
            values=positive_amounts["amount"],
            marker={
                "colors": [colours[group] for group in positive_amounts["group"]],
                "line": {"color": SURFACE_COLOUR, "width": GAP_BETWEEN_SEGMENTS},
            },
            hole=PIE_HOLE_SIZE,
            sort=False,
            direction="clockwise",
            texttemplate="%{percent:.0%}",
            textposition="auto",
            customdata=positive_amounts["bar_label"],
            hovertemplate="<b>%{label}</b><br>%{customdata}<br>%{percent} of the total<extra></extra>",
        )
    )
    if PIE_HOLE_SIZE >= 0.4:
        total_text = format_amount(positive_amounts["amount"].sum(), panel.amount_is_dollars)
        # When losses are left out, say so: the pie then adds up to the gains, not the net total.
        total_caption = "" if len(positive_amounts) == len(amounts) else "<br>gains only"
        figure.add_annotation(
            text=f"<b>{total_text}</b>{total_caption}",
            showarrow=False,
            font={"size": label_font_size(chart_height) + 2, "color": TEXT_PRIMARY_COLOUR},
        )
    return apply_shared_layout(figure, chart_height, show_legend=True)


def build_stacked_bar_chart(panel: PanelData, chart_height: int) -> go.Figure:
    """One column with every group stacked on the next, so its height is the total.
    Negative amounts stack downwards from zero."""
    amounts = panel.amounts_by_group
    colours = colour_by_group(panel)
    has_negative_amount = (amounts["amount"] < 0).any()
    positive_total = amounts["amount"].clip(lower=0).sum()
    figure = go.Figure()
    for row in amounts.itertuples(index=False):
        # A share only makes sense when every group adds to the total; with losses, show the amount instead.
        segment_label = (
            row.bar_label if has_negative_amount else f"{row.amount / positive_total:.0%}"
        )
        figure.add_trace(
            go.Bar(
                x=[TOTAL_GROUP_LABEL],
                y=[row.amount],
                name=row.group,
                width=0.5,
                marker={
                    "color": colours[row.group],
                    "line": {"color": SURFACE_COLOUR, "width": GAP_BETWEEN_SEGMENTS},
                },
                text=[segment_label],
                textposition="inside",
                insidetextanchor="middle",
                textangle=0,
                customdata=[row.bar_label],
                hovertemplate=f"<b>{row.group}</b><br>%{{customdata}}<extra></extra>",
            )
        )
    net_total = format_amount(amounts["amount"].sum(), panel.amount_is_dollars)
    figure.update_layout(
        barmode="relative",
        uniformtext={"minsize": 10, "mode": "hide"},
        title={
            "text": f"Total {net_total}",
            "x": 0.5,
            "xanchor": "center",
            "font": {"size": FONT_SIZE + 1, "color": TEXT_PRIMARY_COLOUR},
        },
    )
    figure.update_xaxes(showticklabels=False)
    figure.update_yaxes(**axis_tick_format(panel))
    return apply_shared_layout(figure, chart_height, show_legend=True)


def build_waterfall_chart(panel: PanelData, chart_height: int) -> go.Figure:
    """Steps from one group to the next, right for gains and left for losses, ending at the net total.
    Drawn sideways so the group names have room at any chart size."""
    amounts = panel.amounts_by_group
    net_total = amounts["amount"].sum()
    figure = go.Figure(
        go.Waterfall(
            orientation="h",
            y=[*amounts["group"], TOTAL_GROUP_LABEL],
            x=[*amounts["amount"], net_total],
            measure=["relative"] * len(amounts) + ["total"],
            # Amount only, to keep the labels short; the percentage change is in the hover text.
            text=[
                *amounts["amount"].map(
                    lambda amount: format_amount(amount, panel.amount_is_dollars)
                ),
                format_amount(net_total, panel.amount_is_dollars),
            ],
            customdata=[
                *amounts["bar_label"].str.replace("<br>", " "),
                format_amount(net_total, panel.amount_is_dollars),
            ],
            textposition="outside",
            textfont={"size": label_font_size(chart_height)},
            constraintext="none",
            cliponaxis=False,
            increasing={"marker": {"color": GAIN_COLOUR}},
            decreasing={"marker": {"color": LOSS_COLOUR}},
            totals={"marker": {"color": TOTAL_COLOUR}},
            connector={"line": {"color": AXIS_COLOUR, "width": 1}},
            hovertemplate="<b>%{y}</b><br>%{customdata}<extra></extra>",
        )
    )
    apply_shared_layout(figure, chart_height, show_legend=False)
    # Leave room either side of the steps for the labels drawn outside them.
    running_total = amounts["amount"].cumsum()
    leftmost, rightmost = min(0.0, running_total.min()), max(0.0, running_total.max())
    label_room = (rightmost - leftmost) * WATERFALL_LABEL_ROOM
    figure.update_xaxes(
        showgrid=True,
        gridcolor=GRID_COLOUR,
        zerolinecolor=AXIS_COLOUR,
        zerolinewidth=1.5,
        range=[leftmost - (label_room if leftmost < 0 else 0), rightmost + label_room],
        nticks=4,
        tickformat="$~s" if panel.amount_is_dollars else "~s",
    )  # short ticks: $100k
    figure.update_yaxes(
        showgrid=False,
        autorange="reversed",
        ticksuffix="  ",
        tickfont={"color": TEXT_SECONDARY_COLOUR, "size": label_font_size(chart_height)},
    )
    return figure


ShareChartBuilder = Callable[[PanelData, int], go.Figure]

# The radio button under each panel lists these, in this order. The first is the default.
SHARE_CHART_BUILDERS: dict[str, ShareChartBuilder] = {
    "Pie chart": build_pie_chart,
    "Stacked bar": build_stacked_bar_chart,
    "Waterfall": build_waterfall_chart,
}


def describe_groups_left_out_of_pie(panel: PanelData) -> str:
    """A sentence naming the groups a pie chart cannot show, or an empty string when it shows them all."""
    amounts = panel.amounts_by_group
    left_out = amounts[amounts["amount"] <= 0]
    if left_out.empty:
        return ""
    names = ", ".join(
        f"{row.group} ({format_amount(row.amount, panel.amount_is_dollars)})"
        for row in left_out.itertuples(index=False)
    )
    return f"A pie cannot show amounts at or below zero, so it leaves out: {names}."


# --------------------------------------------------------------------------
# With AI and without
# --------------------------------------------------------------------------
WITH_AI_COLOUR = GAIN_COLOUR
WITHOUT_AI_COLOUR = TEXT_SECONDARY_COLOUR


# --------------------------------------------------------------------------
# Summary charts: one per question (app_pages/summary.py)
# --------------------------------------------------------------------------
# Blue where AI saved, red where it cost more, grey where it is too early to tell.
SAVED_COLOUR = GAIN_COLOUR
COST_MORE_COLOUR = LOSS_COLOUR
TOO_EARLY_COLOUR = UNTAGGED_COLOUR
WHOLE_DOLLAR = 0.5  # amounts smaller than this round to $0
# One colour per cost category, in the order the legend shows them: cool colours for what the
# bills charge (billed cost), warm colours for staff time (staff cost).
COLOUR_BY_COST_CATEGORY = {
    tca.AI_SEATS: "#2a78d6",
    tca.AI_MODEL_USAGE: "#0f8fa8",
    tca.CLOUD_SUPPORTING_AI: "#6250d6",
    tca.STAFF_TIME_TRAINING: "#eda100",
    tca.STAFF_TIME_LOOKING_AFTER_TOOLS: "#eb6834",
    tca.STAFF_TIME_USE_CASES: "#8a5a2b",
}
# Other cloud is not AI, so it is a neutral grey, darker than Untagged's.
OTHER_CLOUD_COLOUR = "#8f8e88"
# One colour per kind of spend in a Cloud and AI spend bar: the AI kinds keep their cost
# category's colour.
COLOUR_BY_KIND_OF_SPEND = {
    tca.AI_SEATS: COLOUR_BY_COST_CATEGORY[tca.AI_SEATS],
    tca.AI_MODEL_USAGE: COLOUR_BY_COST_CATEGORY[tca.AI_MODEL_USAGE],
    tca.CLOUD_SUPPORTING_AI: COLOUR_BY_COST_CATEGORY[tca.CLOUD_SUPPORTING_AI],
    OTHER_CLOUD_SPEND: OTHER_CLOUD_COLOUR,
}


def _colour_by_sign(amounts: pd.Series) -> list[str]:
    return [SAVED_COLOUR if amount >= 0 else COST_MORE_COLOUR for amount in amounts]


def _signed_bar_chart(
    names: pd.Series,
    amounts: pd.Series,
    labels: list[str],
    colours: list[str],
    chart_height: int,
) -> go.Figure:
    """Horizontal bars that can go either side of zero, with each bar's label beside it."""
    figure = go.Figure(
        go.Bar(
            y=names,
            x=amounts,
            orientation="h",
            marker={"color": colours, "cornerradius": BAR_CORNER_RADIUS},
            text=labels,
            textposition="outside",
            textfont={"color": TEXT_PRIMARY_COLOUR, "size": FONT_SIZE},
            cliponaxis=False,
            hovertemplate="<b>%{y}</b><br>%{text}<extra></extra>",
            showlegend=False,
        )
    )
    apply_shared_layout(figure, chart_height, show_legend=False)
    # Leave room either side so the labels outside the bars are not cut off.
    lowest, highest = min(0.0, amounts.min()), max(0.0, amounts.max())
    room = (highest - lowest) * 0.25
    figure.update_xaxes(
        range=[lowest - (room if lowest < 0 else 0), highest + room],
        showgrid=True,
        gridcolor=GRID_COLOUR,
        zeroline=True,
        zerolinecolor=AXIS_COLOUR,
        zerolinewidth=1.5,
    )
    figure.update_yaxes(autorange="reversed", showgrid=False)  # first row at the top
    figure.update_layout(bargap=0.35, margin={"t": 8})
    return figure


def _cost_category_bar(category: str, **bar: object) -> go.Bar:
    """One cost category's bars, in its colour, its cost type in the hover text."""
    return go.Bar(
        name=category,
        marker={
            "color": COLOUR_BY_COST_CATEGORY[category],
            "line": {"color": SURFACE_COLOUR, "width": GAP_BETWEEN_SEGMENTS},
        },
        **bar,
    )


def build_total_cost_of_ai_by_month_chart(costs: pd.DataFrame, chart_height: int) -> go.Figure:
    """Question 1: the total cost of AI by month, stacked by cost category. costs has the
    columns Month, Cost category and Amount (USD)."""
    figure = go.Figure()
    for category in COLOUR_BY_COST_CATEGORY:
        rows = costs[costs["Cost category"] == category]
        if abs(rows["Amount (USD)"].sum()) < WHOLE_DOLLAR:
            continue  # nothing to draw, so no legend entry
        cost_type = tca.COST_TYPE_BY_CATEGORY[category].lower()
        figure.add_trace(
            _cost_category_bar(
                category,
                x=rows["Month"],
                y=rows["Amount (USD)"],
                hovertemplate=f"<b>{category}</b> ({cost_type})<br>%{{x|%B %Y}}: "
                "$%{y:,.0f}<extra></extra>",
            )
        )
    apply_shared_layout(figure, chart_height, show_legend=True)
    figure.update_layout(barmode="relative", bargap=0.35)
    figure.update_xaxes(dtick="M1", tickformat="%b %Y")
    figure.update_yaxes(tickformat="$,.0f", title="Total cost of AI (USD)")
    return figure


def build_total_cost_of_ai_by_team_chart(by_team: pd.DataFrame, chart_height: int) -> go.Figure:
    """Each team's total cost of AI, one column per team, stacked by cost category. by_team has
    one row per team (its name as the index) and one column per cost category."""
    figure = go.Figure()
    for category in COLOUR_BY_COST_CATEGORY:
        if abs(by_team[category].sum()) < WHOLE_DOLLAR:
            continue
        cost_type = tca.COST_TYPE_BY_CATEGORY[category].lower()
        figure.add_trace(
            _cost_category_bar(
                category,
                x=by_team.index.map(wrap_group_name),
                y=by_team[category],
                customdata=by_team.index,
                hovertemplate=f"<b>%{{customdata}}</b><br>{category} ({cost_type}): "
                "$%{y:,.0f}<extra></extra>",
            )
        )
    apply_shared_layout(figure, chart_height, show_legend=True)
    # The legend goes above the columns, clear of the team names beneath them.
    figure.update_layout(
        barmode="relative",
        bargap=0.45,
        legend={"y": 1.0, "yanchor": "bottom", "x": 0.5, "xanchor": "center"},
        margin={"t": 60},
    )
    figure.update_yaxes(tickformat="$,.0f", title="Total cost of AI (USD)")
    return figure


def build_total_cost_of_ai_by_cost_category_chart(
    amounts: pd.Series, chart_height: int
) -> go.Figure:
    """One division's or project's total cost of AI, one column per cost category, each in its
    category's colour with its amount above it. This is the Spend page's drill-down when spend
    is AI only: the detail behind one bar of the AI spend chart. amounts: one amount per cost
    category (its name as the index); categories that round to $0 are left out."""
    return _labelled_columns_chart(
        amounts,
        COLOUR_BY_COST_CATEGORY,
        tca.COST_TYPE_BY_CATEGORY,
        "Total cost of AI (USD)",
        chart_height,
    )


def build_cloud_and_ai_spend_by_kind_chart(amounts: pd.Series, chart_height: int) -> go.Figure:
    """One bar of the Cloud and AI spend chart, broken down: one column per kind of spend (AI
    seats, AI model usage, cloud services that support AI, other cloud), billed cost, each with
    its amount above it. This is the Spend page's drill-down when spend includes cloud and AI.
    amounts: metrics.cloud_and_ai_spend_of_group; kinds that round to $0 are left out."""
    every_kind_is_billed_cost = {kind: tca.BILLED_COST for kind in amounts.index}
    return _labelled_columns_chart(
        amounts,
        COLOUR_BY_KIND_OF_SPEND,
        every_kind_is_billed_cost,
        "Cloud and AI spend (USD)",
        chart_height,
    )


def _labelled_columns_chart(
    amounts: pd.Series,
    colour_by_name: dict[str, str],
    cost_type_by_name: dict[str, str],
    amount_label: str,
    chart_height: int,
) -> go.Figure:
    """One column per amount, in its name's colour with the amount above it; hovering shows the
    name and its cost type. Amounts that round to $0 are left out. Both of the Spend page's
    drill-downs are drawn with it."""
    shown = amounts[amounts.abs() >= WHOLE_DOLLAR]
    cost_types = [cost_type_by_name[name].lower() for name in shown.index]
    figure = go.Figure(
        go.Bar(
            x=shown.index.map(wrap_group_name),
            y=shown,
            marker={
                "color": [colour_by_name[name] for name in shown.index],
                "cornerradius": BAR_CORNER_RADIUS,
            },
            text=[format_amount(amount, is_dollars=True) for amount in shown],
            textposition="outside",
            textfont={"color": TEXT_PRIMARY_COLOUR, "size": label_font_size(chart_height)},
            constraintext="none",  # keep labels at full size instead of shrinking them to the bar
            cliponaxis=False,
            customdata=list(zip(shown.index, cost_types, strict=True)),
            hovertemplate="<b>%{customdata[0]}</b> (%{customdata[1]})<br>%{text}<extra></extra>",
        )
    )
    apply_shared_layout(figure, chart_height, show_legend=False)
    # Leave headroom so the labels above (or, for credits, below) the columns are not cut off.
    lowest, highest = min(0.0, *shown), max(0.0, *shown)
    headroom = (highest - lowest) * 0.2
    figure.update_layout(bargap=0.45)
    figure.update_yaxes(
        tickformat="$,.0f",
        title=amount_label,
        range=[lowest - (headroom if lowest < 0 else 0), highest + headroom],
    )
    return figure


def build_hours_saved_by_team_chart(hours: pd.DataFrame, chart_height: int) -> go.Figure:
    """Question 2: hours of staff time saved, one bar per team (columns Team, Hours saved)."""
    labels = [f"{amount:,.0f} hours" for amount in hours["Hours saved"]]
    figure = _signed_bar_chart(
        hours["Team"],
        hours["Hours saved"],
        labels,
        _colour_by_sign(hours["Hours saved"]),
        chart_height,
    )
    figure.update_xaxes(tickformat=",.0f", title="Hours saved")
    return figure


def build_savings_minus_ai_cost_chart(
    savings: pd.DataFrame, colour_by_verdict: dict[str, str], chart_height: int
) -> go.Figure:
    """Question 3: savings minus the total cost of AI per use case, largest first, coloured by
    verdict.

    savings has the columns Use case, savings_minus_ai_cost_usd and verdict;
    colour_by_verdict gives each verdict its colour, and the legend shows them in that order.
    """
    rows = savings.sort_values("savings_minus_ai_cost_usd", ascending=False)
    figure = _signed_bar_chart(
        rows["Use case"],
        rows["savings_minus_ai_cost_usd"],
        [format_amount(amount, is_dollars=True) for amount in rows["savings_minus_ai_cost_usd"]],
        [colour_by_verdict[verdict] for verdict in rows["verdict"]],
        chart_height,
    )
    # One empty trace per verdict, only to draw the legend.
    for verdict, colour in colour_by_verdict.items():
        figure.add_trace(
            go.Bar(x=[None], y=[None], name=verdict, marker={"color": colour}, showlegend=True)
        )
    # The legend goes above the bars, clear of the axis title beneath them.
    figure.update_layout(
        showlegend=True,
        legend={"y": 1.0, "yanchor": "bottom", "x": 0.5, "xanchor": "center"},
        margin={"t": 40},
    )
    figure.update_xaxes(tickformat="$,.0f", title="Savings minus the total cost of AI (USD)")
    return figure


def build_cash_saved_by_team_chart(cash: pd.DataFrame, chart_height: int) -> go.Figure:
    """Question 4: cash saved by team (columns Team, cash_saved_usd); below zero, the team
    spent more on overtime and contractors than before AI."""
    figure = _signed_bar_chart(
        cash["Team"],
        cash["cash_saved_usd"],
        [format_amount(amount, is_dollars=True) for amount in cash["cash_saved_usd"]],
        _colour_by_sign(cash["cash_saved_usd"]),
        chart_height,
    )
    figure.update_xaxes(tickformat="$,.0f", title="Cash saved (USD)")
    return figure


def build_rates_with_and_without_ai_chart(rates: pd.DataFrame, chart_height: int) -> go.Figure:
    """Question 5: renewal rate and deal win rate, with AI next to without.

    rates has one row per measure (column Measure) and the columns With AI and Without AI,
    as shares between 0 and 1.
    """
    figure = go.Figure()
    for column, colour in [("With AI", WITH_AI_COLOUR), ("Without AI", WITHOUT_AI_COLOUR)]:
        figure.add_trace(
            go.Bar(
                x=rates["Measure"],
                y=rates[column],
                name=column,
                marker={"color": colour, "cornerradius": BAR_CORNER_RADIUS},
                text=[f"{rate:.0%}" for rate in rates[column]],
                textposition="outside",
                textfont={"color": TEXT_PRIMARY_COLOUR, "size": FONT_SIZE},
                cliponaxis=False,
                hovertemplate="%{x}: %{y:.1%}<extra>" + column + "</extra>",
            )
        )
    apply_shared_layout(figure, chart_height, show_legend=True)
    figure.update_layout(barmode="group", bargap=0.4, bargroupgap=0.08)
    figure.update_yaxes(tickformat=".0%", range=[0, 1.12], title="Share")
    return figure


# --------------------------------------------------------------------------
# Detail charts: the Use cases and Sales and renewals pages
# --------------------------------------------------------------------------
def build_cost_per_piece_by_month_chart(monthly: pd.DataFrame, chart_height: int) -> go.Figure:
    """One use case's cost per piece of work by month, with AI and in the comparison group.

    monthly has the columns month, group and cost_per_piece_usd
    (value_calculations.cost_per_piece_by_month for one use case).
    """
    figure = go.Figure()
    for group, colour in [
        (vc.WITH_AI_LABEL, WITH_AI_COLOUR),
        (vc.WITHOUT_AI_LABEL, WITHOUT_AI_COLOUR),
    ]:
        rows = monthly[monthly["group"] == group]
        figure.add_trace(
            go.Scatter(
                x=rows["month"],
                y=rows["cost_per_piece_usd"],
                name=group,
                mode="lines+markers",
                line={"color": colour, "width": 2.5},
                hovertemplate="%{x|%B %Y}: $%{y:,.2f} a piece of work<extra>" + group + "</extra>",
            )
        )
    apply_shared_layout(figure, chart_height, show_legend=True)
    figure.update_yaxes(tickprefix="$", rangemode="tozero", title="Cost per piece of work (USD)")
    figure.update_xaxes(dtick="M1", tickformat="%b %Y")
    return figure


def build_reruns_chart(
    reruns: np.ndarray, answer: float, amount_label: str, chart_height: int
) -> go.Figure:
    """How the re-runs came out: one bar per range of results, with the answer from the data
    itself marked. The more of the bars sit on the answer's side of zero, the surer we are."""
    figure = go.Figure(
        go.Histogram(
            x=reruns[~np.isnan(reruns)],
            nbinsx=40,
            marker={"color": AXIS_COLOUR, "line": {"color": SURFACE_COLOUR, "width": 1}},
            hovertemplate="%{x}: %{y} re-runs<extra></extra>",
        )
    )
    apply_shared_layout(figure, chart_height, show_legend=False)
    figure.add_vline(x=0, line={"color": TEXT_SECONDARY_COLOUR, "width": 1.5, "dash": "dot"})
    figure.add_vline(
        x=answer,
        line={"color": WITH_AI_COLOUR, "width": 2.5},
        annotation_text="The answer from our data",
        annotation_position="top",
    )
    figure.update_xaxes(title=amount_label)
    figure.update_yaxes(title="Re-runs")
    figure.update_layout(bargap=0.05)
    return figure
