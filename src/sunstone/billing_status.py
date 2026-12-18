"""Billing status: is each loaded billing month current, complete and invoiced?

Before relying on a billing number, it helps to know three things about the month it
comes from:

- Currentness: how recent the loaded charges are, and whether a newer download (or, for
  AWS, a newer export in S3) exists that has not been loaded. One of the FinOps
  Principles is that FinOps data should be accessible, timely and accurate; ISO/IEC 25012,
  the data quality model, calls this "currentness".
- Completeness: whether the rows and BilledCost in PostgreSQL still match the file they
  were loaded from, and which days of the month have no charges at all.
- Status: a billing month is Open until its BillingPeriodEnd, then Awaiting invoice until
  the provider fills in InvoiceId on its charges, then Invoiced. Until it is invoiced its
  numbers are provisional: the provider can still add or correct charges.

The check reads PostgreSQL and the files under data/ and changes nothing. For AWS it can
also list the export in S3, which costs a fraction of a cent. It never queries BigQuery for
Google Cloud, because every BigQuery query is billed.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import tomllib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sunstone import metrics
from sunstone.config import DOWNLOAD_TIME_FORMAT, Settings
from sunstone.provenance import PROVIDER_BY_SOURCE_SYSTEM_PREFIX
from sunstone.provider_billing import billing_period_of_snapshot_key, metadata_path_for

logger = logging.getLogger(__name__)

# A billing month's status, from least to most final.
NO_CHARGES = "No charges"
OPEN = "Open"
AWAITING_INVOICE = "Awaiting invoice"
INVOICED = "Invoiced"
NOT_LOADED = "Not loaded"
PROVISIONAL_STATUSES = (OPEN, AWAITING_INVOICE)

# How much a finding matters. Only ATTENTION makes `sunstone billing check` exit with 3.
OK = "OK"
ATTENTION = "Attention"
INFO = "Info"

PROVIDER_LABELS = {
    "aws": "AWS",
    "gcp": "Google Cloud",
    "anthropic": "Anthropic",
    "openai": "OpenAI",
}
# Providers usually deliver new charges within 24 to 48 hours, so an open month whose newest
# loaded charge is older than this probably has newer charges waiting.
NEWER_DATA_EXPECTED_AFTER = timedelta(days=2)
# Downloaded and prepared file names end with the download time, such as
# aws-focus_2026-11_20261124T155047Z.csv (see DOWNLOAD_TIME_FORMAT).
DOWNLOAD_TIME_IN_NAME = re.compile(r"_(\d{8}T\d{6}Z)\.csv$")


@dataclass(frozen=True)
class ChargeSummary:
    """What a set of FOCUS charge rows says about its billing month."""

    row_count: int
    invoiced_row_count: int  # rows with an InvoiceId
    billing_period_end: datetime | None  # the latest BillingPeriodEnd
    data_through: datetime | None  # the latest ChargePeriodEnd: how recent the charges are
    charge_days: frozenset[date]  # UTC dates with at least one ChargePeriodStart
    billed_cost_by_currency: dict[str, Decimal | None]


@dataclass(frozen=True)
class LoadedMonth:
    """One provider's billing month as it is loaded in PostgreSQL."""

    provider: str  # aws or gcp, or the source system itself when it belongs to neither
    source_system: str
    billing_period: str  # YYYY-MM
    loaded_file_name: str
    loaded_file_sha256: str
    loaded_record_count: int  # the row count the load recorded in sunstone.ingestion_batch
    loaded_at: datetime
    charges: ChargeSummary  # the rows in sunstone.fact_cost now


@dataclass(frozen=True)
class AwsExportListing:
    """One listing of the AWS export in S3, compared with the downloads on disk."""

    billing_periods: frozenset[str]  # months with export files in S3
    downloaded: frozenset[str]  # months with a complete download on disk
    unchanged_since_download: frozenset[str]  # months whose S3 files match the last download


@dataclass(frozen=True)
class Finding:
    level: str  # OK, ATTENTION or INFO
    message: str


@dataclass(frozen=True)
class MonthStatus:
    """The result of checking one provider's billing month."""

    provider: str
    billing_period: str
    status: str
    data_through: datetime | None
    loaded_at: datetime | None
    loaded_file_name: str | None
    row_count: int
    billed_cost_by_currency: dict[str, Decimal | None]
    findings: tuple[Finding, ...]

    @property
    def needs_attention(self) -> bool:
        return any(finding.level == ATTENTION for finding in self.findings)


# --- The checks: pure functions, each about one question ----------------------------------


def summarize_charges(rows: list[dict[str, Any]]) -> ChargeSummary:
    """Summarize charge rows with snake_case FOCUS keys (billing_currency, billed_cost, ...).

    Rows come from PostgreSQL (timestamps as datetimes) or from a CSV file (as text);
    both work. BilledCost is totalled per currency with metrics.billed_cost_total.
    """
    currencies = sorted({row["billing_currency"] for row in rows})
    return ChargeSummary(
        row_count=len(rows),
        invoiced_row_count=sum(1 for row in rows if row.get("invoice_id")),
        billing_period_end=max(
            (as_utc(row["billing_period_end"]) for row in rows if row.get("billing_period_end")),
            default=None,
        ),
        data_through=max(
            (as_utc(row["charge_period_end"]) for row in rows if row.get("charge_period_end")),
            default=None,
        ),
        charge_days=frozenset(
            as_utc(row["charge_period_start"]).date()
            for row in rows
            if row.get("charge_period_start")
        ),
        billed_cost_by_currency={
            currency: metrics.billed_cost_total(
                [row for row in rows if row["billing_currency"] == currency]
            )
            for currency in currencies
        },
    )


def billing_month_status(charges: ChargeSummary, now: datetime) -> str:
    """Open, Awaiting invoice, Invoiced, or No charges.

    Open: the billing period has not ended, so charges are still arriving.
    Awaiting invoice: it has ended, but not every charge has an InvoiceId yet.
    Invoiced: every charge has an InvoiceId, so the provider has issued the invoice.
    """
    if charges.row_count == 0:
        return NO_CHARGES
    if charges.billing_period_end is None or now < charges.billing_period_end:
        return OPEN
    if charges.invoiced_row_count == charges.row_count:
        return INVOICED
    return AWAITING_INVOICE


def days_without_charges(
    billing_period: str, charge_days: frozenset[date], data_through: datetime | None
) -> list[date]:
    """UTC days of the month, up to the latest charge, that have no charge at all.

    A small account can have quiet days, so this is information, not an error.
    """
    if data_through is None:
        return []
    first_day = datetime.strptime(billing_period, "%Y-%m").date()
    # Day 28 plus 4 days always lands in the next month, whatever the month's length.
    first_day_of_next_month = (first_day.replace(day=28) + timedelta(days=4)).replace(day=1)
    last_day_of_month = first_day_of_next_month - timedelta(days=1)
    # ChargePeriodEnd is exclusive: charges up to 08:00 on the 24th cover part of the 24th.
    last_covered_day = min((data_through - timedelta(microseconds=1)).date(), last_day_of_month)
    covered_days = [
        first_day + timedelta(days=offset)
        for offset in range((last_covered_day - first_day).days + 1)
    ]
    return [day for day in covered_days if day not in charge_days]


def load_record_findings(loaded: LoadedMonth) -> list[Finding]:
    """Do the rows in PostgreSQL still number what the load recorded?"""
    if loaded.charges.row_count == loaded.loaded_record_count:
        return [Finding(OK, f"{loaded.charges.row_count:,} rows, as the load recorded.")]
    return [
        Finding(
            ATTENTION,
            f"PostgreSQL has {loaded.charges.row_count:,} rows for this month, but the load "
            f"of {loaded.loaded_file_name} recorded {loaded.loaded_record_count:,}.",
        )
    ]


def file_comparison_findings(
    loaded: LoadedMonth, file_charges: ChargeSummary, file_name: str
) -> list[Finding]:
    """Do the rows and BilledCost in PostgreSQL match the file they were loaded from?"""
    findings = []
    if file_charges.row_count != loaded.charges.row_count:
        findings.append(
            Finding(
                ATTENTION,
                f"{file_name} has {file_charges.row_count:,} rows, but PostgreSQL has "
                f"{loaded.charges.row_count:,}.",
            )
        )
    if file_charges.billed_cost_by_currency != loaded.charges.billed_cost_by_currency:
        findings.append(
            Finding(
                ATTENTION,
                f"BilledCost differs: {format_amounts(file_charges.billed_cost_by_currency)} in "
                f"{file_name}, {format_amounts(loaded.charges.billed_cost_by_currency)} in "
                "PostgreSQL.",
            )
        )
    if not findings:
        findings.append(Finding(OK, f"Rows and BilledCost match {file_name}."))
    return findings


def newest_download_findings(
    loaded: LoadedMonth, newest_file: Path, newest_sha256: str, load_command: str
) -> list[Finding]:
    """Is the loaded file the newest download of this month?"""
    if newest_sha256 == loaded.loaded_file_sha256:
        return [Finding(OK, "The loaded file is the newest download.")]
    downloaded_at = download_time_of(newest_file)
    if downloaded_at is not None and downloaded_at > loaded.loaded_at:
        return [
            Finding(
                ATTENTION,
                f"A newer download, {newest_file.name}, has not been loaded. "
                f"Load it with: {load_command}",
            )
        ]
    return [
        Finding(
            INFO,
            f"The newest download, {newest_file.name}, is older than the load, so the loaded "
            "data came from somewhere else (for example `sunstone billing sync gcp`).",
        )
    ]


def s3_export_findings(billing_period: str, listing: AwsExportListing) -> list[Finding]:
    """Has AWS delivered anything for this month that has not been downloaded?"""
    download_and_load = f"sunstone billing download aws --billing-period {billing_period}"
    if billing_period not in listing.billing_periods:
        return [Finding(INFO, "The S3 export has no files for this month.")]
    if billing_period not in listing.downloaded:
        return [
            Finding(
                ATTENTION,
                "S3 has export files for this month that have never been downloaded. "
                f"Run: {download_and_load}",
            )
        ]
    if billing_period not in listing.unchanged_since_download:
        return [
            Finding(
                ATTENTION,
                f"S3 has a newer export than the last download. Run: {download_and_load}",
            )
        ]
    return [Finding(OK, "The S3 export is unchanged since the last download.")]


def data_age_findings(
    provider: str, billing_period: str, status: str, data_through: datetime | None, now: datetime
) -> list[Finding]:
    """For an open month: how old is the newest loaded charge?

    Providers usually deliver new charges within a day or two, so older data in an
    open month probably means newer charges exist. Without a billed BigQuery query
    the check cannot tell for Google Cloud, so this is information, with the free
    dry run that shows what a fresh download would cost.
    """
    if status != OPEN or data_through is None or now - data_through <= NEWER_DATA_EXPECTED_AFTER:
        return []
    days_old = (now - data_through).days
    message = f"The newest loaded charge is {days_old} days old; newer charges probably exist."
    if provider == "gcp":
        message += (
            " See what a fresh download would cost with: "
            f"sunstone billing download gcp --billing-period {billing_period} --dry-run"
        )
    return [Finding(INFO, message)]


def check_loaded_month(
    loaded: LoadedMonth,
    settings: Settings,
    now: datetime,
    aws_export: AwsExportListing | None,
) -> MonthStatus:
    """Run every check on one loaded billing month."""
    status = billing_month_status(loaded.charges, now)
    findings = load_record_findings(loaded)
    findings += local_file_findings(loaded, settings)
    if loaded.provider == "aws" and aws_export is not None:
        findings += s3_export_findings(loaded.billing_period, aws_export)
    findings += data_age_findings(
        loaded.provider, loaded.billing_period, status, loaded.charges.data_through, now
    )
    quiet_days = days_without_charges(
        loaded.billing_period, loaded.charges.charge_days, loaded.charges.data_through
    )
    if quiet_days:
        findings.append(
            Finding(INFO, "No charges on: " + ", ".join(day.isoformat() for day in quiet_days))
        )
    return MonthStatus(
        provider=loaded.provider,
        billing_period=loaded.billing_period,
        status=status,
        data_through=loaded.charges.data_through,
        loaded_at=loaded.loaded_at,
        loaded_file_name=loaded.loaded_file_name,
        row_count=loaded.charges.row_count,
        billed_cost_by_currency=loaded.charges.billed_cost_by_currency,
        findings=tuple(findings),
    )


def months_only_in_s3(
    aws_export: AwsExportListing, loaded_months: list[LoadedMonth]
) -> list[MonthStatus]:
    """Billing months AWS has delivered to S3 that are not loaded in PostgreSQL at all."""
    loaded_aws_periods = {m.billing_period for m in loaded_months if m.provider == "aws"}
    return [
        MonthStatus(
            provider="aws",
            billing_period=billing_period,
            status=NOT_LOADED,
            data_through=None,
            loaded_at=None,
            loaded_file_name=None,
            row_count=0,
            billed_cost_by_currency={},
            findings=(
                Finding(
                    ATTENTION,
                    "AWS has delivered this month to S3, but it is not loaded. Run: "
                    f"sunstone billing download aws --billing-period {billing_period}",
                ),
            ),
        )
        for billing_period in sorted(aws_export.billing_periods - loaded_aws_periods)
    ]


# --- Reading PostgreSQL, the files on disk, and S3 ----------------------------------------

LOADED_SNAPSHOTS_SQL = """
-- The latest load of each provider snapshot (one source system's billing month) of
-- cost-and-usage data: the file it came from, when it was loaded, and its recorded row count.
SELECT
    s.snapshot_id,
    s.source_system,
    s.snapshot_key,
    b.source_filename,
    b.source_sha256,
    b.record_count,
    b.ingested_at
FROM sunstone.provider_billing_snapshot AS s
JOIN sunstone.ingestion_batch AS b
    ON b.ingestion_batch_id = s.latest_ingestion_batch_id
WHERE s.focus_dataset = 'cost_and_usage'
ORDER BY s.source_system, s.snapshot_key
"""

LOADED_CHARGES_SQL = """
-- Every loaded provider charge, with only the columns the check needs. A load replaces its
-- snapshot's earlier rows, so these are the rows of each snapshot's latest load.
SELECT
    c.provider_snapshot_id AS snapshot_id,
    c.billing_currency,
    c.billed_cost,
    c.charge_period_start,
    c.charge_period_end,
    c.billing_period_start,
    c.billing_period_end,
    c.invoice_id
FROM sunstone.fact_cost AS c
WHERE c.provider_snapshot_id IS NOT NULL
"""


def read_loaded_months(conn: Any) -> list[LoadedMonth]:
    """Read every loaded provider billing month from PostgreSQL, without changing anything."""
    conn.execute("SET TRANSACTION READ ONLY")
    snapshots = _dict_rows(conn.execute(LOADED_SNAPSHOTS_SQL))
    charges_by_snapshot: dict[Any, list[dict[str, Any]]] = {}
    for row in _dict_rows(conn.execute(LOADED_CHARGES_SQL)):
        charges_by_snapshot.setdefault(row["snapshot_id"], []).append(row)
    logger.info(
        "Read %d loaded provider snapshot(s) and %d charge row(s) from PostgreSQL tables "
        "sunstone.provider_billing_snapshot, sunstone.ingestion_batch and sunstone.fact_cost.",
        len(snapshots),
        sum(len(rows) for rows in charges_by_snapshot.values()),
    )
    loaded_months = []
    for snapshot in snapshots:
        rows = charges_by_snapshot.get(snapshot["snapshot_id"], [])
        billing_period = billing_period_of_snapshot_key(snapshot["snapshot_key"]) or min(
            (as_utc(row["billing_period_start"]).strftime("%Y-%m") for row in rows),
            default=snapshot["snapshot_key"],
        )
        loaded_months.append(
            LoadedMonth(
                provider=provider_of(snapshot["source_system"]),
                source_system=snapshot["source_system"],
                billing_period=billing_period,
                loaded_file_name=snapshot["source_filename"],
                loaded_file_sha256=snapshot["source_sha256"],
                loaded_record_count=snapshot["record_count"],
                loaded_at=as_utc(snapshot["ingested_at"]),
                charges=summarize_charges(rows),
            )
        )
    return loaded_months


def local_file_findings(loaded: LoadedMonth, settings: Settings) -> list[Finding]:
    """Compare the load with the downloads of this month on disk."""
    files = local_billing_files(loaded.provider, loaded.billing_period, settings)
    if not files:
        return [
            Finding(
                INFO,
                f"No `sunstone billing download` file for this month was found on disk, so "
                f"the loaded file, {loaded.loaded_file_name}, could not be compared with one "
                "(a `sunstone billing sync gcp --ingest` load leaves its files elsewhere).",
            )
        ]
    sha256_by_file = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    findings = []
    loaded_file = next(
        (path for path, sha in sha256_by_file.items() if sha == loaded.loaded_file_sha256), None
    )
    if loaded_file is None:
        findings.append(
            Finding(
                INFO,
                f"The loaded file, {loaded.loaded_file_name}, is not among the downloads in "
                f"{files[-1].parent}, so its rows and BilledCost were not compared.",
            )
        )
    else:
        file_charges = summarize_charges(charge_rows_from_csv(loaded_file))
        findings += file_comparison_findings(loaded, file_charges, loaded_file.name)
    newest_file = files[-1]
    findings += newest_download_findings(
        loaded,
        newest_file,
        sha256_by_file[newest_file],
        load_command_for(loaded.provider, loaded.billing_period, newest_file),
    )
    return findings


def local_billing_files(provider: str, billing_period: str, settings: Settings) -> list[Path]:
    """The files of this month that `sunstone billing load` can load, oldest first."""
    if provider == "aws":
        from sunstone.billing import aws_focus  # needs the optional 'aws' extra

        return aws_focus.prepared_files(settings.prepared_data_dir, billing_period)
    if provider == "gcp":
        from sunstone.billing import gcp_focus

        return gcp_focus.landed_files(settings.raw_data_dir, billing_period)
    if provider in ("anthropic", "openai"):
        # The FOCUS files converted from each download (billing/vendor_api.save_month).
        folder = settings.raw_data_dir / provider / billing_period
        return sorted(folder.glob(f"{provider}-focus_{billing_period}_*.csv"))
    return []


def aws_export_is_configured(config_path: Path) -> bool:
    """Whether the settings file has an [aws] section, so there is an S3 export to list."""
    if not config_path.is_file():
        return False
    with config_path.open("rb") as config_file:
        return "aws" in tomllib.load(config_file)


def list_aws_export(config_path: Path, settings: Settings) -> AwsExportListing:
    """List the AWS export in S3 once and compare each month with its last download.

    The S3 listing is recorded as an api_request provenance event.
    """
    from sunstone.billing import aws_focus  # needs the optional 'aws' extra
    from sunstone.config import load_aws_data_export_settings
    from sunstone.provenance import ProvenanceRun

    export_settings = load_aws_data_export_settings(config_path)
    provenance_run = ProvenanceRun.start(settings.provenance_events_path)
    files_by_period = aws_focus.list_export_files(
        aws_focus.s3_client_for_profile(export_settings.profile), export_settings, provenance_run
    )
    downloaded, unchanged = set(), set()
    for billing_period, export_files in files_by_period.items():
        record = aws_focus.find_latest_download_record(
            settings.raw_data_dir / aws_focus.PROVIDER / billing_period
        )
        if record is not None:
            downloaded.add(billing_period)
            if aws_focus.is_unchanged_since_download(export_files, record):
                unchanged.add(billing_period)
    return AwsExportListing(
        billing_periods=frozenset(files_by_period),
        downloaded=frozenset(downloaded),
        unchanged_since_download=frozenset(unchanged),
    )


# --- Small helpers -------------------------------------------------------------------------


def charge_rows_from_csv(path: Path) -> list[dict[str, str]]:
    """A FOCUS CSV's rows with the snake_case keys summarize_charges reads."""
    with io.StringIO(path.read_bytes().decode("utf-8-sig"), newline="") as text:
        return [
            {
                "billing_currency": row["BillingCurrency"],
                "billed_cost": row["BilledCost"],
                "charge_period_start": row.get("ChargePeriodStart", ""),
                "charge_period_end": row.get("ChargePeriodEnd", ""),
                "billing_period_end": row.get("BillingPeriodEnd", ""),
                "invoice_id": row.get("InvoiceId", ""),
            }
            for row in csv.DictReader(text)
        ]


def load_command_for(provider: str, billing_period: str, csv_path: Path) -> str:
    """The command that loads a downloaded file.

    Files saved before the metadata recorded the source system need the
    download command instead, which supplies it when it loads.
    """
    metadata_path = metadata_path_for(csv_path)
    if metadata_path.exists() and "SourceSystem" in json.loads(
        metadata_path.read_text(encoding="utf-8")
    ):
        return f"sunstone billing load '{csv_path}'"
    return f"sunstone billing download {provider} --billing-period {billing_period}"


def download_time_of(path: Path) -> datetime | None:
    """The download time in a downloaded file's name, or None if the name has none."""
    match = DOWNLOAD_TIME_IN_NAME.search(path.name)
    if match is None:
        return None
    return datetime.strptime(match.group(1), DOWNLOAD_TIME_FORMAT).replace(tzinfo=UTC)


def provider_of(source_system: str) -> str:
    """aws or gcp from a source system name, or the name itself for any other source."""
    return next(
        (
            provider
            for prefix, provider in PROVIDER_BY_SOURCE_SYSTEM_PREFIX.items()
            if source_system.startswith(prefix)
        ),
        source_system,
    )


def as_utc(value: datetime | str) -> datetime:
    """A timestamp from PostgreSQL (datetime) or a FOCUS CSV (ISO 8601 text), in UTC."""
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return moment.astimezone(UTC)


def format_amounts(amounts: dict[str, Decimal | None]) -> str:
    """Amounts with their currencies, such as "USD 40.00; EUR 3.10"."""
    if not amounts:
        return "none"
    return "; ".join(
        f"{currency} {amount:f}" if amount is not None else f"{currency} not reported"
        for currency, amount in amounts.items()
    )


def _dict_rows(cursor: Any) -> list[dict[str, Any]]:
    names = [column.name for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
