"""Provider billing verification in throwaway databases only."""

import hashlib
import json
import os
from contextlib import contextmanager
from decimal import Decimal

import pytest
from focus_fixtures import cost_row, supplemental_row, write_csv
from psycopg.rows import dict_row
from test_postgres_provenance import database_settings, initialized_settings, psycopg
from typer.testing import CliRunner

from sunstone import cli
from sunstone.config import Settings
from sunstone.db import initialize_database
from sunstone.focus_dataset import columns, parse_value, sql_column
from sunstone.provider_billing import ingest_focus

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Requires a disposable PostgreSQL test database",
)


@pytest.mark.parametrize(
    "version,dataset",
    [
        ("1.0", "cost_and_usage"),
        ("1.1", "cost_and_usage"),
        ("1.2", "cost_and_usage"),
        ("1.3", "cost_and_usage"),
        ("1.4", "cost_and_usage"),
        ("1.3", "contract_commitment"),
        ("1.4", "billing_period"),
        ("1.4", "contract_commitment"),
        ("1.4", "invoice_detail"),
    ],
)
def test_every_supported_focus_field_roundtrips_in_postgres(
    initialized_settings, tmp_path, version, dataset
):
    row = cost_row(version) if dataset == "cost_and_usage" else supplemental_row(dataset, version)
    row["x_TestProviderDetails"] = '{"credits":[{"amount":"-0.0001"}],"cost_type":"regular"}'
    path = write_csv(tmp_path / "provider.csv", [row])
    table = "fact_cost" if dataset == "cost_and_usage" else "focus_" + dataset
    with psycopg.connect(initialized_settings.database_url, row_factory=dict_row) as conn:
        assert (
            ingest_focus(
                conn,
                path,
                version=version,
                dataset=dataset,
                source_system="provider",
                snapshot_key="2026-11",
            )
            == 1
        )
        result = conn.execute(f"SELECT * FROM sunstone.{table}").fetchone()
        for name, col in columns(version, dataset).items():
            expected = parse_value(row.get(name), col)
            actual = result[sql_column(name)]
            if col["type"] == "JSON" and expected:
                expected = json.loads(expected, parse_float=Decimal)
                # psycopg's default JSON decoder uses floats, inspect exact JSON
                # numerics separately below instead of changing global adapters.
                actual = json.loads(
                    conn.execute(
                        f"SELECT {sql_column(name)}::text FROM sunstone.{table}"
                    ).fetchone()[sql_column(name)],
                    parse_float=Decimal,
                )
            assert actual == expected, name
        assert result["source_payload"] == row
        batch = conn.execute("SELECT * FROM sunstone.ingestion_batch").fetchone()
        assert batch["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert batch["record_count"] == 1
        if dataset != "cost_and_usage":
            assert conn.execute("SELECT count(*) n FROM sunstone.fact_cost").fetchone()["n"] == 0


def test_provider_snapshot_refresh_reconciles_precise_totals_without_duplicates(
    initialized_settings, tmp_path
):
    row = cost_row()
    credit = {
        **row,
        "ChargeCategory": "Credit",
        "BilledCost": "-0.00234567890123456789",
        "EffectiveCost": "-0.00234567890123456789",
    }
    path = write_csv(tmp_path / "billing.csv", [row, row, credit])
    with psycopg.connect(initialized_settings.database_url) as conn:
        for _ in range(2):
            ingest_focus(
                conn,
                path,
                version="1.4",
                source_system="provider",
                snapshot_key="2026-11",
                use_case_id="UC-TEST",
            )
        assert conn.execute(
            "SELECT count(*), sum(billed_cost) FROM sunstone.fact_cost"
        ).fetchone() == (3, Decimal("0.02234567890123456789"))
        # A revised full snapshot changes a charge, removes one duplicate and
        # keeps the credit. Old charge values must not accumulate as new costs.
        revised = {**row, "BilledCost": "0.02", "EffectiveCost": "0.015"}
        write_csv(path, [revised, credit])
        ingest_focus(
            conn,
            path,
            version="1.4",
            source_system="provider",
            snapshot_key="2026-11",
            use_case_id="UC-TEST",
        )
        assert conn.execute(
            "SELECT count(*), sum(billed_cost) FROM sunstone.fact_cost"
        ).fetchone() == (2, Decimal("0.01765432109876543211"))
        total = conn.execute(
            "SELECT total_effective_cost FROM sunstone.v_use_case_financial_summary WHERE use_case_id='UC-TEST'"
        ).fetchone()[0]
        assert total == Decimal("0.01265432109876543211")
        assert conn.execute("SELECT count(*) FROM sunstone.ingestion_batch").fetchone()[0] == 3


def test_refresh_rollback_preserves_previous_snapshot_and_connection_is_reusable(
    initialized_settings, tmp_path
):
    path = write_csv(tmp_path / "billing.csv", [cost_row()])
    with psycopg.connect(initialized_settings.database_url) as conn:
        ingest_focus(conn, path, version="1.4", source_system="provider", snapshot_key="month")
        conn.execute(
            "ALTER TABLE sunstone.fact_cost ADD CONSTRAINT test_reject_cost CHECK (effective_cost < 1)"
        )
        conn.commit()
        previous = conn.execute(
            "SELECT cost_id, ingestion_batch_id FROM sunstone.fact_cost"
        ).fetchall()
        write_csv(path, [{**cost_row(), "EffectiveCost": "2"}])
        with pytest.raises(psycopg.errors.CheckViolation):
            ingest_focus(conn, path, version="1.4", source_system="provider", snapshot_key="month")
        assert (
            conn.execute("SELECT cost_id, ingestion_batch_id FROM sunstone.fact_cost").fetchall()
            == previous
        )
        assert conn.execute("SELECT count(*) FROM sunstone.ingestion_batch").fetchone()[0] == 1
        write_csv(path, [cost_row()])
        ingest_focus(conn, path, version="1.4", source_system="provider", snapshot_key="month")


def test_replacement_is_scoped_to_its_provider_and_partition(initialized_settings, tmp_path):
    path = write_csv(tmp_path / "billing.csv", [cost_row()])
    with psycopg.connect(initialized_settings.database_url) as conn:
        for source, key in [
            ("provider-a", "month-1"),
            ("provider-a", "month-2"),
            ("provider-b", "month-1"),
        ]:
            ingest_focus(conn, path, version="1.4", source_system=source, snapshot_key=key)
        write_csv(path, [], headers=list(cost_row()))
        ingest_focus(
            conn,
            path,
            version="1.4",
            source_system="provider-a",
            snapshot_key="month-1",
            allow_empty=True,
        )
        assert conn.execute("SELECT count(*) FROM sunstone.fact_cost").fetchone()[0] == 2


def test_cost_cli_import_and_explain_show_provider_provenance(
    initialized_settings, tmp_path, monkeypatch
):
    path = write_csv(tmp_path / "provider-charges.csv", [cost_row()])

    @contextmanager
    def connect():
        with psycopg.connect(initialized_settings.database_url) as conn:
            yield conn

    monkeypatch.setattr(cli, "connection", connect)
    runner = CliRunner()
    result = runner.invoke(
        cli.app,
        [
            "billing",
            "load",
            str(path),
            "--focus-version",
            "1.4",
            "--source-system",
            "test-provider",
            "--snapshot-key",
            "2026-11",
            "--use-case",
            "UC-TEST",
        ],
    )
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli.app, ["metrics", "explain", "UC-TEST"])
    assert result.exit_code == 0, result.output
    assert "provider-charges.csv" in result.output
    assert hashlib.sha256(path.read_bytes()).hexdigest() in result.output
    assert "focus-provider-snapshot-v1" in result.output
    assert "sku=sku-test-input" in result.output
    assert "invoice=invoice-202611" in result.output
    assert "billed_cost=0.01234567890123456789" in result.output


def test_upgrade_preserves_view_permissions_and_existing_billing(database_settings, tmp_path):
    old_dir = tmp_path / "old_sql"
    old_dir.mkdir()
    for name in (
        "001_schema.sql",
        "002_core_tables.sql",
        "003_views.sql",
        "004_ingestion_batch.sql",
    ):
        (old_dir / name).write_bytes((database_settings.sql_dir / name).read_bytes())
    initialize_database(Settings(database_settings.database_url, old_dir))
    with psycopg.connect(database_settings.database_url) as conn:
        from sunstone.config import REPO_ROOT
        from sunstone.ingestion import ingest_cost

        ingest_cost(conn, REPO_ROOT / "data/sample/focus_cost.csv")
        before = conn.execute(
            "SELECT cost_id, effective_cost, ingestion_batch_id FROM sunstone.fact_cost ORDER BY cost_id"
        ).fetchall()
        conn.execute("GRANT SELECT ON sunstone.v_use_case_financial_summary TO PUBLIC")
        conn.execute(
            "ALTER VIEW sunstone.v_use_case_financial_summary SET (security_barrier=true)"
        )
        conn.commit()
    # The upgrade applies every migration after the old ones, whatever later ones exist.
    assert initialize_database(database_settings) == sorted(
        path.name
        for path in database_settings.sql_dir.glob("*.sql")
        if not (old_dir / path.name).exists()
    )
    with psycopg.connect(database_settings.database_url) as conn:
        assert (
            conn.execute(
                "SELECT cost_id, effective_cost, ingestion_batch_id FROM sunstone.fact_cost ORDER BY cost_id"
            ).fetchall()
            == before
        )
        assert conn.execute(
            "SELECT has_table_privilege('public', 'sunstone.v_use_case_financial_summary', 'SELECT')"
        ).fetchone()[0]
        assert conn.execute(
            "SELECT reloptions FROM pg_class WHERE oid='sunstone.v_use_case_financial_summary'::regclass"
        ).fetchone()[0] == ["security_barrier=true"]
        assert (
            conn.execute("SELECT count(*) FROM sunstone.v_use_case_financial_summary").fetchone()[
                0
            ]
            > 0
        )
