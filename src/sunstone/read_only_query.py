"""Run one SELECT that an AI model wrote, without letting it change anything.

The MCP server's run_read_only_query tool sends model-written SQL here. A model can be
mistaken, or misled by text inside the data it reads, so five independent guards apply:

1. A role that may only read. The connection comes from SUNSTONE_MCP_DATABASE_URL, never
   DATABASE_URL. Every call first checks the role and refuses a superuser, a role that can
   change or create anything in the sunstone schema, or one that may read or write files on
   the database server.
2. A read-only transaction, so even a wrongly granted role cannot write.
3. One statement. The query is sent with a parameter, and PostgreSQL refuses to run more
   than one statement in a parameterized query.
4. Only a query. The SQL is placed inside SELECT * FROM ( ... ), which accepts SELECT,
   WITH ... SELECT, VALUES and TABLE, and nothing that changes data.
5. Limits. At most MAX_ROWS_RETURNED rows come back, and a statement that runs longer than
   STATEMENT_TIMEOUT_SECONDS is cancelled.

Docs: docs/MCP_SERVER.md explains how to create the read-only role.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import psycopg

logger = logging.getLogger(__name__)

MAX_ROWS_RETURNED = 500
STATEMENT_TIMEOUT_SECONDS = 30

# The model's SQL goes on its own lines, so a trailing -- comment cannot hide the bracket.
# LIMIT asks for one row more than is returned, to tell whether rows were left out.
WRAPPED_QUERY_TEMPLATE = """SELECT *
FROM (
{query}
) AS model_query
LIMIT %s"""

ROLE_SAFETY_SQL = """
-- Could the connected role change anything? A superuser can do anything. Otherwise check
-- every table in the sunstone schema for a write privilege, the schema itself for CREATE,
-- and the built-in roles that let a role read, write or run files on the database server.
SELECT
    r.rolsuper AS is_superuser,
    coalesce(
        bool_or(has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')),
        false
    ) AS can_change_tables,
    has_schema_privilege('sunstone', 'CREATE') AS can_create_in_schema,
    pg_has_role('pg_read_server_files', 'USAGE')
        OR pg_has_role('pg_write_server_files', 'USAGE')
        OR pg_has_role('pg_execute_server_program', 'USAGE') AS can_use_server_files
FROM pg_roles AS r
LEFT JOIN pg_class AS c
    ON c.relnamespace = 'sunstone'::regnamespace
    AND c.relkind IN ('r', 'p')  -- ordinary and partitioned tables
WHERE r.rolname = current_user
GROUP BY r.rolsuper
"""


class QueryRefusedError(Exception):
    """The query or the connection broke a guard, so the query was not run."""


@dataclass(frozen=True)
class ReadOnlyQueryResult:
    columns: list[str]
    rows: list[dict[str, Any]]  # raw values from psycopg: Decimal, datetime, dict for jsonb
    was_truncated: bool  # True when more than MAX_ROWS_RETURNED rows matched
    source_tables: list[str]  # the tables PostgreSQL read, from the query plan
    # Each table's description (sql/015): what it holds and what its data can and cannot show
    table_descriptions: dict[str, str | None]
    duration_seconds: float


def run_read_only_query(database_url: str, sql_text: str) -> ReadOnlyQueryResult:
    """Run one model-written query as the read-only role. Raises QueryRefusedError when a guard
    stops it, and psycopg.Error, with PostgreSQL's own message, when the SQL is wrong."""
    query = sql_text.strip().rstrip(";").rstrip()
    if not query:
        raise QueryRefusedError("The query is empty.")
    # The query is sent with a parameter, so psycopg reads % as a placeholder marker;
    # doubling it keeps a LIKE 'Amazon%' pattern as the model wrote it.
    wrapped_query = WRAPPED_QUERY_TEMPLATE.format(query=query.replace("%", "%%"))

    started = time.monotonic()
    with psycopg.connect(database_url) as conn:
        conn.read_only = True  # every transaction on this connection starts READ ONLY
        refuse_roles_that_can_change_data(conn)
        # set_config(..., true) is SET LOCAL: these settings end with the transaction.
        conn.execute(
            "SELECT set_config('statement_timeout', %s, true)", (f"{STATEMENT_TIMEOUT_SECONDS}s",)
        )
        conn.execute("SELECT set_config('search_path', 'sunstone, public', true)")
        try:
            source_tables = tables_read_by(conn, wrapped_query)
            cursor = conn.execute(wrapped_query, (MAX_ROWS_RETURNED + 1,))
        except psycopg.errors.QueryCanceled as exc:
            raise QueryRefusedError(
                f"The query was stopped after {STATEMENT_TIMEOUT_SECONDS} seconds. "
                "Filter to fewer billing periods or aggregate more."
            ) from exc
        except psycopg.errors.SyntaxError as exc:
            # Also what a DELETE, a second statement or a broken bracket produces, because
            # the query is placed inside SELECT * FROM ( ... ).
            raise QueryRefusedError(
                f"PostgreSQL could not read this as one SELECT query. {exc}"
            ) from exc
        columns = [column.name for column in cursor.description]
        fetched = cursor.fetchall()
        table_descriptions = describe_tables(conn, source_tables)

    rows = [dict(zip(columns, values, strict=True)) for values in fetched[:MAX_ROWS_RETURNED]]
    duration_seconds = time.monotonic() - started
    logger.debug(
        "Ran a model-written query as the read-only role on %s: %d rows in %.2f seconds.",
        ", ".join(source_tables) or "no tables",
        len(rows),
        duration_seconds,
    )
    return ReadOnlyQueryResult(
        columns=columns,
        rows=rows,
        was_truncated=len(fetched) > MAX_ROWS_RETURNED,
        source_tables=source_tables,
        table_descriptions=table_descriptions,
        duration_seconds=duration_seconds,
    )


def refuse_roles_that_can_change_data(conn: psycopg.Connection) -> None:
    """Raise QueryRefusedError unless the connected role can only read."""
    is_superuser, can_change_tables, can_create, can_use_server_files = conn.execute(
        ROLE_SAFETY_SQL
    ).fetchone()
    problems = [
        reason
        for applies, reason in (
            (is_superuser, "is a superuser"),
            (can_change_tables, "can change sunstone tables"),
            (can_create, "can create objects in the sunstone schema"),
            (can_use_server_files, "can read or write files on the database server"),
        )
        if applies
    ]
    if problems:
        role = conn.info.user
        raise QueryRefusedError(
            f"The database role {role!r} in SUNSTONE_MCP_DATABASE_URL {' and '.join(problems)}, "
            "so it will not run model-written SQL. Use a role that may only read; "
            "docs/MCP_SERVER.md shows how to create one."
        )


def describe_tables(conn: psycopg.Connection, tables: list[str]) -> dict[str, str | None]:
    """Each table's description, from COMMENT ON (sql/015), or None when it has none.

    Sent with every query result, so the model reads what the data can and cannot show
    before it draws conclusions from the rows.
    """
    return {
        table: conn.execute(
            "SELECT obj_description(to_regclass(%s), 'pg_class')", (table,)
        ).fetchone()[0]
        for table in tables
    }


def tables_read_by(conn: psycopg.Connection, wrapped_query: str) -> list[str]:
    """The tables a query reads, as schema.table, from PostgreSQL's plan for it.

    A view is listed as the tables it reads. EXPLAIN plans the query without running it.
    """
    plan = conn.execute(
        "EXPLAIN (FORMAT JSON, VERBOSE) " + wrapped_query, (MAX_ROWS_RETURNED + 1,)
    ).fetchone()[0]
    tables: set[str] = set()

    def collect(node: dict[str, Any]) -> None:
        if "Relation Name" in node:
            tables.add(f"{node.get('Schema', 'sunstone')}.{node['Relation Name']}")
        for child in node.get("Plans", []):
            collect(child)

    collect(plan[0]["Plan"])
    return sorted(tables)
