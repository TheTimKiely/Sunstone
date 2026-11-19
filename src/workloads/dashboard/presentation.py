"""Shared dashboard presentation helpers, independent of individual page views."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pandas as pd
import streamlit as st


def when(value) -> str:
    try:
        return (
            datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            .astimezone(timezone.utc)
            .strftime("%d %b, %H:%M UTC")
        )
    except ValueError:
        return "Time unavailable"


def amount(value, currency: str = "") -> str:
    if value is None:
        return "Not available"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{currency} {text}".strip()


def quantity_text(value: Decimal | None) -> str:
    if value is None:
        return "Not available"
    text = format(value, ",f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                key: str(value)
                if isinstance(value, Decimal)
                else json.dumps(value, default=str)
                if isinstance(value, (dict, list))
                else value
                for key, value in row.items()
            }
            for row in rows
        ]
    )


def kpis(values: list[tuple[str, str, str]]) -> None:
    for col, (label, value, help_text) in zip(st.columns(len(values)), values):
        col.metric(label, value, border=True, help=help_text)


def compact_number(value: Decimal | None) -> str:
    """Readable overview values; exact financial amounts remain in help/tables."""
    if value is None:
        return "Not available"
    magnitude = abs(value)
    for threshold, suffix in ((Decimal("1e9"), "B"), (Decimal("1e6"), "M"), (Decimal("1e3"), "k")):
        if magnitude >= threshold:
            return f"{value / threshold:.3g}{suffix}"
    return format(value, ".4g").rstrip(".") if magnitude else "0"


def chart(
    rows,
    x: str,
    ys: list[str],
    *,
    key: str,
    kind: str = "line",
    unit: str = "",
    time: bool = False,
    horizontal: bool = False,
    height: int = 280,
):
    df = pd.DataFrame(rows)
    if df.empty:
        st.info("No recorded values to plot.")
        return
    if time:
        df[x] = pd.to_datetime(df[x], utc=True)
    series: list[dict[str, Any]] = [
        {
            "type": kind,
            "name": name,
            "encode": {"x": name if horizontal else x, "y": x if horizontal else name},
            "showSymbol": len(df) < 30,
            "symbolSize": 7,
            "lineStyle": {"width": 2.5},
        }
        for name in ys
    ]
    if kind == "line" and {"Billed cost", "Effective cost"}.issubset(ys):
        styles = {
            "Billed cost": {
                "lineStyle": {"color": "#0072B2", "width": 5, "type": "solid"},
                "itemStyle": {"color": "#0072B2"},
                "symbol": "emptyCircle",
                "symbolSize": 14,
                "showSymbol": True,
                "z": 2,
            },
            "Effective cost": {
                "lineStyle": {"color": "#D55E00", "width": 3, "type": "dashed"},
                "itemStyle": {"color": "#D55E00"},
                "symbol": "diamond",
                "symbolSize": 8,
                "showSymbol": True,
                "z": 3,
            },
        }
        for item in series:
            item.update(styles.get(item["name"], {}))
    for item in series:
        if item["name"] in (
            "Provider labels",
            "Request labels (direct)",
            "Usage proportions",
            "Allocated",
            "Unallocated",
        ):
            item["itemStyle"] = {
                "color": {
                    "Provider labels": "#0072B2",
                    "Request labels (direct)": "#0072B2",
                    "Usage proportions": "#D55E00",
                    "Allocated": "#0072B2",
                    "Unallocated": "#777777",
                }[item["name"]]
            }
        if item["name"] == "Estimated cost":
            item.update(
                itemStyle={"color": "#7C3AED"},
                lineStyle={"color": "#7C3AED", "width": 3, "type": "dotted"},
                symbol="triangle",
            )
        if item["name"] == "Failed":
            item["itemStyle"] = {"color": "#D55E00"}
    category = {
        "type": "time" if time else "category",
        "axisLabel": {"fontSize": 14},
        "axisTick": {"show": False},
    }
    numeric = {
        "type": "value",
        "name": unit,
        "axisLabel": {"fontSize": 14},
        "splitLine": {"lineStyle": {"opacity": 0.18}},
    }
    if horizontal:
        numeric.update(nameLocation="middle", nameGap=35)
    options = {
        "tooltip": {"trigger": "axis", "confine": True},
        "legend": {
            "show": len(ys) > 1,
            "type": "scroll",
            "top": 0,
            "itemWidth": 32,
            "textStyle": {"fontSize": 14},
        },
        "grid": {"left": 15, "right": 25, "top": 45, "bottom": 30, "containLabel": True},
        "dataset": {"source": df},
        "xAxis": numeric if horizontal else category,
        "yAxis": {**category, "inverse": True} if horizontal else numeric,
        "series": series,
    }
    if horizontal:
        options["grid"]["bottom"] = 50
    if len(df) > 35 and not horizontal:
        options["dataZoom"] = [{"type": "inside"}, {"type": "slider", "height": 16}]
        options["grid"]["bottom"] = 55
    st.echarts_chart(options, height=height, key=key, alt=f"{', '.join(ys)} by {x}; {unit}")
