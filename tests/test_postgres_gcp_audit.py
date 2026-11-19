"""Audit pipeline tests use only disposable PostgreSQL and mocked Google clients."""

import os
from contextlib import contextmanager
from decimal import Decimal

import pytest
from test_gcp_audit import audit_setup
from test_postgres_provenance import database_settings, initialized_settings, psycopg

from sunstone.db import initialize_database

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"), reason="Requires disposable PostgreSQL"
)


@pytest.mark.parametrize("billing_rows", [0, 1])
def test_full_audit_download_ingestion_is_idempotent_and_empty_billing_keeps_costs(
    initialized_settings, audit_setup, billing_rows
):
    from test_gcp_audit import AuditClient

    from sunstone.billing.gcp_audit import sync_gcp
    from sunstone.config import REPO_ROOT
    from sunstone.ingestion import ingest_cost

    with psycopg.connect(initialized_settings.database_url) as conn:
        ingest_cost(conn, REPO_ROOT / "data/sample/focus_cost.csv")

    @contextmanager
    def connect():
        with psycopg.connect(initialized_settings.database_url) as conn:
            yield conn

    for _ in range(2):
        report = sync_gcp(
            **audit_setup,
            client=AuditClient(billing_rows=billing_rows),
            ingest=True,
            connect=connect,
            initialize=lambda: initialize_database(initialized_settings),
        )
        assert report["errors"] == []
        assert report["database"]["usage_ingested"] == 1
        assert report["database"]["cost_ingested"] == billing_rows
        assert report["database"]["usage_after"][0] == 1
    with psycopg.connect(initialized_settings.database_url) as conn:
        assert conn.execute("SELECT count(*) FROM sunstone.fact_ai_usage").fetchone()[0] == 1
        assert (
            conn.execute("SELECT count(*) FROM sunstone.fact_cost").fetchone()[0]
            == 3 + billing_rows
        )
        if billing_rows:
            assert conn.execute(
                "SELECT billed_cost FROM sunstone.fact_cost WHERE provider_snapshot_id IS NOT NULL"
            ).fetchone()[0] == Decimal("0.01234567890123456789")


def test_native_google_preview_import_keeps_unknown_invoice_fields_null(
    initialized_settings, audit_setup
):
    from test_gcp_audit import GooglePreviewClient

    from sunstone.billing.gcp_audit import sync_gcp

    @contextmanager
    def connect():
        with psycopg.connect(initialized_settings.database_url) as conn:
            yield conn

    report = sync_gcp(
        **audit_setup,
        client=GooglePreviewClient(billing_rows=1),
        ingest=True,
        connect=connect,
        initialize=lambda: initialize_database(initialized_settings),
    )
    assert report["errors"] == []
    assert report["database"]["cost_ingested"] == 1
    with psycopg.connect(initialized_settings.database_url) as conn:
        assert conn.execute(
            "SELECT billing_account_name, invoice_issuer_name, service_category FROM sunstone.fact_cost"
        ).fetchone() == (None, None, None)
        metadata = conn.execute(
            "SELECT source_metadata FROM sunstone.ingestion_batch WHERE domain='cost'"
        ).fetchone()[0]
        assert metadata["SourceProfile"] == "gcp-native-focus-1.2"


def test_both_default_commands_ingest_one_shared_cost_snapshot_without_touching_application_telemetry(
    initialized_settings, audit_setup
):
    from test_gcp_audit import GooglePreviewClient

    from sunstone.billing.gcp_audit import sync_billing_gcp, sync_usage_gcp

    class CostConnection:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def execute(self, sql, *args):
            assert "fact_ai_usage" not in sql, (
                "Default command must not read or write application telemetry"
            )
            return self.conn.execute(sql, *args)

    @contextmanager
    def connect():
        with psycopg.connect(initialized_settings.database_url) as conn:
            yield CostConnection(conn)

    options = {
        key: value
        for key, value in audit_setup.items()
        if key not in {"domain", "telemetry", "monitoring_session"}
    }
    for command in (sync_usage_gcp, sync_billing_gcp):
        report = command(
            **options,
            client=GooglePreviewClient(billing_rows=1),
            ingest=True,
            connect=connect,
            initialize=lambda: initialize_database(initialized_settings),
        )
        assert report["errors"] == [], report["errors"]
        assert report["database"]["cost_ingested"] == 1
        assert report["database"]["usage_ingested"] == 0
        assert "usage_before" not in report["database"]
        assert report["telemetry"]["status"] == "NOT_REQUESTED"
    with psycopg.connect(initialized_settings.database_url) as conn:
        assert conn.execute("SELECT count(*) FROM sunstone.fact_cost").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM sunstone.fact_ai_usage").fetchone()[0] == 0
