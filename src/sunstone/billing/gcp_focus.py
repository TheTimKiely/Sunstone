"""Download Google Cloud's FOCUS billing export from BigQuery, without aggregating or estimating charges.

Google Cloud's billing export writes billing data to a BigQuery table, and its
FOCUS version uses FOCUS column names. Sunstone reads one billing month at a
time into a CSV under data/raw/gcp/, plus a metadata file the loader checks.

BigQuery bills each query by the bytes it scans. So every download first
runs a dry run, which is free: BigQuery reports how many bytes the query
would scan without running it. Sunstone logs that estimate and refuses to
continue if it is more than the cap.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sunstone.config import DOWNLOAD_TIME_FORMAT
from sunstone.focus_dataset import (
    GCP_NATIVE_PROFILE,
    columns,
    focus_csv_bytes,
    read_focus_csv,
    validate_focus_data,
)
from sunstone.logging_setup import human_size
from sunstone.provenance import BILLING_PERIOD_PATTERN, ProvenanceRun
from sunstone.provider_billing import billing_month_snapshot_key, metadata_path_for

logger = logging.getLogger(__name__)

PROVIDER = "gcp"
# Google currently publishes FOCUS fields through 1.2. Keep that source
# version rather than relabeling its accounting semantics as a newer one.
GCP_FOCUS_VERSION = "1.2"
TABLE_ID_PATTERN = re.compile(
    r"[A-Za-z0-9-]+\.[A-Za-z0-9_]+\.gcp_billing_export_focus_[A-Za-z0-9_-]+"
)


def landing_path(raw_data_dir: Path, billing_period: str, downloaded_at: datetime) -> Path:
    """Where a download lands: <raw data>/gcp/<billing period>/gcp-focus_<billing period>_<download time>.csv."""
    download_time = downloaded_at.astimezone(UTC).strftime(DOWNLOAD_TIME_FORMAT)
    return (
        raw_data_dir
        / PROVIDER
        / billing_period
        / f"gcp-focus_{billing_period}_{download_time}.csv"
    )


def ingest_source_system(table: str, sub_account: str | None) -> str:
    """The source name `sunstone billing load` records for these charges.

    The loader treats each source system and snapshot key pair as one complete
    scope, and every load replaces that scope's earlier rows. Keeping this name
    the same between downloads is what stops a re-downloaded billing period
    from adding duplicate rows.
    """
    return f"gcp-focus:{table}:project={sub_account or '*'}"


def landed_files(raw_data_dir: Path, billing_period: str) -> list[Path]:
    """Every landed CSV for this billing month, oldest first.

    Landed file names end with the download time (see landing_path), so the
    names sort in download order.
    """
    folder = raw_data_dir / PROVIDER / billing_period
    return sorted(folder.glob(f"gcp-focus_{billing_period}_*.csv"))


def find_latest_download(raw_data_dir: Path, billing_period: str) -> Path | None:
    """The most recent landed CSV for this billing month, or None if there is none."""
    downloads = landed_files(raw_data_dir, billing_period)
    return downloads[-1] if downloads else None


def has_same_charge_rows(earlier_csv: bytes, new_csv: bytes) -> bool:
    """Whether two downloads hold the same charge rows, in any order.

    BigQuery does not promise a row order, so the rows are compared as sorted
    lists rather than by file checksum.
    """
    earlier_headers, earlier_rows = read_focus_csv(earlier_csv)
    new_headers, new_rows = read_focus_csv(new_csv)
    if earlier_headers != new_headers:
        return False

    def sorted_rows(rows: list[dict[str, str]]) -> list[str]:
        return sorted(json.dumps(row, sort_keys=True) for row in rows)

    return sorted_rows(earlier_rows) == sorted_rows(new_rows)


def estimate_gcp_focus_download(
    table: str,
    billing_period: str,
    *,
    provenance_run: ProvenanceRun,
    sub_account: str | None = None,
    query_project: str | None = None,
    location: str = "US",
    maximum_bytes_billed: int = 1_000_000_000,
    client: Any = None,
) -> int:
    """Run only the free dry run for one billing month and return the bytes it would scan.

    This is what `sunstone billing download gcp --dry-run` does: nothing is
    queried for real, billed, or saved.
    """
    query, params, client, request_parameters = _prepare_query(
        table, billing_period, sub_account, query_project, location, maximum_bytes_billed, client
    )
    return _estimate_bytes_processed(
        client,
        query,
        params,
        location=location,
        table=table,
        billing_period=billing_period,
        request_parameters=request_parameters,
        provenance_run=provenance_run,
    )


def _prepare_query(
    table: str,
    billing_period: str,
    sub_account: str | None,
    query_project: str | None,
    location: str,
    maximum_bytes_billed: int,
    client: Any,
) -> tuple[str, list[Any], Any, dict[str, Any]]:
    """Check the inputs, then build the query, its parameters, the client and the logged parameters.

    Invalid inputs are refused here, before BigQuery is contacted.
    """
    if not TABLE_ID_PATTERN.fullmatch(table):
        raise ValueError("Expected a fully qualified native Google FOCUS billing table ID")
    if not BILLING_PERIOD_PATTERN.fullmatch(billing_period):
        raise ValueError("billing_period must be YYYY-MM")
    if maximum_bytes_billed <= 0:
        raise ValueError("maximum_bytes_billed must be positive")
    start = datetime.strptime(billing_period, "%Y-%m").replace(tzinfo=UTC)
    end = (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )
    try:
        from google.cloud import bigquery
    except ImportError as exc:
        raise RuntimeError("Install GCP support with pip install -e '.[gcp]'") from exc
    # Select the invoice-month containing the provider period start. Native
    # Google periods need not begin at UTC midnight (e.g. November 1 07:00Z).
    # Preserve source boundaries, including DST changes, in the exported rows.
    query = (
        f"SELECT * FROM `{table}` WHERE BillingPeriodStart >= @start AND BillingPeriodStart < @end"
    )
    params = [
        bigquery.ScalarQueryParameter("start", "TIMESTAMP", start),
        bigquery.ScalarQueryParameter("end", "TIMESTAMP", end),
    ]
    if sub_account:
        query += " AND SubAccountId = @sub_account"
        params.append(bigquery.ScalarQueryParameter("sub_account", "STRING", sub_account))
    # DATA FLOW step 4 (GCP): authentication. bigquery.Client uses the gcloud
    # application-default login (`gcloud auth application-default login`); no key file in code.
    client = (
        client
        if client is not None
        else bigquery.Client(project=query_project or table.split(".")[0])
    )
    request_parameters = {
        "BillingPeriod": billing_period,
        "SubAccountId": sub_account,
        "Location": location,
        "MaximumBytesBilled": maximum_bytes_billed,
    }
    return query, params, client, request_parameters


def download_gcp_focus_export(
    table: str,
    billing_period: str,
    output: Path,
    *,
    provenance_run: ProvenanceRun,
    sub_account: str | None = None,
    query_project: str | None = None,
    location: str = "US",
    maximum_bytes_billed: int = 1_000_000_000,
    client: Any = None,
    previous_download: Path | None = None,
) -> tuple[Path, Path] | None:
    """Land one complete invoice month as a CSV and a metadata file; return both paths.

    Invalid inputs, or an output file that already exists, are refused before
    BigQuery is contacted. Earlier downloads are never overwritten.

    When previous_download is given and the query returns the same charge rows
    it holds, nothing is saved and None is returned. BigQuery has no free way
    to tell whether a month changed, so the query has already run (and been
    billed) by then; the check only avoids saving a duplicate.
    """
    metadata_path = metadata_path_for(output)
    if output.exists() or metadata_path.exists():
        raise FileExistsError("Choose a new output filename to retain earlier billing evidence")
    query, params, client, request_parameters = _prepare_query(
        table, billing_period, sub_account, query_project, location, maximum_bytes_billed, client
    )
    from google.cloud import bigquery

    # DATA FLOW step 5 (GCP): the requests to Google Cloud, a free dry run and then the query.
    # Step 1: the dry run, so the cost of the query is known before it runs.
    estimated_bytes = _estimate_bytes_processed(
        client,
        query,
        params,
        location=location,
        table=table,
        billing_period=billing_period,
        request_parameters=request_parameters,
        provenance_run=provenance_run,
    )
    if estimated_bytes > maximum_bytes_billed:
        raise ValueError(
            f"Downloading billing period {billing_period} from {table} would scan {human_size(estimated_bytes)}, "
            f"more than the cap of {human_size(maximum_bytes_billed)}. Raise maximum_bytes_billed in config.toml, "
            "or pass --maximum-bytes-billed, to allow it."
        )

    # Step 2: the query itself, with BigQuery's own hard cap on the bytes it may bill.
    started = time.monotonic()
    try:
        config = bigquery.QueryJobConfig(
            query_parameters=params,
            maximum_bytes_billed=maximum_bytes_billed,
            use_legacy_sql=False,
        )
        job = client.query(query, job_config=config, location=location)
        result = job.result()
        headers = [field.name for field in result.schema]
        if not set(columns(GCP_FOCUS_VERSION)).intersection(headers):
            raise ValueError("Query did not return a FOCUS schema")
        # Prepare and validate before writing either landing file. The source
        # is never collapsed to project/day totals; all provider extensions survive.
        rows = list(result)
        data = focus_csv_bytes(headers, rows)
        report = validate_focus_data(data, GCP_FOCUS_VERSION, source_profile=GCP_NATIVE_PROFILE)
        if not report.ok:
            raise ValueError(
                "Google FOCUS export failed ingestion checks: " + "; ".join(report.errors)
            )
        if previous_download is not None and has_same_charge_rows(
            previous_download.read_bytes(), data
        ):
            # The query ran and was billed, so it is still recorded; no file is saved.
            provenance_run.record_event(
                event_type="api_request",
                provider=PROVIDER,
                source=f"BigQuery query on {table}",
                status="success",
                request_parameters=request_parameters,
                row_count=len(rows),
                focus_version=GCP_FOCUS_VERSION,
                billing_period=billing_period,
                duration_seconds=time.monotonic() - started,
            )
            logger.info(
                "Google Cloud FOCUS export for billing period %s is unchanged since %s "
                "(%s rows; BigQuery billed %s); no new files saved.",
                billing_period,
                previous_download,
                f"{len(rows):,}",
                human_size(job.total_bytes_billed or 0),
            )
            return None
        metadata = {
            # `sunstone billing load` reads these two, so the file can be loaded by name alone.
            "SourceSystem": ingest_source_system(table, sub_account),
            "SnapshotKey": billing_month_snapshot_key(billing_period),
            "SourceTable": table,
            "FocusVersion": GCP_FOCUS_VERSION,
            "Dataset": "CostAndUsage",
            "BillingPeriod": billing_period,
            "SubAccountId": sub_account,
            "PeriodSelection": "provider-period-start-in-calendar-month",
            "ExportedAt": datetime.now(UTC).isoformat(),
            "QueryJobId": job.job_id,
            "QueryLocation": location,
            "QuerySha256": hashlib.sha256(query.encode()).hexdigest(),
            "EstimatedBytesProcessed": estimated_bytes,
            "TotalBytesProcessed": job.total_bytes_processed,
            "TotalBytesBilled": job.total_bytes_billed,
            "RecordCount": len(rows),
            "SourceSha256": hashlib.sha256(data).hexdigest(),
            "SnapshotMode": "complete-replacement",
            "SourceProfile": GCP_NATIVE_PROFILE,
            "ProviderConformanceWarnings": report.warnings,
            "SourceSchema": [
                field.to_api_repr() if hasattr(field, "to_api_repr") else {"name": field.name}
                for field in result.schema
            ],
            "ProvenanceRunId": provenance_run.run_id,
        }
        # DATA FLOW step 6 (GCP): the download lands as a CSV plus metadata file under
        # data/raw/gcp/<billing period>/; a file_download event records its SHA-256.
        _write_landing_files(output, data, metadata_path, metadata)
    except Exception as err:
        provenance_run.record_event(
            event_type="file_download",
            provider=PROVIDER,
            source=f"BigQuery table {table}",
            destination=str(output),
            status="failure",
            request_parameters=request_parameters,
            focus_version=GCP_FOCUS_VERSION,
            billing_period=billing_period,
            duration_seconds=time.monotonic() - started,
            error_message=f"{type(err).__name__}: {err}",
        )
        raise

    provenance_run.record_event(
        event_type="file_download",
        provider=PROVIDER,
        source=f"BigQuery table {table}",
        destination=str(output),
        status="success",
        request_parameters=request_parameters,
        row_count=len(rows),
        size_bytes=len(data),
        sha256=metadata["SourceSha256"],
        focus_version=GCP_FOCUS_VERSION,
        billing_period=billing_period,
        duration_seconds=time.monotonic() - started,
    )
    logger.info(
        "Downloaded Google Cloud FOCUS export for billing period %s from BigQuery table %s to %s "
        "(%s rows, %s; BigQuery billed %s).",
        billing_period,
        table,
        output,
        f"{len(rows):,}",
        human_size(len(data)),
        human_size(job.total_bytes_billed or 0),
    )
    return output, metadata_path


def _estimate_bytes_processed(
    client: Any,
    query: str,
    params: list[Any],
    *,
    location: str,
    table: str,
    billing_period: str,
    request_parameters: dict[str, Any],
    provenance_run: ProvenanceRun,
) -> int:
    """Ask BigQuery, with a free dry run, how many bytes the query would scan. Returns no rows."""
    from google.cloud import bigquery

    started = time.monotonic()
    source = f"BigQuery dry run on {table}"
    try:
        job_config = bigquery.QueryJobConfig(
            query_parameters=params, dry_run=True, use_query_cache=False, use_legacy_sql=False
        )
        estimated_bytes = int(
            client.query(query, job_config=job_config, location=location).total_bytes_processed
        )
    except Exception as err:
        provenance_run.record_event(
            event_type="api_request",
            provider=PROVIDER,
            source=source,
            status="failure",
            request_parameters=request_parameters,
            billing_period=billing_period,
            duration_seconds=time.monotonic() - started,
            error_message=f"{type(err).__name__}: {err}",
        )
        raise
    provenance_run.record_event(
        event_type="api_request",
        provider=PROVIDER,
        source=source,
        status="success",
        request_parameters=request_parameters,
        billing_period=billing_period,
        duration_seconds=time.monotonic() - started,
    )
    logger.info(
        "BigQuery dry run: downloading billing period %s from %s would scan %s. The cap is %s, "
        "and BigQuery bills at least 10 MB for any query that scans data.",
        billing_period,
        table,
        human_size(estimated_bytes),
        human_size(request_parameters["MaximumBytesBilled"]),
    )
    return estimated_bytes


def _write_landing_files(
    output: Path, data: bytes, metadata_path: Path, metadata: dict[str, Any]
) -> None:
    """Write the CSV and then its metadata file, each only if it does not already exist.

    If either write fails, both files from this download are removed, so the
    loader never sees a CSV without its metadata.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation protects prior evidence even if another download races.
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
