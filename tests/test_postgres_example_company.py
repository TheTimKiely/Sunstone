"""Live PostgreSQL check of loading the example company; set SUNSTONE_TEST_DATABASE_URL.

Creates and drops its own database, and loads the example company's files from
tests/data/example_company/.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import sql  # noqa: E402 - imported after the setup above, on purpose
from psycopg.conninfo import make_conninfo  # noqa: E402 - imported after the setup above, on purpose

from sunstone.config import REPO_ROOT, Settings  # noqa: E402 - imported after the setup above, on purpose
from sunstone.db import initialize_database  # noqa: E402 - imported after the setup above, on purpose
from sunstone.example_company import (  # noqa: E402
    FILE_LOADERS,
    load_example_company,
    load_focus_bill,
    prepare_focus_bill,
)
from sunstone.provenance import ProvenanceRun  # noqa: E402

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

# The example company's files, as `sunstone example advance` assembles them (seed 20261143,
# weeks through 2026-W47).
GENERATED_DATA = REPO_ROOT / "tests" / "data" / "example_company"


@pytest.fixture
def database_settings():
    admin_dsn = os.environ["SUNSTONE_TEST_DATABASE_URL"]
    database_name = "sunstone_test_" + uuid4().hex
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
        try:
            settings = Settings(
                database_url=make_conninfo(admin_dsn, dbname=database_name),
                sql_dir=REPO_ROOT / "sql",
            )
            initialize_database(settings)
            yield settings
        finally:
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database_name))
            )


def _csv_row_count(path: Path) -> int:
    with path.open(encoding="utf-8", newline="") as csv_file:
        return sum(1 for _ in csv.DictReader(csv_file))


def test_loading_twice_gives_the_same_rows(database_settings: Settings, tmp_path: Path) -> None:
    generation_directory = tmp_path / "synthetic" / "20261124T100000Z"
    shutil.copytree(GENERATED_DATA, generation_directory)
    provenance_run = ProvenanceRun.start(tmp_path / "events.jsonl")

    with psycopg.connect(database_settings.database_url) as conn:
        load_example_company(conn, generation_directory, provenance_run)
        loaded_files = load_example_company(conn, generation_directory, provenance_run)

        for file_name, table, _ in FILE_LOADERS:
            if table == "dim_use_case":
                continue  # loads its use cases and one AI workload each
            in_database = conn.execute(
                sql.SQL("SELECT count(*) FROM sunstone.{}").format(sql.Identifier(table))
            ).fetchone()[0]
            assert in_database == _csv_row_count(generation_directory / file_name), table

        ai_usage_cost = conn.execute(
            "SELECT sum(usage_cost) FROM sunstone.fact_ai_usage"
        ).fetchone()[0]
        periods = conn.execute("SELECT count(*) FROM sunstone.measurement_period").fetchone()[0]

    with (generation_directory / "ai_usage_events.csv").open(encoding="utf-8") as csv_file:
        expected_cost = sum(Decimal(row["usage_cost_usd"]) for row in csv.DictReader(csv_file))
    assert ai_usage_cost == expected_cost
    assert periods == 10  # 5 divisions, each with a baseline and an AI period
    assert len(loaded_files) == len(FILE_LOADERS)


def test_the_bill_loads_as_focus_with_billed_cost_by_division_matching_the_csv(
    database_settings: Settings, tmp_path: Path
) -> None:
    generation_directory = tmp_path / "raw" / "synthetic" / "20261124T100000Z"
    shutil.copytree(GENERATED_DATA, generation_directory)
    provenance_run = ProvenanceRun.start(tmp_path / "events.jsonl")
    focus_paths = prepare_focus_bill(generation_directory, tmp_path / "prepared", provenance_run)

    expected: dict[str, Decimal] = {}
    with (generation_directory / "billing_charges.csv").open(encoding="utf-8") as bill_file:
        for charge in csv.DictReader(bill_file):
            division = json.loads(charge["Tags"]).get("division") if charge["Tags"] else None
            expected[division] = expected.get(division, Decimal(0)) + Decimal(charge["BilledCost"])

    with psycopg.connect(database_settings.database_url) as conn:
        load_focus_bill(conn, focus_paths, provenance_run)
        load_focus_bill(conn, focus_paths, provenance_run)  # a reload replaces, never adds
        rows = conn.execute(
            """
            SELECT tags ->> 'division', sum(billed_cost)
            FROM sunstone.fact_cost
            WHERE source_system = 'sunstone-example:billing'
            GROUP BY 1
            """
        ).fetchall()

    assert dict(rows) == expected
