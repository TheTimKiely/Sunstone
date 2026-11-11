from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from .validation import validate_csv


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


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def ingest_usage(conn: object, path: Path) -> int:
    report = validate_csv(path, "usage")
    if not report.ok:
        raise ValueError("; ".join(report.errors))
    count = 0
    for row in _rows(path):
        _ensure_dimensions(conn, row["use_case_id"], row["workload_id"], row.get("provider"))
        conn.execute(
            """
            INSERT INTO sunstone.fact_ai_usage (
                usage_id, use_case_id, workload_id, task_id, experiment_id, occurred_at,
                provider, model_id, operation_name, input_tokens, output_tokens, latency_ms,
                successful, error_code, tool_calls, metadata, evidence_class, source_system, source_record_id
            ) VALUES (
                %(usage_id)s, %(use_case_id)s, %(workload_id)s, %(task_id)s, %(experiment_id)s, %(occurred_at)s,
                %(provider)s, %(model_id)s, %(operation_name)s, %(input_tokens)s, %(output_tokens)s, %(latency_ms)s,
                %(successful)s, %(error_code)s, %(tool_calls)s, %(metadata)s, %(evidence_class)s, %(source_system)s, %(source_record_id)s
            )
            ON CONFLICT (usage_id) DO UPDATE SET
                occurred_at = EXCLUDED.occurred_at,
                input_tokens = EXCLUDED.input_tokens,
                output_tokens = EXCLUDED.output_tokens,
                latency_ms = EXCLUDED.latency_ms,
                successful = EXCLUDED.successful,
                error_code = EXCLUDED.error_code,
                tool_calls = EXCLUDED.tool_calls,
                metadata = EXCLUDED.metadata,
                ingested_at = now()
            """,
            {
                **row,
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
    conn.commit()
    return count


def ingest_cost(conn: object, path: Path) -> int:
    report = validate_csv(path, "cost")
    if not report.ok:
        raise ValueError("; ".join(report.errors))
    count = 0
    for row in _rows(path):
        use_case_id = row["x_SunstoneUseCaseId"]
        workload_id = _none(row.get("x_SunstoneWorkloadId"))
        _ensure_dimensions(conn, use_case_id, workload_id, row.get("ProviderName"))
        conn.execute(
            """
            INSERT INTO sunstone.fact_cost (
                cost_id, use_case_id, workload_id, charge_period_start, charge_period_end,
                provider_name, service_name, charge_category, billing_currency, billed_cost,
                effective_cost, consumed_quantity, consumed_unit, resource_id, tags, focus_version,
                evidence_class, source_system, source_record_id
            ) VALUES (
                %(cost_id)s, %(use_case_id)s, %(workload_id)s, %(charge_period_start)s, %(charge_period_end)s,
                %(provider_name)s, %(service_name)s, %(charge_category)s, %(billing_currency)s, %(billed_cost)s,
                %(effective_cost)s, %(consumed_quantity)s, %(consumed_unit)s, %(resource_id)s, %(tags)s, %(focus_version)s,
                %(evidence_class)s, %(source_system)s, %(source_record_id)s
            )
            ON CONFLICT (cost_id) DO UPDATE SET
                billed_cost = EXCLUDED.billed_cost,
                effective_cost = EXCLUDED.effective_cost,
                consumed_quantity = EXCLUDED.consumed_quantity,
                tags = EXCLUDED.tags,
                ingested_at = now()
            """,
            {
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
    conn.commit()
    return count


def ingest_labor(conn: object, path: Path) -> int:
    report = validate_csv(path, "labor")
    if not report.ok:
        raise ValueError("; ".join(report.errors))
    count = 0
    for row in _rows(path):
        workload_id = _none(row.get("workload_id"))
        _ensure_dimensions(conn, row["use_case_id"], workload_id)
        conn.execute(
            """
            INSERT INTO sunstone.fact_labor (
                labor_id, use_case_id, workload_id, task_id, experiment_id, person_key, role_name,
                activity_type, measurement_context, minutes_spent, loaded_hourly_rate, currency,
                occurred_at, evidence_class, source_system, source_record_id, notes
            ) VALUES (
                %(labor_id)s, %(use_case_id)s, %(workload_id)s, %(task_id)s, %(experiment_id)s, %(person_key)s, %(role_name)s,
                %(activity_type)s, %(measurement_context)s, %(minutes_spent)s, %(loaded_hourly_rate)s, %(currency)s,
                %(occurred_at)s, %(evidence_class)s, %(source_system)s, %(source_record_id)s, %(notes)s
            )
            ON CONFLICT (labor_id) DO UPDATE SET
                minutes_spent = EXCLUDED.minutes_spent,
                loaded_hourly_rate = EXCLUDED.loaded_hourly_rate,
                notes = EXCLUDED.notes,
                ingested_at = now()
            """,
            {
                **row,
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
    conn.commit()
    return count
