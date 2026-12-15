"""Read-only PostgreSQL sessions, and one logged read per query.

Every session is opened with default_transaction_read_only=on, so PostgreSQL itself refuses any
statement that would change data, whatever the SQL says. Sessions use UTC, so every time comes
back in UTC.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import pandas as pd
import psycopg
from psycopg.conninfo import conninfo_to_dict

from sunstone.data_access.source_reads import SourceRead, record_source_read
from sunstone.tracing import traced_step

logger = logging.getLogger(__name__)

# libpq options for every session: read-only transactions, UTC times.
READ_ONLY_SESSION_OPTIONS = "-c default_transaction_read_only=on -c TimeZone=UTC"


def describe_connection(database_url: str) -> str:
    """user@host:port/database for log messages: never the password. (The same as
    sunstone.mcp_server.describe_connection, which belongs to the older server.)"""
    parts = conninfo_to_dict(database_url)
    return (
        f"{parts.get('user', '?')}@{parts.get('host', 'localhost')}:"
        f"{parts.get('port', '5432')}/{parts.get('dbname', '?')}"
    )


DESTINATION = "Sunstone's services (in memory)"


@contextmanager
def read_only_connection(database_url: str) -> Iterator[psycopg.Connection]:
    """A PostgreSQL connection whose transactions are all read-only, closed afterwards."""
    conn = psycopg.connect(database_url, options=READ_ONLY_SESSION_OPTIONS)
    try:
        yield conn
    finally:
        conn.close()


def read_frame(
    conn: psycopg.Connection,
    source: str,
    sql: str,
    params: Sequence[Any] | None = None,
) -> pd.DataFrame:
    """Run one SELECT and return its rows, logging the source, rows and bytes.

    source names the tables or views the query reads, for the log and the call's lineage.
    Values come back as psycopg gives them: numeric as Decimal, timestamptz as UTC datetimes.
    """
    # A timed trace step for the query. Its SQL has placeholders only; the values are not kept.
    with traced_step(
        f"read {source}", {"db.system.name": "postgresql", "db.query.text": sql}
    ) as step:
        cursor = conn.execute(sql, params)
        columns = [column.name for column in cursor.description]
        rows = cursor.fetchall()
        size_bytes = len(json.dumps(rows, default=str).encode("utf-8"))
        if step is not None:
            step.set_attributes({"sunstone.rows": len(rows), "sunstone.bytes": size_bytes})
    # Outside the query's step, so the read is noted on the service's step with the others.
    record_source_read(
        SourceRead(source=source, rows=len(rows), size_bytes=size_bytes), DESTINATION
    )
    return pd.DataFrame(rows, columns=columns)
