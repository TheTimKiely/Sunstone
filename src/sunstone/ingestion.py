from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .bulk import bulk_upsert
from .validation import validate_csv_data

# Bump a domain's version when its CSV-to-fact transformation changes.
TRANSFORMATION_VERSIONS = {
    "usage": "usage-csv-v1",
    "cost": "cost-csv-v1",
    "labor": "labor-csv-v1",
}


def _bool(value: str | None) -> bool:
    return (value or "").strip().lower() in {"true", "1", "yes"}


def _none(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def _json(value: str | None) -> dict[str, Any]:
    value = (value or "").strip()
    if not value:
        return {}
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError("JSON field must contain an object")
    return parsed


def _rows(data: bytes) -> list[dict[str, str]]:
    with io.StringIO(data.decode("utf-8-sig"), newline="") as handle:
        return list(csv.DictReader(handle))


@contextmanager
def _ingestion_batch(
    conn: Any,
    path: Path,
    domain: str,
) -> Generator[tuple[UUID, list[dict[str, str]]], None, None]:
    if getattr(conn, "autocommit", False) is True:
        raise ValueError("CSV ingestion requires autocommit=False")
    data = path.read_bytes()
    report = validate_csv_data(data, domain, str(path))
    if not report.ok:
        raise ValueError("; ".join(report.errors))
    rows = _rows(data)
    batch_id = uuid4()
    try:
        conn.execute(
            """
            INSERT INTO sunstone.ingestion_batch (
                ingestion_batch_id, domain, source_filename, source_sha256,
                record_count, transformation_version
            ) VALUES (
                %(ingestion_batch_id)s, %(domain)s, %(source_filename)s, %(source_sha256)s,
                %(record_count)s, %(transformation_version)s
            )
            """,
            {
                "ingestion_batch_id": batch_id,
                "domain": domain,
                "source_filename": path.name,
                "source_sha256": hashlib.sha256(data).hexdigest(),
                "record_count": len(rows),
                "transformation_version": TRANSFORMATION_VERSIONS[domain],
            },
        )
        yield batch_id, rows
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def ingest_usage(conn: Any, path: Path) -> int:
    with _ingestion_batch(conn, path, "usage") as (batch_id, rows):

        def records():
            for row in rows:
                yield {
                    **row,
                    "ingestion_batch_id": batch_id,
                    "task_id": _none(row.get("task_id")),
                    "experiment_id": _none(row.get("experiment_id")),
                    "operation_name": _none(row.get("operation_name")),
                    "input_tokens": _none(row.get("input_tokens")),
                    "output_tokens": _none(row.get("output_tokens")),
                    "latency_ms": _none(row.get("latency_ms")),
                    "successful": _bool(row.get("successful")),
                    "error_code": _none(row.get("error_code")),
                    "tool_calls": _none(row.get("tool_calls")),
                    "metadata": json.dumps(_json(row.get("metadata_json"))),
                    "evidence_class": (_none(row.get("evidence_class")) or "OBSERVED").upper(),
                }

        columns = (
            "usage_id",
            "use_case_id",
            "workload_id",
            "task_id",
            "experiment_id",
            "occurred_at",
            "provider",
            "model_id",
            "operation_name",
            "input_tokens",
            "output_tokens",
            "latency_ms",
            "successful",
            "error_code",
            "tool_calls",
            "metadata",
            "evidence_class",
            "source_system",
            "source_record_id",
            "ingestion_batch_id",
        )
        count = bulk_upsert(
            conn,
            "fact_ai_usage",
            columns,
            records(),
            id_column="usage_id",
            dimensions=True,
            provider_column="provider",
        )
    return count


def ingest_cost(conn: Any, path: Path) -> int:
    with _ingestion_batch(conn, path, "cost") as (batch_id, rows):

        def records():
            for row in rows:
                use_case_id = row["x_SunstoneUseCaseId"]
                workload_id = _none(row.get("x_SunstoneWorkloadId"))
                yield {
                    "ingestion_batch_id": batch_id,
                    "cost_id": row["x_SunstoneCostId"],
                    "use_case_id": use_case_id,
                    "workload_id": workload_id,
                    "charge_period_start": row["ChargePeriodStart"],
                    "charge_period_end": row["ChargePeriodEnd"],
                    "provider_name": row["ProviderName"],
                    "service_name": _none(row.get("ServiceName")),
                    "charge_category": _none(row.get("ChargeCategory")),
                    "billing_currency": row["BillingCurrency"],
                    "billed_cost": _none(row.get("BilledCost")),
                    "effective_cost": row["EffectiveCost"],
                    "consumed_quantity": _none(row.get("ConsumedQuantity")),
                    "consumed_unit": _none(row.get("ConsumedUnit")),
                    "resource_id": _none(row.get("ResourceId")),
                    "tags": json.dumps(_json(row.get("Tags"))),
                    "focus_version": _none(row.get("x_FocusVersion")),
                    "evidence_class": (_none(row.get("evidence_class")) or "FINANCIAL").upper(),
                    "source_system": row["source_system"],
                    "source_record_id": row["source_record_id"],
                }

        columns = (
            "cost_id",
            "use_case_id",
            "workload_id",
            "charge_period_start",
            "charge_period_end",
            "provider_name",
            "service_name",
            "charge_category",
            "billing_currency",
            "billed_cost",
            "effective_cost",
            "consumed_quantity",
            "consumed_unit",
            "resource_id",
            "tags",
            "focus_version",
            "evidence_class",
            "source_system",
            "source_record_id",
            "ingestion_batch_id",
        )
        count = bulk_upsert(
            conn,
            "fact_cost",
            columns,
            records(),
            id_column="cost_id",
            dimensions=True,
            provider_column="provider_name",
        )
    return count


def ingest_labor(conn: Any, path: Path) -> int:
    with _ingestion_batch(conn, path, "labor") as (batch_id, rows):

        def records():
            for row in rows:
                workload_id = _none(row.get("workload_id"))
                yield {
                    **row,
                    "ingestion_batch_id": batch_id,
                    "workload_id": workload_id,
                    "task_id": _none(row.get("task_id")),
                    "experiment_id": _none(row.get("experiment_id")),
                    "person_key": _none(row.get("person_key")),
                    "role_name": _none(row.get("role_name")),
                    "measurement_context": row["measurement_context"].upper(),
                    "loaded_hourly_rate": _none(row.get("loaded_hourly_rate")),
                    "currency": _none(row.get("currency")),
                    "evidence_class": (_none(row.get("evidence_class")) or "OBSERVED").upper(),
                    "notes": _none(row.get("notes")),
                }

        columns = (
            "labor_id",
            "use_case_id",
            "workload_id",
            "task_id",
            "experiment_id",
            "person_key",
            "role_name",
            "activity_type",
            "measurement_context",
            "minutes_spent",
            "loaded_hourly_rate",
            "currency",
            "occurred_at",
            "evidence_class",
            "source_system",
            "source_record_id",
            "notes",
            "ingestion_batch_id",
        )
        count = bulk_upsert(
            conn,
            "fact_labor",
            columns,
            records(),
            id_column="labor_id",
            dimensions=True,
            provider_column=None,
        )
    return count
