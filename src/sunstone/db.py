from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .config import Settings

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
