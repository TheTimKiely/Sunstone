"""Bulk behavior verified against disposable databases, never production data."""

import csv
import json
import os

import pytest
from test_postgres_provenance import (
    DOMAINS,
    SAMPLE,
    database_settings,
    initialized_settings,
    psycopg,
)

from sunstone.ingestion import ingest_usage

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"), reason="Requires disposable PostgreSQL"
)


def write_rows(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize("domain,ingest,filename,table,_", DOMAINS)
def test_5000_row_import_and_refresh_preserve_counts_and_special_values(
    initialized_settings, tmp_path, domain, ingest, filename, table, _
):
    with (SAMPLE / filename).open(newline="", encoding="utf-8") as handle:
        template = next(csv.DictReader(handle))
    primary = "x_SunstoneCostId" if domain == "cost" else domain + "_id"
    rows = [
        {**template, primary: f"bulk-{index}", "source_record_id": f"bulk-{index}"}
        for index in range(5000)
    ]
    if domain == "usage":
        rows[0]["metadata_json"] = json.dumps({"text": '雪 café\n\t\\N "quoted"', "null": None})
    elif domain == "cost":
        rows[0]["Tags"] = json.dumps({"text": '雪 café\n\t\\N "quoted"', "empty": ""})
    else:
        rows[0]["notes"] = '雪 café\n\t\\N "quoted"'
    path = tmp_path / filename
    write_rows(path, rows)
    with psycopg.connect(initialized_settings.database_url) as conn:
        for _ in range(2):
            assert ingest(conn, path) == 5000
            assert conn.execute(f"SELECT count(*) FROM sunstone.{table}").fetchone()[0] == 5000
            # Temp stages are gone after the import's commit.
            assert (
                conn.execute(
                    "SELECT count(*) FROM pg_class WHERE relnamespace=pg_my_temp_schema() AND "
                    "relname LIKE 'sunstone_stage_%'"
                ).fetchone()[0]
                == 0
            )
        assert conn.execute("SELECT count(*) FROM sunstone.ingestion_batch").fetchone()[0] == 2
        if domain == "usage":
            assert conn.execute(
                "SELECT metadata FROM sunstone.fact_ai_usage WHERE usage_id='bulk-0'"
            ).fetchone()[0] == json.loads(rows[0]["metadata_json"])
        elif domain == "cost":
            assert conn.execute(
                "SELECT tags FROM sunstone.fact_cost WHERE cost_id='bulk-0'"
            ).fetchone()[0] == json.loads(rows[0]["Tags"])
        else:
            assert (
                conn.execute(
                    "SELECT notes FROM sunstone.fact_labor WHERE labor_id='bulk-0'"
                ).fetchone()[0]
                == rows[0]["notes"]
            )


def test_copy_type_failure_rolls_back_batch_and_leaves_connection_reusable(
    initialized_settings, tmp_path
):
    with (SAMPLE / "ai_usage.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    rows[1]["input_tokens"] = str(
        2**63
    )  # Python int validates; PostgreSQL bigint rejects during COPY.
    path = tmp_path / "overflow.csv"
    write_rows(path, rows)
    with psycopg.connect(initialized_settings.database_url) as conn:
        with pytest.raises(psycopg.errors.NumericValueOutOfRange):
            ingest_usage(conn, path)
        for table in ("ingestion_batch", "fact_ai_usage", "dim_use_case", "dim_ai_workload"):
            assert conn.execute(f"SELECT count(*) FROM sunstone.{table}").fetchone()[0] == 0
        assert ingest_usage(conn, SAMPLE / "ai_usage.csv") == 3


def test_bulk_dimensions_preserve_first_source_and_curated_values(initialized_settings, tmp_path):
    with (SAMPLE / "ai_usage.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    for index, row in enumerate(rows):
        row.update(
            use_case_id="UC-Z" if index == 0 else "UC-A",
            workload_id="WL-SHARED",
            provider="first-provider" if index == 0 else "other-provider",
        )
    path = tmp_path / "dimensions.csv"
    write_rows(path, rows)
    with psycopg.connect(initialized_settings.database_url) as conn:
        ingest_usage(conn, path)
        assert conn.execute(
            "SELECT use_case_id, provider FROM sunstone.dim_ai_workload WHERE workload_id='WL-SHARED'"
        ).fetchone() == ("UC-Z", "first-provider")
        conn.execute(
            "UPDATE sunstone.dim_ai_workload SET name='Curated workload', provider='curated-provider'"
        )
        conn.commit()
        ingest_usage(conn, path)
        assert conn.execute(
            "SELECT name, provider FROM sunstone.dim_ai_workload WHERE workload_id='WL-SHARED'"
        ).fetchone() == ("Curated workload", "curated-provider")
