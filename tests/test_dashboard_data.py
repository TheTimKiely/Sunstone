"""The AI value explorer's spend on a cost basis: what credits hide, how months add up, and
which cloud services support AI."""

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
        "use_case_id": [None] * 4,
    }
)

# Shaped like the real customer email workload: a Lambda function allocated to ticket reply
# drafting supports AI; the Vertex AI charge of complaint triage is AI itself, use case or not;
# an S3 bucket with no use case is other cloud.
CHARGES_WITH_USE_CASES = pd.DataFrame(
    {
        "ServiceProviderName": ["AWS", "AWS", "Google Cloud", "AWS"],
        "ServiceCategory": ["Compute", "Compute", None, "Storage"],
        "ServiceName": [
            "AWS Lambda",
            "AWS Lambda",
            "Vertex AI",
            "Amazon Simple Storage Service",
        ],
        "ChargeCategory": ["Usage", "Usage", "Usage", "Usage"],
        "BilledCost": [0.25, 0.50, 2.00, 4.00],
        "EffectiveCost": [0.25, 0.50, 2.00, 4.00],
        "charge_period_start": pd.to_datetime(["2026-11-02"] * 4),
        "division_id": ["DIV-SUPPORT", "DIV-SUPPORT", "DIV-SUPPORT", None],
        "use_case_id": ["UC-SUPPORT-01", "UC-SUPPORT-01", "UC-SUPPORT-03", None],
    }
)
USE_CASES = pd.DataFrame({"use_case_id": ["UC-SUPPORT-01"], "name": ["Ticket reply drafting"]})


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


def test_a_charge_with_a_use_case_supports_ai_unless_it_is_ai_itself() -> None:
    kinds = dashboard_data.spend_kind(CHARGES_WITH_USE_CASES)

    assert list(kinds) == [
        dashboard_data.CLOUD_SUPPORTING_AI_SPEND,
        dashboard_data.CLOUD_SUPPORTING_AI_SPEND,
        dashboard_data.AI_SPEND,
        dashboard_data.OTHER_CLOUD_SPEND,
    ]


def test_cloud_services_supporting_ai_add_up_per_use_case_and_service() -> None:
    supporting = dashboard_data.cloud_services_supporting_ai(
        CHARGES_WITH_USE_CASES, USE_CASES, metrics.COST_BASIS_BILLED
    )

    # Only the two Lambda charges: $0.25 + $0.50.
    assert supporting.to_dict("records") == [
        {
            "Use case": "Ticket reply drafting",
            "Provider": "AWS",
            "Service": "AWS Lambda",
            "Amount (USD)": pytest.approx(0.75),
            "Charges": 2,
        }
    ]


def test_ai_credits_are_the_credits_on_ai_charges_as_a_positive_amount() -> None:
    # The Bedrock credit counts; the Google Cloud discount is not a credit and not AI.
    assert dashboard_data.ai_credits_usd(CHARGES) == pytest.approx(0.036501)
