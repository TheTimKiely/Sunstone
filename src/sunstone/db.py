from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import Settings

logger = logging.getLogger(__name__)

BOOTSTRAP_SQL = """
CREATE SCHEMA IF NOT EXISTS sunstone;
CREATE TABLE IF NOT EXISTS sunstone.schema_migration (
    migration_name text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
"""


def _import_psycopg():
    try:
        import psycopg  # type: ignore
    except ImportError as exc:  # pragma: no cover - environment-specific
        raise RuntimeError(
            "psycopg is required for database commands. Install Sunstone with `pip install -e .`."
        ) from exc
    return psycopg


@contextmanager
def connection(settings: Settings | None = None) -> Iterator[object]:
    # DATA FLOW steps 8 and 9 (both): every PostgreSQL connection, for loading and for the
    # dashboard, is opened here from DATABASE_URL in .env.
    settings = settings or Settings.from_env()
    psycopg = _import_psycopg()
    conn = psycopg.connect(settings.require_database_url())
    try:
        yield conn
    finally:
        conn.close()


def sql_files(sql_dir: Path) -> list[Path]:
    files = sorted(p for p in sql_dir.glob("*.sql") if p.is_file())
    if not files:
        raise RuntimeError(f"No SQL files found in {sql_dir}")
    return files


def initialize_database(settings: Settings | None = None) -> list[str]:
    """Apply each SQL file once, recording it in sunstone.schema_migration."""
    settings = settings or Settings.from_env()
    applied: list[str] = []
    with connection(settings) as conn:
        conn.execute(BOOTSTRAP_SQL)
        conn.commit()
        for path in sql_files(settings.sql_dir):
            exists = conn.execute(
                "SELECT 1 FROM sunstone.schema_migration WHERE migration_name = %s",
                (path.name,),
            ).fetchone()
            if exists:
                continue
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute(
                "INSERT INTO sunstone.schema_migration (migration_name) VALUES (%s)",
                (path.name,),
            )
            conn.commit()
            applied.append(path.name)
    return applied


def pending_migrations(conn: Any, sql_dir: Path) -> list[str]:
    """The SQL files in sql_dir this database has not applied, by name, in the order
    `sunstone db init` would apply them. Every file, for a database never initialized."""
    (table,) = conn.execute("SELECT to_regclass('sunstone.schema_migration')").fetchone()
    applied = (
        set()
        if table is None
        else {
            name
            for (name,) in conn.execute(
                "SELECT migration_name FROM sunstone.schema_migration"
            ).fetchall()
        }
    )
    return [path.name for path in sql_files(sql_dir) if path.name not in applied]


def pending_migrations_warning(pending: list[str]) -> str | None:
    """What to tell the person starting the dashboard or the MCP server, or None."""
    if not pending:
        return None
    return (
        f"The database is behind the code: {len(pending)} SQL file(s) not applied "
        f"({', '.join(pending)}). Run `sunstone db init` for this install."
    )


def check_for_pending_migrations(settings: Settings | None = None) -> list[str]:
    """Log a warning naming the SQL files the database has not applied, and return them.

    Never applies them: updating a database stays a command someone runs.
    """
    settings = settings or Settings.from_env()
    with connection(settings) as conn:
        pending = pending_migrations(conn, settings.sql_dir)
    warning = pending_migrations_warning(pending)
    if warning:
        logger.warning(warning)
    else:
        logger.info("The database has applied all %d SQL files.", len(sql_files(settings.sql_dir)))
    return pending
