"""The AI value explorer's spend on a cost basis: what credits hide, and how months add up."""

from __future__ import annotations

import sys

import pandas as pd
import pytest

from sunstone import metrics
from sunstone.config import REPO_ROOT

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))
import dashboard_data  # noqa: E402

# Shaped like the real November 2026 bills: Bedrock filed under "Other" with a credit
# cancelling it, and a Google Cloud free-tier discount as a negative Usage row.
CHARGES = pd.DataFrame(
    {
        "ServiceProviderName": ["AWS", "AWS", "Google Cloud", "Google Cloud"],
        "ServiceCategory": ["Other", "Other", None, None],
        "ServiceName": [
            "Amazon Bedrock Service",
            "Amazon Bedrock Service",
            "Compute Engine",
            "Compute Engine",
        ],
        "ChargeCategory": ["Usage", "Credit", "Usage", "Usage"],
        "BilledCost": [0.036501, -0.036501, 0.60269, -0.603078],
        "EffectiveCost": [0.036501, -0.036501, 0.60269, -0.603078],
        "charge_period_start": pd.to_datetime(["2026-11-02"] * 4),
        "division_id": ["DIV-ENG", "DIV-ENG", None, None],
    }
)


def test_usage_before_credits_shows_the_ai_spend_that_credits_hide() -> None:
    monthly = dashboard_data.monthly_spend(CHARGES, metrics.COST_BASIS_USAGE_BEFORE_CREDITS)
    billed = dashboard_data.monthly_spend(CHARGES, metrics.COST_BASIS_BILLED)

    def amount(spend: pd.DataFrame, provider: str, kind: str) -> float:
        row = spend[(spend["Provider"] == provider) & (spend["Kind"] == kind)]
        return float(row["Amount (USD)"].iloc[0])

    assert amount(monthly, "AWS", dashboard_data.AI_SPEND) == pytest.approx(0.036501)
    assert amount(billed, "AWS", dashboard_data.AI_SPEND) == pytest.approx(0.0)
    # The free-tier discount is a negative Usage row, so it stays in usage before credits.
    assert amount(monthly, "Google Cloud", dashboard_data.OTHER_CLOUD_SPEND) == pytest.approx(
        -0.000388
    )


def test_an_unknown_cost_basis_is_refused() -> None:
    with pytest.raises(ValueError, match="cost basis"):
        dashboard_data.charge_amounts(CHARGES, "Amortized")
