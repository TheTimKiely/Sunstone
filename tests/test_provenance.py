"""Recording provenance events to the append-only events file."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from sunstone.provenance import ProvenanceEvent, ProvenanceRun, read_provenance_events

EXAMPLE_SOURCE = "s3://example-billing-bucket/focus/focus-export/data/BILLING_PERIOD=2026-10/focus-export-00001.parquet"
EXAMPLE_DESTINATION = "data/raw/aws/2026-10/aws-focus_2026-10_20261117T180529Z_part-00001.parquet"

# The fields CLAUDE.md requires, in the order it lists them.
CLAUDE_MD_FIELDS = [
    "event_id",
    "run_id",
    "event_time_utc",
    "event_type",
    "provider",
    "source",
    "request_parameters",
    "destination",
    "row_count",
    "size_bytes",
    "sha256",
    "focus_version",
    "billing_period",
    "duration_seconds",
    "status",
    "error_message",
    "inputs",
]


def record_example_download(run: ProvenanceRun) -> ProvenanceEvent:
    return run.record_event(
        event_type="file_download",
        provider="aws",
        source=EXAMPLE_SOURCE,
        status="success",
        request_parameters={"billing_period": "2026-10"},
        destination=EXAMPLE_DESTINATION,
        row_count=3,
        size_bytes=2048,
        sha256="0" * 64,
        focus_version="1.2",
        billing_period="2026-10",
        duration_seconds=1.23456,
    )


def test_an_event_is_written_as_one_json_line_with_every_field(tmp_path: Path) -> None:
    events_path = tmp_path / "provenance" / "events.jsonl"  # the folder does not exist yet
    run = ProvenanceRun.start(events_path)

    record_example_download(run)

    lines = events_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    written = json.loads(lines[0])
    assert list(written) == CLAUDE_MD_FIELDS
    assert written["run_id"] == run.run_id
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", written["event_time_utc"])
    assert written["source"] == EXAMPLE_SOURCE
    assert written["destination"] == EXAMPLE_DESTINATION
    assert written["row_count"] == 3
    assert written["duration_seconds"] == 1.235  # rounded to milliseconds
    assert written["error_message"] is None
    assert written["inputs"] == []


def test_events_are_appended_and_earlier_lines_are_kept(tmp_path: Path) -> None:
    events_path = tmp_path / "events.jsonl"
    earlier_line = '{"event_id": "from-an-earlier-run"}\n'
    events_path.write_text(earlier_line, encoding="utf-8")
    run = ProvenanceRun.start(events_path)

    record_example_download(run)
    record_example_download(run)

    lines = events_path.read_text(encoding="utf-8").splitlines(keepends=True)
    assert len(lines) == 3
    assert lines[0] == earlier_line


def test_events_in_one_run_share_its_run_id_and_have_their_own_event_ids(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    first = record_example_download(run)
    second = record_example_download(run)

    assert first.run_id == second.run_id == run.run_id
    assert first.event_id != second.event_id


def test_each_run_gets_a_readable_run_id_of_its_own(tmp_path: Path) -> None:
    first_run = ProvenanceRun.start(tmp_path / "events.jsonl")
    second_run = ProvenanceRun.start(tmp_path / "events.jsonl")

    assert re.fullmatch(r"\d{8}T\d{6}Z-[0-9a-f]{8}", first_run.run_id)
    assert first_run.run_id != second_run.run_id


def test_a_transformation_lists_its_inputs_and_reads_back_unchanged(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    download = record_example_download(run)

    transformation = run.record_event(
        event_type="transformation",
        provider="aws",
        source=EXAMPLE_DESTINATION,
        status="success",
        destination="data/prepared/aws/aws-focus_2026-10_20261117T180529Z.csv",
        row_count=3,
        billing_period="2026-10",
        inputs=[download.event_id],
    )

    assert read_provenance_events(run.events_path) == [download, transformation]


def test_a_failure_records_its_error_message(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    event = run.record_event(
        event_type="api_request",
        provider="aws",
        source="s3:ListObjectsV2 s3://example-billing-bucket/focus/focus-export/data/",
        status="failure",
        error_message="AccessDenied: not authorized to perform s3:ListBucket",
    )

    assert read_provenance_events(run.events_path) == [event]


@pytest.mark.parametrize(
    ("changed_field", "expected_message"),
    [
        pytest.param(
            {"event_type": "download"}, "event_type must be one of", id="unknown event type"
        ),
        pytest.param({"provider": "azure"}, "provider must be one of", id="unknown provider"),
        pytest.param({"status": "ok"}, "status must be one of", id="unknown status"),
        pytest.param(
            {"billing_period": "2026-13"},
            "billing_period must be a month",
            id="bad billing period",
        ),
        pytest.param({"status": "failure"}, "needs an error_message", id="failure without error"),
        pytest.param(
            {"error_message": "oops"}, "must not have an error_message", id="success with error"
        ),
    ],
)
def test_invalid_events_are_rejected_and_not_written(
    tmp_path: Path, changed_field: dict[str, str], expected_message: str
) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    fields = {
        "event_type": "file_download",
        "provider": "aws",
        "source": EXAMPLE_SOURCE,
        "status": "success",
    }

    with pytest.raises(ValueError, match=expected_message):
        run.record_event(**(fields | changed_field))

    assert not run.events_path.exists()


def test_generated_files_are_recorded_with_sunstone_as_the_provider(tmp_path: Path) -> None:
    run = ProvenanceRun.start(tmp_path / "events.jsonl")

    event = run.record_event(
        event_type="file_generation",
        provider="sunstone",
        source="sunstone example generate (seed 20261122)",
        destination="data/raw/synthetic/tasks.csv",
        status="success",
        row_count=7662,
    )

    assert (event.event_type, event.provider) == ("file_generation", "sunstone")


class RecordingConnection:
    """Records inserts; an event ID seen before is not inserted again, like ON CONFLICT."""

    def __init__(self) -> None:
        self.event_ids: set[str] = set()
        self.committed = False

    def execute(self, statement: str, fields: dict):
        is_new = fields["event_id"] not in self.event_ids
        self.event_ids.add(fields["event_id"])
        return type("Result", (), {"rowcount": 1 if is_new else 0})()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass


def test_loading_the_events_file_again_adds_only_new_events(tmp_path: Path) -> None:
    from sunstone.provenance import load_provenance_events

    events_path = tmp_path / "events.jsonl"
    run = ProvenanceRun.start(events_path)
    for _ in range(2):
        run.record_event(event_type="api_request", provider="aws", source="S3", status="success")
    conn = RecordingConnection()

    assert load_provenance_events(conn, events_path) == (2, 2)
    run.record_event(event_type="file_load", provider="aws", source="f.csv", status="success")
    assert load_provenance_events(conn, events_path) == (3, 1)
    assert conn.committed
