"""Dashboard reads are bounded, truthful, and do not implicitly call GCP."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from workloads.dashboard import data


def test_discovery_retains_corrupt_runs_and_orders_valid_runs(tmp_path):
    for name, value in (
        (
            "r20260101",
            {"run_id": "older", "status": "complete", "started_at": "2026-01-01T00:00:00Z"},
        ),
        (
            "r20260102",
            {"run_id": "newer", "status": "running", "started_at": "2026-01-02T00:00:00Z"},
        ),
    ):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "manifest.json").write_text(json.dumps(value), encoding="utf-8")
    bad = tmp_path / "r20260103"
    bad.mkdir()
    (bad / "manifest.json").write_text('{"incomplete":', encoding="utf-8")
    (tmp_path / "not-a-run").mkdir()
    runs = data.discover_runs(tmp_path)
    assert {run.run_id for run in runs} == {"older", "newer", "r20260103"}
    assert [run.run_id for run in runs if not run.error] == ["newer", "older"]
    broken = next(run for run in runs if run.error)
    assert broken.status == "unreadable"
    assert "Could not read manifest" in broken.error
    assert data.discover_runs(tmp_path / "missing") == []


def test_invalid_manifest_structure_is_readable_error(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text("[1,2]", encoding="utf-8")
    assert data.load_run(tmp_path).error
    path.write_text('{"requests": null}', encoding="utf-8")
    assert data.load_run(tmp_path).error
    path.write_text("{}", encoding="utf-8")
    run = data.load_run(tmp_path)
    assert run.status == "unknown"
    assert run.run_id == tmp_path.name


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "nested/../../outside.txt",
        "..\\outside.txt",
        "/outside.txt",
        "C:\\outside.txt",
    ],
)
def test_artifact_paths_cannot_escape_run(tmp_path, path):
    with pytest.raises(ValueError):
        data.read_artifact(tmp_path, path)


def test_artifact_reads_are_bounded_and_binary_exact(tmp_path):
    (tmp_path / "input.txt").write_bytes(b"\xef\xbb\xbfexample\r\n")
    assert data.read_artifact(tmp_path, "input.txt") == b"\xef\xbb\xbfexample\r\n"
    with pytest.raises(ValueError, match="preview limit"):
        data.read_artifact(tmp_path, "input.txt", max_bytes=2)


def test_symlink_cannot_escape_artifact_root(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    target = tmp_path / "private.txt"
    target.write_text("outside", encoding="utf-8")
    try:
        (run / "linked.txt").symlink_to(target)
    except OSError:
        pytest.skip("Host does not permit creating test symlinks")
    with pytest.raises(ValueError, match="outside"):
        data.read_artifact(run, "linked.txt")


def test_metrics_preserve_unknowns_and_separate_model_success_from_run_failure():
    manifest = {
        "status": "failed",
        "started_at": "2026-11-13T14:00:00Z",
        "finished_at": "2026-11-13T14:00:03Z",
        "requests": [
            {
                "inference_attempted": True,
                "successful": True,
                "input_tokens": 100,
                "output_tokens": 20,
                "latency_ms": 250,
            },
            {
                "inference_attempted": True,
                "successful": False,
                "latency_ms": 750,
                "error_code": "ClientError",
            },
            {"inference_attempted": False, "successful": False},
        ],
        "storage_objects": [{"bytes": 50, "downloaded_bytes": 50}, {"bytes": 25}],
    }
    result = data.metrics(manifest)
    assert result["run_status"] == "failed"
    assert result["task_count"] == 3
    assert result["inference_attempts"] == 2
    assert result["successful_calls"] == result["failed_calls"] == result["pending_tasks"] == 1
    assert result["input_tokens"] == 100
    assert result["input_tokens_known"] == result["input_tokens_unknown"] == 1
    assert result["avg_latency_ms"] == 500
    assert result["uploaded_bytes"] == 75
    assert result["downloaded_bytes"] == 50
    assert result["elapsed_seconds"] == 3


def test_running_inference_does_not_count_as_failed_or_successful():
    requests = [
        {"inference_attempted": False, "successful": False, "status": "running"},
        {
            "inference_attempted": True,
            "successful": False,
            "status": "running",
            "stages": [{"name": "gemini", "status": "running"}],
        },
        {
            "inference_attempted": True,
            "successful": False,
            "status": "failed",
            "stages": [{"name": "gemini", "status": "failed"}],
        },
        {
            "inference_attempted": True,
            "successful": True,
            "status": "failed",
            "error_code": "PublishError",
            "stages": [
                {"name": "gemini", "status": "complete"},
                {"name": "pubsub", "status": "failed"},
            ],
        },
    ]
    result = data.metrics({"status": "running", "requests": requests})
    assert result["task_count"] == 4
    assert result["inference_attempts"] == 3
    assert result["successful_calls"] == result["failed_calls"] == result["pending_tasks"] == 1


def test_legacy_incomplete_and_completed_unsuccessful_attempts_are_distinguished():
    result = data.metrics(
        {
            "requests": [
                {"inference_attempted": True, "successful": False},
                {"successful": False, "latency_ms": 12, "completed_at": "2026-11-13T14:00:03Z"},
            ]
        }
    )
    assert result["inference_attempts"] == 2
    assert result["failed_calls"] == 1


def test_absent_metrics_do_not_turn_into_zero_usage():
    result = data.metrics(
        {"requests": [{"latency_ms": 12, "successful": False}], "storage_objects": None}
    )
    assert result["input_tokens"] is None
    assert result["output_tokens"] is None
    assert result["uploaded_bytes"] is None
    assert result["elapsed_seconds"] is None
    assert result["input_tokens_unknown"] == 1
    assert data.metrics({})["avg_latency_ms"] is None


def test_invalid_metric_observations_stay_unknown():
    result = data.metrics(
        {
            "requests": [
                {
                    "inference_attempted": True,
                    "input_tokens": -1,
                    "output_tokens": True,
                    "latency_ms": float("nan"),
                }
            ],
            "started_at": "2026-01-01",
            "finished_at": "2026-01-02",
        }
    )
    assert result["input_tokens"] is result["output_tokens"] is result["avg_latency_ms"] is None
    assert result["elapsed_seconds"] is None


@pytest.fixture
def manifest():
    return {
        "project": "test-sunstone-project",
        "run_id": "r20261113t140000z-test",
        "bigquery_location": "EU",
        "bigquery_table": "test-sunstone-project.observed_usage.lab_ai_requests_v1",
        "started_at": "2026-11-13T14:00:00Z",
        "bigquery_jobs": [{"kind": "load", "job_id": "load_123"}],
    }


def test_console_links_are_encoded_and_do_not_call_cloud(manifest):
    links = data.console_links(
        manifest, {"input_object": {"uri": "gs://test-bucket/path/a file.txt"}}
    )
    assert "t=lab_ai_requests_v1" in links["BigQuery table"]
    assert "j=bq%3AEU%3Aload_123" in links["BigQuery load 1"]
    assert "a%20file.txt" in links["Input object"]
    assert data.console_links({"project": "bad?project"}) == {}


def test_explicit_cloud_storage_read_is_bounded_and_records_actual_bytes(monkeypatch):
    storage = pytest.importorskip("google.cloud.storage")
    client = MagicMock()
    blob = client.bucket.return_value.blob.return_value
    blob.generation = 123
    blob.download_as_bytes.return_value = b"actual object content"
    constructor = Mock(
        return_value=MagicMock(
            __enter__=Mock(return_value=client), __exit__=Mock(return_value=False)
        )
    )
    monkeypatch.setattr(storage, "Client", constructor)
    result = data.fetch_gcs_object("gs://test-bucket/input.txt", generation="123", max_bytes=100)
    assert result["text"] == "actual object content"
    assert result["sha256"] == hashlib.sha256(b"actual object content").hexdigest()
    assert result["bytes"] == len(b"actual object content")
    assert client.bucket.return_value.blob.call_args.kwargs["generation"] == 123
    blob.download_as_bytes.assert_called_once_with(start=0, end=100, timeout=30, retry=None)


@pytest.mark.parametrize(
    "uri",
    [
        "https://evil.example/object",
        "gs://test-bucket",
        "gs://test-bucket/input?unexpected=1",
        "gs://bad@bucket/file",
    ],
)
def test_invalid_cloud_object_reference_rejected_before_sdk(uri):
    with pytest.raises(ValueError):
        data.fetch_gcs_object(uri)


def test_explicit_bigquery_read_limits_scan_and_filters_only_recorded_run(monkeypatch, manifest):
    bigquery = pytest.importorskip("google.cloud.bigquery")
    client = MagicMock()
    job = client.query.return_value
    job.job_id, job.total_bytes_processed, job.total_bytes_billed, job.cache_hit = (
        "read_job",
        100,
        0,
        True,
    )
    job.result.return_value = [{"run_id": manifest["run_id"], "input_tokens": 25}]
    constructor = Mock(
        return_value=MagicMock(
            __enter__=Mock(return_value=client), __exit__=Mock(return_value=False)
        )
    )
    monkeypatch.setattr(bigquery, "Client", constructor)
    result = data.fetch_bigquery_rows(manifest, limit=20)
    assert result["rows"] == [{"run_id": manifest["run_id"], "input_tokens": 25}]
    query = client.query.call_args
    assert "WHERE run_id = @run_id AND occurred_at >= @run_start" in query.args[0]
    assert "LIMIT @row_limit" in query.args[0]
    assert query.kwargs["location"] == "EU"
    assert query.kwargs["job_retry"] is None
    options = query.kwargs["job_config"]
    assert options.maximum_bytes_billed == 10 * 1024 * 1024
    assert options.query_parameters[0].value == manifest["run_id"]
    assert options.query_parameters[2].value == 20
    assert result["job_id"] == "read_job"


@pytest.mark.parametrize(
    "field,value",
    [
        ("bigquery_table", "test-sunstone-project.data.table`; SELECT 1; --"),
        ("bigquery_table", "other-project.data.table"),
        ("run_id", "run' OR TRUE"),
        ("started_at", None),
        ("bigquery_location", "EU;drop"),
    ],
)
def test_invalid_bigquery_references_rejected_before_sdk(manifest, field, value):
    manifest[field] = value
    with pytest.raises(ValueError):
        data.fetch_bigquery_rows(manifest)


@pytest.mark.parametrize(
    "status,symbol", [("complete", "✓"), ("failed", "✗"), ("running", "…"), ("unknown", "?")]
)
def test_compact_run_labels_use_utc_and_short_id(tmp_path, status, symbol):
    run = data.RunSnapshot(
        tmp_path,
        {
            "run_id": "r20261113t211458z-88e5d277",
            "status": status,
            "started_at": "2026-11-13T16:14:58-05:00",
        },
    )
    assert data.run_label(run) == f"{symbol}\u2002\u200213 Nov 21:14\u2003·\u2003d277"


def test_compact_run_label_handles_missing_timestamp(tmp_path):
    run = data.RunSnapshot(tmp_path, {"run_id": "broken-1234"}, "Unreadable manifest")
    assert data.run_label(run) == "?\u2002\u2002Unknown time\u2003·\u20031234"
