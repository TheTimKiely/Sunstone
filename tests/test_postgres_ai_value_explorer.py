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
import answers  # noqa: E402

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
AI_SPEND_TILE = "$18,071"
# AI spend, cloud services that support AI and staff time on AI over the AI period, from
# billing_charges.csv, timesheet_entries.csv and ai_work_items.csv.
TOTAL_COST_OF_AI = "$37,574"
# The pages that answer for the whole company, with no filters, besides the Summary.
ANSWERS_PAGES = [
    "app_pages/use_cases.py",
    "app_pages/sales_and_renewals.py",
    "app_pages/how_we_worked_this_out.py",
]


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
        answers.SPEND_QUESTION,
        answers.WORK_QUESTION,
        answers.SAVINGS_QUESTION,
        answers.CASH_QUESTION,
        answers.SALES_AND_RENEWALS_QUESTION,
    ]
    sentences = [markdown.value for markdown in app.markdown]
    assert any(
        AI_PERIOD in sentence and PROVIDERS in sentence and "Data as of" in sentence
        for sentence in sentences
    )
    assert any(
        sentence.startswith(f"The total cost of AI from {AI_PERIOD} was **{TOTAL_COST_OF_AI}**")
        and f"**{AI_SPEND_TILE}** of AI seats and model usage (billed cost)" in sentence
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
    for answers_page in ANSWERS_PAGES:
        assert _sidebar_filter_keys(explorer(answers_page)) == set(), answers_page


def test_the_spend_page_names_cost_type_range_and_providers(explorer) -> None:
    app = explorer("app_pages/spend.py")

    captions = [caption.value for caption in app.caption]
    for cost_type in ("Billed cost", "Billed cost per FOCUS ProviderName"):
        assert any(
            caption.startswith(cost_type) and DEFAULT_MONTHS in caption and PROVIDERS in caption
            for caption in captions
        ), cost_type


def test_the_spend_page_looks_at_one_division_or_project(explorer) -> None:
    app = explorer("app_pages/spend.py")

    def sentences() -> list[str]:
        return [markdown.value for markdown in app.markdown]

    # The first division is chosen to begin with.
    assert any(
        sentence.startswith(f"The total cost of AI for Sales from {DEFAULT_MONTHS} was")
        for sentence in sentences()
    )

    app.segmented_control(key="spend-group-by").set_value("Project").run()

    assert not app.exception
    # Sales and Marketing share this project, owned by Sales.
    assert any(
        sentence.startswith(
            f"The total cost of AI for New Customer Acquisition from {DEFAULT_MONTHS} was"
        )
        for sentence in sentences()
    )


def test_the_spend_page_switches_to_usage_before_credits(explorer) -> None:
    app = explorer("app_pages/spend.py")

    app.segmented_control(key="spend-cost-basis").set_value("Usage before credits").run()

    assert not app.exception
    assert any(
        caption.value.startswith("Usage before credits") and DEFAULT_MONTHS in caption.value
        for caption in app.caption
    )


def test_the_use_cases_page_shows_every_use_case_and_the_first_one_by_month(explorer) -> None:
    app = explorer("app_pages/use_cases.py")

    table = app.dataframe(key="use-cases-table").value
    assert len(table) == 10
    first = table.iloc[0]
    assert app.subheader[0].value == f"{first['Use case']} ({first['Team']})"
    assert any(
        caption.value.startswith(f"Cost per piece of work, {AI_PERIOD}") for caption in app.caption
    )


def test_the_sales_and_renewals_page_shows_each_group_and_how_outcomes_are_shared(
    explorer,
) -> None:
    app = explorer("app_pages/sales_and_renewals.py")

    assert [subheader.value for subheader in app.subheader] == ["Customers renewed", "Deals won"]
    frames = [frame.value for frame in app.dataframe]
    renewal_groups = next(frame for frame in frames if "Renewal rate" in frame.columns)
    assert renewal_groups.index.tolist() == ["With AI support", "Without AI (comparison group)"]
    shares = next(frame for frame in frames if "Extra customers or deals" in frame.columns)
    assert len(shares) == 5  # two Support use cases and three sales tools


def test_how_we_worked_this_out_shows_the_rules_status_costs_usage_and_provenance(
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

    app = explorer("app_pages/how_we_worked_this_out.py")

    status_table = next(item.value for item in app.dataframe if "Needs attention" in item.value)
    assert status_table["Status"].tolist() == ["Open (provisional)"]
    by_provider = next(item.value for item in app.dataframe if "Billed cost" in item.value)
    assert "Example AI Vendor" in by_provider.iloc[:, 0].tolist()
    bedrock = next(item.value for item in app.dataframe if "Model" in item.value)
    assert bedrock[["Calls", "Input tokens"]].values.tolist() == [["11", "2,420"]]
    coverage = next(item.value for item in app.dataframe if "Untagged share" in item.value)
    assert coverage["Provider"].iloc[0] == "All providers"
    seats = next(
        item.value for item in app.dataframe if "Split equally (for comparison)" in item.value
    )
    assert len(seats) == 10
