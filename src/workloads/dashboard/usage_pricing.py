"""Pair measured usage and its own on-demand estimate on one time axis."""

from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Any

import pandas as pd
import streamlit as st

from sunstone.estimates import provider_estimates, token_estimates
from sunstone.pricing import PRICE_ROOT, timestamp
from workloads.dashboard import economics_data as data
from workloads.dashboard.data_labels import ESTIMATED_COST, data_label, latest
from workloads.dashboard.presentation import amount, frame, when
from workloads.dashboard.pricing_view import catalog_data


def paired_usage(rows: list[dict], rated: list[dict], *, tokens: bool) -> list[dict]:
    """Keep all usage, but leave the cost of an incompletely priced bucket unknown."""
    groups: dict[str, list] = {}
    for row, estimate in zip(rows, rated, strict=True):
        date = timestamp(row["occurred_at"] if tokens else row["charge_period_start"])
        date = (
            date.replace(minute=0, second=0, microsecond=0)
            if tokens
            else date.replace(hour=0, minute=0, second=0, microsecond=0)
        )
        groups.setdefault(date.isoformat(), []).append((row, estimate))
    result = []
    for date, records in sorted(groups.items()):
        costs = [estimate["estimate"] for _, estimate in records]
        record = {
            "Time": date,
            "Estimated cost": data.total(costs)
            if all(cost is not None for cost in costs)
            else None,
            "Unpriced records": sum(cost is None for cost in costs),
        }
        if tokens:
            inputs, outputs = [], []
            for row, _ in records:
                inputs.append(row.get("input_tokens"))
                metadata = row.get("metadata") or row.get("metadata_json") or {}
                metadata = json.loads(metadata) if isinstance(metadata, str) else metadata
                thoughts = data.decimal_value(
                    (metadata.get("provider_usage") or {}).get("thoughts_token_count")
                ) or Decimal(0)
                output = data.decimal_value(row.get("output_tokens"))
                outputs.append(output + thoughts if output is not None else None)
            record.update(
                {"Input tokens": data.total(inputs), "Output tokens": data.total(outputs)}
            )
        else:
            record["Consumed quantity"] = data.total(
                row.get("consumed_quantity") for row, _ in records
            )
        result.append(record)
    return result


def usage_cost_chart(
    snapshot: dict, rows: list[dict], *, tokens: bool, unit: str, key: str
) -> None:
    currencies = sorted({row["billing_currency"] for row in rows}) if not tokens else ["USD"]
    currency = currencies[0]
    if len(currencies) > 1:
        currency = st.selectbox("Billing currency", currencies, key=key + ":currency")
    selected = rows if tokens else [row for row in rows if row["billing_currency"] == currency]
    catalog = {}
    if snapshot.get("project") and snapshot.get("period"):
        try:
            catalog = catalog_data(
                snapshot["project"],
                snapshot["period"],
                currency,
                os.getenv("SUNSTONE_PRICE_DIR", str(PRICE_ROOT)),
                snapshot["source"],
            )
        except Exception as exc:  # noqa: BLE001 - shown to the person viewing the dashboard
            st.warning(f"Cost estimate unavailable: {exc}. Measured usage is still shown.")
    data_label(
        ESTIMATED_COST,
        description="Calculated cost line alongside measured usage bars. Estimates are excluded from reported charges.",
        activity_at=latest(selected, "occurred_at")
        if tokens
        else latest(selected, "charge_period_end", "ChargePeriodEnd"),
        prices_at=catalog.get("retrieved_at"),
    )
    rated = (
        token_estimates(selected, catalog, currency)
        if tokens
        else provider_estimates(selected, catalog, currency)
    )
    records = paired_usage(selected, rated, tokens=tokens)
    if not records:
        st.info("No measured usage to plot.")
        return
    known = data.total(row["estimate"] for row in rated)
    micro = known is not None and 0 < abs(known) < 1
    scale = 1_000_000 if micro else 1
    money_unit = "micro-" + currency if micro else currency
    values = [
        {
            name: float(value * scale if name == "Estimated cost" else value)
            if isinstance(value, Decimal)
            else value
            for name, value in record.items()
        }
        for record in records
    ]
    quantities = ["Input tokens", "Output tokens"] if tokens else ["Consumed quantity"]
    series: list[dict[str, Any]] = [
        {
            "name": name,
            "type": "bar",
            "yAxisIndex": 0,
            "encode": {"x": "Time", "y": name},
            "itemStyle": {"color": color},
            "barMaxWidth": 32,
        }
        for name, color in zip(quantities, ["#0072B2", "#009E73"], strict=False)
    ]
    plotted_cost = any(record["Estimated cost"] is not None for record in records)
    if plotted_cost:
        series.append(
            {
                "name": "Estimated cost",
                "type": "line",
                "yAxisIndex": 1,
                "encode": {"x": "Time", "y": "Estimated cost"},
                "connectNulls": False,
                "lineStyle": {"color": "#7C3AED", "type": "dotted", "width": 3},
                "itemStyle": {"color": "#7C3AED"},
                "symbol": "triangle",
                "symbolSize": 10,
            }
        )
    axes = [
        {
            "type": "value",
            "name": unit,
            "position": "left",
            "axisLabel": {"fontSize": 14},
            "splitLine": {"lineStyle": {"opacity": 0.15}},
        }
    ]
    if plotted_cost:
        axes.append(
            {
                "type": "value",
                "name": money_unit,
                "position": "right",
                "axisLabel": {"fontSize": 14, "color": "#7C3AED"},
                "splitLine": {"show": False},
            }
        )
    options = {
        "useUTC": True,
        "dataset": {"source": pd.DataFrame(values)},
        "tooltip": {"trigger": "axis", "confine": True},
        "legend": {"top": 0, "textStyle": {"fontSize": 14}},
        "grid": {"left": 20, "right": 30, "top": 65, "bottom": 25, "containLabel": True},
        "xAxis": {"type": "time", "axisLabel": {"fontSize": 14}},
        "yAxis": axes,
        "series": series,
    }
    # Real time spacing keeps missing observation periods from being compressed.
    options["dataset"]["source"]["Time"] = pd.to_datetime(
        options["dataset"]["source"]["Time"], utc=True
    )
    st.echarts_chart(
        options,
        height=310,
        key=key,
        alt=f"{', '.join(quantities)} over time; {unit} left axis; "
        + (
            f"estimated cost in {money_unit} right axis"
            if plotted_cost
            else "estimate unavailable"
        ),
    )
    priced = sum(row["estimate"] is not None for row in rated)
    st.caption(
        f"Usage bars: left axis ({unit}). "
        + (
            f"Purple estimate: right axis ({money_unit}). Separate scales; heights are not directly comparable."
            if plotted_cost
            else "No estimate line: no fully priced time buckets."
        )
        + f" UTC {'hours' if tokens else 'days'}."
    )
    st.caption(
        f"Known estimate: {amount(known, currency)} · Priced records: {priced}/{len(rated)} · "
        f"Public list prices, before credits/discounts; never added to reported costs."
        + (f" 1 micro-{currency} = {currency} 0.000001." if micro else "")
    )
    if priced != len(rated):
        st.warning(
            "Some usage is unpriced. All measured quantities remain visible; the estimate has a "
            "gap for any time bucket containing an unpriced record."
        )
    if tokens:
        st.caption(
            "Output includes recorded thinking tokens. Pricing assumes the configured uncached "
            "text basis where older telemetry lacks variant details."
        )
    details = st.expander(
        "Usage and estimate calculations", expanded=False, key=key + ":details", on_change="rerun"
    )
    if details.open:
        with details:
            if catalog:
                st.caption(f"Catalog {when(catalog['retrieved_at'])} · {catalog['catalog_id']}")
            else:
                billing_period = snapshot.get("period", "YYYY-MM")
                st.code(
                    f"sunstone pricing sync gcp --billing-period {billing_period} "
                    f"--currency {currency}",
                    language="powershell",
                )
            st.dataframe(
                frame(records),
                hide_index=True,
                alt="Exact usage and fully priced cost totals per UTC time bucket, with unpriced counts",
            )
            st.dataframe(
                frame(rated),
                hide_index=True,
                alt="Per-record price matches, calculations and reasons estimates are unavailable",
            )
