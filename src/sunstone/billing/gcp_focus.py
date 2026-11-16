"""Read Google's native FOCUS export without aggregating or estimating charges."""
from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sunstone.focus_dataset import GCP_NATIVE_PROFILE, columns, validate_focus_data


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        # Extensions retain exact decimals as strings, not binary floats.
        return format(value, "f")
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if hasattr(value, "items"):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def _csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)) or hasattr(value, "items"):
        return json.dumps(_json_value(value), ensure_ascii=False, allow_nan=False)
    return str(_json_value(value))


def export_gcp_focus(
    table: str, billing_period: str, output: Path, *, sub_account: str | None = None,
    query_project: str | None = None, location: str = "US", maximum_bytes_billed: int = 1_000_000_000,
    client: Any = None,
) -> tuple[Path, Path]:
    """Land a complete invoice month; API calls occur only when explicitly invoked.

    Google currently publishes FOCUS fields through 1.2. Keep that source
    version rather than relabeling its accounting semantics as a newer one.
    """
    if not re.fullmatch(r"[A-Za-z0-9-]+\.[A-Za-z0-9_]+\.gcp_billing_export_focus_[A-Za-z0-9_-]+", table):
        raise ValueError("Expected a fully qualified native Google FOCUS billing table ID")
    if not re.fullmatch(r"\d{4}-\d{2}", billing_period):
        raise ValueError("billing_period must be YYYY-MM")
    start = datetime.strptime(billing_period, "%Y-%m").replace(tzinfo=timezone.utc)
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    if maximum_bytes_billed <= 0:
        raise ValueError("maximum_bytes_billed must be positive")
    metadata_path = output.with_suffix(output.suffix + ".metadata.json")
    if output.exists() or metadata_path.exists():
        raise FileExistsError("Choose a new output filename to retain earlier billing evidence")
    try:
        from google.cloud import bigquery
    except ImportError as exc:
        raise RuntimeError("Install GCP support with pip install -e '.[gcp]'") from exc
    # Select the invoice-month containing the provider period start. Native
    # Google periods need not begin at UTC midnight (e.g. November 1 07:00Z).
    # Preserve source boundaries, including DST changes, in the exported rows.
    query = f"SELECT * FROM `{table}` WHERE BillingPeriodStart >= @start AND BillingPeriodStart < @end"
    params = [bigquery.ScalarQueryParameter("start", "TIMESTAMP", start), bigquery.ScalarQueryParameter("end", "TIMESTAMP", end)]
    if sub_account:
        query += " AND SubAccountId = @sub_account"
        params.append(bigquery.ScalarQueryParameter("sub_account", "STRING", sub_account))
    config = bigquery.QueryJobConfig(query_parameters=params, maximum_bytes_billed=maximum_bytes_billed, use_legacy_sql=False)
    client = client if client is not None else bigquery.Client(project=query_project or table.split(".")[0])
    job = client.query(query, job_config=config, location=location)
    result = job.result()
    headers = [field.name for field in result.schema]
    if not set(columns("1.2")).intersection(headers):
        raise ValueError("Query did not return a FOCUS schema")
    # Prepare and validate before publishing either landing artifact. The source
    # is never collapsed to project/day totals; all provider extensions survive.
    import io

    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=headers)
    writer.writeheader()
    count = 0
    for row in result:
        writer.writerow({key: _csv_value(row[key]) for key in headers})
        count += 1
    data = buffer.getvalue().encode("utf-8")
    report = validate_focus_data(data, "1.2", source_profile=GCP_NATIVE_PROFILE)
    if not report.ok:
        raise ValueError("Google FOCUS export failed ingestion checks: " + "; ".join(report.errors))
    metadata = {
        "SourceTable": table, "FocusVersion": "1.2", "Dataset": "CostAndUsage",
        "BillingPeriod": billing_period, "SubAccountId": sub_account,
        "PeriodSelection": "provider-period-start-in-calendar-month",
        "ExportedAt": datetime.now(timezone.utc).isoformat(),
        "QueryJobId": job.job_id, "QueryLocation": location,
        "QuerySha256": hashlib.sha256(query.encode()).hexdigest(),
        "TotalBytesProcessed": job.total_bytes_processed, "TotalBytesBilled": job.total_bytes_billed,
        "RecordCount": count, "SourceSha256": hashlib.sha256(data).hexdigest(),
        "SnapshotMode": "complete-replacement",
        "SourceProfile": GCP_NATIVE_PROFILE,
        "ProviderConformanceWarnings": report.warnings,
        "SourceSchema": [field.to_api_repr() if hasattr(field, "to_api_repr") else {"name": field.name} for field in result.schema],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation protects prior evidence even if another exporter races.
    owns_output = owns_metadata = False
    try:
        with output.open("xb") as handle:
            owns_output = True
            handle.write(data)
        with metadata_path.open("x", encoding="utf-8") as handle:
            owns_metadata = True
            json.dump(metadata, handle, indent=2)
            handle.write("\n")
    except Exception:
        if owns_output:
            output.unlink(missing_ok=True)
        if owns_metadata:
            metadata_path.unlink(missing_ok=True)
        raise
    return output, metadata_path
