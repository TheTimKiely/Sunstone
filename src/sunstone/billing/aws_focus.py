"""Download the AWS Data Exports FOCUS export from S3 and prepare it for loading.

AWS Data Exports is the AWS Billing feature that writes billing data as files
to an S3 bucket on a schedule. Sunstone's export uses the FOCUS 1.2 table in
Parquet format (a compressed, column-oriented file format). AWS rewrites the
current billing period's files as the month goes on, and can restate earlier
periods, so the same billing period may be downloaded more than once.

The work happens in three steps, each recorded as provenance events:

1. List: find the export's Parquet files in S3, grouped by billing period.
2. Land: copy a billing period's files byte-for-byte into a new folder,
   data/raw/aws/<billing period>/<download time>/. Raw files are never changed
   afterwards. A download record (JSON) is written last, so a folder without
   one is an incomplete download.
3. Prepare: join the billing period's Parquet files into one CSV under
   data/prepared/aws/, in the form `sunstone billing load` reads, plus a
   metadata file the loader checks the CSV against.

The S3 client is passed in, so the command can use a boto3 client built from
a named AWS profile and the tests can use a fake one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow
import pyarrow.parquet

from sunstone.config import DOWNLOAD_TIME_FORMAT, AwsDataExportSettings
from sunstone.focus_dataset import (
    AWS_NATIVE_PROFILE,
    focus_csv_bytes,
    plain_decimal_text,
    read_focus_csv,
    utc_text,
    validate_focus_data,
)
from sunstone.logging_setup import human_size
from sunstone.provenance import ProvenanceRun
from sunstone.provider_billing import billing_month_snapshot_key, metadata_path_for

logger = logging.getLogger(__name__)

PROVIDER = "aws"
# AWS Data Exports puts each billing period's files under a folder named billing_period=YYYY-MM.
# The FOCUS export writes it in lowercase; other exports have used BILLING_PERIOD=, so either
# case is accepted.
BILLING_PERIOD_FOLDER_PATTERN = re.compile(r"billing_period=(\d{4}-\d{2})/(.+)$", re.IGNORECASE)
PARQUET_SUFFIX = ".parquet"
# File endings AWS uses when an export is set to CSV instead of Parquet.
CSV_DELIVERY_SUFFIXES = (".csv", ".csv.gz", ".csv.zip")
DOWNLOAD_CHUNK_BYTES = 8 * 1024 * 1024  # copy S3 objects 8 MB at a time rather than all at once
# The prepared file always holds the whole billing period, so loading it replaces
# that billing period's earlier rows rather than adding to them. The loader checks this.
SNAPSHOT_MODE = "complete-replacement"
# Cost types whose totals are compared before and after preparing, per BillingCurrency.
COST_COLUMNS = ("BilledCost", "EffectiveCost")
# Columns whose missing values are counted and logged, as CLAUDE.md asks.
KEY_COLUMNS = (
    "BilledCost",
    "EffectiveCost",
    "BillingCurrency",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "ServiceName",
    "SubAccountId",
)
MAXIMUM_VALIDATION_ERRORS_SHOWN = 20


@dataclass(frozen=True)
class ExportFile:
    """One Parquet file of the export, as listed in S3."""

    billing_period: str  # YYYY-MM
    s3_key: str
    etag: str  # S3's tag for the object's content; it changes whenever AWS rewrites the file
    size_bytes: int
    last_modified_utc: str


@dataclass(frozen=True)
class LandedFile:
    """One export file saved unchanged under data/raw/aws/."""

    export_file: ExportFile
    path: Path
    sha256: str
    row_count: int
    download_event_id: str


@dataclass(frozen=True)
class LandedDownload:
    """All of one billing period's export files from one download."""

    billing_period: str
    download_time: str  # DOWNLOAD_TIME_FORMAT; also names the folder
    folder: Path
    record_path: Path
    files: list[LandedFile]


@dataclass(frozen=True)
class PreparedFile:
    """The CSV and metadata file that `sunstone billing load` loads."""

    billing_period: str
    csv_path: Path
    metadata_path: Path
    row_count: int


@dataclass(frozen=True)
class AwsFocusDownloadResult:
    """What one run did, for the command to report."""

    billing_periods_found: list[str]
    unchanged_billing_periods: list[str]
    changed_billing_periods: list[str]  # downloaded, or in a dry run, would be downloaded
    prepared_files: list[PreparedFile]  # empty in a dry run


def download_aws_focus_export(
    s3_client: Any,
    settings: AwsDataExportSettings,
    provenance_run: ProvenanceRun,
    raw_data_dir: Path,
    prepared_data_dir: Path,
    *,
    billing_periods: set[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> AwsFocusDownloadResult:
    """Download and prepare every billing period whose export files changed since the last download.

    billing_periods limits the run to those months (YYYY-MM). force downloads
    even unchanged billing periods again. dry_run only lists what would be
    downloaded; the S3 listing itself is still a real request.
    """
    # DATA FLOW step 5 (AWS): ask S3 which export files exist (list_export_files).
    files_found = list_export_files(s3_client, settings, provenance_run)
    files_by_billing_period = files_found
    if billing_periods:
        for billing_period in sorted(billing_periods - set(files_found)):
            logger.warning("The export has no files for billing period %s.", billing_period)
        files_by_billing_period = {
            billing_period: export_files
            for billing_period, export_files in files_found.items()
            if billing_period in billing_periods
        }

    unchanged_billing_periods: list[str] = []
    changed_billing_periods: list[str] = []
    prepared_files: list[PreparedFile] = []
    for billing_period, export_files in sorted(files_by_billing_period.items()):
        latest_record = find_latest_download_record(raw_data_dir / PROVIDER / billing_period)
        if (
            latest_record is not None
            and not force
            and is_unchanged_since_download(export_files, latest_record)
        ):
            logger.info(
                "AWS FOCUS export for billing period %s is unchanged since the download at %s; "
                "skipping it. Use --force to download it again.",
                billing_period,
                latest_record["DownloadedAtUtc"],
            )
            unchanged_billing_periods.append(billing_period)
            continue
        changed_billing_periods.append(billing_period)
        if dry_run:
            logger.info(
                "Dry run: would download %d file(s) for billing period %s (%s).",
                len(export_files),
                billing_period,
                human_size(sum(f.size_bytes for f in export_files)),
            )
            continue
        # DATA FLOW step 6 (AWS): copy the Parquet files unchanged into data/raw/aws/.
        landed = land_billing_period(
            s3_client, settings, provenance_run, export_files, raw_data_dir
        )
        # DATA FLOW step 7 (AWS): join them into one CSV under data/prepared/aws/ for loading.
        prepared_files.append(
            prepare_billing_period(landed, settings, provenance_run, prepared_data_dir)
        )

    return AwsFocusDownloadResult(
        billing_periods_found=sorted(files_found),
        unchanged_billing_periods=unchanged_billing_periods,
        changed_billing_periods=changed_billing_periods,
        prepared_files=prepared_files,
    )


def export_data_prefix(settings: AwsDataExportSettings) -> str:
    """The S3 folder holding the export's data files: <prefix>/<export_name>/data/."""
    prefix = settings.prefix.strip("/")
    return f"{prefix}/{settings.export_name}/data/" if prefix else f"{settings.export_name}/data/"


def s3_client_for_profile(profile: str | None) -> Any:
    """A boto3 S3 client using a named AWS profile, or boto3's default credentials when profile is None.

    Credentials come from the AWS credentials file, never from Sunstone's own settings.
    """
    try:
        # DATA FLOW step 4 (AWS): authentication. boto3 reads the named profile's credentials
        # from ~/.aws/credentials or an SSO cache; Sunstone never sees or stores them.
        import boto3
    except ImportError as err:
        raise RuntimeError('AWS support is not installed. Run: pip install -e ".[aws]"') from err
    return boto3.Session(profile_name=profile).client("s3")


def ingest_source_system(settings: AwsDataExportSettings) -> str:
    """The source name `sunstone billing load` records for these charges.

    The loader treats each source system and snapshot key pair as one complete
    scope, and every load replaces that scope's earlier rows. Keeping this name
    the same between downloads is what stops a re-downloaded billing period
    from adding duplicate rows.
    """
    return f"aws-focus:{settings.bucket}/{settings.export_name}"


def list_export_files(
    s3_client: Any, settings: AwsDataExportSettings, provenance_run: ProvenanceRun
) -> dict[str, list[ExportFile]]:
    """List the export's Parquet files in S3, grouped by billing period (YYYY-MM).

    Skips files in versioned sub-folders, which AWS creates when an export is
    set to "Create new data export file" instead of overwriting: loading every
    version would count the same charges more than once.
    """
    data_prefix = export_data_prefix(settings)
    data_uri = f"s3://{settings.bucket}/{data_prefix}"
    started = time.monotonic()
    try:
        # DATA FLOW step 5 (AWS): the request to AWS. S3 ListObjectsV2 on the export's data
        # prefix; written to the provenance log as an api_request event.
        paginator = s3_client.get_paginator("list_objects_v2")
        s3_objects = [
            s3_object
            for page in paginator.paginate(Bucket=settings.bucket, Prefix=data_prefix)
            for s3_object in page.get("Contents", [])
        ]
    except Exception as err:
        provenance_run.record_event(
            event_type="api_request",
            provider=PROVIDER,
            source=f"S3 ListObjectsV2 {data_uri}",
            status="failure",
            request_parameters={"Bucket": settings.bucket, "Prefix": data_prefix},
            duration_seconds=time.monotonic() - started,
            error_message=f"{type(err).__name__}: {err}",
        )
        raise RuntimeError(
            f"Could not list {data_uri}. Check bucket, prefix and export_name in config.toml, and that "
            "the AWS profile has valid credentials and is allowed s3:ListBucket on the bucket."
        ) from err
    provenance_run.record_event(
        event_type="api_request",
        provider=PROVIDER,
        source=f"S3 ListObjectsV2 {data_uri}",
        status="success",
        request_parameters={"Bucket": settings.bucket, "Prefix": data_prefix},
        duration_seconds=time.monotonic() - started,
    )

    files_by_billing_period: dict[str, list[ExportFile]] = {}
    versioned_file_count = 0
    ignored_object_count = 0
    for s3_object in s3_objects:
        key = s3_object["Key"]
        match = BILLING_PERIOD_FOLDER_PATTERN.search(key[len(data_prefix) :])
        if key.endswith(CSV_DELIVERY_SUFFIXES):
            raise ValueError(
                f"The export delivers CSV files, such as s3://{settings.bucket}/{key}. Sunstone expects "
                "Parquet: set the export's file format to Parquet in the AWS Billing console."
            )
        if match is None or not key.endswith(PARQUET_SUFFIX):
            logger.debug(
                "Ignoring s3://%s/%s: not a Parquet file in a billing period folder.",
                settings.bucket,
                key,
            )
            ignored_object_count += 1
            continue
        billing_period, path_within_billing_period = match.groups()
        if "/" in path_within_billing_period:
            logger.debug(
                "Skipping s3://%s/%s: it is in a versioned sub-folder.", settings.bucket, key
            )
            versioned_file_count += 1
            continue
        files_by_billing_period.setdefault(billing_period, []).append(
            ExportFile(
                billing_period=billing_period,
                s3_key=key,
                etag=s3_object["ETag"],
                size_bytes=s3_object["Size"],
                last_modified_utc=utc_text(s3_object["LastModified"]),
            )
        )

    if versioned_file_count:
        logger.warning(
            "Skipped %d file(s) in versioned sub-folders of %s, because loading every version would count "
            "charges more than once. Edit the export in the AWS Billing console and choose "
            "'Overwrite existing data export file'.",
            versioned_file_count,
            data_uri,
        )
    if ignored_object_count:
        logger.info(
            "Ignored %d S3 object(s) under %s that are not billing period Parquet files.",
            ignored_object_count,
            data_uri,
        )
    file_count = sum(len(export_files) for export_files in files_by_billing_period.values())
    if file_count:
        logger.info(
            "Listed %s: found %d Parquet file(s) for billing period(s) %s.",
            data_uri,
            file_count,
            ", ".join(sorted(files_by_billing_period)),
        )
    else:
        logger.warning(
            "Listed %s: found no export files. A new export can take up to 24 hours to deliver its first "
            "files. If it is older than that, check bucket, prefix and export_name in config.toml.",
            data_uri,
        )
    return files_by_billing_period


def find_latest_download_record(billing_period_dir: Path) -> dict[str, Any] | None:
    """Return the most recent complete download record for one billing period, if any.

    Download folders are named by UTC download time, so the last name sorts
    last. A folder without a download record is an incomplete download.
    """
    if not billing_period_dir.exists():
        return None
    latest_record = None
    for download_folder in sorted(path for path in billing_period_dir.iterdir() if path.is_dir()):
        record_paths = list(download_folder.glob("*_download.json"))
        if not record_paths:
            logger.warning(
                "Ignoring %s: it has no download record, so that download did not finish.",
                download_folder,
            )
            continue
        latest_record = json.loads(record_paths[0].read_text(encoding="utf-8"))
    return latest_record


def prepared_files(prepared_data_dir: Path, billing_period: str) -> list[Path]:
    """Every prepared CSV for this billing month that has its metadata file, oldest first.

    Prepared file names end with the download time, so the names sort in
    download order. A CSV without its metadata file is skipped, because the
    loader checks the two together.
    """
    folder = prepared_data_dir / PROVIDER / billing_period
    return [
        path
        for path in sorted(folder.glob(f"aws-focus_{billing_period}_*.csv"))
        if metadata_path_for(path).exists()
    ]


def find_latest_prepared_file(prepared_data_dir: Path, billing_period: str) -> Path | None:
    """The most recent prepared CSV for this billing month, or None."""
    prepared = prepared_files(prepared_data_dir, billing_period)
    return prepared[-1] if prepared else None


def is_unchanged_since_download(
    export_files: list[ExportFile], download_record: dict[str, Any]
) -> bool:
    """True when S3 holds exactly the files the download record saved: same keys, ETags and sizes."""
    listed = {(f.s3_key, f.etag, f.size_bytes) for f in export_files}
    downloaded = {(f["S3Key"], f["ETag"], f["SizeBytes"]) for f in download_record["Files"]}
    return listed == downloaded


def land_billing_period(
    s3_client: Any,
    settings: AwsDataExportSettings,
    provenance_run: ProvenanceRun,
    export_files: list[ExportFile],
    raw_data_dir: Path,
) -> LandedDownload:
    """Copy one billing period's export files unchanged into a new download folder, then write its record."""
    billing_period = export_files[0].billing_period
    downloaded_at = _utc_now()
    download_time = downloaded_at.strftime(DOWNLOAD_TIME_FORMAT)
    folder = raw_data_dir / PROVIDER / billing_period / download_time
    folder.mkdir(parents=True, exist_ok=False)  # a new folder for every download; never reuse one
    file_stem = f"aws-focus_{billing_period}_{download_time}"

    # AWS numbers the parts of a billing period (…-00001, …-00002), so key order is part order.
    landed_files = [
        _download_export_file(
            s3_client,
            settings,
            provenance_run,
            export_file,
            folder / f"{file_stem}_part-{part_number:05d}{PARQUET_SUFFIX}",
        )
        for part_number, export_file in enumerate(
            sorted(export_files, key=lambda f: f.s3_key), start=1
        )
    ]

    record_path = folder / f"{file_stem}_download.json"
    download_record = {
        "Provider": PROVIDER,
        "BillingPeriod": billing_period,
        "DownloadedAtUtc": utc_text(downloaded_at),
        "FocusVersion": settings.focus_version,
        "Bucket": settings.bucket,
        "ExportName": settings.export_name,
        "ProvenanceRunId": provenance_run.run_id,
        "Files": [
            {
                "S3Key": landed.export_file.s3_key,
                "ETag": landed.export_file.etag,
                "SizeBytes": landed.export_file.size_bytes,
                "S3LastModifiedUtc": landed.export_file.last_modified_utc,
                "LocalFile": landed.path.name,
                "Sha256": landed.sha256,
                "RowCount": landed.row_count,
                "DownloadEventId": landed.download_event_id,
            }
            for landed in landed_files
        ],
    }
    with record_path.open("x", encoding="utf-8") as record_file:
        json.dump(download_record, record_file, indent=2)
        record_file.write("\n")
    logger.info(
        "Saved the download record for billing period %s to %s (%d file(s), %s rows).",
        billing_period,
        record_path,
        len(landed_files),
        f"{sum(f.row_count for f in landed_files):,}",
    )
    return LandedDownload(
        billing_period=billing_period,
        download_time=download_time,
        folder=folder,
        record_path=record_path,
        files=landed_files,
    )


def _download_export_file(
    s3_client: Any,
    settings: AwsDataExportSettings,
    provenance_run: ProvenanceRun,
    export_file: ExportFile,
    destination: Path,
) -> LandedFile:
    """Copy one S3 object byte-for-byte to destination, checking its size and recording its SHA-256."""
    s3_uri = f"s3://{settings.bucket}/{export_file.s3_key}"
    # Write under a temporary name first, so a file with the final name is always complete.
    partial_path = destination.with_name(destination.name + ".part")
    started = time.monotonic()
    try:
        # DATA FLOW step 6 (AWS): the download. S3 GetObject, streamed byte-for-byte to
        # data/raw/aws/<billing period>/<download time>/; a file_download event records its SHA-256.
        response = s3_client.get_object(Bucket=settings.bucket, Key=export_file.s3_key)
        checksum = hashlib.sha256()
        with partial_path.open("xb") as partial_file:
            while chunk := response["Body"].read(DOWNLOAD_CHUNK_BYTES):
                checksum.update(chunk)
                partial_file.write(chunk)
        size_bytes = partial_path.stat().st_size
        if size_bytes != export_file.size_bytes:
            raise ValueError(
                f"received {size_bytes:,} bytes, but S3 listed {export_file.size_bytes:,}"
            )
        partial_path.replace(destination)
        row_count = pyarrow.parquet.read_metadata(destination).num_rows
    except Exception as err:
        partial_path.unlink(missing_ok=True)
        provenance_run.record_event(
            event_type="file_download",
            provider=PROVIDER,
            source=s3_uri,
            destination=str(destination),
            status="failure",
            request_parameters={"Bucket": settings.bucket, "Key": export_file.s3_key},
            focus_version=settings.focus_version,
            billing_period=export_file.billing_period,
            duration_seconds=time.monotonic() - started,
            error_message=f"{type(err).__name__}: {err}",
        )
        raise RuntimeError(f"Could not download {s3_uri} to {destination}") from err

    event = provenance_run.record_event(
        event_type="file_download",
        provider=PROVIDER,
        source=s3_uri,
        destination=str(destination),
        status="success",
        request_parameters={"Bucket": settings.bucket, "Key": export_file.s3_key},
        row_count=row_count,
        size_bytes=size_bytes,
        sha256=checksum.hexdigest(),
        focus_version=settings.focus_version,
        billing_period=export_file.billing_period,
        duration_seconds=time.monotonic() - started,
    )
    logger.info(
        "Downloaded AWS FOCUS export file for billing period %s from %s to %s (%s rows, %s).",
        export_file.billing_period,
        s3_uri,
        destination,
        f"{row_count:,}",
        human_size(size_bytes),
    )
    return LandedFile(
        export_file=export_file,
        path=destination,
        sha256=checksum.hexdigest(),
        row_count=row_count,
        download_event_id=event.event_id,
    )


def prepare_billing_period(
    landed: LandedDownload,
    settings: AwsDataExportSettings,
    provenance_run: ProvenanceRun,
    prepared_data_dir: Path,
) -> PreparedFile:
    """Join one download's Parquet files into the CSV and metadata file that `sunstone billing load` loads.

    The raw Parquet files are only read, never changed. The row count and the
    BilledCost and EffectiveCost totals per BillingCurrency must be the same
    before and after, or nothing is written.
    """
    csv_path = (
        prepared_data_dir
        / PROVIDER
        / landed.billing_period
        / f"aws-focus_{landed.billing_period}_{landed.download_time}.csv"
    )
    metadata_path = metadata_path_for(csv_path)
    started = time.monotonic()
    wrote_csv = False
    try:
        # DATA FLOW step 7 (AWS): the only transformation before loading. Parquet files are
        # joined into one CSV; row count and BilledCost/EffectiveCost totals per currency are
        # checked before and after, and a transformation event lists the download events as inputs.
        table = _join_parquet_files(landed.files)
        rows = _python_rows(table)
        cost_totals_before = _cost_totals_by_currency(rows)
        _log_missing_key_values(landed.billing_period, table.column_names, rows)

        csv_bytes = focus_csv_bytes(table.column_names, rows)
        _, csv_rows = read_focus_csv(csv_bytes)
        cost_totals_after = _cost_totals_by_currency(csv_rows)
        if len(csv_rows) != len(rows):
            raise ValueError(
                f"the CSV has {len(csv_rows):,} rows, but the Parquet files have {len(rows):,}"
            )
        if cost_totals_after != cost_totals_before:
            raise ValueError(
                f"cost totals changed from {cost_totals_before} to {cost_totals_after}"
            )

        # AWS's FOCUS 1.2 export has a known gap (an empty ServiceSubcategory). The AWS profile
        # accepts it as a warning and keeps the values as delivered; any other version is
        # checked strictly.
        source_profile = AWS_NATIVE_PROFILE if settings.focus_version == "1.2" else None
        report = validate_focus_data(
            csv_bytes, settings.focus_version, target=str(csv_path), source_profile=source_profile
        )
        for warning in report.warnings:
            logger.warning(
                "FOCUS %s check of %s: %s", settings.focus_version, csv_path.name, warning
            )
        if not report.ok:
            shown_errors = "; ".join(report.errors[:MAXIMUM_VALIDATION_ERRORS_SHOWN])
            raise ValueError(
                f"the prepared CSV failed {len(report.errors):,} FOCUS {settings.focus_version} check(s), "
                f"for example: {shown_errors}"
            )

        csv_sha256 = hashlib.sha256(csv_bytes).hexdigest()
        metadata = {
            # These four fields are the ones `sunstone billing load` checks against the CSV.
            "FocusVersion": settings.focus_version,
            "SourceSha256": csv_sha256,
            "RecordCount": len(rows),
            "SnapshotMode": SNAPSHOT_MODE,
            # `sunstone billing load` reads these two, so the file can be loaded by name alone.
            "SourceSystem": ingest_source_system(settings),
            "SnapshotKey": billing_month_snapshot_key(landed.billing_period),
            "Provider": PROVIDER,
            "Dataset": "CostAndUsage",
            "BillingPeriod": landed.billing_period,
            "DownloadedAtUtc": utc_text(
                datetime.strptime(landed.download_time, DOWNLOAD_TIME_FORMAT)
            ),
            "PreparedAtUtc": utc_text(_utc_now()),
            "DownloadRecord": str(landed.record_path),
            "RawFiles": [
                {
                    "S3Key": f.export_file.s3_key,
                    "LocalFile": str(f.path),
                    "Sha256": f.sha256,
                    "RowCount": f.row_count,
                }
                for f in landed.files
            ],
            "Transformation": (
                "Parquet files joined in part order and written as CSV text: decimals in plain notation, "
                "timestamps in UTC as ISO 8601 ending in Z, and nested values such as Tags as JSON objects."
            ),
            "CostTotalsByCurrency": {
                currency: {cost_type: format(total, "f") for cost_type, total in totals.items()}
                for currency, totals in cost_totals_after.items()
            },
            "ProvenanceRunId": provenance_run.run_id,
            # `sunstone billing load` validates with the same profile, so it accepts the same
            # known provider gaps and nothing else.
            "SourceProfile": source_profile,
            "ProviderConformanceWarnings": report.warnings,
        }
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("xb") as csv_file:
            csv_file.write(csv_bytes)
        wrote_csv = True
        with metadata_path.open("x", encoding="utf-8") as metadata_file:
            json.dump(metadata, metadata_file, indent=2)
            metadata_file.write("\n")
    except Exception as err:
        # The loader must only ever see a CSV together with its metadata file.
        if wrote_csv:
            csv_path.unlink(missing_ok=True)
        provenance_run.record_event(
            event_type="transformation",
            provider=PROVIDER,
            source=str(landed.folder),
            destination=str(csv_path),
            status="failure",
            focus_version=settings.focus_version,
            billing_period=landed.billing_period,
            duration_seconds=time.monotonic() - started,
            error_message=f"{type(err).__name__}: {err}",
            inputs=[f.download_event_id for f in landed.files],
        )
        raise RuntimeError(
            f"Could not prepare billing period {landed.billing_period} from {landed.folder} to {csv_path}. "
            "The raw files are kept unchanged."
        ) from err

    provenance_run.record_event(
        event_type="transformation",
        provider=PROVIDER,
        source=str(landed.folder),
        destination=str(csv_path),
        status="success",
        row_count=len(rows),
        size_bytes=len(csv_bytes),
        sha256=csv_sha256,
        focus_version=settings.focus_version,
        billing_period=landed.billing_period,
        duration_seconds=time.monotonic() - started,
        inputs=[f.download_event_id for f in landed.files],
    )
    logger.info(
        "Prepared AWS FOCUS export for billing period %s from %s (%d Parquet file(s)) to %s (%s rows, %s). "
        "Row count before and after: %s and %s.",
        landed.billing_period,
        landed.folder,
        len(landed.files),
        csv_path,
        f"{len(rows):,}",
        human_size(len(csv_bytes)),
        f"{len(rows):,}",
        f"{len(csv_rows):,}",
    )
    for currency, totals in sorted(cost_totals_after.items()):
        for cost_type, total in totals.items():
            logger.info(
                "%s total for billing period %s, before and after preparing: %s %s and %s %s.",
                cost_type,
                landed.billing_period,
                currency,
                _display_amount(cost_totals_before[currency][cost_type]),
                currency,
                _display_amount(total),
            )
    return PreparedFile(
        billing_period=landed.billing_period,
        csv_path=csv_path,
        metadata_path=metadata_path,
        row_count=len(rows),
    )


def _join_parquet_files(landed_files: list[LandedFile]) -> pyarrow.Table:
    """Read the Parquet files and join them in part order; every file must have the same columns."""
    tables = [pyarrow.parquet.read_table(landed.path) for landed in landed_files]
    first_schema = tables[0].schema
    for landed, table in zip(landed_files[1:], tables[1:], strict=True):
        if not table.schema.equals(first_schema):
            raise ValueError(
                f"{landed.path.name} has different columns or column types from {landed_files[0].path.name}"
            )
    return pyarrow.concat_tables(tables)


def _python_rows(table: pyarrow.Table) -> list[dict[str, Any]]:
    """Turn the Arrow table into Python rows: timestamps as UTC datetimes, maps (such as Tags) as dicts."""
    for index, field in enumerate(table.schema):
        if pyarrow.types.is_timestamp(field.type):
            if field.type.tz is None:
                # FOCUS requires every date/time to be UTC, so a time without a zone is UTC.
                logger.info(
                    "Column %s has timestamps without a time zone; reading them as UTC, as FOCUS requires.",
                    field.name,
                )
            # Casting refuses to drop detail finer than a microsecond, so no value is silently changed.
            table = table.set_column(
                index, field.name, table.column(index).cast(pyarrow.timestamp("us", tz="UTC"))
            )
    map_columns = [field.name for field in table.schema if pyarrow.types.is_map(field.type)]
    rows = table.to_pylist()
    for row in rows:
        for name in map_columns:
            if row[name] is not None:
                row[name] = dict(row[name])  # Arrow returns a map as a list of (key, value) pairs
    return rows


def _as_decimal(value: Any) -> Decimal | None:
    """A cost value as an exact Decimal, from Parquet (Decimal or float) or CSV (text)."""
    if value is None or value == "":
        return None
    if isinstance(value, float):
        return Decimal(plain_decimal_text(value))
    return Decimal(value)


def _cost_totals_by_currency(rows: list[dict[str, Any]]) -> dict[str, dict[str, Decimal]]:
    """BilledCost and EffectiveCost totals for each BillingCurrency; amounts in different currencies are never added."""
    totals: dict[str, dict[str, Decimal]] = {}
    for row in rows:
        currency = row.get("BillingCurrency") or "(no BillingCurrency)"
        currency_totals = totals.setdefault(
            currency, {cost_type: Decimal(0) for cost_type in COST_COLUMNS}
        )
        for cost_type in COST_COLUMNS:
            amount = _as_decimal(row.get(cost_type))
            if amount is not None:
                currency_totals[cost_type] += amount
    return totals


def _log_missing_key_values(
    billing_period: str, column_names: list[str], rows: list[dict[str, Any]]
) -> None:
    """Log how many rows lack a value in each key column, rather than quietly ignoring them."""
    counts = []
    for name in KEY_COLUMNS:
        if name not in column_names:
            counts.append(f"{name} column absent")
        else:
            counts.append(
                f"{name} {sum(1 for row in rows if row[name] is None or row[name] == ''):,}"
            )
    logger.info(
        "Rows with missing values in key columns for billing period %s: %s.",
        billing_period,
        ", ".join(counts),
    )


def _utc_now() -> datetime:
    """The current time in UTC. The tests replace this to get predictable download times."""
    return datetime.now(UTC)


def _display_amount(amount: Decimal) -> str:
    """An amount for a log message, without trailing zeros (0.000033000 becomes 0.000033)."""
    return format(amount.normalize(), "f") if amount else "0"
