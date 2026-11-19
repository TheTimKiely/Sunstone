from __future__ import annotations

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path


@dataclass
class ValidationReport:
    domain: str
    target: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rows_checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors


REQUIRED_COLUMNS: dict[str, set[str]] = {
    "usage": {
        "usage_id",
        "use_case_id",
        "workload_id",
        "occurred_at",
        "provider",
        "model_id",
        "successful",
        "source_system",
        "source_record_id",
    },
    "cost": {
        "x_SunstoneCostId",
        "x_SunstoneUseCaseId",
        "ChargePeriodStart",
        "ChargePeriodEnd",
        "ProviderName",
        "BillingCurrency",
        "EffectiveCost",
        "source_system",
        "source_record_id",
    },
    "labor": {
        "labor_id",
        "use_case_id",
        "activity_type",
        "measurement_context",
        "minutes_spent",
        "occurred_at",
        "source_system",
        "source_record_id",
    },
}


def _decimal(value: str) -> None:
    if value == "":
        return
    Decimal(value)


def _integer(value: str) -> None:
    if value == "":
        return
    int(value)


def _boolean(value: str) -> None:
    if value.strip().lower() not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError("expected boolean")


def _datetime(value: str) -> None:
    datetime.fromisoformat(value.replace("Z", "+00:00"))


TYPE_CHECKS: dict[str, dict[str, Callable[[str], None]]] = {
    "usage": {
        "occurred_at": _datetime,
        "input_tokens": _integer,
        "output_tokens": _integer,
        "latency_ms": _decimal,
        "successful": _boolean,
        "tool_calls": _integer,
    },
    "cost": {
        "ChargePeriodStart": _datetime,
        "ChargePeriodEnd": _datetime,
        "BilledCost": _decimal,
        "EffectiveCost": _decimal,
        "ConsumedQuantity": _decimal,
    },
    "labor": {
        "minutes_spent": _decimal,
        "loaded_hourly_rate": _decimal,
        "occurred_at": _datetime,
    },
}


def infer_domain(path: Path) -> str | None:
    name = path.name.lower()
    for domain in ("usage", "cost", "labor"):
        if domain in name:
            return domain
    return None


def validate_csv(path: Path, domain: str) -> ValidationReport:
    domain = domain.lower()
    report = ValidationReport(domain=domain, target=str(path))
    if domain not in REQUIRED_COLUMNS:
        report.errors.append(f"Unsupported domain: {domain}")
        return report
    if not path.exists():
        report.errors.append(f"File not found: {path}")
        return report

    return validate_csv_data(path.read_bytes(), domain, str(path))


def validate_csv_data(data: bytes, domain: str, target: str = "<memory>") -> ValidationReport:
    """Validate a byte snapshot, so ingestion can hash exactly what it imports."""
    domain = domain.lower()
    report = ValidationReport(domain=domain, target=target)
    if domain not in REQUIRED_COLUMNS:
        report.errors.append(f"Unsupported domain: {domain}")
        return report

    with io.StringIO(data.decode("utf-8-sig"), newline="") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or [])
        missing = sorted(REQUIRED_COLUMNS[domain] - columns)
        if missing:
            report.errors.append(f"Missing required columns: {', '.join(missing)}")
            return report

        seen_ids: set[str] = set()
        id_col = {"usage": "usage_id", "cost": "x_SunstoneCostId", "labor": "labor_id"}[domain]
        for row_number, row in enumerate(reader, start=2):
            report.rows_checked += 1
            for col in REQUIRED_COLUMNS[domain]:
                if not (row.get(col) or "").strip():
                    report.errors.append(f"row {row_number}: {col} is required")

            record_id = (row.get(id_col) or "").strip()
            if record_id:
                if record_id in seen_ids:
                    report.errors.append(f"row {row_number}: duplicate {id_col}={record_id}")
                seen_ids.add(record_id)

            for col, checker in TYPE_CHECKS[domain].items():
                value = (row.get(col) or "").strip()
                if not value:
                    continue
                try:
                    checker(value)
                except (ValueError, InvalidOperation) as exc:
                    report.errors.append(f"row {row_number}: invalid {col}={value!r} ({exc})")

            if domain == "usage":
                for col in ("input_tokens", "output_tokens", "latency_ms", "tool_calls"):
                    value = (row.get(col) or "").strip()
                    if value and Decimal(value) < 0:
                        report.errors.append(f"row {row_number}: {col} cannot be negative")
            elif domain == "labor":
                minutes = (row.get("minutes_spent") or "").strip()
                if minutes and Decimal(minutes) < 0:
                    report.errors.append(f"row {row_number}: minutes_spent cannot be negative")
                ctx = (row.get("measurement_context") or "").strip().upper()
                if ctx and ctx not in {"BASELINE", "AI_ASSISTED", "OTHER"}:
                    report.errors.append(f"row {row_number}: invalid measurement_context={ctx}")

    if report.rows_checked == 0:
        report.warnings.append("File contains headers but no data rows")
    return report


def validate_database(conn: object, domain: str) -> ValidationReport:
    domain = domain.lower()
    report = ValidationReport(domain=domain, target="database")
    queries = {
        "usage": [
            (
                "negative token/latency values",
                """
                SELECT count(*) FROM sunstone.fact_ai_usage
                WHERE coalesce(input_tokens,0) < 0 OR coalesce(output_tokens,0) < 0 OR coalesce(latency_ms,0) < 0
            """,
            ),
        ],
        "cost": [
            (
                "invalid charge periods",
                """
                SELECT count(*) FROM sunstone.fact_cost WHERE charge_period_end < charge_period_start
            """,
            ),
        ],
        "labor": [
            (
                "negative labor values",
                """
                SELECT count(*) FROM sunstone.fact_labor
                WHERE minutes_spent < 0 OR coalesce(loaded_hourly_rate,0) < 0
            """,
            ),
            (
                "task references missing from fact_task",
                """
                SELECT count(*) FROM sunstone.fact_labor l
                LEFT JOIN sunstone.fact_task t ON t.task_id = l.task_id
                WHERE l.task_id IS NOT NULL AND t.task_id IS NULL
            """,
            ),
        ],
    }
    if domain not in queries:
        report.errors.append(f"Unsupported domain: {domain}")
        return report
    for label, query in queries[domain]:
        count = conn.execute(query).fetchone()[0]
        report.rows_checked += 1
        if count:
            severity = report.warnings if "missing from fact_task" in label else report.errors
            severity.append(f"{label}: {count} row(s)")
    return report
