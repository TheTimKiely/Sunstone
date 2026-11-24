"""The file_load provenance event that links loaded rows back to the file that was loaded."""

from __future__ import annotations

import hashlib
import logging
from contextlib import contextmanager
from pathlib import Path

from typer.testing import CliRunner

from sunstone import cli
from sunstone.provenance import ProvenanceRun, read_provenance_events, record_file_load
from sunstone.provider_billing import billing_period_of_snapshot_key, destination_table

AWS_SOURCE_SYSTEM = "aws-focus:example-bucket/example-export"


def write_prepared_file(directory: Path) -> tuple[Path, str]:
    csv_path = directory / "aws-focus_2026-10_20261101T000000Z.csv"
    csv_path.write_bytes(b"BilledCost\n1.00\n")
    return csv_path, hashlib.sha256(csv_path.read_bytes()).hexdigest()


def record_load(run: ProvenanceRun, csv_path: Path, **overrides):
    arguments = {
        "source_path": csv_path,
        "destination_table": "sunstone.fact_cost",
        "source_system": AWS_SOURCE_SYSTEM,
        "snapshot_key": "billing-month:2026-10",
        "dataset": "cost_and_usage",
        "focus_version": "1.2",
        "billing_period": "2026-10",
        "row_count": 1,
        "duration_seconds": 0.5,
    }
    return record_file_load(run, **{**arguments, **overrides})


def test_a_load_is_linked_to_the_transformation_that_wrote_the_file(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    csv_path, sha256 = write_prepared_file(tmp_path)
    transformation = run.record_event(
        event_type="transformation",
        provider="aws",
        source="data/raw/aws/2026-10",
        destination=str(csv_path),
        status="success",
        sha256=sha256,
    )

    load = record_load(run, csv_path)

    assert load is not None
    assert (load.event_type, load.provider, load.status) == ("file_load", "aws", "success")
    assert (load.source, load.destination) == (str(csv_path), "sunstone.fact_cost")
    assert (load.row_count, load.size_bytes, load.sha256) == (1, 16, sha256)
    assert load.billing_period == "2026-10"
    assert load.request_parameters["SnapshotKey"] == "billing-month:2026-10"
    assert load.inputs == (transformation.event_id,)
    assert read_provenance_events(tmp_path / "events.jsonl")[-1] == load


def test_a_changed_file_is_not_linked_to_the_event_that_wrote_the_earlier_version(
    tmp_path: Path, caplog
) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    csv_path, _ = write_prepared_file(tmp_path)
    run.record_event(
        event_type="transformation",
        provider="aws",
        source="data/raw/aws/2026-10",
        destination=str(csv_path),
        status="success",
        sha256="0" * 64,  # the SHA-256 of an earlier version of the file
    )

    with caplog.at_level(logging.WARNING, logger="sunstone.provenance"):
        load = record_load(run, csv_path)

    assert load is not None and load.inputs == ()
    assert "lineage starts at this load" in caplog.text


def test_a_failed_load_records_the_error(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    csv_path, _ = write_prepared_file(tmp_path)

    load = record_load(run, csv_path, row_count=None, error=ValueError("Empty snapshot"))

    assert load is not None
    assert load.status == "failure"
    assert load.error_message == "ValueError: Empty snapshot"
    assert load.row_count is None


def test_a_source_system_with_no_provider_records_nothing_and_warns(
    tmp_path: Path, caplog
) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    csv_path, _ = write_prepared_file(tmp_path)

    with caplog.at_level(logging.WARNING, logger="sunstone.provenance"):
        load = record_load(run, csv_path, source_system="test")

    assert load is None
    assert not (tmp_path / "events.jsonl").exists()
    assert "is not an AWS or Google Cloud FOCUS export" in caplog.text


def test_billing_period_and_table_come_from_the_snapshot_key_and_dataset() -> None:
    assert billing_period_of_snapshot_key("billing-month:2026-10") == "2026-10"
    assert billing_period_of_snapshot_key("2026-10") is None
    assert destination_table("cost_and_usage") == "sunstone.fact_cost"


def test_billing_load_records_a_file_load_event(tmp_path: Path, monkeypatch) -> None:
    events_path = tmp_path / "events.jsonl"
    monkeypatch.setenv("SUNSTONE_PROVENANCE_EVENTS_PATH", str(events_path))
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(tmp_path / "logs"))
    csv_path, _ = write_prepared_file(tmp_path)

    @contextmanager
    def no_database():
        yield object()

    monkeypatch.setattr(cli, "connection", no_database)
    monkeypatch.setattr(cli, "ingest_focus", lambda *args, **kwargs: 1)
    command = [
        "billing",
        "load",
        str(csv_path),
        "--focus-version",
        "1.2",
        "--source-system",
        AWS_SOURCE_SYSTEM,
        "--snapshot-key",
        "billing-month:2026-10",
    ]

    result = CliRunner().invoke(cli.app, command)

    assert result.exit_code == 0, result.output
    [load] = read_provenance_events(events_path)
    assert (load.event_type, load.status, load.row_count) == ("file_load", "success", 1)

    def failing_load(*args, **kwargs):
        raise ValueError("Metadata RecordCount does not match the imported file")

    monkeypatch.setattr(cli, "ingest_focus", failing_load)
    result = CliRunner().invoke(cli.app, command)

    assert result.exit_code == 1
    failed = read_provenance_events(events_path)[-1]
    assert failed.status == "failure"
    assert "RecordCount does not match" in failed.error_message


def test_billing_load_needs_only_the_file_when_its_metadata_records_the_rest(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("SUNSTONE_PROVENANCE_EVENTS_PATH", str(tmp_path / "events.jsonl"))
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(tmp_path / "logs"))
    csv_path, _ = write_prepared_file(tmp_path)
    metadata_path = tmp_path / (csv_path.name + ".metadata.json")
    metadata_path.write_text(
        '{"FocusVersion": "1.2", "SourceSystem": "' + AWS_SOURCE_SYSTEM + '", '
        '"SnapshotKey": "billing-month:2026-10"}',
        encoding="utf-8",
    )
    loads = []

    @contextmanager
    def no_database():
        yield object()

    def recorded_load(conn, path, **options):
        loads.append(options)
        return 1

    monkeypatch.setattr(cli, "connection", no_database)
    monkeypatch.setattr(cli, "ingest_focus", recorded_load)

    result = CliRunner().invoke(cli.app, ["billing", "load", str(csv_path)])

    assert result.exit_code == 0, result.output
    [load] = loads
    assert load["version"] == "1.2"
    assert load["source_system"] == AWS_SOURCE_SYSTEM
    assert load["snapshot_key"] == "billing-month:2026-10"
    assert load["metadata_path"] == metadata_path
