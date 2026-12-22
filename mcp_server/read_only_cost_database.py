"""Read-only access to Sunstone's DuckDB cost database, with guardrails.

Every MCP tool goes through this module, so the safety rules live in one place:

1. The database file is opened read-only.
2. SQL may read files only inside the data directory (the folder that holds the
   database file and the raw billing exports). Everything else on disk, the
   network and extension installs are switched off, and the settings are locked
   so a query cannot switch them back on.
3. Only a single SELECT statement is accepted (WITH, DESCRIBE and SHOW count as
   SELECT in DuckDB).
4. Results are capped at a maximum number of rows, and a query that runs too
   long is interrupted.

A connection is opened per call and closed straight after, so the server never
holds the database file lock while it waits for the next question.
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb

logger = logging.getLogger("sunstone.cost_database")

# FOCUS 1.0 to 1.2 name the cloud provider "ProviderName". FOCUS 1.3 deprecated it
# and 1.4 removed it in favour of "ServiceProviderName". Exports from different
# clouds can be on different FOCUS versions, so we look for either.
PROVIDER_COLUMN_CANDIDATES = ("ServiceProviderName", "ProviderName")


class QueryRejected(Exception):  # noqa: N818 - the name the server and its guide use
    """A query broke one of the guardrails, so it was never run."""


@dataclass(frozen=True)
class CostDatabaseSettings:
    database_path: Path
    focus_cost_table: str
    max_rows_returned: int = 500
    query_time_limit_seconds: float = 30.0

    @property
    def data_directory(self) -> Path:
        """The only folder SQL is allowed to read files from."""
        return self.database_path.parent


@dataclass
class QueryResult:
    sql: str
    source_tables: list[str]
    columns: list[str]
    rows: list[list[Any]]
    was_truncated: bool
    duration_ms: float
    row_count: int = field(init=False)

    def __post_init__(self) -> None:
        self.row_count = len(self.rows)

    def as_tool_output(self) -> dict[str, Any]:
        return {
            "columns": self.columns,
            "rows": self.rows,
            "row_count": self.row_count,
            "was_truncated": self.was_truncated,
            "source_tables": self.source_tables,
        }


def to_json_value(value: Any) -> Any:
    """Convert DuckDB result values into plain JSON types for the MCP client."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(key): to_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_value(item) for item in value]
    return str(value)


def json_size_in_bytes(payload: Any) -> int:
    """Size of a payload as it travels to the MCP client (a proxy for model tokens)."""
    return len(json.dumps(payload, default=str).encode("utf-8"))


class ReadOnlyCostDatabase:
    def __init__(self, settings: CostDatabaseSettings) -> None:
        self.settings = settings

    @contextmanager
    def open_guarded_connection(self) -> Iterator[duckdb.DuckDBPyConnection]:
        database_path = self.settings.database_path
        if not database_path.is_file():
            raise FileNotFoundError(
                f"DuckDB database not found at {database_path}. "
                "Set SUNSTONE_DUCKDB_PATH to the full path of your .duckdb file."
            )
        connection = duckdb.connect(str(database_path), read_only=True)
        try:
            connection.execute(
                "SET allowed_directories = ?", [[str(self.settings.data_directory)]]
            )
            connection.execute("SET enable_external_access = false")
            connection.execute("SET lock_configuration = true")
            yield connection
        finally:
            connection.close()

    def run_select(
        self,
        sql: str,
        parameters: list[Any] | None = None,
        source_tables: list[str] | None = None,
    ) -> QueryResult:
        """Run one guarded SELECT.

        DuckDB can only work out which tables a query reads when the query has no
        ? placeholders, so callers that pass parameters must also name the tables.
        """
        if parameters is not None and source_tables is None:
            raise ValueError("A parameterized query must state its source_tables.")

        statements = duckdb.extract_statements(sql)
        if len(statements) != 1:
            raise QueryRejected(f"Send exactly one SQL statement; received {len(statements)}.")
        statement_type = statements[0].type
        if statement_type != duckdb.StatementType.SELECT:
            raise QueryRejected(
                f"Only SELECT queries are allowed; this statement is {statement_type.name}."
            )

        max_rows = self.settings.max_rows_returned
        started = time.perf_counter()
        with self.open_guarded_connection() as connection:
            time_limit = threading.Timer(
                self.settings.query_time_limit_seconds, connection.interrupt
            )
            time_limit.start()
            try:
                cursor = connection.execute(sql, parameters)
                columns = [description[0] for description in cursor.description]
                fetched_rows = cursor.fetchmany(max_rows + 1)
            except duckdb.InterruptException as error:
                raise QueryRejected(
                    f"Query stopped after the {self.settings.query_time_limit_seconds:.0f}-second limit. "
                    "Filter to fewer days or aggregate further."
                ) from error
            finally:
                time_limit.cancel()
            if source_tables is None:
                source_tables = sorted(connection.get_table_names(sql))

        was_truncated = len(fetched_rows) > max_rows
        rows = [[to_json_value(value) for value in row] for row in fetched_rows[:max_rows]]
        duration_ms = round((time.perf_counter() - started) * 1000, 1)
        logger.debug(
            "Ran query on %s (tables %s): %d rows in %.1f ms",
            self.settings.database_path,
            source_tables,
            len(rows),
            duration_ms,
        )
        return QueryResult(
            sql=sql,
            source_tables=source_tables,
            columns=columns,
            rows=rows,
            was_truncated=was_truncated,
            duration_ms=duration_ms,
        )

    def describe_tables(self) -> list[dict[str, Any]]:
        """Every table and view with its columns, types and row count."""
        with self.open_guarded_connection() as connection:
            table_rows = connection.execute(
                """
                SELECT table_name, table_type
                FROM information_schema.tables
                WHERE table_schema = 'main'
                ORDER BY table_name
                """
            ).fetchall()
            tables = []
            for table_name, table_type in table_rows:
                column_rows = connection.execute(
                    """
                    SELECT column_name, data_type
                    FROM information_schema.columns
                    WHERE table_schema = 'main' AND table_name = ?
                    ORDER BY ordinal_position
                    """,
                    [table_name],
                ).fetchall()
                row_count = connection.execute(f'SELECT count(*) FROM "{table_name}"').fetchone()[
                    0
                ]
                tables.append(
                    {
                        "table_name": table_name,
                        "table_type": table_type,
                        "row_count": row_count,
                        "columns": [
                            {"name": name, "type": data_type} for name, data_type in column_rows
                        ],
                    }
                )
        return tables

    def find_provider_column(self, table_name: str) -> str:
        """Return whichever cloud-provider column this FOCUS table uses."""
        with self.open_guarded_connection() as connection:
            column_names = {
                row[0]
                for row in connection.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                    [table_name],
                ).fetchall()
            }
        for candidate in PROVIDER_COLUMN_CANDIDATES:
            if candidate in column_names:
                return candidate
        raise QueryRejected(
            f"Table {table_name} has none of the FOCUS provider columns {PROVIDER_COLUMN_CANDIDATES}."
        )
