"""Auditable usage checks and provider billing download/ingestion.

Only reads existing cloud resources. Usage telemetry never becomes a charge.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any
from uuid import uuid4

from sunstone.config import GCP_CONFIG_PATH, REPO_ROOT, Settings
from sunstone.focus_dataset import (
    GCP_NATIVE_PROFILE,
    focus_csv_text,
    focus_json_value,
    validate_focus_data,
)
from sunstone.provenance import ProvenanceRun, record_file_load
from sunstone.validation import validate_csv_data

from .gcp_focus import download_gcp_focus_export

DEFAULT_CONFIG = GCP_CONFIG_PATH
USAGE_COLUMNS = (
    "usage_id use_case_id workload_id task_id experiment_id occurred_at provider model_id "
    "operation_name input_tokens output_tokens latency_ms successful error_code tool_calls "
    "evidence_class source_system source_record_id metadata_json"
).split()


def period_bounds(period: str) -> tuple[datetime, datetime]:
    if not re.fullmatch(r"\d{4}-\d{2}", period):
        raise ValueError("Billing period must be YYYY-MM")
    start = datetime.strptime(period, "%Y-%m").replace(tzinfo=UTC)
    end = (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )
    return start, end


def _usage_key(row: dict) -> dict:
    normalized = {name: focus_csv_text(row.get(name)) for name in USAGE_COLUMNS}
    normalized["successful"] = normalized["successful"].lower()
    if normalized["occurred_at"]:
        normalized["occurred_at"] = (
            datetime.fromisoformat(normalized["occurred_at"].replace("Z", "+00:00"))
            .astimezone(UTC)
            .isoformat()
        )
    for name in ("input_tokens", "output_tokens", "latency_ms", "tool_calls"):
        if normalized[name]:
            normalized[name] = format(Decimal(normalized[name]).normalize(), "f")
    if normalized["metadata_json"]:
        normalized["metadata_json"] = json.dumps(
            json.loads(normalized["metadata_json"]), sort_keys=True
        )
    return normalized


def merge_usage(groups: list[list[dict]]) -> tuple[list[dict], int]:
    """Local CSV and BigQuery are replicas, not additional invocations."""
    unique: dict[str, dict] = {}
    duplicates = 0
    for group in groups:
        for raw in group:
            row = _usage_key(raw)
            identity = row["usage_id"]
            if not identity:
                raise ValueError("Usage record has no usage_id")
            if identity in unique:
                if row != unique[identity]:
                    raise ValueError(
                        f"Conflicting replicas for usage_id={identity}; refusing to choose silently"
                    )
                duplicates += 1
            unique[identity] = row
    return sorted(
        unique.values(), key=lambda row: (row["occurred_at"], row["usage_id"])
    ), duplicates


def usage_summary(rows: list[dict]) -> dict:
    def total(field):
        known = [int(row[field]) for row in rows if row.get(field) not in (None, "")]
        return {"known_total": sum(known), "missing_count": len(rows) - len(known)}

    times = [row["occurred_at"] for row in rows]
    successes = sum(str(row["successful"]).lower() in {"true", "1", "yes"} for row in rows)
    return {
        "records": len(rows),
        "successful": successes,
        "failed": len(rows) - successes,
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "first_usage": min(times) if times else None,
        "last_usage": max(times) if times else None,
    }


def project_usage(rows: list[dict], project: str) -> list[dict]:
    """Retain the known source project when telemetry is imported into PostgreSQL."""
    result = []
    for row in rows:
        metadata = json.loads(row.get("metadata_json") or "{}")
        existing = (
            metadata.get("sunstone_project_id")
            or metadata.get("project_id")
            or metadata.get("project")
        )
        if existing and existing != project:
            raise ValueError(
                "Application telemetry project conflicts with the verified source project"
            )
        metadata["sunstone_project_id"] = project
        result.append(
            {**row, "metadata_json": json.dumps(metadata, ensure_ascii=False, sort_keys=True)}
        )
    return result


def local_usage(root: Path, project: str, period: str) -> tuple[dict, list[dict]]:
    start, end = period_bounds(period)
    groups, files, errors = [], [], []
    for manifest_path in sorted(root.glob("*/manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            if manifest.get("project") != project:
                continue
            path = manifest_path.parent / "ai_usage.csv"
            if not path.exists():
                errors.append(f"{path}: usage CSV missing (run status={manifest.get('status')})")
                continue
            data = path.read_bytes()
            report = validate_csv_data(data, "usage", str(path))
            if not report.ok:
                raise ValueError("; ".join(report.errors))
            rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
            rows = [
                row
                for row in rows
                if start <= datetime.fromisoformat(row["occurred_at"].replace("Z", "+00:00")) < end
            ]
            if any(
                row["source_system"] != "gcp-vertex-ai" or row.get("evidence_class") != "OBSERVED"
                for row in rows
            ):
                raise ValueError(
                    "Not observed Vertex telemetry; refusing synthetic/historical measurements"
                )
            groups.append(rows)
            files.append(
                {
                    "path": str(path.resolve()),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "run_id": manifest.get("run_id"),
                    "run_status": manifest.get("status"),
                    "selected_records": len(rows),
                }
            )
        except (ValueError, OSError, TypeError) as exc:
            errors.append(f"{manifest_path}: {exc}")
    rows, duplicates = merge_usage(groups)
    return {
        "status": "ERROR" if errors else "FOUND" if rows else "EMPTY",
        **usage_summary(rows),
        "files": files,
        "duplicates": duplicates,
        "errors": errors,
    }, rows


def _write_json(path: Path, value: dict) -> None:
    path.write_text(
        json.dumps(focus_json_value(value), indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def _exact_total(values: list[str]) -> str | None:
    numbers = [Decimal(value) for value in values if value != ""]
    if not numbers:
        return None
    with localcontext() as context:
        context.prec = max(
            28,
            max(max(0, number.adjusted() + 1) for number in numbers)
            + max(max(0, -int(number.as_tuple().exponent)) for number in numbers)
            + len(str(len(numbers)))
            + 1,
        )
        return format(sum(numbers, Decimal(0)), "f")


def summarize_provider_usage(path: Path) -> dict:
    """Keep quantities separated by meter/unit and money by currency."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    dimensions = (
        "ServiceName",
        "SkuId",
        "SkuMeter",
        "ConsumedUnit",
        "PricingUnit",
        "BillingCurrency",
        "ChargeCategory",
    )
    grouped: dict[tuple, list] = {}
    currencies: dict[str, list] = {}
    for row in rows:
        grouped.setdefault(tuple(row.get(name) or "" for name in dimensions), []).append(row)
        currencies.setdefault(row["BillingCurrency"], []).append(row)
    meters = []
    for key, records in sorted(grouped.items()):
        meter = dict(zip(dimensions, key, strict=True))
        meter["records"] = len(records)
        for field in ("ConsumedQuantity", "PricingQuantity", "BilledCost", "EffectiveCost"):
            values = [record.get(field) or "" for record in records]
            meter[field] = _exact_total(values)
            meter[field + "MissingCount"] = values.count("")
        meters.append(meter)
    totals = [
        {
            "currency": currency,
            "records": len(records),
            "billed_cost": _exact_total([row.get("BilledCost") or "" for row in records]),
            "effective_cost": _exact_total([row.get("EffectiveCost") or "" for row in records]),
        }
        for currency, records in sorted(currencies.items())
    ]
    return {"status": "FOUND", "records": len(rows), "meters": meters, "cost_totals": totals}


class QueryBudget:
    """Share one maximum billed-byte budget across all audit/download queries."""

    def __init__(self, client: Any, maximum: int, queries: list, emit: Callable):
        self.client, self.maximum, self.used = client, maximum, 0
        self.queries, self.emit = queries, emit

    def query(self, sql, *, job_config, location, **kwargs):
        remaining = self.maximum - self.used
        if remaining < 10 * 1024 * 1024:
            raise RuntimeError("Audit query budget exhausted; increase --maximum-bytes-billed")
        job_config.maximum_bytes_billed = remaining
        job = self.client.query(sql, job_config=job_config, location=location, **kwargs)
        budget = self

        class TrackedJob:
            def __getattr__(self, name):
                return getattr(job, name)

            def result(self, **options):
                options.setdefault("timeout", 120)
                entry = {
                    "job_id": job.job_id,
                    "location": location,
                    "sql": sql,
                    "parameters": [p.to_api_repr() for p in job_config.query_parameters],
                    "maximum_bytes_billed": remaining,
                }
                budget.queries.append(entry)
                budget.emit(f"Checking BigQuery job {job.job_id}")
                try:
                    result = job.result(**options)

                    # Materialize before returning, so download/paging failures
                    # remain attached to this query in the audit trail.
                    class Rows(list):
                        schema: Any

                    rows = Rows(result)
                    rows.schema = result.schema
                    entry["status"] = "OK"
                    return rows
                except Exception as exc:
                    entry.update(status="ERROR", error=str(exc))
                    raise
                finally:
                    billed = job.total_bytes_billed
                    # Unknown spend after an error conservatively consumes the
                    # remaining budget; do not keep issuing unbounded queries.
                    charged = int(billed) if billed is not None else remaining
                    budget.used += charged
                    entry.update(
                        total_bytes_billed=billed, total_bytes_processed=job.total_bytes_processed
                    )

        return TrackedJob()


def _query(budget: QueryBudget, sql: str, params: list, location: str) -> list[dict]:
    from google.cloud import bigquery

    config = bigquery.QueryJobConfig(query_parameters=params, use_legacy_sql=False)
    return [
        dict(row.items())
        for row in budget.query(sql, job_config=config, location=location).result()
    ]


def sync_gcp(
    *,
    config_path: Path = DEFAULT_CONFIG,
    period: str | None = None,
    # Anchored to the repository, not the current folder, so audits never land inside src/.
    usage_root: Path = REPO_ROOT / "data/local/gcp-workloads",
    output_root: Path = REPO_ROOT / "data/local/billing-audits",
    billing_project: str | None = None,
    focus_table: str | None = None,
    maximum_bytes_billed: int = 1_000_000_000,
    local_only: bool = False,
    ingest: bool = False,
    client: Any = None,
    connect: Any = None,
    initialize: Any = None,
    domain: str = "billing",
    telemetry: bool = False,
    monitoring_session: Any = None,
    emit: Callable[[str], None] = print,
) -> dict:
    if domain not in {"usage", "billing"}:
        raise ValueError("Choose the usage or billing command")
    if domain == "billing" and telemetry:
        raise ValueError("Operational telemetry belongs to usage sync-gcp --telemetry")
    if local_only and not telemetry:
        raise ValueError("--local-only requires usage sync-gcp --telemetry")
    if local_only and ingest:
        raise ValueError("--local-only cannot be combined with --ingest")
    if maximum_bytes_billed < 10 * 1024 * 1024:
        raise ValueError("Query budget must be at least 10 MiB")
    period = period or datetime.now(UTC).strftime("%Y-%m")
    start, end = period_bounds(period)
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    project = config["gcp_project"]
    for identifier in (project, billing_project or project):
        if not re.fullmatch(r"[A-Za-z0-9-]+", identifier):
            raise ValueError("Invalid project identifier")
    dataset = (
        (config.get("gcp_workload_dataset") or config.get("gcp_billing_dataset", ""))
        if telemetry
        else "unused"
    )
    if not re.fullmatch(r"[A-Za-z0-9_]+", dataset):
        raise ValueError("Invalid telemetry dataset identifier")
    if focus_table and not re.fullmatch(
        r"[A-Za-z0-9-]+\.[A-Za-z0-9_]+\.gcp_billing_export_focus_[A-Za-z0-9_-]+", focus_table
    ):
        raise ValueError("Invalid fully qualified FOCUS table identifier")
    directory = output_root / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8])
    directory.mkdir(parents=True, exist_ok=False)
    report: dict[str, Any] = {
        "command": domain,
        "telemetry": {"status": "REQUESTED" if telemetry else "NOT_REQUESTED"},
        "project": project,
        "billing_project": billing_project or project,
        "billing_period": period,
        "started_at": datetime.now(UTC).isoformat(),
        "directory": str(directory.resolve()),
        "queries": [],
        "errors": [],
        "diagnoses": [],
        "billing_tables": [],
        "focus": {"status": "NOT_CHECKED"},
        "database": {"status": "NOT_REQUESTED", "usage_ingested": 0, "cost_ingested": 0},
    }
    rows: list[dict] = []
    focus_paths = None
    owned_client = False
    budget = None
    usage_safe = True
    try:
        if telemetry:
            report["local_usage"], rows = local_usage(usage_root, project, period)
            report["errors"].extend(report["local_usage"]["errors"])
            usage_safe = not report["local_usage"]["errors"]
            emit(
                f"Local usage: {len(rows)} attempts; {report['local_usage']['successful']} successful; "
                f"known input tokens={report['local_usage']['input_tokens']['known_total']} "
                f"(missing={report['local_usage']['input_tokens']['missing_count']}); "
                f"known output tokens={report['local_usage']['output_tokens']['known_total']} "
                f"(missing={report['local_usage']['output_tokens']['missing_count']})"
            )
        if not local_only:
            from google.cloud import bigquery

            if client is None:
                client = bigquery.Client(project=project)
                owned_client = True
            budget = QueryBudget(client, maximum_bytes_billed, report["queries"], emit)
            # One provenance run per sync. For now only the FOCUS download records
            # events; the audit queries are covered by the later provenance design.
            provenance_run = ProvenanceRun.start(Settings.from_env().provenance_events_path)
            report["provenance_run_id"] = provenance_run.run_id
            params = [
                bigquery.ScalarQueryParameter("project", "STRING", project),
                bigquery.ScalarQueryParameter("start", "TIMESTAMP", start),
                bigquery.ScalarQueryParameter("end", "TIMESTAMP", end),
            ]
            if telemetry:
                telemetry_table = f"{project}.{dataset}.lab_ai_requests_v1"
                try:
                    table = client.get_table(telemetry_table)
                    cloud_rows = _query(
                        budget,
                        f"SELECT {', '.join(USAGE_COLUMNS)} FROM `{telemetry_table}` "
                        "WHERE occurred_at >= @start AND occurred_at < @end AND source_system = "
                        "'gcp-vertex-ai' AND evidence_class = 'OBSERVED'",
                        params[1:],
                        table.location,
                    )
                    unique_cloud, duplicated = merge_usage([cloud_rows])
                    report["cloud_usage"] = {
                        "status": "FOUND" if cloud_rows else "EMPTY",
                        "table": telemetry_table,
                        "duplicates": duplicated,
                        **usage_summary(unique_cloud),
                    }
                    rows, duplicates = merge_usage([rows, cloud_rows])
                    report["replicated_usage_rows"] = duplicates
                    emit(
                        f"BigQuery usage: {len(unique_cloud)} unique requests; local/cloud combined: {len(rows)}"
                    )
                except Exception as exc:  # noqa: BLE001 - recorded in the audit report, which ends PARTIAL or ERROR
                    report["cloud_usage"] = {"status": "ERROR", "error": str(exc)}
                    report["errors"].append(f"Telemetry check: {exc}")
                    if isinstance(exc, ValueError):
                        usage_safe = False
            if telemetry:
                from sunstone.gcp_telemetry import collect_monitoring

                emit("Collecting operational telemetry from Cloud Monitoring")
                monitoring = collect_monitoring(project, start, end, session=monitoring_session)
                monitoring_path = directory / "cloud-monitoring.json"
                _write_json(monitoring_path, monitoring)
                report["cloud_monitoring"] = {
                    "status": monitoring["status"],
                    "path": str(monitoring_path.resolve()),
                    "sha256": hashlib.sha256(monitoring_path.read_bytes()).hexdigest(),
                }
                report["errors"].extend(monitoring["errors"])
            discovered = {}
            discovery_complete = True
            try:
                datasets = list(client.list_datasets(project=billing_project or project))
            except Exception as exc:  # noqa: BLE001 - recorded in the audit report, which ends PARTIAL or ERROR
                datasets = []
                discovery_complete = False
                report["errors"].append(f"Dataset discovery (not proof of no billing): {exc}")
            for item in datasets:
                try:
                    for table_item in client.list_tables(item.reference):
                        name = table_item.table_id
                        if name.startswith(
                            (
                                "gcp_billing_export_focus_",
                                "gcp_billing_export_resource_v1_",
                                "gcp_billing_export_v1_",
                            )
                        ):
                            full_name = f"{item.project}.{item.dataset_id}.{name}"
                            discovered[full_name] = client.get_table(full_name)
                except Exception as exc:  # noqa: BLE001 - recorded in the audit report, which ends PARTIAL or ERROR
                    discovery_complete = False
                    report["errors"].append(f"Table discovery in {item.dataset_id}: {exc}")
            if focus_table and focus_table not in discovered:
                discovered[focus_table] = client.get_table(focus_table)
            focus_candidates = []
            for name, table in sorted(discovered.items()):
                kind = (
                    "focus"
                    if table.table_id.startswith("gcp_billing_export_focus_")
                    else "detailed"
                    if table.table_id.startswith("gcp_billing_export_resource_")
                    else "standard"
                )
                state: dict[str, Any] = {
                    "table": name,
                    "kind": kind,
                    "location": table.location,
                    "metadata_total_rows": table.num_rows,
                    "modified": table.modified,
                }
                report["billing_tables"].append(state)
                if kind == "focus":
                    focus_candidates.append(name)
                    schema = getattr(table, "schema", [])
                    if schema:
                        buffer = io.StringIO()
                        csv.writer(buffer).writerow([field.name for field in schema])
                        checked = validate_focus_data(
                            buffer.getvalue().encode(), "1.2", source_profile=GCP_NATIVE_PROFILE
                        )
                        state["columns"] = [field.name for field in schema]
                        state["conformance_warnings"] = checked.warnings
                        state["schema_errors"] = checked.errors
                        report["diagnoses"].extend(checked.warnings)
                        report["errors"].extend(
                            f"FOCUS schema {name}: {message}" for message in checked.errors
                        )
                try:
                    if kind == "focus":
                        sql = (
                            f"SELECT COUNT(*) AS project_rows, COUNTIF(BillingPeriodStart >= "
                            f"@start AND BillingPeriodStart < @end) AS period_rows, "
                            f"MIN(BillingPeriodStart) AS first_billing_period, "
                            f"MAX(BillingPeriodStart) AS last_billing_period, "
                            f"MIN(ChargePeriodStart) AS first_usage, MAX(ChargePeriodEnd) AS "
                            f"last_usage FROM `{name}` WHERE SubAccountId = @project"
                        )
                    else:
                        sql = (
                            f"SELECT COUNT(*) AS project_rows, COUNTIF(invoice.month = @invoice) "
                            f"AS period_rows, COUNTIF(usage_start_time >= @start AND "
                            f"usage_start_time < @end) AS usage_period_rows, "
                            f"MIN(usage_start_time) AS first_usage, MAX(usage_end_time) AS "
                            f"last_usage, MAX(export_time) AS latest_provider_export FROM "
                            f"`{name}` WHERE project.id = @project"
                        )
                    query_params = (
                        params
                        if kind == "focus"
                        else [
                            *params,
                            bigquery.ScalarQueryParameter(
                                "invoice", "STRING", period.replace("-", "")
                            ),
                        ]
                    )
                    state.update(_query(budget, sql, query_params, table.location)[0])
                    state["status"] = (
                        "FOUND"
                        if state["period_rows"]
                        else "OTHER_PERIOD"
                        if state["project_rows"]
                        else "EMPTY"
                    )
                    emit(
                        f"Billing {kind}: {state['period_rows']} selected invoice-month rows; "
                        f"{state['project_rows']} project rows overall ({name})"
                    )
                except Exception as exc:  # noqa: BLE001 - recorded in the audit report, which ends PARTIAL or ERROR
                    state.update(status="ERROR", error=str(exc))
                    report["errors"].append(f"Billing query {name}: {exc}")
            eligible = [
                name for name in focus_candidates if not focus_table or name == focus_table
            ]
            report["discovery_complete"] = discovery_complete
            if not eligible:
                report["focus"] = {
                    "status": "NO_VISIBLE_EXPORT" if discovery_complete else "DISCOVERY_INCOMPLETE"
                }
                report["diagnoses"].append(
                    "No accessible native FOCUS export found. Standard/detailed exports are "
                    "separate; check Cloud Billing FOCUS export configuration and billing-project "
                    "permissions."
                )
            elif len(eligible) != 1:
                report["focus"] = {"status": "AMBIGUOUS", "candidates": eligible}
                report["errors"].append(
                    "Multiple FOCUS exports: choose one explicitly with --focus-table; none were combined or imported"
                )
            else:
                selected = next(
                    state for state in report["billing_tables"] if state["table"] == eligible[0]
                )
                report["focus"] = {
                    "status": selected["status"],
                    "table": selected["table"],
                    "location": selected["location"],
                }
                if selected["status"] == "FOUND":
                    try:
                        path, metadata = download_gcp_focus_export(
                            selected["table"],
                            period,
                            directory / "provider-focus.csv",
                            provenance_run=provenance_run,
                            sub_account=project,
                            location=selected["location"],
                            maximum_bytes_billed=maximum_bytes_billed,
                            client=budget,
                        )
                        meta = json.loads(metadata.read_text(encoding="utf-8"))
                        # Export can become empty between audit and download;
                        # never clear existing costs during a usage check.
                        focus_paths = (path, metadata) if meta["RecordCount"] else None
                        report["focus"].update(
                            status="DOWNLOADED" if focus_paths else "EMPTY",
                            csv=str(path.resolve()),
                            metadata=str(metadata.resolve()),
                            records=meta["RecordCount"],
                            sha256=meta["SourceSha256"],
                            version="1.2",
                        )
                        report["focus"]["conformance_warnings"] = meta.get(
                            "ProviderConformanceWarnings", []
                        )
                        report["diagnoses"].extend(meta.get("ProviderConformanceWarnings", []))
                    except Exception as exc:  # noqa: BLE001 - recorded in the audit report, which ends PARTIAL or ERROR
                        report["focus"].update(status="EXPORT_ERROR", error=str(exc))
                        report["errors"].append(f"FOCUS download: {exc}")
                elif selected["status"] == "EMPTY":
                    report["diagnoses"].append(
                        "The FOCUS export exists but has no provider cost-and-usage rows for this "
                        "project. This does not establish whether operational activity occurred."
                    )
                elif selected["status"] == "OTHER_PERIOD":
                    report["diagnoses"].append(
                        "Billing rows exist in other invoice periods. Compare first/last billing "
                        "periods and usage times; rerun with the appropriate --billing-period."
                    )
        if telemetry:
            rows = project_usage(rows, project)
            report["usage"] = usage_summary(rows)
            if rows:
                path = directory / "ai_usage.csv"
                with path.open("x", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=USAGE_COLUMNS)
                    writer.writeheader()
                    writer.writerows(rows)
                report["usage"].update(
                    csv=str(path.resolve()), sha256=hashlib.sha256(path.read_bytes()).hexdigest()
                )
                if not focus_paths:
                    report["diagnoses"].append(
                        "Measured usage exists. No provider cost file was imported; do not "
                        "interpret missing billing as no usage or estimate a financial charge "
                        "from tokens."
                    )
            else:
                report["diagnoses"].append(
                    "No usage evidence found in the selected UTC month in accessible sources. "
                    "Check project, usage root, telemetry permissions, and period; provider "
                    "billing may still exist."
                )
        if telemetry:
            report["application_usage"] = report.pop("usage")
            report["telemetry"]["status"] = "PARTIAL" if report["errors"] else "COMPLETE"
        if focus_paths:
            provider = summarize_provider_usage(focus_paths[0])
            if domain == "usage":
                report["provider_usage"] = provider
                emit(f"Provider cost-and-usage records: {provider['records']}")
                for meter in provider["meters"]:
                    emit(
                        f"  {meter['ServiceName']} | SKU={meter['SkuId']} {meter['SkuMeter']} | "
                        f"quantity={meter['ConsumedQuantity']} {meter['ConsumedUnit']} | "
                        f"billed={meter['BilledCost']} effective={meter['EffectiveCost']} {meter['BillingCurrency']}"
                    )
            else:
                report["billing_summary"] = {
                    "records": provider["records"],
                    "cost_totals": provider["cost_totals"],
                }
            for cost in provider["cost_totals"]:
                emit(
                    f"Provider costs: billed={cost['billed_cost']} "
                    f"effective={cost['effective_cost']} {cost['currency']}"
                )
        else:
            report["provider_usage" if domain == "usage" else "billing_summary"] = {
                "status": "UNAVAILABLE",
                "records": None,
            }
        if domain == "usage" and not telemetry:
            emit("Operational telemetry: not requested (add --telemetry to include it)")
        if ingest:
            from sunstone.db import connection, initialize_database
            from sunstone.ingestion import ingest_usage
            from sunstone.provider_billing import destination_table, ingest_focus

            database: dict[str, Any] = report["database"]
            database["migrations"] = (initialize or initialize_database)()
            with (connect or connection)() as conn:
                db_conn: Any = conn

                def database_usage():
                    return db_conn.execute(
                        """SELECT count(*), count(*) FILTER (WHERE successful),
                        sum(input_tokens), sum(output_tokens) FROM sunstone.fact_ai_usage
                        WHERE source_system = 'gcp-vertex-ai' AND provider = 'gcp'
                        AND occurred_at >= %s AND occurred_at < %s""",
                        (start, end),
                    ).fetchone()

                if telemetry:
                    report["database"]["usage_before"] = database_usage()
                if rows and usage_safe:
                    report["database"]["usage_ingested"] = ingest_usage(
                        conn, Path(report["application_usage"]["csv"])
                    )
                if focus_paths:
                    source = f"gcp-focus:{report['focus']['table']}:project={project}"
                    snapshot = f"billing-month:{period}"
                    # What the file_load provenance event records, whether the load succeeds
                    # or fails.
                    load_event = {
                        "source_path": Path(focus_paths[0]),
                        "destination_table": destination_table("cost_and_usage"),
                        "source_system": source,
                        "snapshot_key": snapshot,
                        "dataset": "cost_and_usage",
                        "focus_version": "1.2",
                        "billing_period": period,
                    }
                    load_started = time.monotonic()
                    try:
                        cost_ingested = ingest_focus(
                            conn,
                            focus_paths[0],
                            version="1.2",
                            source_system=source,
                            snapshot_key=snapshot,
                            metadata_path=focus_paths[1],
                        )
                    except Exception as err:
                        record_file_load(
                            provenance_run,
                            **load_event,
                            row_count=None,
                            duration_seconds=time.monotonic() - load_started,
                            error=err,
                        )
                        raise
                    # DATA FLOW step 8 (GCP): sync-gcp --ingest loads here and records the
                    # file_load event, linked to this run's file_download event.
                    record_file_load(
                        provenance_run,
                        **load_event,
                        row_count=cost_ingested,
                        duration_seconds=time.monotonic() - load_started,
                    )
                    report["database"].update(
                        cost_ingested=cost_ingested,
                        source_system=source,
                        snapshot_key=snapshot,
                    )
                report["database"]["status"] = (
                    "INGESTED"
                    if report["database"]["usage_ingested"] or report["database"]["cost_ingested"]
                    else "NO_IMPORT"
                )
                if telemetry:
                    report["database"]["usage_after"] = database_usage()
                if focus_paths:
                    report["database"]["cost_after"] = db_conn.execute(
                        """SELECT billing_currency, count(*), sum(billed_cost), sum(effective_cost)
                        FROM sunstone.fact_cost WHERE source_system = %s AND source_record_id LIKE %s
                        GROUP BY billing_currency""",
                        (source, snapshot + ":%"),
                    ).fetchall()
        report["status"] = (
            "PARTIAL"
            if report["errors"]
            else "COMPLETE"
            if focus_paths
            else "LOCAL_ONLY"
            if local_only
            else "PROVIDER_DATA_UNAVAILABLE"
            if domain == "usage"
            else "BILLING_UNAVAILABLE"
        )
    except Exception as exc:  # noqa: BLE001 - recorded in the audit report, which ends PARTIAL or ERROR
        report["errors"].append(str(exc))
        report["status"] = "ERROR"
    finally:
        # Authentication/discovery failures must still leave local usage
        # evidence downloadable, alongside the failure report.
        if telemetry and "application_usage" not in report:
            report["application_usage"] = usage_summary(rows)
            if rows:
                fallback = directory / "ai_usage.csv"
                with fallback.open("x", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=USAGE_COLUMNS)
                    writer.writeheader()
                    writer.writerows(rows)
                report["application_usage"]["csv"] = str(fallback.resolve())
                report["application_usage"]["sha256"] = hashlib.sha256(
                    fallback.read_bytes()
                ).hexdigest()
        report["finished_at"] = datetime.now(UTC).isoformat()
        report["maximum_bytes_billed"] = maximum_bytes_billed
        report["query_bytes_billed"] = budget.used if budget else 0
        report["report_path"] = str((directory / "audit.json").resolve())
        _write_json(directory / "audit.json", report)
        if owned_client:
            client.close()
    emit(f"Audit status: {report['status']}; report: {report['report_path']}")
    return report


def sync_usage_gcp(*, telemetry: bool = False, **kwargs) -> dict:
    return sync_gcp(domain="usage", telemetry=telemetry, **kwargs)


def sync_billing_gcp(**kwargs) -> dict:
    return sync_gcp(domain="billing", **kwargs)
