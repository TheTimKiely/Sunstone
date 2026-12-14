"""A disposable PostgreSQL database with the example company loaded, for live tests.

Needs SUNSTONE_TEST_DATABASE_URL: an admin connection whose role may create databases. The
database is created, loaded from the generator's committed CSV files, and dropped afterwards.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from sunstone.config import REPO_ROOT, Settings
from sunstone.db import initialize_database
from sunstone.example_company import load_example_company, load_focus_bill, prepare_focus_bill
from sunstone.provenance import ProvenanceRun

# The example company's files, as `sunstone example advance` assembles them (seed 20261143,
# weeks through 2026-W47).
GENERATED_DATA = REPO_ROOT / "tests" / "data" / "example_company"


@contextmanager
def company_database(work_directory: Path) -> Iterator[Settings]:
    """Settings for a new database holding the example company: operations and FOCUS bill."""
    admin_dsn = os.environ["SUNSTONE_TEST_DATABASE_URL"]
    database_name = "sunstone_test_" + uuid4().hex
    generation_directory = work_directory / "raw" / "synthetic" / "20261124T100000Z"
    shutil.copytree(GENERATED_DATA, generation_directory)
    provenance_run = ProvenanceRun.start(work_directory / "events.jsonl")
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
        try:
            settings = Settings(
                database_url=make_conninfo(admin_dsn, dbname=database_name),
                sql_dir=REPO_ROOT / "sql",
            )
            initialize_database(settings)
            with psycopg.connect(settings.database_url) as conn:
                load_example_company(conn, generation_directory, provenance_run)
                focus_paths = prepare_focus_bill(
                    generation_directory, work_directory / "prepared", provenance_run
                )
                load_focus_bill(conn, focus_paths, provenance_run)
            yield settings
        finally:
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database_name))
            )


@contextmanager
def company_database_with_read_only_role(work_directory: Path) -> Iterator[Settings]:
    """The example company's database, plus a role that may only read it, as in
    docs/MCP_SERVER.md: Settings.mcp_database_url connects as that role. Roles belong to the
    whole server rather than one database, so the role is dropped afterwards."""
    admin_dsn = os.environ["SUNSTONE_TEST_DATABASE_URL"]
    role_name = "sunstone_mcp_reader_" + uuid4().hex[:12]
    password = uuid4().hex
    with company_database(work_directory) as settings:
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            for statement in (
                "CREATE ROLE {role} LOGIN PASSWORD {password}",
                "GRANT CONNECT ON DATABASE {database} TO {role}",
                "GRANT USAGE ON SCHEMA sunstone TO {role}",
                "GRANT SELECT ON ALL TABLES IN SCHEMA sunstone TO {role}",
            ):
                conn.execute(
                    sql.SQL(statement).format(
                        role=sql.Identifier(role_name),
                        password=sql.Literal(password),
                        database=sql.Identifier(conn.info.dbname),
                    )
                )
        yield Settings(
            database_url=settings.database_url,
            sql_dir=settings.sql_dir,
            mcp_database_url=make_conninfo(
                settings.database_url, user=role_name, password=password
            ),
        )
    # company_database has dropped the database, and with it the role's privileges.
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role_name)))
