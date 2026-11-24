"""The AI value explorer's view of real cloud accounts: AI services, spend, and the panels."""

from __future__ import annotations

import sys
from decimal import Decimal

import pytest
from streamlit.testing.v1 import AppTest

from sunstone import metrics, reporting
from sunstone.ai_services import is_ai_service
from sunstone.config import REPO_ROOT

METRICS_DASHBOARD_DIR = REPO_ROOT / "src" / "workloads" / "metrics_dashboard"
sys.path.insert(0, str(METRICS_DASHBOARD_DIR))

import real_data_panels as real  # noqa: E402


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


def test_the_real_spend_panel_groups_by_service_and_keeps_fractions_of_a_cent():
    panel = real.build_real_spend_panel(
        ROWS,
        real.GROUP_BY_SERVICE,
        metrics.COST_BASIS_USAGE_BEFORE_CREDITS,
        real.REAL_SPEND_AI_ONLY,
        "2026-11",
        "USD",
    )

    first = panel.amounts_by_group.iloc[0]
    assert (first["group"], first["bar_label"]) == ("Amazon Bedrock Service", "$0.036501")
    assert panel.axis_tick_format == real.REAL_AXIS_TICK_FORMAT
    assert "Usage before credits" in panel.description and "2026-11" in panel.description


def test_untagged_charges_are_shown_as_untagged_with_the_tag_coverage():
    panel = real.build_real_spend_panel(
        ROWS,
        real.GROUP_BY_DIVISION,
        metrics.COST_BASIS_BILLED,
        real.REAL_SPEND_CLOUD_AND_AI,
        "2026-11",
        "USD",
    )

    assert panel.amounts_by_group["group"].tolist() == ["Untagged"]
    assert "0 of 7 charges have a division tag" in panel.description


def test_more_groups_than_colours_are_combined():
    rows = [
        charge("AWS", f"Service {index:02d}", "Other", "Usage", str(index), str(index))
        for index in range(1, 13)
    ]

    panel = real.build_real_spend_panel(
        rows,
        real.GROUP_BY_SERVICE,
        metrics.COST_BASIS_BILLED,
        real.REAL_SPEND_CLOUD_AND_AI,
        "2026-11",
        "USD",
    )

    assert len(panel.amounts_by_group) == real.MAXIMUM_GROUPS_SHOWN
    assert panel.amounts_by_group["group"].iloc[-1] == "All others (4)"
    assert panel.amounts_by_group["records"].tolist()[-1] == 4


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


def test_the_explorer_shows_real_spend_and_explains_the_value_panels(monkeypatch):
    import streamlit as st

    st.cache_data.clear()
    real_rows = [{**row, "provider": "aws"} for row in ROWS]
    monkeypatch.setattr(reporting, "read_provider_charges", lambda billing_period: real_rows)
    monkeypatch.chdir(METRICS_DASHBOARD_DIR)

    app = AppTest.from_file(
        str(METRICS_DASHBOARD_DIR / "ai_value_dashboard.py"), default_timeout=120
    )
    app.run()
    app.sidebar.radio(key="data-source").set_value(real.DATA_REAL).run()

    assert not app.exception
    assert any("your cloud accounts" in markdown.value for markdown in app.markdown)
    amounts = next(item.value for item in app.dataframe if "ai_usd" in item.value)
    assert amounts["group"].tolist() == ["AWS", "Google Cloud"]
    assert sum(real.NEEDS_BUSINESS_DATA == info.value for info in app.info) == 6
    st.cache_data.clear()


def test_the_evidence_tab_shows_status_costs_and_bedrock_usage(monkeypatch):
    from datetime import UTC, datetime

    import streamlit as st

    from sunstone import billing_status as bs

    st.cache_data.clear()
    status = bs.MonthStatus(
        provider="aws",
        billing_period="2026-11",
        status=bs.OPEN,
        data_through=datetime(2026, 11, 24, 8, tzinfo=UTC),
        loaded_at=datetime(2026, 11, 24, 17, tzinfo=UTC),
        loaded_file_name="aws-focus_2026-11.csv",
        row_count=394,
        billed_cost_by_currency={},
        findings=(bs.Finding(bs.OK, "394 rows, as the load recorded."),),
    )
    usage = [
        {
            "region_id": "us-east-2",
            "model_id": "anthropic.claude-3-haiku-20240307-v1:0",
            "metric_name": name,
            "metric_unit": "Count" if name == "Invocations" else "Tokens",
            "period_start": datetime(2026, 11, 24, 17, tzinfo=UTC),
            "metric_value": Decimal(value),
        }
        for name, value in (("Invocations", "11"), ("InputTokenCount", "2420"))
    ]
    monkeypatch.setattr(
        reporting, "read_provider_charges", lambda period: [{**r, "provider": "aws"} for r in ROWS]
    )
    monkeypatch.setattr(reporting, "read_billing_status", lambda period, providers: [status])
    monkeypatch.setattr(reporting, "read_provider_usage_metrics", lambda period: usage)
    monkeypatch.chdir(METRICS_DASHBOARD_DIR)

    app = AppTest.from_file(
        str(METRICS_DASHBOARD_DIR / "ai_value_dashboard.py"), default_timeout=120
    )
    app.run()
    app.sidebar.radio(key="data-source").set_value(real.DATA_REAL).run()

    assert not app.exception
    assert app.tabs[-1].label == "Data and evidence"
    status_table = next(item.value for item in app.dataframe if "Needs attention" in item.value)
    assert status_table["Status"].tolist() == ["Open (provisional)"]
    categories = next(item.value for item in app.dataframe if "Charge category" in item.value)
    assert "Credit" in categories["Charge category"].tolist()
    bedrock = next(item.value for item in app.dataframe if "Model" in item.value)
    assert bedrock[["Calls", "Input tokens"]].values.tolist() == [["11", "2,420"]]
    st.cache_data.clear()
