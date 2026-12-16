from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from typer.testing import CliRunner

from sunstone import cli

runner = CliRunner()
USE_CASE = "UC-PROVENANCE"
INGESTED_AT = datetime(2026, 11, 11, 12, 30, tzinfo=UTC)


class RecordCursor:
    def __init__(self, rows):
        columns = list(rows[0]) if rows else []
        self.description = [SimpleNamespace(name=column) for column in columns]
        self.rows = [tuple(row[column] for column in columns) for row in rows]

    def fetchall(self):
        return self.rows


class ExplainConnection:
    def __init__(self, tables):
        self.tables = tables
        self.queries = []

    def execute(self, sql, params):
        self.queries.append((sql, params))
        for table, rows in self.tables.items():
            if f"FROM sunstone.{table}" in sql:
                return RecordCursor(rows)
        raise AssertionError(f"Unexpected query: {sql}")


def install_connection(monkeypatch, tables):
    conn = ExplainConnection(tables)

    @contextmanager
    def connection():
        yield conn

    monkeypatch.setattr(cli, "connection", connection)
    return conn


def source(record_id, evidence_class="OBSERVED"):
    return {
        "source_system": "sample-provenance",
        "source_record_id": record_id,
        "evidence_class": evidence_class,
        "ingested_at": INGESTED_AT,
    }


def batch(domain, number):
    return {
        "ingestion_batch_id": UUID(int=number),
        "source_filename": f"{domain}-source.csv",
        "source_sha256": str(number) * 64,
        "batch_ingested_at": INGESTED_AT,
        "record_count": number * 10,
        "transformation_version": f"{domain}-csv-v1",
    }


@pytest.fixture
def tables():
    return {
        "dim_use_case": [{"use_case_id": USE_CASE, "name": "Provenance example"}],
        "fact_ai_usage": [
            {
                "usage_id": "USAGE-1",
                "successful": True,
                "input_tokens": 100,
                "output_tokens": 20,
                **source("usage-row-1"),
                **batch("usage", 1),
            }
        ],
        "fact_labor": [
            {
                "labor_id": "LABOR-BASELINE",
                "measurement_context": "BASELINE",
                "minutes_spent": Decimal("120"),
                "loaded_hourly_rate": Decimal("50"),
                **source("labor-row-1"),
                **batch("labor", 2),
            },
            {
                "labor_id": "LABOR-ASSISTED",
                "measurement_context": "AI_ASSISTED",
                "minutes_spent": Decimal("60"),
                "loaded_hourly_rate": Decimal("50"),
                **source("labor-row-2"),
                **batch("labor", 2),
            },
        ],
        "fact_cost": [
            {
                "cost_id": "COST-1",
                "billing_currency": "USD",
                "effective_cost": Decimal("12.50"),
                **source("cost-row-1", "FINANCIAL"),
                **batch("cost", 3),
            }
        ],
        "fact_financial_realization": [
            {
                "realization_id": "REALIZED-1",
                "currency": "USD",
                "amount": Decimal("30"),
                **source("realized-row-1", "FINANCIAL"),
            },
            {
                "realization_id": "MODELED-1",
                "currency": "USD",
                "amount": Decimal("1000"),
                **source("modeled-row-1", "MODELED"),
            },
        ],
        "fact_risk": [
            {
                "risk_id": "RISK-1",
                "currency": "USD",
                "residual_likelihood": Decimal("0.1"),
                "residual_impact_amount": Decimal("20"),
                **source("risk-row-1"),
            }
        ],
        "v_use_case_operational_summary": [
            {
                "ai_invocations": 1,
                "successful_invocations": 1,
                "input_tokens": 100,
                "output_tokens": 20,
                "observed_capacity_hours_released": Decimal("1"),
            }
        ],
        "v_use_case_financial_summary": [
            {
                "currency": "USD",
                "total_effective_cost": Decimal("12.50"),
                "financially_realized_value": Decimal("30"),
                "residual_expected_loss": Decimal("2"),
                "risk_adjusted_net_realized_value": Decimal("15.50"),
            }
        ],
    }


def test_explain_shows_batch_metadata_and_preserves_metrics(monkeypatch, tables):
    conn = install_connection(monkeypatch, tables)

    result = runner.invoke(cli.app, ["metrics", "explain", USE_CASE])

    assert result.exit_code == 0, result.output
    for domain, number in (("usage", 1), ("labor", 2), ("cost", 3)):
        assert f"batch={UUID(int=number)}" in result.output
        assert f"filename={domain}-source.csv" in result.output
        assert f"sha256={str(number) * 64}" in result.output
        assert f"batch_record_count={number * 10}" in result.output
        assert f"transformation_version={domain}-csv-v1" in result.output
    assert f"batch_ingested={INGESTED_AT}" in result.output
    assert "source=sample-provenance/usage-row-1 | evidence=OBSERVED" in result.output
    assert f"ingested={INGESTED_AT}" in result.output
    assert "WARNING: Synthetic sample records" in result.output
    assert "Invocations=1, successful=1, tokens=120" in result.output
    assert "capacity_hours=1" in result.output
    assert "USD total=12.50" in result.output
    assert "USD financially classified=30" in result.output
    assert "REALIZED-1" in result.output
    assert "MODELED-1" not in result.output
    assert "RISK-1" in result.output
    assert result.output.count("[OK]") == 8
    assert "MISMATCH" not in result.output
    assert "Batch provenance unavailable" not in result.output
    assert "entire imported file, including other use cases" in result.output
    assert "not yet persisted" not in result.output
    assert len(conn.queries) == 8
    for sql, params in conn.queries:
        assert params == (USE_CASE,)
        assert "use_case_id = %s" in sql
    for table in ("fact_ai_usage", "fact_labor", "fact_cost"):
        sql = next(sql for sql, _ in conn.queries if f"FROM sunstone.{table}" in sql)
        assert "LEFT JOIN sunstone.ingestion_batch" in sql
        assert "b.ingestion_batch_id = f.ingestion_batch_id" in sql


def test_explain_preserves_legacy_records_and_distinct_batches(monkeypatch, tables):
    legacy = {
        **tables["fact_ai_usage"][0],
        "usage_id": "LEGACY-USAGE",
        "source_record_id": "legacy-row",
        "ingestion_batch_id": None,
        "source_filename": None,
        "source_sha256": None,
        "batch_ingested_at": None,
        "record_count": None,
        "transformation_version": None,
    }
    tables["fact_ai_usage"].append(legacy)
    tables["fact_ai_usage"].append(
        {
            **tables["fact_ai_usage"][0],
            "usage_id": "NEW-USAGE",
            "source_record_id": "new-row",
            **batch("usage", 4),
        }
    )
    tables["v_use_case_operational_summary"][0].update(
        {
            "ai_invocations": 3,
            "successful_invocations": 3,
            "input_tokens": 300,
            "output_tokens": 60,
        }
    )
    install_connection(monkeypatch, tables)

    result = runner.invoke(cli.app, ["metrics", "explain", USE_CASE])

    assert result.exit_code == 0, result.output
    assert "LEGACY-USAGE | source=sample-provenance/legacy-row" in result.output
    assert result.output.count("Batch provenance unavailable for this record.") == 1
    assert f"batch={UUID(int=1)}" in result.output
    assert f"batch={UUID(int=4)}" in result.output
    assert "batch=None" not in result.output
    assert "filename=None" not in result.output
    assert "Invocations=3, successful=3, tokens=360" in result.output
    assert "MISMATCH" not in result.output


def test_explain_empty_use_case(monkeypatch, tables):
    for name in tables:
        if name != "dim_use_case":
            tables[name] = []
    install_connection(monkeypatch, tables)

    result = runner.invoke(cli.app, ["metrics", "explain", USE_CASE])

    assert result.exit_code == 0, result.output
    assert "Invocations=0, successful=0, tokens=0" in result.output
    assert "capacity_hours=N/A" in result.output
    assert "No contributing records." in result.output
    assert "No cost records; cost is unknown." in result.output
    assert "No FINANCIAL realization records." in result.output
    assert "No risk records." in result.output
    assert "filename=" not in result.output
    assert "Batch provenance unavailable" not in result.output


def test_explain_unknown_use_case(monkeypatch, tables):
    tables["dim_use_case"] = []
    conn = install_connection(monkeypatch, tables)

    result = runner.invoke(cli.app, ["metrics", "explain", "UNKNOWN"])

    assert result.exit_code == 2
    assert "Unknown use case: UNKNOWN" in result.output
    assert len(conn.queries) == 1
    assert conn.queries[0][1] == ("UNKNOWN",)


def test_serve_http_stops_within_a_few_seconds_even_with_a_client_connected(
    monkeypatch, tmp_path
):
    """Claude keeps a connection open, so uvicorn's graceful shutdown must not wait forever:
    Ctrl+C has to stop the server within SHUTDOWN_WAIT_SECONDS, and the console says so."""
    import uvicorn

    import sunstone.adapters.mcp_http_server as mcp_http_server

    started_with = {}
    monkeypatch.setattr(  # not the real mcp_server.toml, which may turn tracing on
        mcp_http_server,
        "serve_http_settings",
        lambda: mcp_http_server.ServeHttpSettings(tmp_path, "text", None),
    )
    monkeypatch.setattr(mcp_http_server, "create_app", lambda **_: "app")
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: started_with.update(options))

    result = runner.invoke(cli.app, ["mcp", "serve-http", "--port", "8123"])

    assert result.exit_code == 0, result.output
    assert started_with["port"] == 8123
    assert started_with["timeout_graceful_shutdown"] == cli.SHUTDOWN_WAIT_SECONDS == 3
    assert "Press Ctrl+C to stop" in result.output
