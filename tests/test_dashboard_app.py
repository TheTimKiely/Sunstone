"""Behavioral checks for the read-only workload inspector; no cloud requests."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

from sunstone.config import REPO_ROOT
from workloads.dashboard import data


APP = REPO_ROOT / "src/workloads/dashboard/app.py"


def create_run(root, name, *, status="complete", schema_version=None):
    directory = root / name
    directory.mkdir(parents=True)
    event = {
        "request_id": "GCP-" + name + "-0001",
        "document_id": "document-0001",
        "source_filename": "complaint.txt",
        "synthetic_input": False,
        "started_at": "2026-11-13T15:00:01Z",
        "completed_at": "2026-11-13T15:00:02Z",
        "model": "test-model",
        "vertex_location": "global",
        "successful": True,
        "input_tokens": 101,
        "output_tokens": 17,
        "latency_ms": 125,
        "response_id": "provider-response-1",
        "model_version": "test-model-version",
        "response_text": '{"category":"billing_dispute","summary":"Review duplicate fee."}',
        "provider_usage": {"prompt_token_count": 101, "candidates_token_count": 17},
        "input_object": {
            "uri": "gs://test-bucket/workload/input.txt",
            "generation": "123",
            "bytes": 42,
            "downloaded_bytes": 42,
            "sha256": "a" * 64,
        },
    }
    manifest = {
        "run_id": name,
        "status": status,
        "started_at": "2026-11-13T15:00:00Z",
        "finished_at": "2026-11-13T15:00:03Z",
        "project": "test-project",
        "model": "test-model",
        "vertex_location": "global",
        "requests": [event],
        "limits": {"documents": 1},
        "storage_objects": [event["input_object"]],
        "bigquery_table": "test-project.observed_usage.lab_ai_requests_v1",
        "bigquery_location": "US",
        "bigquery_jobs": [],
        "billing_status": "not_queried; retrieve actual charges from Cloud Billing export",
    }
    if status == "failed":
        manifest["error"] = "RuntimeError: publish failed after model response"
    if schema_version is not None:
        manifest["schema_version"] = schema_version
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory, manifest


@pytest.fixture
def cloud_reads_forbidden(monkeypatch):
    reads = {}
    for name in ("fetch_gcs_object", "fetch_bigquery_rows"):
        mock = Mock(side_effect=AssertionError("Cloud evidence must be explicitly requested"))
        monkeypatch.setattr(data, name, mock)
        reads[name] = mock
    return reads


def open_app(monkeypatch, root):
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(root))
    return AppTest.from_file(str(APP), default_timeout=15).run()


def visible_text(app):
    return "\n".join(
        str(element.value)
        for kind in (
            "title",
            "header",
            "subheader",
            "markdown",
            "caption",
            "info",
            "warning",
            "error",
            "code",
            "json",
        )
        for element in app.get(kind)
    )


def test_empty_run_folder_does_not_invent_runs(monkeypatch, tmp_path, cloud_reads_forbidden):
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    assert "run" in visible_text(app).lower()
    assert not any(widget.key == "selected_run" for widget in app.radio)
    assert not app.metric
    for read in cloud_reads_forbidden.values():
        read.assert_not_called()


def test_malformed_manifest_is_visible_without_crashing(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    bad = tmp_path / "broken-run"
    bad.mkdir()
    (bad / "manifest.json").write_text('{"status":', encoding="utf-8")
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    assert app.error or app.warning
    assert "manifest" in visible_text(app).lower()
    for read in cloud_reads_forbidden.values():
        read.assert_not_called()


def test_legacy_run_preserves_metrics_and_marks_missing_evidence(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    create_run(tmp_path, "r20261113t150000z-11111111")
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    text = visible_text(app)
    assert "Not recorded" in text
    assert "Review duplicate fee." in text
    assert {"101", "17"}.issubset({metric.value for metric in app.metric})
    for read in cloud_reads_forbidden.values():
        read.assert_not_called()


def test_run_navigation_and_refresh_do_not_execute_cloud_reads(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    older, _ = create_run(tmp_path, "r20261113t150000z-11111111")
    failed, _ = create_run(tmp_path, "r20261113t150100z-22222222", status="failed")
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    app.radio(key="selected_run").set_value(failed.name).run()
    assert not app.exception
    assert "publish failed after model response" in visible_text(app)
    assert {"101", "17"}.issubset({metric.value for metric in app.metric})
    app.radio(key="selected_run").set_value(older.name).run()
    assert not app.exception
    assert "publish failed after model response" not in visible_text(app)
    app.run()
    assert not app.exception
    for read in cloud_reads_forbidden.values():
        read.assert_not_called()


def test_recorded_payloads_display_without_cloud_access(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    directory, manifest = create_run(tmp_path, "r20261113t150000z-33333333", schema_version=2)
    artifacts = directory / "artifacts/document-0001"
    artifacts.mkdir(parents=True)
    values = {
        "input": ("input.txt", "The same fee was charged twice."),
        "downloaded": ("downloaded.txt", "The same fee was charged twice."),
        "gemini_request": (
            "gemini_request.json",
            json.dumps(
                {
                    "model": "test-model",
                    "contents": "Classify this complaint: The same fee was charged twice.",
                }
            ),
        ),
        "gemini_response": (
            "gemini_response.json",
            json.dumps(
                {"response_id": "provider-response-1", "response_text": "Review duplicate fee."}
            ),
        ),
        "pubsub_payload": (
            "pubsub_payload.json",
            json.dumps({"result": {"category": "billing_dispute"}}),
        ),
    }
    manifest["requests"][0]["artifacts"] = {}
    for key, (filename, content) in values.items():
        (artifacts / filename).write_text(content, encoding="utf-8")
        manifest["requests"][0]["artifacts"][key] = f"artifacts/document-0001/{filename}"
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    text = visible_text(app)
    assert "The same fee was charged twice." in text
    assert "Classify this complaint:" in text
    assert "Review duplicate fee." in text
    for read in cloud_reads_forbidden.values():
        read.assert_not_called()


def test_explicit_storage_read_is_cached_across_local_refreshes(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    directory, manifest = create_run(tmp_path, "r20261113t150000z-44444444")
    storage_read = cloud_reads_forbidden["fetch_gcs_object"]
    storage_read.side_effect = None
    storage_read.return_value = {
        "uri": "gs://test-bucket/workload/input.txt",
        "generation": "123",
        "text": "Stored document fetched on request.",
        "bytes": 36,
        "sha256": "a" * 64,
    }
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    storage_read.assert_not_called()
    request_id = manifest["requests"][0]["request_id"]
    app.button(key=f"read-gcs:{directory.resolve()}:{request_id}").click().run()
    assert not app.exception
    assert "Stored document fetched on request." in visible_text(app)
    storage_read.assert_called_once_with("gs://test-bucket/workload/input.txt", "123")
    app.run()
    assert not app.exception
    storage_read.assert_called_once()
    cloud_reads_forbidden["fetch_bigquery_rows"].assert_not_called()


def test_explicit_bigquery_read_is_cached_and_scoped_to_selected_run(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    directory, manifest = create_run(tmp_path, "r20261113t150000z-55555555")
    bq_read = cloud_reads_forbidden["fetch_bigquery_rows"]
    bq_read.side_effect = None
    bq_read.return_value = {
        "rows": [{"usage_id": "read-back-usage-row", "input_tokens": 101}],
        "job_id": "read-back-job",
        "location": "US",
        "total_bytes_billed": 1024,
    }
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    bq_read.assert_not_called()
    app.button(key=f"read-bq:{directory.resolve()}").click().run()
    assert not app.exception
    bq_read.assert_called_once_with(manifest)
    assert any("read-back-usage-row" in str(frame.value) for frame in app.dataframe)
    assert "read-back-job" in visible_text(app)
    app.run()
    assert not app.exception
    bq_read.assert_called_once()
    cloud_reads_forbidden["fetch_gcs_object"].assert_not_called()


def test_upload_failure_is_not_presented_as_a_failed_model_attempt(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    directory, manifest = create_run(
        tmp_path, "r20261113t150000z-66666666", status="failed", schema_version=2
    )
    event = manifest["requests"][0]
    event.update(
        {
            "inference_attempted": False,
            "successful": False,
            "status": "failed",
            "error_code": "PermissionDenied",
        }
    )
    for key in (
        "input_tokens",
        "output_tokens",
        "latency_ms",
        "response_id",
        "response_text",
        "provider_usage",
    ):
        event.pop(key, None)
    manifest["error"] = "PermissionDenied: input upload was rejected"
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    titles = [alert.proto.title for alert in app.error]
    assert "Document processing failed before inference" in titles
    assert "Model attempt failed" not in titles
    assert "input upload was rejected" in visible_text(app)
    for read in cloud_reads_forbidden.values():
        read.assert_not_called()


def test_delivery_failure_preserves_successful_model_result(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    directory, manifest = create_run(
        tmp_path, "r20261113t150000z-77777777", status="failed", schema_version=2
    )
    manifest["requests"][0].update(
        {
            "inference_attempted": True,
            "successful": True,
            "status": "failed",
            "error_code": "PublishError",
        }
    )
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    assert any(
        "model returned successfully" in alert.value
        and "later processing step failed" in alert.value
        for alert in app.warning
    )
    assert "Model attempt failed" not in [alert.proto.title for alert in app.error]
    assert "Review duplicate fee." in visible_text(app)
    assert {"101", "17"}.issubset({metric.value for metric in app.metric})
    for read in cloud_reads_forbidden.values():
        read.assert_not_called()


def test_null_optional_artifacts_and_stages_remain_inspectable(
    monkeypatch, tmp_path, cloud_reads_forbidden
):
    directory, manifest = create_run(tmp_path, "r20261113t150000z-88888888", schema_version=2)
    manifest.update({"artifacts": None, "stages": None})
    manifest["requests"][0].update({"artifacts": None, "stages": None})
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    app = open_app(monkeypatch, tmp_path)
    assert not app.exception
    assert "Not recorded" in visible_text(app)
    assert "Review duplicate fee." in visible_text(app)
    for read in cloud_reads_forbidden.values():
        read.assert_not_called()
