"""Tests for the provider and date range filters on the value calculations' tables."""

from __future__ import annotations

import pandas as pd

from sunstone.company_tables import with_providers, with_spend_and_usage_in_range


def _tables() -> dict[str, pd.DataFrame]:
    return {
        "billing_charges": pd.DataFrame(
            {
                "ServiceProviderName": ["AWS", "Google Cloud", "AWS"],
                "charge_period_start": pd.to_datetime(["2026-04-30", "2026-05-01", "2026-06-01"]),
                "BilledCost": [1.0, 2.0, 4.0],
            }
        ),
        "ai_usage_events": pd.DataFrame(
            {"event_timestamp": ["2026-04-30 23:59:00", "2026-05-15 08:00:00"]}
        ),
        "tasks": pd.DataFrame({"created_at": pd.to_datetime(["2025-11-03", "2026-05-04"])}),
    }


def test_with_providers_keeps_only_those_providers_charges() -> None:
    tables = _tables()

    kept = with_providers(tables, ["AWS"])

    assert kept["billing_charges"]["BilledCost"].tolist() == [1.0, 4.0]
    assert len(tables["billing_charges"]) == 3  # the tables passed in are unchanged


def test_the_range_limits_spend_and_usage_but_not_tasks() -> None:
    kept = with_spend_and_usage_in_range(
        _tables(), pd.Timestamp("2026-05-01"), pd.Timestamp("2026-06-01")
    )

    # Start included, end not.
    assert kept["billing_charges"]["BilledCost"].tolist() == [2.0]
    assert kept["ai_usage_events"]["event_timestamp"].tolist() == ["2026-05-15 08:00:00"]
    # Tasks keep their whole history, so the baseline is still there to compare with.
    assert len(kept["tasks"]) == 2
