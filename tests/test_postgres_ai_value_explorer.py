"""The dashboard's pages run against PostgreSQL, and say what each figure covers.

Runs each page with Streamlit's AppTest against a disposable database holding the example
company (set SUNSTONE_TEST_DATABASE_URL). The figures themselves are checked against the CSV
files by tests/test_postgres_company_tables.py.
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager

import pytest

psycopg = pytest.importorskip("psycopg")
import streamlit as st  # noqa: E402
from company_database import company_database  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

from sunstone.config import REPO_ROOT  # noqa: E402

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))
import summary_answers  # noqa: E402

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

ENTRY_POINT = REPO_ROOT / "src" / "workloads" / "metrics_dashboard" / "ai_value_dashboard.py"
# The company's AI period, the default date range, and the providers on its bill.
AI_PERIOD = "May to November 2026"
# The sidebar's default months: the latest six with operations data.
DEFAULT_MONTHS = "June to November 2026"
PROVIDERS = "AWS, Example AI Vendor and Google Cloud"
# AI seats and AI usage over the AI period, from billing_charges.csv.
AI_SPEND_TILE = "$17,717"


@pytest.fixture(scope="module")
def company_settings(tmp_path_factory: pytest.TempPathFactory):
    with company_database(tmp_path_factory.mktemp("explorer")) as settings:
        yield settings


@pytest.fixture
def explorer(company_settings, monkeypatch: pytest.MonkeyPatch):
    """Runs a page of the explorer, reading the disposable database."""

    @contextmanager
    def connect():
        with psycopg.connect(company_settings.database_url) as conn:
            yield conn

    monkeypatch.setattr("sunstone.db.connection", connect)
    # sunstone.reporting binds connection when first imported; patch its copy too.
    monkeypatch.setattr("sunstone.reporting.connection", connect)
    st.cache_data.clear()

    def run_page(page_file: str | None = None) -> AppTest:
        app = AppTest.from_file(str(ENTRY_POINT), default_timeout=120).run()
        if page_file:
            app.switch_page(page_file).run()
        assert not app.exception, [exception.value for exception in app.exception]
        assert not app.error, [error.value for error in app.error]
        return app

    yield run_page
    st.cache_data.clear()


def _texts(app: AppTest) -> list[str]:
    return [element.value for element in [*app.caption, *app.subheader, *app.markdown]]


def test_the_summary_answers_the_five_questions_for_the_whole_company(explorer) -> None:
    app = explorer()

    assert [subheader.value for subheader in app.subheader] == [
        summary_answers.SPEND_QUESTION,
        summary_answers.WORK_QUESTION,
        summary_answers.SAVINGS_QUESTION,
        summary_answers.CASH_QUESTION,
        summary_answers.SALES_AND_RENEWALS_QUESTION,
    ]
    sentences = [markdown.value for markdown in app.markdown]
    assert any(
        AI_PERIOD in sentence and PROVIDERS in sentence and "Data as of" in sentence
        for sentence in sentences
    )
    assert any(
        sentence.startswith(f"We spent **{AI_SPEND_TILE}** on AI (billed cost) from {AI_PERIOD}")
        for sentence in sentences
    )
    # Every chart says which cost type, period and providers it covers.
    spend_caption = app.caption[0].value
    assert "billed cost" in spend_caption and AI_PERIOD in spend_caption
    assert PROVIDERS in spend_caption


def _sidebar_filter_keys(app: AppTest) -> set[str]:
    widgets = [*app.sidebar.select_slider, *app.sidebar.pills, *app.sidebar.multiselect]
    return {widget.key for widget in widgets}


def test_each_page_shows_only_the_filters_it_reads(explorer) -> None:
    assert _sidebar_filter_keys(explorer()) == set()
    assert _sidebar_filter_keys(explorer("app_pages/spend.py")) == {
        "filter-months",
        "filter-divisions",
        "filter-providers",
    }
    assert _sidebar_filter_keys(explorer("app_pages/value.py")) == {
        "filter-divisions",
        "filter-use-cases",
        "filter-providers",
    }


def test_the_overview_answers_for_the_ai_period(explorer) -> None:
    app = explorer("app_pages/overview.py")

    tiles = {metric.label: metric.value for metric in app.metric}
    assert tiles["AI spend (billed cost)"] == AI_SPEND_TILE
    assert tiles["Data as of (UTC)"] != "Nothing loaded"
    texts = _texts(app)
    assert any(AI_PERIOD in text and PROVIDERS in text for text in texts)


def test_the_spend_page_names_cost_type_range_and_providers(explorer) -> None:
    app = explorer("app_pages/spend.py")

    captions = [caption.value for caption in app.caption]
    for cost_type in ("Billed cost", "Billed cost per FOCUS ProviderName"):
        assert any(
            caption.startswith(cost_type) and DEFAULT_MONTHS in caption and PROVIDERS in caption
            for caption in captions
        ), cost_type


def test_the_spend_page_switches_to_usage_before_credits(explorer) -> None:
    app = explorer("app_pages/spend.py")

    app.segmented_control(key="spend-cost-basis").set_value("Usage before credits").run()

    assert not app.exception
    assert any(
        caption.value.startswith("Usage before credits") and DEFAULT_MONTHS in caption.value
        for caption in app.caption
    )


def test_the_impact_page_measures_tasks_over_the_ai_period(explorer) -> None:
    app = explorer("app_pages/impact.py")

    assert any(f"AI period, {AI_PERIOD}" in caption.value for caption in app.caption)
    app.segmented_control(key="impact-measure").set_value("Rework").run()
    assert not app.exception


def test_the_value_page_shows_unit_economics_for_the_chosen_use_cases(explorer) -> None:
    app = explorer("app_pages/value.py")

    unit_table = next(
        frame.value for frame in app.dataframe if "Cost per unit with AI (USD)" in frame.value
    )
    assert len(unit_table) == 10
    app.sidebar.multiselect(key="filter-use-cases").set_value(["UC-SUPPORT-01"]).run()
    assert not app.exception
    unit_table = next(
        frame.value for frame in app.dataframe if "Cost per unit with AI (USD)" in frame.value
    )
    assert unit_table["Use case"].tolist() == ["UC-SUPPORT-01 Ticket reply drafting"]


def test_the_evidence_page_shows_status_costs_usage_and_provenance(
    explorer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime
    from decimal import Decimal

    from sunstone import billing_status as bs
    from sunstone import reporting

    status = bs.MonthStatus(
        provider="aws",
        billing_period="2026-10",
        status=bs.OPEN,
        data_through=datetime(2026, 10, 30, 8, tzinfo=UTC),
        loaded_at=datetime(2026, 10, 30, 17, tzinfo=UTC),
        loaded_file_name="aws-focus_2026-10.csv",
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
            "period_start": datetime(2026, 10, 24, 17, tzinfo=UTC),
            "metric_value": Decimal(value),
        }
        for name, value in (("Invocations", "11"), ("InputTokenCount", "2420"))
    ]
    monkeypatch.setattr(reporting, "read_billing_status", lambda period, providers: [status])
    monkeypatch.setattr(reporting, "read_provider_usage_metrics", lambda period: usage)

    app = explorer("app_pages/evidence.py")

    status_table = next(item.value for item in app.dataframe if "Needs attention" in item.value)
    assert status_table["Status"].tolist() == ["Open (provisional)"]
    by_provider = next(item.value for item in app.dataframe if "Billed cost" in item.value)
    assert "Example AI Vendor" in by_provider.iloc[:, 0].tolist()
    bedrock = next(item.value for item in app.dataframe if "Model" in item.value)
    assert bedrock[["Calls", "Input tokens"]].values.tolist() == [["11", "2,420"]]
    coverage = next(item.value for item in app.dataframe if "Untagged share" in item.value)
    assert coverage["Provider"].iloc[0] == "All providers"
