"""Consistent source labels and independent evidence timestamps."""

from __future__ import annotations

import os
from datetime import UTC
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import streamlit as st

from sunstone.pricing import timestamp

APPLICATION_USAGE = "Application usage"
PROVIDER_USAGE = "Provider-reported usage"
PROVIDER_COST = "Provider-reported cost"
RECONCILIATION = "Usage-to-cost reconciliation"
ESTIMATED_COST = "Estimated cost"
PROVIDER_TELEMETRY = "Provider operational telemetry"

COLORS: dict[str, Literal["blue", "green", "violet", "orange", "gray"]] = {
    APPLICATION_USAGE: "blue",
    PROVIDER_USAGE: "gray",
    PROVIDER_COST: "green",
    RECONCILIATION: "violet",
    ESTIMATED_COST: "orange",
    PROVIDER_TELEMETRY: "gray",
}
DESCRIPTIONS = {
    APPLICATION_USAGE: "Recorded by our workload; requests, tokens and latency.",
    PROVIDER_USAGE: "GCP-metered consumption from the cost-and-usage export.",
    PROVIDER_COST: "Charges received from the providers' FOCUS billing exports.",
    RECONCILIATION: "Matches application usage to provider-reported charges.",
    ESTIMATED_COST: "Calculated from usage and dated unit prices; excluded from reported cost totals.",
    PROVIDER_TELEMETRY: "Measurements from GCP Cloud Monitoring; not billing charges.",
}


def format_time(value) -> str:
    if value in (None, ""):
        return "Not available"
    zone = st.context.timezone or os.getenv("SUNSTONE_DISPLAY_TIMEZONE", "America/New_York")
    try:
        display_zone = ZoneInfo(zone)
    except ZoneInfoNotFoundError:
        display_zone = UTC
    return timestamp(value).astimezone(display_zone).strftime("%d %b, %I:%M %p %Z")


def latest(rows: list[dict], *fields: str):
    return max(
        (timestamp(row[field]) for row in rows for field in fields if row.get(field)), default=None
    )


def snapshot_times(snapshot: dict, kind: str) -> dict:
    application = kind == APPLICATION_USAGE
    rows = snapshot.get("usage" if application else "costs", [])
    audit = snapshot.get("usage_audit" if application else "cost_audit")
    pulled = audit.report.get("finished_at") if audit else None
    return {
        "activity_at": latest(rows, "occurred_at") if application else None,
        "charge_at": None if application else latest(rows, "charge_period_end", "ChargePeriodEnd"),
        "pulled_at": pulled or latest(rows, "batch_ingested_at"),
    }


def data_label(
    kind: str,
    *,
    description: str | None = None,
    activity_at=None,
    charge_at=None,
    pulled_at=None,
    prices_at=None,
    pulled_label: str = "Last downloaded/imported",
    synthetic: bool = False,
) -> None:
    st.badge(kind, color=COLORS[kind], help=DESCRIPTIONS[kind])
    if synthetic:
        st.caption(
            "Synthetic learning example; these records are not live application or provider evidence."
        )
        return
    parts = [description or DESCRIPTIONS[kind]]
    if kind in (APPLICATION_USAGE, RECONCILIATION, ESTIMATED_COST, PROVIDER_TELEMETRY):
        label = (
            "Latest measurement"
            if kind == PROVIDER_TELEMETRY
            else "Latest underlying usage"
            if kind == ESTIMATED_COST
            else "Latest activity"
        )
        parts.append(f"{label}: {format_time(activity_at)}")
    if kind in (PROVIDER_COST, PROVIDER_USAGE, RECONCILIATION):
        label = (
            "Latest provider usage period ends"
            if kind == PROVIDER_USAGE
            else "Latest charge period ends"
        )
        parts.append(f"{label}: {format_time(charge_at)}")
    if kind == ESTIMATED_COST:
        parts.append(f"Prices retrieved: {format_time(prices_at)}")
    else:
        parts.append(f"{pulled_label}: {format_time(pulled_at)}")
    st.caption(" · ".join(parts))


def snapshot_label(kind: str, snapshot: dict, **overrides) -> None:
    values = {**snapshot_times(snapshot, kind), **overrides}
    data_label(kind, synthetic=snapshot.get("source") == "Synthetic learning example", **values)
