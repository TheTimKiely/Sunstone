"""Downloading the AWS Data Exports FOCUS export and preparing it for loading.

Uses a fake S3 client serving tiny Parquet files built here, so no AWS account
is needed. The example billing period 2026-11 has three charges split over
two Parquet files:

    ServiceName      BilledCost  EffectiveCost
    Amazon Bedrock   0.01        0.005
    Amazon S3        0.02        0.015
    Amazon Bedrock   0.03        0.025
    Total            0.06        0.045
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

pytest.importorskip("pyarrow")  # part of the optional 'aws' extra; skip these tests without it
import pyarrow  # noqa: E402
import pyarrow.parquet  # noqa: E402
from focus_fixtures import cost_row  # noqa: E402

from sunstone.billing import aws_focus  # noqa: E402
from sunstone.cli import app  # noqa: E402
from sunstone.config import AwsDataExportSettings  # noqa: E402
from sunstone.focus_dataset import (  # noqa: E402
    AWS_NATIVE_PROFILE,
    columns,
    focus_csv_bytes,
    validate_focus_data,
)
from sunstone.provenance import ProvenanceRun, read_provenance_events  # noqa: E402

FOCUS_VERSION = "1.2"
SETTINGS = AwsDataExportSettings(
    profile=None,
    bucket="example-billing-bucket",
    prefix="focus",
    export_name="focus-export",
    focus_version=FOCUS_VERSION,
)
DATA_PREFIX = "focus/focus-export/data/"
NOVEMBER_PART_1 = DATA_PREFIX + "BILLING_PERIOD=2026-11/focus-export-00001.snappy.parquet"
NOVEMBER_PART_2 = DATA_PREFIX + "BILLING_PERIOD=2026-11/focus-export-00002.snappy.parquet"
OCTOBER_PART_1 = DATA_PREFIX + "BILLING_PERIOD=2026-10/focus-export-00001.snappy.parquet"
S3_LAST_MODIFIED = datetime(2026, 11, 17, 6, 0, tzinfo=UTC)
FIRST_DOWNLOAD_TIME = datetime(2026, 11, 17, 18, 5, 29, tzinfo=UTC)
# AWS writes some timestamps without a time zone; these columns exercise reading them as UTC.
TIMESTAMP_COLUMNS_WITHOUT_ZONE = {"BillingPeriodStart", "BillingPeriodEnd"}


# --- Example data -----------------------------------------------------------


def example_charge(
    service_name: str, billed_cost: str, effective_cost: float, tags: dict[str, str]
) -> dict[str, Any]:
    """One FOCUS 1.2 charge row, with AWS as the provider."""
    row: dict[str, Any] = cost_row(FOCUS_VERSION)
    row.update(
        {
            "ProviderName": "AWS",
            "PublisherName": "AWS",
            "InvoiceIssuerName": "AWS",
            "ServiceName": service_name,
            "BilledCost": billed_cost,
            "EffectiveCost": effective_cost,
            "Tags": tags,
        }
    )
    return row


BEDROCK_CHARGE = example_charge("Amazon Bedrock", "0.01", 0.005, {"team": "ai-platform"})
S3_CHARGE = example_charge("Amazon S3", "0.02", 0.015, {})
SECOND_BEDROCK_CHARGE = example_charge("Amazon Bedrock", "0.03", 0.025, {"team": "ai-platform"})


def arrow_column(name: str, values: list[Any]) -> Any:
    """Type one column the way a Parquet export stores it."""
    kind = columns(FOCUS_VERSION).get(name, {}).get("type", "String")
    if name == "Tags":
        return pyarrow.array(
            [list(tags.items()) for tags in values],
            type=pyarrow.map_(pyarrow.string(), pyarrow.string()),
        )
    if name == "EffectiveCost":
        return pyarrow.array(
            values, type=pyarrow.float64()
        )  # a float column, to test plain-notation output
    if kind == "Decimal":
        return pyarrow.array(
            [Decimal(value) if value else None for value in values],
            type=pyarrow.decimal128(38, 20),
        )
    if kind == "Date/Time":
        moments = [
            datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None
            for value in values
        ]
        if name in TIMESTAMP_COLUMNS_WITHOUT_ZONE:
            return pyarrow.array(
                [m.replace(tzinfo=None) if m else None for m in moments],
                type=pyarrow.timestamp("us"),
            )
        return pyarrow.array(moments, type=pyarrow.timestamp("us", tz="UTC"))
    return pyarrow.array([value or None for value in values], type=pyarrow.string())


def parquet_bytes(rows: list[dict[str, Any]], *, leave_out: str | None = None) -> bytes:
    """A Parquet file holding rows, plus the AWS extension column x_ServiceCode."""
    names = [name for name in rows[0] if name != leave_out]
    table = pyarrow.table(
        {name: arrow_column(name, [row[name] for row in rows]) for name in names}
    )
    table = table.append_column(
        "x_ServiceCode", pyarrow.array([row["ServiceName"] for row in rows])
    )
    buffer = io.BytesIO()
    pyarrow.parquet.write_table(table, buffer)
    return buffer.getvalue()


NOVEMBER_OBJECTS = {
    NOVEMBER_PART_1: parquet_bytes([BEDROCK_CHARGE, S3_CHARGE]),
    NOVEMBER_PART_2: parquet_bytes([SECOND_BEDROCK_CHARGE]),
}


# --- Fakes and helpers ------------------------------------------------------


class FakeS3Client:
    """Just enough of boto3's S3 client: list_objects_v2 pages and get_object."""

    def __init__(
        self,
        objects: dict[str, bytes],
        *,
        short_bodies: set[str] = frozenset(),
        fail_listing: bool = False,
    ):
        self.objects = objects
        self.short_bodies = short_bodies  # keys whose download stops early
        self.fail_listing = fail_listing
        self.downloaded_keys: list[str] = []

    def get_paginator(self, operation_name: str) -> FakeS3Client:
        assert operation_name == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str) -> Iterator[dict[str, Any]]:  # noqa: N803 (boto3's names)
        if self.fail_listing:
            raise PermissionError("AccessDenied: not authorized to perform s3:ListBucket")
        contents = [
            {
                "Key": key,
                "ETag": f'"{hashlib.md5(data).hexdigest()}"',
                "Size": len(data),
                "LastModified": S3_LAST_MODIFIED,
            }
            for key, data in sorted(self.objects.items())
            if key.startswith(Prefix)
        ]
        yield {"Contents": contents} if contents else {}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803 (boto3's names)
        self.downloaded_keys.append(Key)
        data = self.objects[Key]
        return {"Body": io.BytesIO(data[:-10] if Key in self.short_bodies else data)}


@pytest.fixture
def download_times(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """Fixed download times, one minute apart, so file names are predictable."""
    times = [FIRST_DOWNLOAD_TIME.replace(minute=FIRST_DOWNLOAD_TIME.minute + n) for n in range(10)]
    remaining = iter(times)
    monkeypatch.setattr(aws_focus, "_utc_now", lambda: next(remaining))
    return times


def run_download(
    tmp_path: Path, s3_client: FakeS3Client, **options: Any
) -> tuple[aws_focus.AwsFocusDownloadResult, ProvenanceRun]:
    provenance_run = ProvenanceRun.start(tmp_path / "provenance" / "events.jsonl")
    result = aws_focus.download_aws_focus_export(
        s3_client, SETTINGS, provenance_run, tmp_path / "raw", tmp_path / "prepared", **options
    )
    return result, provenance_run


# --- Listing ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("focus", "focus/focus-export/data/"),
        ("/focus/", "focus/focus-export/data/"),
        ("", "focus-export/data/"),
    ],
)
def test_export_data_prefix(prefix: str, expected: str) -> None:
    settings = AwsDataExportSettings(
        None, "example-billing-bucket", prefix, "focus-export", FOCUS_VERSION
    )

    assert aws_focus.export_data_prefix(settings) == expected


def test_listing_groups_parquet_files_by_billing_period_and_skips_versioned_ones(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    s3_client = FakeS3Client(
        {
            **NOVEMBER_OBJECTS,
            OCTOBER_PART_1: b"october",
            DATA_PREFIX
            + "BILLING_PERIOD=2026-10/20261101T000000Z/focus-export-00001.snappy.parquet": b"old version",
            DATA_PREFIX + "BILLING_PERIOD=2026-10/focus-export-Manifest.json": b"{}",
        }
    )
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    files_by_billing_period = aws_focus.list_export_files(s3_client, SETTINGS, run)

    assert {
        period: [f.s3_key for f in files] for period, files in files_by_billing_period.items()
    } == {
        "2026-10": [OCTOBER_PART_1],
        "2026-11": [NOVEMBER_PART_1, NOVEMBER_PART_2],
    }
    assert "Skipped 1 file(s) in versioned sub-folders" in caplog.text
    [event] = read_provenance_events(run.events_path)
    assert (event.event_type, event.source, event.status) == (
        "api_request",
        "S3 ListObjectsV2 s3://example-billing-bucket/focus/focus-export/data/",
        "success",
    )


def test_listing_accepts_the_lowercase_billing_period_folder_the_focus_export_writes(
    tmp_path: Path,
) -> None:
    # The layout an AWS FOCUS export delivered on 2026-11-24, with the folder in lowercase.
    lowercase_part = DATA_PREFIX + "billing_period=2026-11/focus-export-00001.snappy.parquet"
    s3_client = FakeS3Client(
        {
            lowercase_part: b"november",
            "focus/focus-export/metadata/billing_period=2026-11/focus-export-Manifest.json": b"{}",
        }
    )

    files_by_billing_period = aws_focus.list_export_files(
        s3_client, SETTINGS, ProvenanceRun.start(tmp_path / "events.jsonl")
    )

    assert {
        period: [f.s3_key for f in files] for period, files in files_by_billing_period.items()
    } == {"2026-11": [lowercase_part]}


def test_listing_rejects_an_export_delivered_as_csv(tmp_path: Path) -> None:
    s3_client = FakeS3Client(
        {DATA_PREFIX + "BILLING_PERIOD=2026-11/focus-export-00001.csv.gz": b"csv"}
    )

    with pytest.raises(ValueError, match="set the export's file format to Parquet"):
        aws_focus.list_export_files(
            s3_client, SETTINGS, ProvenanceRun.start(tmp_path / "events.jsonl")
        )


def test_a_failed_listing_is_recorded_and_raised_with_its_cause(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    with pytest.raises(
        RuntimeError, match="Could not list s3://example-billing-bucket/focus/focus-export/data/"
    ) as raised:
        aws_focus.list_export_files(FakeS3Client({}, fail_listing=True), SETTINGS, run)

    assert isinstance(raised.value.__cause__, PermissionError)
    [event] = read_provenance_events(run.events_path)
    assert event.status == "failure"
    assert "AccessDenied" in event.error_message


# --- Downloading and preparing ----------------------------------------------


def test_files_are_landed_unchanged_and_prepared_as_one_csv(
    tmp_path: Path, download_times: list[datetime]
) -> None:
    result, provenance_run = run_download(tmp_path, FakeS3Client(dict(NOVEMBER_OBJECTS)))

    # Landed: each S3 object byte-for-byte, named by provider, billing period and download time.
    download_folder = tmp_path / "raw" / "aws" / "2026-11" / "20261117T180529Z"
    part_1 = download_folder / "aws-focus_2026-11_20261117T180529Z_part-00001.parquet"
    part_2 = download_folder / "aws-focus_2026-11_20261117T180529Z_part-00002.parquet"
    assert part_1.read_bytes() == NOVEMBER_OBJECTS[NOVEMBER_PART_1]
    assert part_2.read_bytes() == NOVEMBER_OBJECTS[NOVEMBER_PART_2]
    download_record = json.loads(
        (download_folder / "aws-focus_2026-11_20261117T180529Z_download.json").read_text()
    )
    assert [f["S3Key"] for f in download_record["Files"]] == [NOVEMBER_PART_1, NOVEMBER_PART_2]
    assert [f["RowCount"] for f in download_record["Files"]] == [2, 1]
    assert (
        download_record["Files"][0]["Sha256"]
        == hashlib.sha256(NOVEMBER_OBJECTS[NOVEMBER_PART_1]).hexdigest()
    )

    # Prepared: one CSV with all three charges, in plain text the loader reads.
    [prepared] = result.prepared_files
    assert (
        prepared.csv_path
        == tmp_path / "prepared" / "aws" / "2026-11" / "aws-focus_2026-11_20261117T180529Z.csv"
    )
    csv_text = prepared.csv_path.read_text(encoding="utf-8")
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert [row["ServiceName"] for row in rows] == [
        "Amazon Bedrock",
        "Amazon S3",
        "Amazon Bedrock",
    ]
    assert [Decimal(row["BilledCost"]) for row in rows] == [
        Decimal("0.01"),
        Decimal("0.02"),
        Decimal("0.03"),
    ]
    assert [row["EffectiveCost"] for row in rows] == ["0.005", "0.015", "0.025"]
    assert [row["Tags"] for row in rows] == [
        '{"team": "ai-platform"}',
        "{}",
        '{"team": "ai-platform"}',
    ]
    assert rows[0]["ChargePeriodStart"] == "2026-11-12T12:00:00Z"
    assert (
        rows[0]["BillingPeriodStart"] == "2026-11-01T00:00:00Z"
    )  # stored without a time zone; read as UTC
    assert rows[0]["x_ServiceCode"] == "Amazon Bedrock"

    # The metadata file has what the loader checks, and the cost totals per currency.
    metadata = json.loads(prepared.metadata_path.read_text())
    assert metadata["FocusVersion"] == FOCUS_VERSION
    assert metadata["RecordCount"] == 3
    assert metadata["SourceSha256"] == hashlib.sha256(prepared.csv_path.read_bytes()).hexdigest()
    assert metadata["SnapshotMode"] == "complete-replacement"
    usd_totals = metadata["CostTotalsByCurrency"]["USD"]
    assert (Decimal(usd_totals["BilledCost"]), Decimal(usd_totals["EffectiveCost"])) == (
        Decimal("0.06"),
        Decimal("0.045"),
    )

    assert (result.billing_periods_found, result.changed_billing_periods) == (
        ["2026-11"],
        ["2026-11"],
    )


def test_provenance_events_trace_listing_downloads_and_preparation(
    tmp_path: Path, download_times: list[datetime]
) -> None:
    _, provenance_run = run_download(tmp_path, FakeS3Client(dict(NOVEMBER_OBJECTS)))

    events = read_provenance_events(provenance_run.events_path)

    assert [event.event_type for event in events] == [
        "api_request",
        "file_download",
        "file_download",
        "transformation",
    ]
    assert {event.run_id for event in events} == {provenance_run.run_id}
    assert {event.status for event in events} == {"success"}
    listing, first_download, second_download, transformation = events
    assert first_download.source == f"s3://example-billing-bucket/{NOVEMBER_PART_1}"
    assert (
        first_download.row_count,
        first_download.billing_period,
        first_download.focus_version,
    ) == (2, "2026-11", "1.2")
    assert transformation.inputs == (first_download.event_id, second_download.event_id)
    assert transformation.row_count == 3


def test_an_unchanged_billing_period_is_skipped_unless_forced(
    tmp_path: Path, download_times: list[datetime]
) -> None:
    s3_client = FakeS3Client(dict(NOVEMBER_OBJECTS))
    run_download(tmp_path, s3_client)

    second_result, _ = run_download(tmp_path, s3_client)
    assert second_result.unchanged_billing_periods == ["2026-11"]
    assert len(s3_client.downloaded_keys) == 2  # only from the first run

    forced_result, _ = run_download(tmp_path, s3_client, force=True)
    assert forced_result.changed_billing_periods == ["2026-11"]
    assert len(s3_client.downloaded_keys) == 4
    assert sorted(p.name for p in (tmp_path / "raw" / "aws" / "2026-11").iterdir()) == [
        "20261117T180529Z",
        "20261117T180729Z",  # the forced download got a folder of its own
    ]


def test_a_rewritten_export_file_is_downloaded_again(
    tmp_path: Path, download_times: list[datetime]
) -> None:
    s3_client = FakeS3Client(dict(NOVEMBER_OBJECTS))
    run_download(tmp_path, s3_client)
    s3_client.objects[NOVEMBER_PART_2] = parquet_bytes(
        [SECOND_BEDROCK_CHARGE, S3_CHARGE]
    )  # AWS refreshed the month

    result, _ = run_download(tmp_path, s3_client)

    assert result.changed_billing_periods == ["2026-11"]
    assert result.prepared_files[0].row_count == 4


def test_a_dry_run_lists_but_downloads_nothing(tmp_path: Path) -> None:
    s3_client = FakeS3Client(dict(NOVEMBER_OBJECTS))

    result, provenance_run = run_download(tmp_path, s3_client, dry_run=True)

    assert result.changed_billing_periods == ["2026-11"]
    assert result.prepared_files == []
    assert s3_client.downloaded_keys == []
    assert not (tmp_path / "raw").exists()
    assert [event.event_type for event in read_provenance_events(provenance_run.events_path)] == [
        "api_request"
    ]


def test_billing_periods_can_be_chosen_and_a_missing_one_is_reported(
    tmp_path: Path, download_times: list[datetime], caplog: pytest.LogCaptureFixture
) -> None:
    s3_client = FakeS3Client({**NOVEMBER_OBJECTS, OCTOBER_PART_1: parquet_bytes([BEDROCK_CHARGE])})

    result, _ = run_download(tmp_path, s3_client, billing_periods={"2026-10", "2026-09"})

    assert result.changed_billing_periods == ["2026-10"]
    assert s3_client.downloaded_keys == [OCTOBER_PART_1]
    assert "The export has no files for billing period 2026-09." in caplog.text


def test_an_incomplete_earlier_download_is_ignored(
    tmp_path: Path, download_times: list[datetime], caplog: pytest.LogCaptureFixture
) -> None:
    incomplete_folder = tmp_path / "raw" / "aws" / "2026-11" / "20261116T000000Z"
    incomplete_folder.mkdir(parents=True)  # a download that stopped before writing its record

    result, _ = run_download(tmp_path, FakeS3Client(dict(NOVEMBER_OBJECTS)))

    assert result.changed_billing_periods == ["2026-11"]
    assert "it has no download record, so that download did not finish" in caplog.text


# --- Failures ---------------------------------------------------------------


def test_a_short_download_fails_and_leaves_no_partial_file(
    tmp_path: Path, download_times: list[datetime]
) -> None:
    s3_client = FakeS3Client(dict(NOVEMBER_OBJECTS), short_bodies={NOVEMBER_PART_2})

    with pytest.raises(
        RuntimeError, match=f"Could not download s3://example-billing-bucket/{NOVEMBER_PART_2}"
    ) as raised:
        run_download(tmp_path, s3_client)

    assert "S3 listed" in str(raised.value.__cause__)
    download_folder = tmp_path / "raw" / "aws" / "2026-11" / "20261117T180529Z"
    assert sorted(p.name for p in download_folder.iterdir()) == [
        "aws-focus_2026-11_20261117T180529Z_part-00001.parquet"
    ]
    assert not (tmp_path / "prepared").exists()


def test_files_with_different_columns_are_not_joined(
    tmp_path: Path, download_times: list[datetime]
) -> None:
    objects = {
        NOVEMBER_PART_1: NOVEMBER_OBJECTS[NOVEMBER_PART_1],
        NOVEMBER_PART_2: parquet_bytes([SECOND_BEDROCK_CHARGE], leave_out="Tags"),
    }

    with pytest.raises(RuntimeError, match="The raw files are kept unchanged") as raised:
        run_download(tmp_path, FakeS3Client(objects))

    assert "has different columns" in str(raised.value.__cause__)
    assert len(list((tmp_path / "raw" / "aws" / "2026-11").rglob("*.parquet"))) == 2
    assert not list((tmp_path / "prepared").rglob("*.csv"))


def test_a_file_failing_the_focus_checks_is_not_prepared(
    tmp_path: Path, download_times: list[datetime]
) -> None:
    objects = {NOVEMBER_PART_1: parquet_bytes([BEDROCK_CHARGE], leave_out="ServiceName")}

    with pytest.raises(RuntimeError, match="Could not prepare billing period 2026-11") as raised:
        run_download(tmp_path, FakeS3Client(objects))

    assert "Missing mandatory FOCUS columns: ServiceName" in str(raised.value.__cause__)
    assert not list((tmp_path / "prepared").rglob("*.csv"))
    transformation = read_provenance_events(tmp_path / "provenance" / "events.jsonl")[-1]
    assert (transformation.event_type, transformation.status) == ("transformation", "failure")


def test_an_empty_service_subcategory_is_prepared_as_a_recorded_aws_gap(
    tmp_path: Path, download_times: list[datetime]
) -> None:
    # The real AWS FOCUS 1.2 export leaves ServiceSubcategory empty on every row.
    charge = {**BEDROCK_CHARGE, "ServiceSubcategory": None}
    objects = {NOVEMBER_PART_1: parquet_bytes([charge])}

    result, _ = run_download(tmp_path, FakeS3Client(objects))

    [prepared] = result.prepared_files
    metadata = json.loads(prepared.metadata_path.read_text(encoding="utf-8"))
    assert metadata["SourceProfile"] == "aws-native-focus-1.2"
    assert metadata["ProviderConformanceWarnings"] == [
        "Native AWS FOCUS value conformance gaps; source values preserved: "
        "ServiceSubcategory is blank"
    ]
    with prepared.csv_path.open(newline="", encoding="utf-8") as csv_file:
        [row] = list(csv.DictReader(csv_file))
    assert row["ServiceSubcategory"] == ""  # kept as AWS delivered it, not filled in


def test_the_aws_profile_accepts_only_the_known_gap() -> None:
    def csv_for(**changes: Any) -> bytes:
        row = {**BEDROCK_CHARGE, **changes}
        return focus_csv_bytes(list(row), [row])

    accepted = validate_focus_data(
        csv_for(ServiceSubcategory=None), "1.2", source_profile=AWS_NATIVE_PROFILE
    )
    strict = validate_focus_data(csv_for(ServiceSubcategory=None), "1.2")
    other_gap = validate_focus_data(
        csv_for(PublisherName=None), "1.2", source_profile=AWS_NATIVE_PROFILE
    )

    assert accepted.ok
    assert not strict.ok
    assert not other_gap.ok  # a gap Google's profile allows is still refused for AWS


# --- Cost totals ----------------------------------------------------------


def test_cost_totals_are_kept_per_currency() -> None:
    rows = [
        {"BillingCurrency": "USD", "BilledCost": "0.01", "EffectiveCost": "0.005"},
        {"BillingCurrency": "EUR", "BilledCost": "0.02", "EffectiveCost": ""},
        {"BillingCurrency": "USD", "BilledCost": 0.03, "EffectiveCost": Decimal("0.025")},
    ]

    assert aws_focus._cost_totals_by_currency(rows) == {
        "USD": {"BilledCost": Decimal("0.04"), "EffectiveCost": Decimal("0.03")},
        "EUR": {"BilledCost": Decimal("0.02"), "EffectiveCost": Decimal("0")},
    }


# --- The command: sunstone billing download aws -----------------------------

# --no-load keeps these tests away from any database; tests of loading add --load, which
# wins because it comes later on the command line.
COMMAND = ["billing", "download", "aws", "--no-load"]
NOVEMBER = ["--billing-period", "2026-11"]
CONFIG_TEXT = """
[aws]
profile = "example-profile"
bucket = "example-billing-bucket"
prefix = "focus"
export_name = "focus-export"
focus_version = "1.2"
"""


@pytest.fixture
def config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A config.toml for the command, with raw and prepared files sent to tmp_path."""
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))
    monkeypatch.setenv("SUNSTONE_PREPARED_DATA_DIR", str(tmp_path / "prepared"))
    path = tmp_path / "config.toml"
    path.write_text(CONFIG_TEXT, encoding="utf-8")
    return path


def use_fake_s3(monkeypatch: pytest.MonkeyPatch, s3_client: FakeS3Client) -> list[str | None]:
    """Make the command use s3_client; returns the AWS profiles it asked for."""
    profiles_asked_for: list[str | None] = []

    def fake_s3_client_for_profile(profile: str | None) -> FakeS3Client:
        profiles_asked_for.append(profile)
        return s3_client

    monkeypatch.setattr(aws_focus, "s3_client_for_profile", fake_s3_client_for_profile)
    return profiles_asked_for


def test_the_command_downloads_prepares_and_prints_the_load_command(
    tmp_path: Path,
    config_path: Path,
    download_times: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profiles_asked_for = use_fake_s3(monkeypatch, FakeS3Client(dict(NOVEMBER_OBJECTS)))

    result = CliRunner().invoke(app, [*COMMAND, *NOVEMBER, "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert profiles_asked_for == ["example-profile"]
    csv_path = tmp_path / "prepared" / "aws" / "2026-11" / "aws-focus_2026-11_20261117T180529Z.csv"
    assert csv_path.exists()
    assert f"Saved billing period 2026-11: {csv_path} (3 rows)" in result.stdout
    # The file name is enough: the metadata file records the rest.
    assert f"sunstone billing load '{csv_path}'\n" in result.stdout
    metadata = json.loads(Path(f"{csv_path}.metadata.json").read_text(encoding="utf-8"))
    assert metadata["SourceSystem"] == "aws-focus:example-billing-bucket/focus-export"
    assert metadata["SnapshotKey"] == "billing-month:2026-11"
    assert metadata["FocusVersion"] == "1.2"


def record_loads(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace the database load with a recorder; returns the loads it received."""
    from contextlib import contextmanager

    from sunstone import cli

    loads: list[dict[str, Any]] = []

    @contextmanager
    def no_database() -> Iterator[object]:
        yield object()

    def recorded_load(conn: object, path: Path, **options: Any) -> int:
        loads.append({"path": path, **options})
        return 3

    monkeypatch.setattr(cli, "connection", no_database)
    monkeypatch.setattr(cli, "ingest_focus", recorded_load)
    return loads


def test_load_downloads_and_loads_the_month_in_one_command(
    tmp_path: Path,
    config_path: Path,
    download_times: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client(dict(NOVEMBER_OBJECTS)))
    loads = record_loads(monkeypatch)

    result = CliRunner().invoke(app, [*COMMAND, *NOVEMBER, "--load", "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    csv_path = tmp_path / "prepared" / "aws" / "2026-11" / "aws-focus_2026-11_20261117T180529Z.csv"
    [load] = loads
    assert load["path"] == csv_path
    assert load["version"] == "1.2"
    assert load["source_system"] == "aws-focus:example-billing-bucket/focus-export"
    assert load["snapshot_key"] == "billing-month:2026-11"
    assert load["metadata_path"] == Path(f"{csv_path}.metadata.json")
    assert "Ingested 3 FOCUS 1.2" in result.stdout
    assert "sunstone billing load" not in result.stdout  # it loaded instead of printing


def test_load_with_an_unchanged_month_loads_its_most_recent_file_again(
    tmp_path: Path,
    config_path: Path,
    download_times: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client(dict(NOVEMBER_OBJECTS)))
    CliRunner().invoke(app, [*COMMAND, *NOVEMBER, "--config", str(config_path)])
    loads = record_loads(monkeypatch)

    result = CliRunner().invoke(app, [*COMMAND, *NOVEMBER, "--load", "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert "is unchanged since the last download" in result.stdout
    [load] = loads
    assert load["path"].name == "aws-focus_2026-11_20261117T180529Z.csv"


def test_loading_is_the_default_and_a_dry_run_never_loads(
    config_path: Path, download_times: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client(dict(NOVEMBER_OBJECTS)))
    loads = record_loads(monkeypatch)
    default = ["billing", "download", "aws", *NOVEMBER, "--config", str(config_path)]

    dry_run = CliRunner().invoke(app, [*default, "--dry-run"])
    assert dry_run.exit_code == 0, dry_run.output
    assert loads == []

    result = CliRunner().invoke(app, default)
    assert result.exit_code == 0, result.output
    assert len(loads) == 1  # no --load needed


def test_the_command_reports_an_unchanged_billing_period(
    config_path: Path, download_times: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client(dict(NOVEMBER_OBJECTS)))
    CliRunner().invoke(app, [*COMMAND, *NOVEMBER, "--config", str(config_path)])

    result = CliRunner().invoke(app, [*COMMAND, *NOVEMBER, "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert "Billing period 2026-11 is unchanged since the last download" in result.stdout
    assert "sunstone billing load" not in result.stdout


def test_a_dry_run_command_prints_what_it_would_download(
    tmp_path: Path, config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client(dict(NOVEMBER_OBJECTS)))

    result = CliRunner().invoke(
        app, [*COMMAND, *NOVEMBER, "--config", str(config_path), "--dry-run"]
    )

    assert result.exit_code == 0, result.output
    assert "Dry run: would download billing period 2026-11" in result.stdout
    assert not (tmp_path / "raw").exists()


def test_the_command_exits_with_2_when_the_export_has_no_files_yet(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client({}))

    result = CliRunner().invoke(app, [*COMMAND, *NOVEMBER, "--config", str(config_path)])

    assert result.exit_code == 2
    assert "No AWS FOCUS export files for billing period 2026-11 yet." in result.stdout


def test_the_command_exits_with_1_and_logs_the_cause_when_listing_fails(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client({}, fail_listing=True))

    result = CliRunner().invoke(app, [*COMMAND, *NOVEMBER, "--config", str(config_path)])

    assert result.exit_code == 1
    assert "Downloading the AWS FOCUS export failed." in result.stderr
    assert "PermissionError: AccessDenied" in result.stderr  # the original error's stack trace


def test_the_command_refuses_an_invalid_billing_period(config_path: Path) -> None:
    result = CliRunner().invoke(
        app, [*COMMAND, "--config", str(config_path), "--billing-period", "2026-13"]
    )

    assert result.exit_code == 2
    # Typer draws the error inside a box, wraps it, and in GitHub Actions adds colour
    # codes, so compare the words with colour codes and box-drawing characters removed.
    without_colour = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    message_words = " ".join(re.sub(r"[─-╿]", " ", without_colour).split())
    assert "'2026-13' is not a billing month in the form YYYY-MM" in message_words


def test_the_command_downloads_the_current_month_by_default(
    tmp_path: Path,
    config_path: Path,
    download_times: list[datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client(dict(NOVEMBER_OBJECTS)))
    monkeypatch.setattr("sunstone.cli.current_billing_period", lambda: "2026-11")

    result = CliRunner().invoke(app, [*COMMAND, "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert "Saved billing period 2026-11" in result.stdout


def test_the_command_downloads_only_the_requested_month(
    config_path: Path, download_times: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    use_fake_s3(monkeypatch, FakeS3Client(dict(NOVEMBER_OBJECTS)))

    result = CliRunner().invoke(
        app, [*COMMAND, "--billing-period", "2026-10", "--config", str(config_path)]
    )

    assert result.exit_code == 2
    assert "No AWS FOCUS export files for billing period 2026-10 yet." in result.stdout
