"""What the Anthropic and OpenAI cost downloads share: the HTTP request, the months to read,
saving the answers unchanged, and writing the converted FOCUS file.

Neither provider offers a FOCUS export. Each has an admin API that reports cost by day, which
Sunstone converts into FOCUS 1.2 rows (anthropic_costs.py, openai_costs.py). The answers are
saved unchanged first, so every converted row can be traced back to them, and the conversion
is recorded as a transformation event whose input is the download.

Cost basis, as agreed for these sources: the API's cost after discounts and before credits is
BilledCost, EffectiveCost and ContractedCost; its list-price cost is ListCost. Credits and
prepaid balances are not in either API, so these figures may not match an invoice.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sunstone.config import DOWNLOAD_TIME_FORMAT
from sunstone.focus_dataset import focus_csv_bytes, validate_focus_data
from sunstone.logging_setup import human_size
from sunstone.provenance import BILLING_PERIOD_PATTERN, ProvenanceRun
from sunstone.provider_billing import billing_month_snapshot_key, metadata_path_for

logger = logging.getLogger(__name__)

FOCUS_VERSION = "1.2"  # the same FOCUS version as the AWS and Google Cloud bills
AI_SERVICE_CATEGORY = "AI and Machine Learning"
# provider_usage_metric needs a region; neither API reports cost or usage by region.
NO_REGION = "all-regions"
REQUEST_TIMEOUT_SECONDS = 60
CENTS_PER_DOLLAR = Decimal(100)

# Asks one API path, with query parameters, and returns the JSON answer.
GetJson = Callable[[str, Sequence[tuple[str, str]]], dict[str, Any]]

# The columns of every converted row, in order: FOCUS 1.2's mandatory columns, the account and
# resource columns that allocation rules match on, then Sunstone's x_ columns for the
# provider's own details.
FOCUS_COLUMNS = [
    "BilledCost",
    "BillingAccountId",
    "BillingAccountName",
    "BillingCurrency",
    "BillingPeriodEnd",
    "BillingPeriodStart",
    "ChargeCategory",
    "ChargeClass",
    "ChargeDescription",
    "ChargePeriodEnd",
    "ChargePeriodStart",
    "ContractedCost",
    "EffectiveCost",
    "InvoiceIssuerName",
    "ListCost",
    "PricingQuantity",
    "PricingUnit",
    "ProviderName",
    "PublisherName",
    "ServiceCategory",
    "ServiceName",
    "SubAccountId",
    "ResourceId",
]


class ApiRequestError(RuntimeError):
    """A provider's API refused a request or could not be reached."""


def http_get_json(
    base_url: str, headers: dict[str, str], *, opener: Callable[..., Any] = urllib.request.urlopen
) -> GetJson:
    """A GetJson that asks base_url over HTTPS, sending headers (which hold the admin key).

    Numbers in the answer are read as Decimal, so no amount passes through a float. An
    error names the path and HTTP status and quotes the provider's message; it never
    contains the headers.
    """

    def get_json(path: str, params: Sequence[tuple[str, str]]) -> dict[str, Any]:
        url = f"{base_url}{path}?{urllib.parse.urlencode(list(params))}"
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with opener(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                body = response.read()
        except urllib.error.HTTPError as err:
            message = err.read().decode("utf-8", errors="replace")[:1000]
            raise ApiRequestError(f"GET {path} returned HTTP {err.code}: {message}") from err
        except urllib.error.URLError as err:
            raise ApiRequestError(f"GET {path} failed: {err.reason}") from err
        return json.loads(body, parse_float=Decimal)

    return get_json


def month_window(billing_period: str, now: datetime) -> tuple[datetime, datetime] | None:
    """The UTC days of the billing month to read: the whole month, or for the current month
    up to the start of today, whose figures are still arriving. None when no whole day of the
    month has passed yet."""
    if not BILLING_PERIOD_PATTERN.fullmatch(billing_period):
        raise ValueError(f"billing_period must be a month as YYYY-MM, not {billing_period!r}")
    start = datetime.strptime(billing_period, "%Y-%m").replace(tzinfo=UTC)
    end = month_end(start)
    today = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    end = min(end, today)
    return (start, end) if end > start else None


def month_end(month_start: datetime) -> datetime:
    """The start of the next month."""
    return (month_start.replace(day=1) + timedelta(days=32)).replace(day=1)


def focus_time(moment: datetime) -> str:
    """A UTC time as FOCUS text, such as 2026-11-03T00:00:00Z."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def usd_only(currency: str, where: str) -> str:
    """USD, or a ValueError: Sunstone has no agreed conversion for other currencies."""
    if currency.upper() != "USD":
        raise ValueError(
            f"{where} is in {currency}; Sunstone loads these costs only in USD and has no "
            "agreed currency conversion."
        )
    return "USD"


def decimal_text(amount: Decimal) -> str:
    """A decimal in plain notation, with no rounding."""
    return format(amount, "f")


def focus_csv(rows: list[dict[str, str]]) -> bytes:
    """The converted rows as a FOCUS CSV: FOCUS_COLUMNS, then any x_ columns, in a fixed order."""
    extra = sorted({name for row in rows for name in row} - set(FOCUS_COLUMNS))
    names = FOCUS_COLUMNS + extra
    return focus_csv_bytes(names, [{name: row.get(name, "") for name in names} for row in rows])


def read_all_pages(
    get_json: GetJson,
    path: str,
    params: list[tuple[str, str]],
    *,
    page_parameter: str,
    provider: str,
    source: str,
    billing_period: str,
    provenance_run: ProvenanceRun,
) -> list[dict[str, Any]]:
    """Every page of one request, following next_page; one api_request event per page."""
    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page_params = params + ([(page_parameter, cursor)] if cursor else [])
        started = time.monotonic()
        request_parameters = {"path": path, "query": page_params}
        try:
            page = get_json(path, page_params)
        except Exception as err:
            provenance_run.record_event(
                event_type="api_request",
                provider=provider,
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
            provider=provider,
            source=source,
            status="success",
            request_parameters=request_parameters,
            row_count=len(page.get("data", [])),
            billing_period=billing_period,
            duration_seconds=time.monotonic() - started,
        )
        pages.append(page)
        if not page.get("has_more"):
            return pages
        cursor = page.get("next_page")
        if not cursor:
            raise ApiRequestError(f"GET {path} said it has more pages but gave no next_page")


@dataclass(frozen=True)
class VendorDownload:
    """What one month's download saved."""

    billing_period: str
    raw_path: Path  # the API's answers, unchanged
    raw_metadata_path: Path  # what the usage loader checks
    focus_csv_path: Path  # the costs, converted to FOCUS 1.2
    focus_metadata_path: Path  # what `sunstone billing load` checks
    charge_count: int
    usage_row_count: int


@dataclass(frozen=True)
class UnchangedMonth:
    """A download whose figures match the last download of the month: nothing was saved."""

    billing_period: str
    previous_raw_path: Path  # the earlier download with the same figures


@dataclass(frozen=True)
class SourceNames:
    """How one provider's files and loads are named."""

    provider: str  # the provenance provider, such as anthropic
    display_name: str  # such as Anthropic
    raw_file_prefix: str  # such as anthropic-api
    focus_file_prefix: str  # such as anthropic-focus
    cost_source_system: str  # the FOCUS load's source system
    usage_source_system: str  # the usage load's source system
    transformation_version: str


def save_month(
    names: SourceNames,
    document: dict[str, Any],
    convert_costs: Callable[[dict[str, Any]], list[dict[str, str]]],
    read_usage: Callable[[dict[str, Any]], list[dict[str, Any]]],
    *,
    raw_data_dir: Path,
    now: datetime,
    provenance_run: ProvenanceRun,
    force: bool = False,
) -> VendorDownload | UnchangedMonth:
    """Save the answers first, then convert them: the costs to a FOCUS file, the usage to rows.

    The answers are saved as the API gave them, except that a number with a decimal point
    is written as text holding the same exact value (JSON numbers would pass through float).
    Saving them before converting keeps them as evidence even when the conversion fails:
    the failure is then recorded as a transformation event, and the error raised. The FOCUS
    file is checked against FOCUS 1.2 before it is written. Nothing is overwritten: every
    download has its own time in its file names.

    When the figures match the month's last converted download, nothing is saved and an
    UnchangedMonth is returned, unless force is set. The API requests are recorded either way.
    """
    billing_period = document["BillingPeriod"]
    previous = None if force else latest_download(names, raw_data_dir, billing_period)
    if previous is not None and has_same_figures(previous, document):
        logger.info(
            "%s cost and usage for billing period %s are unchanged since %s; no new files saved.",
            names.display_name,
            billing_period,
            previous,
        )
        return UnchangedMonth(billing_period=billing_period, previous_raw_path=previous)
    download_time = now.astimezone(UTC).strftime(DOWNLOAD_TIME_FORMAT)
    folder = raw_data_dir / names.provider / billing_period
    raw_path = folder / f"{names.raw_file_prefix}_{billing_period}_{download_time}.json"
    focus_path = folder / f"{names.focus_file_prefix}_{billing_period}_{download_time}.csv"
    snapshot_key = billing_month_snapshot_key(billing_period)

    # 1. The answers, before anything can go wrong converting them.
    raw_data = json.dumps(document, indent=2, default=decimal_text).encode("utf-8")
    raw_sha256 = hashlib.sha256(raw_data).hexdigest()
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    _write_new(raw_path, raw_data)
    download_event = provenance_run.record_event(
        event_type="file_download",
        provider=names.provider,
        source=f"{names.display_name} admin API",
        destination=str(raw_path),
        status="success",
        request_parameters={"Start": document["Start"], "End": document["End"]},
        row_count=sum(
            len(page.get("data", [])) for pages in document["Responses"].values() for page in pages
        ),
        size_bytes=len(raw_data),
        sha256=raw_sha256,
        billing_period=billing_period,
        duration_seconds=time.monotonic() - started,
    )
    logger.info(
        "Saved %s cost and usage answers for billing period %s to %s (%s).",
        names.display_name,
        billing_period,
        raw_path,
        human_size(len(raw_data)),
    )

    # 2. The conversion, recorded as a failure if the answers cannot be converted.
    started = time.monotonic()
    try:
        focus_rows = convert_costs(document)
        usage_row_count = len(read_usage(document))
        focus_data = focus_csv(focus_rows)
        report = validate_focus_data(focus_data, FOCUS_VERSION, target=str(focus_path))
        if not report.ok:
            raise ValueError(
                f"The converted {names.display_name} costs failed FOCUS checks: "
                + "; ".join(report.errors)
            )
    except Exception as err:
        provenance_run.record_event(
            event_type="transformation",
            provider=names.provider,
            source=str(raw_path),
            destination=str(focus_path),
            status="failure",
            request_parameters={"TransformationVersion": names.transformation_version},
            focus_version=FOCUS_VERSION,
            billing_period=billing_period,
            duration_seconds=time.monotonic() - started,
            error_message=f"{type(err).__name__}: {err}",
            inputs=[download_event.event_id],
        )
        logger.error(
            "Could not convert the %s answers for billing period %s; they stay saved in %s.",
            names.display_name,
            billing_period,
            raw_path,
        )
        raise

    raw_metadata = {
        # provider_usage.ingest_provider_usage_metrics checks these against the JSON file.
        "SourceSystem": names.usage_source_system,
        "SnapshotKey": snapshot_key,
        "SourceSha256": raw_sha256,
        "RecordCount": usage_row_count,
        "Provider": names.provider,
        "BillingPeriod": billing_period,
        "DownloadedAtUtc": now.astimezone(UTC).isoformat(),
        "Regions": [NO_REGION],
        "ProvenanceRunId": provenance_run.run_id,
    }
    focus_metadata = {
        # `sunstone billing load` reads these, so the file can be loaded by name alone.
        "SourceSystem": names.cost_source_system,
        "SnapshotKey": snapshot_key,
        "FocusVersion": FOCUS_VERSION,
        "Dataset": "CostAndUsage",
        "BillingPeriod": billing_period,
        "RecordCount": len(focus_rows),
        "SourceSha256": hashlib.sha256(focus_data).hexdigest(),
        "SnapshotMode": "complete-replacement",
        "ConvertedBySunstone": True,
        "ConvertedFrom": raw_path.name,
        "ConvertedFromSha256": raw_sha256,
        "TransformationVersion": names.transformation_version,
        "CostBasis": "BilledCost, EffectiveCost and ContractedCost are the API's cost after "
        "discounts and before credits; ListCost is its list-price cost.",
        "ProviderConformanceWarnings": report.warnings,
        "ProvenanceRunId": provenance_run.run_id,
    }
    _write_new(metadata_path_for(raw_path), _json_bytes(raw_metadata))
    _write_new(focus_path, focus_data)
    _write_new(metadata_path_for(focus_path), _json_bytes(focus_metadata))
    provenance_run.record_event(
        event_type="transformation",
        provider=names.provider,
        source=str(raw_path),
        destination=str(focus_path),
        status="success",
        request_parameters={"TransformationVersion": names.transformation_version},
        row_count=len(focus_rows),
        size_bytes=len(focus_data),
        sha256=focus_metadata["SourceSha256"],
        focus_version=FOCUS_VERSION,
        billing_period=billing_period,
        duration_seconds=time.monotonic() - started,
        inputs=[download_event.event_id],
    )
    logger.info(
        "Converted %s costs for billing period %s from %s to FOCUS %s in %s (%s rows, %s).",
        names.display_name,
        billing_period,
        raw_path.name,
        FOCUS_VERSION,
        focus_path,
        f"{len(focus_rows):,}",
        human_size(len(focus_data)),
    )
    return VendorDownload(
        billing_period=billing_period,
        raw_path=raw_path,
        raw_metadata_path=metadata_path_for(raw_path),
        focus_csv_path=focus_path,
        focus_metadata_path=metadata_path_for(focus_path),
        charge_count=len(focus_rows),
        usage_row_count=usage_row_count,
    )


def latest_download(names: SourceNames, raw_data_dir: Path, billing_period: str) -> Path | None:
    """The month's most recent saved answers that were converted (they have a metadata file),
    or None. File names end with the download time, so they sort in download order."""
    folder = raw_data_dir / names.provider / billing_period
    downloads = sorted(
        path
        for path in folder.glob(f"{names.raw_file_prefix}_{billing_period}_*.json")
        if not path.name.endswith(".metadata.json") and metadata_path_for(path).exists()
    )
    return downloads[-1] if downloads else None


def has_same_figures(previous_raw_path: Path, document: dict[str, Any]) -> bool:
    """Whether a new download holds the same figures as a saved one: the same days, the same
    organization and the same rows. When the provider last refreshed its data, and how the rows
    were split into pages, do not count."""
    previous = json.loads(previous_raw_path.read_text(encoding="utf-8"))
    return _figures(previous) == _figures(document)


def _figures(document: dict[str, Any]) -> Any:
    figures = {
        "Start": document["Start"],
        "End": document["End"],
        "Organization": document["Organization"],
        "Responses": {
            kind: [row for page in pages for row in page.get("data", [])]
            for kind, pages in document["Responses"].items()
        },
    }
    # Through JSON, so a Decimal and the text it was saved as compare equal.
    return json.loads(json.dumps(figures, default=decimal_text))


def _json_bytes(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, indent=2) + "\n").encode("utf-8")


def _write_new(path: Path, data: bytes) -> None:
    """Write a file that must not exist yet: earlier downloads are kept as evidence."""
    with path.open("xb") as new_file:
        new_file.write(data)
