"""Live PostgreSQL checks; set SUNSTONE_TEST_DATABASE_URL to an admin connection.

Each test creates and drops its own database. The supplied database is never
modified; its role must have CREATE DATABASE privilege.
"""

from __future__ import annotations

import csv
import hashlib
import os
from decimal import Decimal
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import sql  # noqa: E402 - imported after the setup above, on purpose
from psycopg.conninfo import make_conninfo  # noqa: E402 - imported after the setup above, on purpose
from psycopg.rows import dict_row  # noqa: E402 - imported after the setup above, on purpose
from typer.testing import CliRunner  # noqa: E402 - imported after the setup above, on purpose

from sunstone import cli  # noqa: E402 - imported after the setup above, on purpose
from sunstone.config import REPO_ROOT, Settings  # noqa: E402 - imported after the setup above, on purpose
from sunstone.db import initialize_database  # noqa: E402 - imported after the setup above, on purpose
from sunstone.ingestion import ingest_cost, ingest_labor, ingest_usage  # noqa: E402 - imported after the setup above, on purpose

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

SAMPLE = REPO_ROOT / "data" / "sample"
DOMAINS = [
    ("usage", ingest_usage, "ai_usage.csv", "fact_ai_usage", 3),
    ("cost", ingest_cost, "focus_cost.csv", "fact_cost", 3),
    ("labor", ingest_labor, "labor.csv", "fact_labor", 6),
]


@pytest.fixture
def database_settings():
    admin_dsn = os.environ["SUNSTONE_TEST_DATABASE_URL"]
    database_name = "sunstone_test_" + uuid4().hex
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
        try:
            yield Settings(
                database_url=make_conninfo(admin_dsn, dbname=database_name),
                sql_dir=REPO_ROOT / "sql",
            )
        finally:
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database_name))
            )


@pytest.fixture
def initialized_settings(database_settings):
    initialize_database(database_settings)
    return database_settings


def _legacy_records(conn):
    conn.execute(
        "INSERT INTO sunstone.dim_use_case (use_case_id, name) VALUES ('legacy', 'Legacy')"
    )
    conn.execute(
        "INSERT INTO sunstone.dim_ai_workload (workload_id, use_case_id, name) "
        "VALUES ('legacy-workload', 'legacy', 'Legacy workload')"
    )
    conn.execute(
        """
        INSERT INTO sunstone.fact_ai_usage (
            usage_id, use_case_id, workload_id, occurred_at, provider, model_id,
            successful, source_system, source_record_id
        ) VALUES ('legacy-usage', 'legacy', 'legacy-workload', now(), 'test',
                  'model', true, 'legacy', 'usage-1')
        """
    )
    conn.execute(
        """
        INSERT INTO sunstone.fact_cost (
            cost_id, use_case_id, charge_period_start, charge_period_end,
            provider_name, billing_currency, effective_cost, source_system, source_record_id
        ) VALUES ('legacy-cost', 'legacy', now(), now(), 'test', 'USD', 12, 'legacy', 'cost-1')
        """
    )
    conn.execute(
        """
        INSERT INTO sunstone.fact_labor (
            labor_id, use_case_id, activity_type, measurement_context, minutes_spent,
            occurred_at, source_system, source_record_id
        ) VALUES ('legacy-labor', 'legacy', 'triage', 'BASELINE', 60, now(), 'legacy', 'labor-1')
        """
    )
    conn.commit()


def test_fresh_initialization_and_repeat_are_safe(database_settings):
    migrations = sorted(path.name for path in database_settings.sql_dir.glob("*.sql"))
    assert initialize_database(database_settings) == migrations
    assert "004_ingestion_batch.sql" in migrations
    assert initialize_database(database_settings) == []
    with psycopg.connect(database_settings.database_url) as conn:
        assert conn.execute("SELECT count(*) FROM sunstone.ingestion_batch").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM sunstone.schema_migration").fetchone()[0] == len(
            migrations
        )


def test_upgrade_preserves_existing_facts_without_inventing_batches(database_settings, tmp_path):
    old_sql = tmp_path / "old_sql"
    old_sql.mkdir()
    for filename in ("001_schema.sql", "002_core_tables.sql", "003_views.sql"):
        (old_sql / filename).write_bytes((database_settings.sql_dir / filename).read_bytes())
    initialize_database(Settings(database_settings.database_url, old_sql))
    with psycopg.connect(database_settings.database_url) as conn:
        _legacy_records(conn)
    # The upgrade applies every migration after the old ones, whatever later ones exist.
    assert initialize_database(database_settings) == sorted(
        path.name
        for path in database_settings.sql_dir.glob("*.sql")
        if not (old_sql / path.name).exists()
    )
    with psycopg.connect(database_settings.database_url) as conn:
        for table in ("fact_ai_usage", "fact_cost", "fact_labor"):
            assert conn.execute(
                sql.SQL("SELECT ingestion_batch_id FROM sunstone.{}").format(sql.Identifier(table))
            ).fetchall() == [(None,)]
        assert conn.execute("SELECT count(*) FROM sunstone.ingestion_batch").fetchone()[0] == 0
        assert conn.execute(
            "SELECT total_effective_cost FROM sunstone.v_use_case_financial_summary "
            "WHERE use_case_id = 'legacy'"
        ).fetchone()[0] == Decimal("12")


@pytest.mark.parametrize("domain,ingest,filename,table,count", DOMAINS)
def test_batch_metadata_and_reimport(initialized_settings, domain, ingest, filename, table, count):
    path = SAMPLE / filename
    with psycopg.connect(initialized_settings.database_url, row_factory=dict_row) as conn:
        started = conn.execute("SELECT clock_timestamp() AS started").fetchone()["started"]
        conn.commit()
        assert ingest(conn, path) == count
        batch = conn.execute("SELECT * FROM sunstone.ingestion_batch").fetchone()
        assert batch["domain"] == domain
        assert batch["source_filename"] == filename
        assert batch["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert batch["record_count"] == count
        assert batch["transformation_version"] == f"{domain}-csv-v1"
        ended = conn.execute("SELECT clock_timestamp() AS ended").fetchone()["ended"]
        assert started <= batch["ingested_at"] <= ended
        assert (
            conn.execute(
                sql.SQL(
                    "SELECT count(*) AS count FROM sunstone.{} WHERE ingestion_batch_id = %s"
                ).format(sql.Identifier(table)),
                (batch["ingestion_batch_id"],),
            ).fetchone()["count"]
            == count
        )
        conn.commit()

        assert ingest(conn, path) == count
        batches = conn.execute("SELECT * FROM sunstone.ingestion_batch").fetchall()
        assert len(batches) == 2
        assert batch in batches  # The first batch remains unchanged.
        latest = next(
            item for item in batches if item["ingestion_batch_id"] != batch["ingestion_batch_id"]
        )
        assert latest["source_sha256"] == batch["source_sha256"]
        rows = conn.execute(
            sql.SQL("SELECT ingestion_batch_id FROM sunstone.{}").format(sql.Identifier(table))
        ).fetchall()
        assert len(rows) == count
        assert all(row["ingestion_batch_id"] == latest["ingestion_batch_id"] for row in rows)


@pytest.mark.parametrize("domain,ingest,filename,table,count", DOMAINS)
def test_changed_reimport_replaces_mapped_record_and_provenance(
    initialized_settings,
    tmp_path,
    domain,
    ingest,
    filename,
    table,
    count,
):
    with (SAMPLE / filename).open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fields = reader.fieldnames
        rows = list(reader)
    updates = {
        "usage": {
            "use_case_id": "UC-UPDATED",
            "workload_id": "WL-UPDATED",
            "task_id": "TASK-UPDATED",
            "experiment_id": "EXP-UPDATED",
            "occurred_at": "2026-11-11T09:00:00Z",
            "provider": "updated-provider",
            "model_id": "updated-model",
            "operation_name": "updated-operation",
            "input_tokens": "17",
            "output_tokens": "19",
            "latency_ms": "23.5",
            "successful": "false",
            "error_code": "updated-error",
            "tool_calls": "2",
            "metadata_json": '{"updated":true}',
        },
        "cost": {
            "x_SunstoneUseCaseId": "UC-UPDATED",
            "x_SunstoneWorkloadId": "WL-UPDATED",
            "ChargePeriodStart": "2026-11-11T09:00:00Z",
            "ChargePeriodEnd": "2026-11-11T10:00:00Z",
            "ProviderName": "Updated Provider",
            "ServiceName": "Updated Service",
            "ChargeCategory": "Purchase",
            "BillingCurrency": "EUR",
            "BilledCost": "2.5",
            "EffectiveCost": "2.25",
            "ConsumedQuantity": "42",
            "ConsumedUnit": "Requests",
            "ResourceId": "updated-resource",
            "Tags": '{"updated":true}',
            "x_FocusVersion": "1.5",
        },
        "labor": {
            "use_case_id": "UC-UPDATED",
            "workload_id": "WL-UPDATED",
            "task_id": "TASK-UPDATED",
            "experiment_id": "EXP-UPDATED",
            "person_key": "PERSON-UPDATED",
            "role_name": "Updated role",
            "activity_type": "updated-activity",
            "measurement_context": "OTHER",
            "minutes_spent": "8.25",
            "loaded_hourly_rate": "99.5",
            "currency": "EUR",
            "occurred_at": "2026-11-11T09:00:00Z",
            "notes": "Updated notes",
        },
    }[domain]
    for index, row in enumerate(rows):
        row.update(updates)
        row["evidence_class"] = "BENCHMARK"
        row["source_system"] = "updated-source"
        row["source_record_id"] = f"updated-{index}"
    path = tmp_path / f"changed_{filename}"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    id_column = {"usage": "usage_id", "cost": "cost_id", "labor": "labor_id"}[domain]
    select_records = sql.SQL("SELECT * FROM sunstone.{} ORDER BY {}").format(
        sql.Identifier(table),
        sql.Identifier(id_column),
    )
    with psycopg.connect(initialized_settings.database_url, row_factory=dict_row) as conn:
        assert ingest(conn, SAMPLE / filename) == count
        original_batch = conn.execute("SELECT * FROM sunstone.ingestion_batch").fetchone()
        original_ids = [row[id_column] for row in conn.execute(select_records).fetchall()]
        conn.commit()
        assert ingest(conn, path) == count
        batches = conn.execute("SELECT * FROM sunstone.ingestion_batch").fetchall()
        assert len(batches) == 2
        assert original_batch in batches
        changed_batch = next(
            batch
            for batch in batches
            if batch["ingestion_batch_id"] != original_batch["ingestion_batch_id"]
        )
        assert changed_batch["source_filename"] == path.name
        assert changed_batch["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert changed_batch["source_sha256"] != original_batch["source_sha256"]
        assert changed_batch["record_count"] == count
        updated = conn.execute(select_records).fetchall()
        assert [row[id_column] for row in updated] == original_ids
        for index, row in enumerate(updated):
            assert row["ingestion_batch_id"] == changed_batch["ingestion_batch_id"]
            assert row["source_system"] == "updated-source"
            assert row["source_record_id"] == f"updated-{index}"
            assert row["use_case_id"] == "UC-UPDATED"
            assert row["workload_id"] == "WL-UPDATED"
            assert row["evidence_class"] == "BENCHMARK"
            if domain == "usage":
                assert row["provider"] == "updated-provider"
            else:
                assert row["billing_currency" if domain == "cost" else "currency"] == "EUR"

        # Every mapped field after an upsert must match a fresh import of the
        # same file, including optional fields and fields outside this test's
        # explicit attribution assertions above.
        conn.execute(sql.SQL("DELETE FROM sunstone.{}").format(sql.Identifier(table)))
        conn.commit()
        assert ingest(conn, path) == count
        fresh = conn.execute(select_records).fetchall()
        for records in (updated, fresh):
            for row in records:
                row.pop("ingestion_batch_id")
                row.pop("ingested_at")
        assert updated == fresh


@pytest.mark.parametrize(
    "field,value",
    [
        ("domain", "other"),
        ("source_sha256", "not-a-sha256"),
        ("source_sha256", "A" * 64),
        ("record_count", -1),
        ("source_filename", ""),
        ("source_filename", "   "),
        ("transformation_version", ""),
        ("transformation_version", "   "),
    ],
)
def test_batch_metadata_constraints(initialized_settings, field, value):
    values = {
        "ingestion_batch_id": uuid4(),
        "domain": "usage",
        "source_filename": "source.csv",
        "source_sha256": "a" * 64,
        "record_count": 0,
        "transformation_version": "usage-csv-v1",
    }
    values[field] = value
    with psycopg.connect(initialized_settings.database_url) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                """
                INSERT INTO sunstone.ingestion_batch (
                    ingestion_batch_id, domain, source_filename, source_sha256,
                    record_count, transformation_version
                ) VALUES (
                    %(ingestion_batch_id)s, %(domain)s, %(source_filename)s,
                    %(source_sha256)s, %(record_count)s, %(transformation_version)s
                )
                """,
                values,
            )
        conn.rollback()
        assert conn.execute("SELECT count(*) FROM sunstone.ingestion_batch").fetchone()[0] == 0


@pytest.mark.parametrize("domain,ingest,filename,table,count", DOMAINS)
def test_fact_batch_foreign_keys(initialized_settings, domain, ingest, filename, table, count):
    with psycopg.connect(initialized_settings.database_url) as conn:
        ingest(conn, SAMPLE / filename)
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                sql.SQL("UPDATE sunstone.{} SET ingestion_batch_id = %s").format(
                    sql.Identifier(table)
                ),
                (uuid4(),),
            )
        conn.rollback()
        assert conn.execute("SELECT count(*) FROM sunstone.ingestion_batch").fetchone()[0] == 1


def test_invalid_input_creates_no_batch(initialized_settings, tmp_path):
    path = tmp_path / "invalid.csv"
    path.write_text("wrong,columns\n1,2\n", encoding="utf-8")
    with psycopg.connect(initialized_settings.database_url) as conn:
        with pytest.raises(ValueError, match="Missing required columns"):
            ingest_usage(conn, path)
        assert conn.execute("SELECT count(*) FROM sunstone.ingestion_batch").fetchone()[0] == 0


def test_database_failure_rolls_back_batch_facts_and_dimensions(initialized_settings, tmp_path):
    with (SAMPLE / "focus_cost.csv").open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fields = reader.fieldnames
        rows = list(reader)
    for row in rows:
        row["x_SunstoneUseCaseId"] = "UC-ROLLBACK"
        row["x_SunstoneWorkloadId"] = "WL-ROLLBACK"
    # Validation accepts each timestamp; the database checks their ordering.
    rows[1]["ChargePeriodEnd"] = "2026-11-09T00:00:00Z"
    path = tmp_path / "failed_cost.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    with psycopg.connect(initialized_settings.database_url) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            ingest_cost(conn, path)
        # This query also proves that rollback left the connection usable.
        for table in ("ingestion_batch", "fact_cost", "dim_use_case", "dim_ai_workload"):
            assert (
                conn.execute(
                    sql.SQL("SELECT count(*) FROM sunstone.{}").format(sql.Identifier(table))
                ).fetchone()[0]
                == 0
            )
        assert ingest_cost(conn, SAMPLE / "focus_cost.csv") == 3


def test_explain_live_provenance_and_reconciliation(initialized_settings, monkeypatch):
    with psycopg.connect(initialized_settings.database_url) as conn:
        for _, ingest, filename, _, _ in DOMAINS:
            ingest(conn, SAMPLE / filename)
    monkeypatch.setenv("DATABASE_URL", initialized_settings.database_url)
    result = CliRunner().invoke(cli.app, ["metrics", "explain", "UC-COMPLAINT-TRIAGE"])
    assert result.exit_code == 0, result.output
    for domain, _, filename, _, _ in DOMAINS:
        assert filename in result.output
        assert hashlib.sha256((SAMPLE / filename).read_bytes()).hexdigest() in result.output
        assert f"{domain}-csv-v1" in result.output
    assert "Invocations=3, successful=2, tokens=5550" in result.output
    assert "MISMATCH" not in result.output
    assert result.output.count("[OK]") == 8


def test_explain_complaints_crm_file_lineage(initialized_settings, monkeypatch):
    path = SAMPLE / "complaints_crm_labor.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        source_records = list(csv.DictReader(handle))

    with psycopg.connect(initialized_settings.database_url, row_factory=dict_row) as conn:
        assert ingest_labor(conn, path) == 12
        batch = conn.execute("SELECT * FROM sunstone.ingestion_batch").fetchone()
        assert batch["source_filename"] == path.name
        assert batch["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert batch["record_count"] == 12
        assert batch["transformation_version"] == "labor-csv-v1"
        assert (
            conn.execute(
                "SELECT count(*) AS count FROM sunstone.fact_labor WHERE ingestion_batch_id = %s",
                (batch["ingestion_batch_id"],),
            ).fetchone()["count"]
            == 12
        )

    monkeypatch.setenv("DATABASE_URL", initialized_settings.database_url)
    result = CliRunner().invoke(cli.app, ["metrics", "explain", "UC-COMPLAINT-TRIAGE"])

    assert result.exit_code == 0, result.output
    assert f"filename={path.name}" in result.output
    assert f"sha256={batch['source_sha256']}" in result.output
    assert f"batch={batch['ingestion_batch_id']}" in result.output
    assert f"batch_ingested={batch['ingested_at']}" in result.output
    assert "batch_record_count=12" in result.output
    assert "transformation_version=labor-csv-v1" in result.output
    for row in source_records:
        assert row["labor_id"] in result.output
        assert f"source=sample-complaints-crm/{row['source_record_id']}" in result.output
    assert "WARNING: Synthetic sample records" in result.output
    assert "capacity_hours=0.75" in result.output
    assert "MISMATCH" not in result.output
    assert result.output.count("[OK]") == 4
