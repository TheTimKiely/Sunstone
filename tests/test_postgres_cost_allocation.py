"""Live PostgreSQL check of sunstone.v_cost_allocated; set SUNSTONE_TEST_DATABASE_URL.

Creates and drops its own database.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg import sql  # noqa: E402 - imported after the setup above, on purpose
from psycopg.conninfo import make_conninfo  # noqa: E402 - imported after the setup above, on purpose

from sunstone.config import REPO_ROOT, Settings  # noqa: E402
from sunstone.cost_allocation import load_allocation_rules  # noqa: E402
from sunstone.db import initialize_database  # noqa: E402

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

RULES = """
[[rules]]
allocation_rule_id = "lambda-any"
priority = 20
description = "Every Lambda function."
match_service_name = "AWS Lambda"
division_id = "DIV-ENG"
valid_from = 2026-11-01

[[rules]]
allocation_rule_id = "lambda-email"
priority = 10
description = "The email function, before the general Lambda rule."
match_service_name = "AWS Lambda"
match_resource_id_pattern = '%:function:customer-email-processor'
division_id = "DIV-SUPPORT"
valid_from = 2026-11-01

[[rules]]
allocation_rule_id = "s3-tooling"
priority = 30
description = "Storage for tooling, until the end of November."
match_service_name = "Amazon S3"
division_id = "DIV-FINOPS"
is_shared_platform = true
valid_from = 2026-11-01
valid_to = 2026-12-01
"""
EMAIL_FUNCTION = "arn:aws:lambda:us-east-2:1:function:customer-email-processor"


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


def _insert_charge(
    conn, cost_id: str, service: str, resource: str | None, start: str, tags: dict
) -> None:
    conn.execute(
        """
        INSERT INTO sunstone.fact_cost (
            cost_id, use_case_id, charge_period_start, charge_period_end, provider_name,
            service_name, resource_id, billing_currency, billed_cost, effective_cost, tags,
            source_system, source_record_id
        ) VALUES (
            %s, 'UC-UNALLOCATED', %s::timestamptz, %s::timestamptz + interval '1 day', 'AWS',
            %s, %s, 'USD', 1, 1, %s, 'test', %s
        )
        """,
        (cost_id, start, start, service, resource, json.dumps(tags), cost_id),
    )


def test_tags_then_rules_by_priority_then_untagged(
    database_settings: Settings, tmp_path: Path
) -> None:
    rules_path = tmp_path / "rules.toml"
    rules_path.write_text(RULES, encoding="utf-8")
    with psycopg.connect(database_settings.database_url) as conn:
        for division_id in ("DIV-ENG", "DIV-SUPPORT", "DIV-FINOPS", "DIV-SALES"):
            conn.execute(
                "INSERT INTO sunstone.dim_division (division_id, division_name, source_system) "
                "VALUES (%s, %s, 'test')",
                (division_id, division_id),
            )
        conn.execute(
            "INSERT INTO sunstone.dim_use_case (use_case_id, name) "
            "VALUES ('UC-UNALLOCATED', 'Unallocated')"
        )
        load_allocation_rules(conn, rules_path)
        load_allocation_rules(conn, rules_path)  # repeatable: still three rules
        november = "2026-11-02T00:00:00Z"
        sales_tags = {"division": "DIV-SALES", "project": "PRJ-SALES-01"}
        _insert_charge(conn, "tagged", "AWS Lambda", EMAIL_FUNCTION, november, sales_tags)
        _insert_charge(conn, "email", "AWS Lambda", EMAIL_FUNCTION, november, {})
        _insert_charge(conn, "other-lambda", "AWS Lambda", "arn:other", november, {})
        _insert_charge(conn, "s3-in-november", "Amazon S3", None, "2026-11-30T00:00:00Z", {})
        _insert_charge(conn, "s3-in-december", "Amazon S3", None, "2026-12-01T00:00:00Z", {})
        _insert_charge(conn, "before-rules", "AWS Lambda", "arn:other", "2026-10-31T00:00:00Z", {})
        conn.commit()
        rows = conn.execute(
            """
            SELECT cost_id, allocation_method, division_id, project_id, allocation_rule_id,
                   is_shared_platform
            FROM sunstone.v_cost_allocated
            ORDER BY cost_id
            """
        ).fetchall()
        rule_count = conn.execute("SELECT count(*) FROM sunstone.allocation_rule").fetchone()[0]

    assert rule_count == 3
    assert rows == [
        ("before-rules", "untagged", None, None, None, False),
        ("email", "rule", "DIV-SUPPORT", None, "lambda-email", False),
        ("other-lambda", "rule", "DIV-ENG", None, "lambda-any", False),
        ("s3-in-december", "untagged", None, None, None, False),
        ("s3-in-november", "rule", "DIV-FINOPS", None, "s3-tooling", True),
        ("tagged", "tag", "DIV-SALES", "PRJ-SALES-01", None, False),
    ]
