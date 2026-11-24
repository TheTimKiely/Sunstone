import json
import os
from contextlib import contextmanager

import pytest
from focus_fixtures import cost_row, write_csv
from test_dashboard_economics import usage_row
from test_postgres_provenance import database_settings, initialized_settings, psycopg

from sunstone.ingestion import ingest_usage
from sunstone.provider_billing import ingest_focus
from workloads.dashboard.economics_data import read_postgres

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"), reason="Requires disposable PostgreSQL"
)


@pytest.mark.parametrize(
    "provider_start,provider_end",
    [
        ("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        ("2026-11-01T07:00:00Z", "2026-12-01T08:00:00Z"),
    ],
)
def test_dashboard_database_reader_filters_project_period_and_demo_data(
    initialized_settings, tmp_path, monkeypatch, provider_start, provider_end
):
    project = "project-test"
    usage = usage_row()
    usage["metadata_json"] = json.dumps({"sunstone_project_id": project})
    other = {
        **usage,
        "usage_id": "other-project",
        "source_record_id": "other-response",
        "metadata_json": json.dumps({"sunstone_project_id": "other-project"}),
    }
    unknown = {
        **usage,
        "usage_id": "unknown-project",
        "source_record_id": "unknown-response",
        "metadata_json": "{}",
    }
    with psycopg.connect(initialized_settings.database_url) as conn:
        ingest_usage(conn, write_csv(tmp_path / "usage.csv", [usage, other, unknown]))
        cost = cost_row("1.2")
        cost["SubAccountId"] = project
        cost["BillingPeriodStart"] = provider_start
        cost["BillingPeriodEnd"] = provider_end
        path = write_csv(tmp_path / "focus.csv", [cost])
        ingest_focus(
            conn,
            path,
            version="1.2",
            source_system="gcp-focus:source:project=project-test",
            snapshot_key="month",
        )

    @contextmanager
    def connect():
        with psycopg.connect(initialized_settings.database_url) as conn:
            yield conn

    monkeypatch.setattr("sunstone.db.connection", connect)
    snapshot = read_postgres(project, "2026-11")
    assert len(snapshot["costs"]) == 1
    assert len(snapshot["usage"]) == 1
    assert snapshot["unattributed_usage"] == 1
    assert snapshot["costs"][0]["source_filename"] == "focus.csv"
    assert snapshot["usage"][0]["source_filename"] == "usage.csv"
    assert read_postgres(project, "2026-10")["costs"] == []
    assert read_postgres("other-project", "2026-11")["costs"] == []


def test_postgres_selection_executes_real_database_query(
    initialized_settings, tmp_path, monkeypatch
):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    from sunstone.config import REPO_ROOT

    cost = cost_row("1.2")
    cost.update(
        SubAccountId="project-test",
        BillingPeriodStart="2026-11-01T07:00:00Z",
        BillingPeriodEnd="2026-11-30T08:00:00Z",
    )
    with psycopg.connect(initialized_settings.database_url) as conn:
        ingest_focus(
            conn,
            write_csv(tmp_path / "provider.csv", [cost]),
            version="1.2",
            source_system="gcp-focus:source:project=project-test",
            snapshot_key="2026-11",
        )

    @contextmanager
    def connect():
        with psycopg.connect(initialized_settings.database_url) as conn:
            yield conn

    monkeypatch.setattr("sunstone.db.connection", connect)
    # sunstone.reporting binds connection when first imported, which an earlier test may have
    # done already; patch its copy too, or the billing status panel opens DATABASE_URL.
    monkeypatch.setattr("sunstone.reporting.connection", connect)
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(tmp_path))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(tmp_path / "no-runs"))
    st.cache_data.clear()
    try:
        for page in ("billing", "usage"):
            app = AppTest.from_file(
                str(REPO_ROOT / "src/workloads/dashboard/app.py"), default_timeout=20
            ).run()
            app.switch_page(f"app_pages/{page}.py").run()
            app.text_input(key=page + ":project").set_value("project-test").run()
            app.text_input(key=page + ":period").set_value("2026-11").run()
            app.get("button_group")[0].set_value("PostgreSQL imports").run()
            assert not app.exception
            assert not app.error, [error.value for error in app.error]
            if page == "usage":
                assert any(
                    metric.label == "Cost and usage line items" and metric.value == "1"
                    for metric in app.metric
                )
            else:
                assert app.metric[0].label == "Billed cost"
                assert any(
                    "Service" in table.value and table.value["Records"].sum() == 1
                    for table in app.dataframe
                )
            assert len(app.get("echarts_chart")) >= 2
    finally:
        st.cache_data.clear()
