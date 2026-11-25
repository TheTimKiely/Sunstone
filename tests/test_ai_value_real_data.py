"""Real cloud charges: which services count as AI, spend before credits, and reading them."""

from __future__ import annotations

from decimal import Decimal

import pytest

from sunstone import metrics, reporting
from sunstone.ai_services import is_ai_service


def charge(
    provider: str,
    service: str,
    category: str,
    charge_category: str,
    billed: str,
    effective: str,
    **extra,
):
    return {
        "provider_label": provider,
        "service_name": service,
        "service_category": category,
        "charge_category": charge_category,
        "billing_currency": "USD",
        "billed_cost": Decimal(billed),
        "effective_cost": Decimal(effective),
        "tags": {},
        **extra,
    }


# Shaped like the real November 2026 data: Bedrock under "Other", credits cancelling usage,
# and Google Cloud charges with no ServiceCategory.
ROWS = [
    charge("AWS", "Amazon Bedrock Service", "Other", "Usage", "0.036501", "0.036501"),
    charge("AWS", "Amazon Bedrock Service", "Other", "Credit", "-0.036501", "-0.036501"),
    charge("AWS", "Amazon Simple Storage Service", "Storage", "Usage", "0.000688", "0.000688"),
    charge("AWS", "Amazon Simple Storage Service", "Storage", "Credit", "-0.000688", "-0.000688"),
    charge("Google Cloud", "Vertex AI", None, "Usage", "0.000428", "0.000428"),
    charge("Google Cloud", "Compute Engine", None, "Usage", "0.60269", "0.60269"),
    charge("Google Cloud", "Compute Engine", None, "Usage", "-0.603078", "-0.603078"),
]


@pytest.mark.parametrize(
    "category,name,expected",
    [
        ("AI and Machine Learning", "Model API", True),
        ("Other", "Amazon Bedrock Service", True),  # AWS files Bedrock under Other
        (None, "Vertex AI", True),  # Google Cloud leaves ServiceCategory empty
        ("Other", "Claude 3 Haiku (Amazon Bedrock Edition)", True),
        ("Storage", "Amazon Simple Storage Service", False),
        (None, None, False),
    ],
)
def test_ai_services_are_found_by_category_or_by_name(category, name, expected):
    assert is_ai_service(category, name) is expected


def test_usage_before_credits_shows_the_ai_spend_that_credits_hide():
    by_provider = {
        row["Group"]: row
        for row in metrics.ai_and_cloud_spend_by_group(
            ROWS, lambda row: row["provider_label"], metrics.COST_BASIS_USAGE_BEFORE_CREDITS
        )
    }
    billed = {
        row["Group"]: row
        for row in metrics.ai_and_cloud_spend_by_group(
            ROWS, lambda row: row["provider_label"], metrics.COST_BASIS_BILLED
        )
    }

    assert by_provider["AWS"]["AI spend"] == Decimal("0.036501")
    assert billed["AWS"]["AI spend"] == Decimal("0.000000")  # the credit cancels it
    assert by_provider["Google Cloud"]["AI spend"] == Decimal("0.000428")
    # Google's free-tier discount is a negative Usage row, so it stays in usage before credits.
    assert by_provider["Google Cloud"]["Other cloud spend"] == Decimal("-0.000388")


def test_an_unknown_cost_basis_is_refused():
    with pytest.raises(ValueError, match="cost basis"):
        metrics.ai_and_cloud_spend_by_group(ROWS, lambda row: "x", "Amortized")


def test_charges_are_read_read_only_with_a_provider_label(monkeypatch):
    class Cursor:
        description = [type("Column", (), {"name": "source_system"})]

        def fetchall(self):
            return [("aws-focus:bucket/export",), ("gcp-focus:table:project=p",)]

    class Connection:
        statements: list[str] = []

        def execute(self, statement, parameters=None):
            self.statements.append(statement)
            return Cursor()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    conn = Connection()
    monkeypatch.setattr(reporting, "connection", lambda: conn)

    rows = reporting.read_provider_charges("2026-11")

    assert conn.statements[0] == "SET TRANSACTION READ ONLY"
    assert [row["provider_label"] for row in rows] == ["AWS", "Google Cloud"]
