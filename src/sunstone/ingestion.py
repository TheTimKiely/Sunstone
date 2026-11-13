from __future__ import annotations

import csv
import hashlib
import io
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from uuid import UUID, uuid4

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


def _ensure_dimensions(conn: object, use_case_id: str, workload_id: str | None = None, provider: str | None = None) -> None:
    conn.execute(
        """
        INSERT INTO sunstone.dim_use_case (use_case_id, name, description)
        VALUES (%s, %s, %s)
        ON CONFLICT (use_case_id) DO NOTHING
        """,
        (use_case_id, use_case_id, "Auto-registered during initial ingestion; curate this record."),
    )
    if workload_id:
        conn.execute(
            """
            INSERT INTO sunstone.dim_ai_workload (workload_id, use_case_id, name, provider)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (workload_id) DO NOTHING
            """,
            (workload_id, use_case_id, workload_id, provider),
        )


def _rows(data: bytes) -> list[dict[str, str]]:
    with io.StringIO(data.decode("utf-8-sig"), newline="") as handle:
        return list(csv.DictReader(handle))


@contextmanager
def _ingestion_batch(
    conn: object, path: Path, domain: str,
) -> Iterator[tuple[UUID, list[dict[str, str]]]]:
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


def ingest_usage(conn: object, path: Path) -> int:
    with _ingestion_batch(conn, path, "usage") as (batch_id, rows):
        count = 0
        for row in rows:
            _ensure_dimensions(conn, row["use_case_id"], row["workload_id"], row.get("provider"))
            conn.execute(
                """
                INSERT INTO sunstone.fact_ai_usage (
                    usage_id, use_case_id, workload_id, task_id, experiment_id, occurred_at,
                    provider, model_id, operation_name, input_tokens, output_tokens, latency_ms,
                    successful, error_code, tool_calls, metadata, evidence_class, source_system, source_record_id, ingestion_batch_id
                ) VALUES (
                    %(usage_id)s, %(use_case_id)s, %(workload_id)s, %(task_id)s, %(experiment_id)s, %(occurred_at)s,
                    %(provider)s, %(model_id)s, %(operation_name)s, %(input_tokens)s, %(output_tokens)s, %(latency_ms)s,
                    %(successful)s, %(error_code)s, %(tool_calls)s, %(metadata)s, %(evidence_class)s, %(source_system)s, %(source_record_id)s, %(ingestion_batch_id)s
                )
                ON CONFLICT (usage_id) DO UPDATE SET
                    use_case_id = EXCLUDED.use_case_id,
                    workload_id = EXCLUDED.workload_id,
                    task_id = EXCLUDED.task_id,
                    experiment_id = EXCLUDED.experiment_id,
                    occurred_at = EXCLUDED.occurred_at,
                    provider = EXCLUDED.provider,
                    model_id = EXCLUDED.model_id,
                    operation_name = EXCLUDED.operation_name,
                    input_tokens = EXCLUDED.input_tokens,
                    output_tokens = EXCLUDED.output_tokens,
                    latency_ms = EXCLUDED.latency_ms,
                    successful = EXCLUDED.successful,
                    error_code = EXCLUDED.error_code,
                    tool_calls = EXCLUDED.tool_calls,
                    metadata = EXCLUDED.metadata,
                    evidence_class = EXCLUDED.evidence_class,
                    source_system = EXCLUDED.source_system,
                    source_record_id = EXCLUDED.source_record_id,
                    ingestion_batch_id = EXCLUDED.ingestion_batch_id,
                    ingested_at = now()
                """,
                {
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
                },
            )
            count += 1
    return count


def ingest_cost(conn: object, path: Path) -> int:
    with _ingestion_batch(conn, path, "cost") as (batch_id, rows):
        count = 0
        for row in rows:
            use_case_id = row["x_SunstoneUseCaseId"]
            workload_id = _none(row.get("x_SunstoneWorkloadId"))
            _ensure_dimensions(conn, use_case_id, workload_id, row.get("ProviderName"))
            conn.execute(
                """
                INSERT INTO sunstone.fact_cost (
                    cost_id, use_case_id, workload_id, charge_period_start, charge_period_end,
                    provider_name, service_name, charge_category, billing_currency, billed_cost,
                    effective_cost, consumed_quantity, consumed_unit, resource_id, tags, focus_version,
                    evidence_class, source_system, source_record_id, ingestion_batch_id
                ) VALUES (
                    %(cost_id)s, %(use_case_id)s, %(workload_id)s, %(charge_period_start)s, %(charge_period_end)s,
                    %(provider_name)s, %(service_name)s, %(charge_category)s, %(billing_currency)s, %(billed_cost)s,
                    %(effective_cost)s, %(consumed_quantity)s, %(consumed_unit)s, %(resource_id)s, %(tags)s, %(focus_version)s,
                    %(evidence_class)s, %(source_system)s, %(source_record_id)s, %(ingestion_batch_id)s
                )
                ON CONFLICT (cost_id) DO UPDATE SET
                    use_case_id = EXCLUDED.use_case_id,
                    workload_id = EXCLUDED.workload_id,
                    charge_period_start = EXCLUDED.charge_period_start,
                    charge_period_end = EXCLUDED.charge_period_end,
                    provider_name = EXCLUDED.provider_name,
                    service_name = EXCLUDED.service_name,
                    charge_category = EXCLUDED.charge_category,
                    billing_currency = EXCLUDED.billing_currency,
                    billed_cost = EXCLUDED.billed_cost,
                    effective_cost = EXCLUDED.effective_cost,
                    consumed_quantity = EXCLUDED.consumed_quantity,
                    consumed_unit = EXCLUDED.consumed_unit,
                    resource_id = EXCLUDED.resource_id,
                    tags = EXCLUDED.tags,
                    focus_version = EXCLUDED.focus_version,
                    evidence_class = EXCLUDED.evidence_class,
                    source_system = EXCLUDED.source_system,
                    source_record_id = EXCLUDED.source_record_id,
                    ingestion_batch_id = EXCLUDED.ingestion_batch_id,
                    ingested_at = now()
                """,
                {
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
                },
            )
            count += 1
    return count


def ingest_labor(conn: object, path: Path) -> int:
    with _ingestion_batch(conn, path, "labor") as (batch_id, rows):
        count = 0
        for row in rows:
            workload_id = _none(row.get("workload_id"))
            _ensure_dimensions(conn, row["use_case_id"], workload_id)
            conn.execute(
                """
                INSERT INTO sunstone.fact_labor (
                    labor_id, use_case_id, workload_id, task_id, experiment_id, person_key, role_name,
                    activity_type, measurement_context, minutes_spent, loaded_hourly_rate, currency,
                    occurred_at, evidence_class, source_system, source_record_id, notes, ingestion_batch_id
                ) VALUES (
                    %(labor_id)s, %(use_case_id)s, %(workload_id)s, %(task_id)s, %(experiment_id)s, %(person_key)s, %(role_name)s,
                    %(activity_type)s, %(measurement_context)s, %(minutes_spent)s, %(loaded_hourly_rate)s, %(currency)s,
                    %(occurred_at)s, %(evidence_class)s, %(source_system)s, %(source_record_id)s, %(notes)s, %(ingestion_batch_id)s
                )
                ON CONFLICT (labor_id) DO UPDATE SET
                    use_case_id = EXCLUDED.use_case_id,
                    workload_id = EXCLUDED.workload_id,
                    task_id = EXCLUDED.task_id,
                    experiment_id = EXCLUDED.experiment_id,
                    person_key = EXCLUDED.person_key,
                    role_name = EXCLUDED.role_name,
                    activity_type = EXCLUDED.activity_type,
                    measurement_context = EXCLUDED.measurement_context,
                    minutes_spent = EXCLUDED.minutes_spent,
                    loaded_hourly_rate = EXCLUDED.loaded_hourly_rate,
                    currency = EXCLUDED.currency,
                    occurred_at = EXCLUDED.occurred_at,
                    evidence_class = EXCLUDED.evidence_class,
                    source_system = EXCLUDED.source_system,
                    source_record_id = EXCLUDED.source_record_id,
                    notes = EXCLUDED.notes,
                    ingestion_batch_id = EXCLUDED.ingestion_batch_id,
                    ingested_at = now()
                """,
                {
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
                },
            )
            count += 1
    return count
