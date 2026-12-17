"""Which SQL files a database has not applied yet (sunstone.db.pending_migrations).

With one copy of the code serving several installs, an update needs `sunstone db init` in each
install's database. The dashboard and the MCP server name the files still missing at start-up.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from uuid import uuid4

import pytest

from sunstone.config import REPO_ROOT, Settings
from sunstone.db import (
    initialize_database,
    pending_migrations,
    pending_migrations_warning,
)


class FakeConnection:
    """Answers the two queries pending_migrations makes, from the migrations given; None
    means the database has no sunstone.schema_migration table at all."""

    def __init__(self, applied: list[str] | None) -> None:
        self.applied = applied

    def execute(self, query: str, params: object = None) -> FakeCursor:
        if "to_regclass" in query:
            exists = None if self.applied is None else "sunstone.schema_migration"
            return FakeCursor([(exists,)])
        return FakeCursor([(name,) for name in self.applied or []])


class FakeCursor:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows

    def fetchone(self) -> tuple:
        return self.rows[0]

    def fetchall(self) -> list[tuple]:
        return self.rows


def sql_dir(tmp_path: Path, *names: str) -> Path:
    for name in names:
        (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")
    return tmp_path


def test_the_files_not_applied_are_named_in_order(tmp_path: Path) -> None:
    directory = sql_dir(tmp_path, "001_schema.sql", "002_tables.sql", "003_views.sql")
    conn = FakeConnection(applied=["001_schema.sql"])

    assert pending_migrations(conn, directory) == ["002_tables.sql", "003_views.sql"]


def test_a_database_that_is_up_to_date_has_none(tmp_path: Path) -> None:
    directory = sql_dir(tmp_path, "001_schema.sql", "002_tables.sql")
    conn = FakeConnection(applied=["001_schema.sql", "002_tables.sql"])

    assert pending_migrations(conn, directory) == []


def test_a_new_database_has_every_file_pending(tmp_path: Path) -> None:
    directory = sql_dir(tmp_path, "001_schema.sql", "002_tables.sql")

    assert pending_migrations(FakeConnection(applied=None), directory) == [
        "001_schema.sql",
        "002_tables.sql",
    ]


def test_the_warning_names_the_files_and_the_command() -> None:
    warning = pending_migrations_warning(["015_table_and_column_comments.sql"])

    assert warning is not None
    assert "015_table_and_column_comments.sql" in warning
    assert "sunstone db init" in warning


def test_no_warning_when_nothing_is_pending() -> None:
    assert pending_migrations_warning([]) is None


@pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)
def test_db_init_clears_what_is_pending(caplog: pytest.LogCaptureFixture) -> None:
    psycopg = pytest.importorskip("psycopg")
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from sunstone.db import check_for_pending_migrations

    admin_dsn = os.environ["SUNSTONE_TEST_DATABASE_URL"]
    database_name = "sunstone_test_" + uuid4().hex
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
        try:
            settings = Settings(
                database_url=make_conninfo(admin_dsn, dbname=database_name),
                sql_dir=REPO_ROOT / "sql",
            )
            every_file = sorted(path.name for path in (REPO_ROOT / "sql").glob("*.sql"))
            with caplog.at_level(logging.WARNING, logger="sunstone.db"):
                assert check_for_pending_migrations(settings) == every_file
            assert "sunstone db init" in caplog.text

            initialize_database(settings)

            assert check_for_pending_migrations(settings) == []
        finally:
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database_name))
            )


def test_the_mcp_server_starts_when_the_check_cannot_reach_the_database(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    psycopg = pytest.importorskip("psycopg")
    from sunstone.adapters import mcp_http_server

    def unreachable(settings: Settings | None = None) -> list[str]:
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr("sunstone.db.check_for_pending_migrations", unreachable)

    with caplog.at_level(logging.ERROR):
        mcp_http_server.check_database_is_up_to_date()

    assert "Could not check which SQL files" in caplog.text
