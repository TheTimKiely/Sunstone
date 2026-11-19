"""Transactional COPY staging and set-based fact/dimension writes."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from itertools import chain
from typing import Any
from uuid import uuid4


def bulk_upsert(
    conn: Any,
    table: str,
    columns: Sequence[str],
    records: Iterable[Mapping[str, Any]],
    *,
    id_column: str,
    dimensions: bool = False,
    provider_column: str | None = None,
) -> int:
    """Stream typed rows through one COPY, then merge the staged set.

    The caller owns commit/rollback, batch metadata and snapshot replacement.
    write_row() encodes rows into COPY's buffered stream; it does not execute
    an INSERT or make a database round trip for each record.
    """
    if getattr(conn, "autocommit", False) is True:
        raise ValueError("Bulk ingestion requires autocommit=False")
    names = [table, id_column, *columns, *([provider_column] if provider_column else [])]
    if not all(re.fullmatch(r"[a-z_][a-z0-9_]*", name) for name in names):
        raise ValueError("Invalid internal SQL identifier")
    if id_column not in columns or len(set(columns)) != len(columns):
        raise ValueError("Bulk columns must be unique and include the primary key")
    iterator = iter(records)
    first = next(iterator, None)
    if first is None:
        return 0
    stage = "sunstone_stage_" + uuid4().hex
    fields = ", ".join(columns)
    conn.execute(
        f"CREATE TEMP TABLE {stage} ON COMMIT DROP AS "
        f"SELECT {fields}, 0::bigint AS _source_row_number FROM sunstone.{table} WITH NO DATA"
    )
    count = 0
    with conn.cursor() as cursor:
        with cursor.copy(
            f"COPY pg_temp.{stage} ({fields}, _source_row_number) FROM STDIN"
        ) as copy:
            for count, record in enumerate(chain((first,), iterator), 1):
                copy.write_row(tuple(record[name] for name in columns) + (count,))
    if dimensions:
        conn.execute(
            f"""INSERT INTO sunstone.dim_use_case (use_case_id, name, description)
                SELECT DISTINCT use_case_id, use_case_id,
                    'Auto-registered during initial ingestion; curate this record.'
                FROM pg_temp.{stage} ORDER BY use_case_id
                ON CONFLICT (use_case_id) DO NOTHING"""
        )
        provider = provider_column or "NULL::text"
        # First source row wins for previously unknown workloads, matching the
        # existing importer. Existing curated dimensions are never overwritten.
        conn.execute(
            f"""INSERT INTO sunstone.dim_ai_workload (workload_id, use_case_id, name, provider)
                SELECT DISTINCT ON (workload_id) workload_id, use_case_id, workload_id, {provider}
                FROM pg_temp.{stage} WHERE workload_id IS NOT NULL
                ORDER BY workload_id, _source_row_number
                ON CONFLICT (workload_id) DO NOTHING"""
        )
    assignments = [
        f"{name} = EXCLUDED.{name}" for name in columns if name not in {id_column, "ingested_at"}
    ]
    assignments.append("ingested_at = now()")
    updates = ",\n    ".join(assignments)
    conn.execute(
        f"INSERT INTO sunstone.{table} ({fields})\n"
        f"SELECT {fields} FROM pg_temp.{stage} ORDER BY {id_column}\n"
        f"ON CONFLICT ({id_column}) DO UPDATE SET\n    {updates}"
    )
    return count
