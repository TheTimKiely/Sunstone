"""Plotly chart builders for the AI value dashboard.

Each panel shows two charts of the same numbers:
- a bar chart, one bar per division or project (build_group_bar_chart);
- a "share of the total" chart that the user switches between the types listed
  in SHARE_CHART_BUILDERS.

To try a new chart type, write one function that takes (panel, chart_height) and
returns a Plotly figure, then add it to SHARE_CHART_BUILDERS. The dashboard picks
it up as a new radio button with no other change.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable

import pandas as pd
import plotly.graph_objects as go
from ai_value_metrics import UNTAGGED_GROUP, PanelData, format_amount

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
# Use case charts: cost per unit over time, outcome value ranges, credit splits
# --------------------------------------------------------------------------
WITH_AI_COLOUR = GAIN_COLOUR
WITHOUT_AI_COLOUR = TEXT_SECONDARY_COLOUR
NOT_INCLUDED_COLOUR = AXIS_COLOUR


def build_cost_per_unit_trend_chart(trend: pd.DataFrame, chart_height: int) -> go.Figure:
    """Cost per unit with and without AI, month by month, for one use case."""
    figure = go.Figure()
    for column, name, colour in [
        ("cost_per_unit_with_ai_usd", "With AI", WITH_AI_COLOUR),
        ("cost_per_unit_without_ai_usd", "Without AI (no-AI group)", WITHOUT_AI_COLOUR),
    ]:
        figure.add_trace(
            go.Scatter(
                x=trend["month"],
                y=trend[column],
                name=name,
                mode="lines+markers",
                line={"color": colour, "width": 2.5},
                hovertemplate="%{x|%B %Y}: $%{y:,.2f} per unit<extra>" + name + "</extra>",
            )
        )
    apply_shared_layout(figure, chart_height, show_legend=True)
    figure.update_yaxes(tickprefix="$", rangemode="tozero", title="Cost per unit (USD)")
    figure.update_xaxes(dtick="M1", tickformat="%b %Y")
    return figure


def build_outcome_range_chart(outcomes: pd.DataFrame, chart_height: int) -> go.Figure:
    """Each outcome value as a point, with its range as a whisker.

    Blue: the whole range is above zero, so the value joins the headline. Red: the whole range is
    below zero, so it is subtracted. Red outline: likely negative but the range includes zero (the
    warning flag). Grey: the range includes zero, so the headline is unchanged.
    """
    colours, symbols = [], []
    for row in outcomes.itertuples(index=False):
        if row.included_in_headline:
            colours.append(GAIN_COLOUR if row.likely_value_usd >= 0 else LOSS_COLOUR)
            symbols.append("circle")
        elif row.warning_flag:
            colours.append(LOSS_COLOUR)
            symbols.append("circle-open")
        else:
            colours.append(NOT_INCLUDED_COLOUR)
            symbols.append("circle")
    figure = go.Figure(
        go.Scatter(
            x=outcomes["use_case_id"],
            y=outcomes["likely_value_usd"],
            mode="markers",
            marker={"color": colours, "symbol": symbols, "size": 14, "line": {"width": 2.5}},
            error_y={
                "type": "data",
                "symmetric": False,
                "array": outcomes["range_high_usd"] - outcomes["likely_value_usd"],
                "arrayminus": outcomes["likely_value_usd"] - outcomes["range_low_usd"],
                "color": TEXT_SECONDARY_COLOUR,
                "thickness": 2,
                "width": 8,
            },
            customdata=outcomes[["range_low_usd", "range_high_usd", "decision_reason"]],
            hovertemplate=(
                "%{x}: likely $%{y:,.0f}<br>range $%{customdata[0]:,.0f} to $%{customdata[1]:,.0f}"
                "<br>%{customdata[2]}<extra></extra>"
            ),
        )
    )
    apply_shared_layout(figure, chart_height, show_legend=False)
    figure.update_yaxes(tickprefix="$", tickformat="~s", title="Outcome value, margin (USD)")
    figure.add_hline(y=0, line={"color": AXIS_COLOUR, "width": 1.5})
    return figure


def build_credit_split_chart(deal_won: pd.DataFrame, chart_height: int) -> go.Figure:
    """The "deal won" outcome value per use case: Shapley credit next to the equal split."""
    figure = go.Figure()
    for column, name, colour in [
        ("likely_value_usd", "Shapley split", GAIN_COLOUR),
        ("equal_split_likely_usd", "Equal split", WITHOUT_AI_COLOUR),
    ]:
        figure.add_trace(
            go.Bar(
                x=deal_won["use_case_id"],
                y=deal_won[column],
                name=name,
                marker={"color": colour, "cornerradius": BAR_CORNER_RADIUS},
                hovertemplate="%{x}: $%{y:,.0f}<extra>" + name + "</extra>",
            )
        )
    apply_shared_layout(figure, chart_height, show_legend=True)
    figure.update_layout(barmode="group")
    figure.update_yaxes(tickprefix="$", tickformat="~s", title="Extra margin credited (USD)")
    return figure


# --------------------------------------------------------------------------
# Summary charts: one per question (app_pages/summary.py)
# --------------------------------------------------------------------------
# Blue where AI saved, red where it cost more, grey where it is too early to tell.
SAVED_COLOUR = GAIN_COLOUR
COST_MORE_COLOUR = LOSS_COLOUR
TOO_EARLY_COLOUR = UNTAGGED_COLOUR
WHOLE_DOLLAR = 0.5  # amounts smaller than this round to $0


def colour_by_team(team_names: list[str]) -> dict[str, str]:
    """One colour per team, in the company's reporting order, as in GROUP_COLOURS."""
    return dict(zip(team_names, GROUP_COLOURS, strict=False))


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


def build_ai_spend_by_month_chart(
    spend: pd.DataFrame, team_names: list[str], chart_height: int
) -> go.Figure:
    """Question 1: AI spend (billed cost) by month, stacked by team. spend has the columns
    Month, Team and AI spend (USD); a team not in team_names (AI charges not tied to a team)
    is grey."""
    colours = colour_by_team(team_names)
    teams_in_order = [team for team in team_names if team in set(spend["Team"])]
    teams_in_order += sorted(set(spend["Team"]) - set(teams_in_order))
    figure = go.Figure()
    for team in teams_in_order:
        rows = spend[spend["Team"] == team]
        if abs(rows["AI spend (USD)"].sum()) < WHOLE_DOLLAR:
            continue  # nothing to draw, so no legend entry; the page's caption gives the amount
        figure.add_trace(
            go.Bar(
                x=rows["Month"],
                y=rows["AI spend (USD)"],
                name=team,
                marker={
                    "color": colours.get(team, UNTAGGED_COLOUR),
                    "line": {"color": SURFACE_COLOUR, "width": GAP_BETWEEN_SEGMENTS},
                },
                hovertemplate=f"<b>{team}</b><br>%{{x|%B %Y}}: $%{{y:,.0f}}<extra></extra>",
            )
        )
    apply_shared_layout(figure, chart_height, show_legend=True)
    figure.update_layout(barmode="relative", bargap=0.35)
    figure.update_xaxes(dtick="M1", tickformat="%b %Y")
    figure.update_yaxes(tickformat="$,.0f", title="AI spend, billed cost (USD)")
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
    """Question 3: savings minus AI cost per use case, largest first, coloured by verdict.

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
    figure.update_xaxes(tickformat="$,.0f", title="Savings minus AI cost (USD)")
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
