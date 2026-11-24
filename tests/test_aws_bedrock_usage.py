"""Amazon Bedrock usage metrics from CloudWatch, tested with a fake client: nothing calls AWS."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from sunstone import cli, provider_usage
from sunstone.config import load_aws_usage_settings
from sunstone.provenance import ProvenanceRun, read_provenance_events
from sunstone.usage import aws_bedrock_metrics as bedrock

NOW = datetime(2026, 11, 24, 18, 25, tzinfo=UTC)
HAIKU = "anthropic.claude-3-haiku-20240307-v1:0"


def listed_metric(name: str, **dimensions: str) -> dict[str, Any]:
    return {
        "Namespace": "AWS/Bedrock",
        "MetricName": name,
        "Dimensions": [{"Name": key, "Value": value} for key, value in dimensions.items()],
    }


class FakePaginator:
    def __init__(self, pages: list[dict[str, Any]]):
        self.pages = pages

    def paginate(self, **options: Any):
        return iter(self.pages)


class FakeCloudWatch:
    """Answers ListMetrics and GetMetricData the way CloudWatch does, from fixed data."""

    def __init__(self, metrics: list[dict[str, Any]], refuse: bool = False):
        self.metrics = metrics
        self.refuse = refuse
        self.requests: list[dict[str, Any]] = []

    def get_paginator(self, name: str) -> FakePaginator:
        if self.refuse:
            raise PermissionError("AccessDenied: not authorized to perform cloudwatch:ListMetrics")
        return FakePaginator([{"Metrics": self.metrics}])

    def get_metric_data(self, **request: Any) -> dict[str, Any]:
        self.requests.append(request)
        hour = datetime(2026, 11, 24, 17, tzinfo=UTC)
        values = {"Invocations": 11.0, "InputTokenCount": 2420.0, "OutputTokenCount": 1100.0}
        return {
            "MetricDataResults": [
                {
                    "Id": query["Id"],
                    "Label": query["MetricStat"]["Metric"]["MetricName"],
                    "Timestamps": [hour],
                    "Values": [values.get(query["MetricStat"]["Metric"]["MetricName"], 0.0)],
                    "StatusCode": "Complete",
                }
                for query in request["MetricDataQueries"]
            ]
        }


HAIKU_METRICS = [
    listed_metric("Invocations", ModelId=HAIKU),
    listed_metric("InputTokenCount", ModelId=HAIKU),
    listed_metric("OutputTokenCount", ModelId=HAIKU),
    listed_metric("InvocationLatency", ModelId=HAIKU),  # an average, not summed: left out
    listed_metric("Invocations"),  # the all-models total: left out
]


def download(tmp_path: Path, client: FakeCloudWatch, **options: Any) -> bedrock.UsageDownload:
    return bedrock.download_bedrock_usage(
        {"us-east-2": client},
        ProvenanceRun.start(tmp_path / "events.jsonl"),
        tmp_path / "raw",
        "2026-11",
        NOW,
        **options,
    )


# --- The month window ----------------------------------------------------------------------


def test_a_past_month_is_read_in_full_and_the_current_month_up_to_the_last_full_hour():
    assert bedrock.month_window("2026-10", NOW) == (
        datetime(2026, 10, 1, tzinfo=UTC),
        datetime(2026, 11, 1, tzinfo=UTC),
    )
    assert bedrock.month_window("2026-11", NOW) == (
        datetime(2026, 11, 1, tzinfo=UTC),
        datetime(2026, 11, 24, 18, tzinfo=UTC),
    )
    with pytest.raises(ValueError, match="has not started"):
        bedrock.month_window("2026-12", NOW)


# --- Finding, reading and saving -----------------------------------------------------------


def test_only_summed_per_model_metrics_are_read(tmp_path):
    result = download(tmp_path, FakeCloudWatch(HAIKU_METRICS), dry_run=True)

    assert sorted(query.metric_name for query in result.queries) == [
        "InputTokenCount",
        "Invocations",
        "OutputTokenCount",
    ]
    assert {query.model_id for query in result.queries} == {HAIKU}


def test_a_dry_run_reads_no_data_and_saves_nothing(tmp_path):
    client = FakeCloudWatch(HAIKU_METRICS)

    result = download(tmp_path, client, dry_run=True)

    assert result.json_path is None
    assert client.requests == []
    assert not (tmp_path / "raw").exists()


def test_the_download_is_saved_with_metadata_and_provenance(tmp_path):
    client = FakeCloudWatch(HAIKU_METRICS)

    result = download(tmp_path, client)

    assert result.json_path.parent == tmp_path / "raw" / "aws-cloudwatch" / "2026-11"
    assert result.json_path.name == "aws-bedrock-metrics_2026-11_20261124T182500Z.json"
    [request] = client.requests
    assert request["EndTime"] == datetime(2026, 11, 24, 18, tzinfo=UTC)
    metadata = json.loads(result.metadata_path.read_text(encoding="utf-8"))
    assert metadata["SourceSystem"] == "aws-cloudwatch:AWS/Bedrock"
    assert metadata["SnapshotKey"] == "billing-month:2026-11"
    assert metadata["RecordCount"] == result.data_point_count == 3
    events = read_provenance_events(tmp_path / "events.jsonl")
    assert [event.event_type for event in events] == [
        "api_request",
        "api_request",
        "file_download",
    ]
    assert events[-1].sha256 == metadata["SourceSha256"]


def test_a_refused_permission_names_the_permissions_needed(tmp_path):
    with pytest.raises(RuntimeError, match="cloudwatch:ListMetrics and cloudwatch:GetMetricData"):
        download(tmp_path, FakeCloudWatch([], refuse=True))

    [event] = read_provenance_events(tmp_path / "events.jsonl")
    assert (event.event_type, event.status) == ("api_request", "failure")


def test_each_data_point_becomes_one_hourly_row(tmp_path):
    result = download(tmp_path, FakeCloudWatch(HAIKU_METRICS))

    rows = bedrock.usage_rows(json.loads(result.json_path.read_text(encoding="utf-8")))

    input_tokens = next(row for row in rows if row["metric_name"] == "InputTokenCount")
    assert input_tokens["metric_unit"] == "Tokens"
    assert input_tokens["metric_value"] == Decimal("2420.0")
    assert input_tokens["period_end"] - input_tokens["period_start"] == timedelta(hours=1)
    assert {row["model_id"] for row in rows} == {HAIKU}


# --- Loading -------------------------------------------------------------------------------


class FakeCursor:
    def __init__(self, connection: FakeConnection):
        self.connection = connection

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def executemany(self, statement: str, rows: list[dict[str, Any]]) -> None:
        self.connection.inserted_rows.extend(rows)


class FakeConnection:
    autocommit = False

    def __init__(self) -> None:
        self.statements: list[tuple[str, Any]] = []
        self.inserted_rows: list[dict[str, Any]] = []
        self.committed = False

    def execute(self, statement: str, parameters: Any = None) -> None:
        self.statements.append((statement, parameters))

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass


def test_loading_replaces_the_months_earlier_rows(tmp_path):
    result = download(tmp_path, FakeCloudWatch(HAIKU_METRICS))
    conn = FakeConnection()

    count = provider_usage.ingest_provider_usage_metrics(
        conn, result.json_path, result.metadata_path
    )

    assert count == 3 and conn.committed
    batch, delete = conn.statements
    assert batch[1]["domain"] == "provider_usage_metric"
    assert "DELETE FROM sunstone.provider_usage_metric" in delete[0]
    assert delete[1] == ("aws-cloudwatch:AWS/Bedrock", "2026-11", ["us-east-2"])
    assert {row["ingestion_batch_id"] for row in conn.inserted_rows} == {
        batch[1]["ingestion_batch_id"]
    }


def test_a_changed_file_is_not_loaded(tmp_path):
    result = download(tmp_path, FakeCloudWatch(HAIKU_METRICS))
    result.json_path.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="SourceSha256"):
        provider_usage.ingest_provider_usage_metrics(
            FakeConnection(), result.json_path, result.metadata_path
        )


# --- Settings and the command --------------------------------------------------------------


def write_config(tmp_path: Path, regions: str = '["us-east-2"]') -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        '[aws]\nprofile = ""\nbucket = "b"\nprefix = "p"\nexport_name = "e"\n'
        'focus_version = "1.2"\n'
        f"[aws_usage]\nregions = {regions}\n",
        encoding="utf-8",
    )
    return config


def test_the_regions_must_be_a_list_of_names(tmp_path):
    assert load_aws_usage_settings(write_config(tmp_path)).regions == ("us-east-2",)
    with pytest.raises(ValueError, match="regions must list"):
        load_aws_usage_settings(write_config(tmp_path, regions="[]"))


def use_fake_cloudwatch(monkeypatch, client: FakeCloudWatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))
    monkeypatch.setattr(
        bedrock, "cloudwatch_clients", lambda profile, regions: {"us-east-2": client}
    )


def test_the_command_lists_the_models_in_a_dry_run(tmp_path, monkeypatch):
    use_fake_cloudwatch(monkeypatch, FakeCloudWatch(HAIKU_METRICS), tmp_path)

    result = CliRunner().invoke(
        cli.app,
        [
            "usage",
            "download",
            "aws",
            "--billing-period",
            "2026-11",
            "--dry-run",
            "--config",
            str(write_config(tmp_path)),
        ],
    )

    assert result.exit_code == 0, result.output
    assert f"us-east-2  {HAIKU}" in result.output


def test_the_command_exits_2_when_there_are_no_bedrock_metrics(tmp_path, monkeypatch):
    use_fake_cloudwatch(monkeypatch, FakeCloudWatch([]), tmp_path)

    result = CliRunner().invoke(
        cli.app,
        [
            "usage",
            "download",
            "aws",
            "--billing-period",
            "2026-11",
            "--config",
            str(write_config(tmp_path)),
        ],
    )

    assert result.exit_code == 2
    assert "No Amazon Bedrock usage metrics in us-east-2" in result.output


def test_the_command_loads_with_load_and_records_a_file_load_event(tmp_path, monkeypatch):
    use_fake_cloudwatch(monkeypatch, FakeCloudWatch(HAIKU_METRICS), tmp_path)

    @contextmanager
    def fake_database():
        yield FakeConnection()

    monkeypatch.setattr(cli, "connection", fake_database)

    result = CliRunner().invoke(
        cli.app,
        [
            "usage",
            "download",
            "aws",
            "--billing-period",
            "2026-11",
            "--load",
            "--config",
            str(write_config(tmp_path)),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Loaded 3 hourly usage rows into sunstone.provider_usage_metric" in result.output
