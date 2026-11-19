"""Exercise the real-workload orchestration without contacting Google Cloud."""

import csv
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sunstone.validation import validate_csv
from workloads.gcp import gcp_ai_workload as workload


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "gcp_config.json"
    path.write_text(
        json.dumps(
            {
                "gcp_project": "test-sunstone-project",
                "gcp_bucket": "test-sunstone-bucket",
                "gcp_topic": "test-sunstone-topic",
                "gcp_billing_dataset": "billing_export",
            }
        ),
        encoding="utf-8",
    )
    return path


def test_config_supports_existing_names_and_workload_dataset_override(config_file):
    config = workload.WorkloadConfig.from_file(config_file)
    assert config.project == "test-sunstone-project"
    assert config.bucket == "test-sunstone-bucket"
    assert config.topic == "test-sunstone-topic"
    assert config.dataset == "billing_export"
    assert config.model == "gemini-3.5-flash-lite"
    assert config.vertex_location == "global"

    payload = json.loads(config_file.read_text(encoding="utf-8"))
    payload["gcp_workload_dataset"] = "observed_usage"
    config_file.write_text(json.dumps(payload), encoding="utf-8")
    assert workload.WorkloadConfig.from_file(config_file).dataset == "observed_usage"


def test_plan_does_not_construct_cloud_clients_or_write_usage(
    config_file, tmp_path, monkeypatch, capsys
):
    clients = Mock(side_effect=AssertionError("A plan must not contact GCP"))
    monkeypatch.setattr(workload, "create_clients", clients)
    monkeypatch.chdir(tmp_path)
    assert workload.main(["--config", str(config_file), "--documents", "1"]) == 0
    clients.assert_not_called()
    output = capsys.readouterr().out
    assert "test-sunstone-project" in output
    assert "gemini-3.5-flash-lite" in output
    assert not list(tmp_path.rglob("ai_usage.csv"))
    assert not list(tmp_path.rglob("observed_usage.jsonl"))


def test_default_config_is_independent_of_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clients = Mock(side_effect=AssertionError("A plan must not contact GCP"))
    monkeypatch.setattr(workload, "create_clients", clients)
    assert workload.main([]) == 0
    clients.assert_not_called()


def test_clients_use_vertex_project_auth_and_one_inference_attempt(config_file, monkeypatch):
    genai = pytest.importorskip("google.genai")
    storage = pytest.importorskip("google.cloud.storage")
    bigquery = pytest.importorskip("google.cloud.bigquery")
    pubsub = pytest.importorskip("google.cloud.pubsub_v1")
    vertex_constructor = Mock()
    monkeypatch.setattr(genai, "Client", vertex_constructor)
    monkeypatch.setattr(storage, "Client", Mock())
    monkeypatch.setattr(bigquery, "Client", Mock())
    monkeypatch.setattr(pubsub, "PublisherClient", Mock())
    workload.create_clients(workload.WorkloadConfig.from_file(config_file))
    kwargs = vertex_constructor.call_args.kwargs
    assert kwargs["vertexai"] is True
    assert kwargs["project"] == "test-sunstone-project"
    assert kwargs["location"] == "global"
    assert "api_key" not in kwargs
    assert kwargs["http_options"].retry_options.attempts == 1


@pytest.mark.parametrize("count", [0, -1, 21])
def test_document_count_is_bounded(count):
    with pytest.raises(ValueError):
        workload.load_documents(None, count)


def test_builtin_documents_are_input_text_not_fabricated_measurements():
    documents = workload.load_documents(None, 2)
    assert len(documents) == 2
    assert len({document.document_id for document in documents}) == 2
    assert all(document.text and document.synthetic_input for document in documents)


def test_local_documents_use_actual_file_contents(tmp_path):
    (tmp_path / "complaint.txt").write_text(
        "The bank charged the same fee twice.", encoding="utf-8"
    )
    (document,) = workload.load_documents(tmp_path, 1)
    assert document.text == "The bank charged the same fee twice."
    assert document.synthetic_input is False


def test_oversized_document_is_rejected_before_execution(tmp_path):
    (tmp_path / "large.txt").write_bytes(b"x" * (32 * 1024 + 1))
    with pytest.raises(ValueError):
        workload.load_documents(tmp_path, 1)


def test_input_directory_without_documents_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        workload.load_documents(tmp_path, 1)


class MemoryBlob:
    def __init__(self, name):
        self.name = name
        self.metadata = {}
        self.generation = 123
        self.data = b""

    def upload_from_string(self, data, **kwargs):
        self.data = data.encode("utf-8") if isinstance(data, str) else data

    def download_as_bytes(self, **kwargs):
        return self.data


class MemoryBucket:
    def __init__(self):
        self.blobs = {}

    def blob(self, name):
        return self.blobs.setdefault(name, MemoryBlob(name))


@pytest.fixture
def cloud_clients():
    types = pytest.importorskip("google.genai.types")
    storage = Mock()
    storage.get_bucket.return_value = MemoryBucket()
    publisher = Mock()
    publisher.topic_path.return_value = "projects/test-sunstone-project/topics/test-sunstone-topic"
    publisher.publish.return_value.result.return_value = "provider-message-456"
    bigquery = Mock()
    bigquery.get_dataset.return_value = SimpleNamespace(location="EU")
    loaded = []

    def load(rows, table_id, **kwargs):
        loaded[:] = rows
        return SimpleNamespace(job_id="provider-load-job", result=lambda **kw: None)

    def query(sql, **kwargs):
        input_tokens = [
            row["input_tokens"] for row in loaded if row.get("input_tokens") is not None
        ]
        output_tokens = [
            row["output_tokens"] for row in loaded if row.get("output_tokens") is not None
        ]
        result = [
            {
                "requests": len(loaded),
                "successes": sum(row["successful"] for row in loaded),
                "input_tokens": sum(input_tokens) if input_tokens else None,
                "output_tokens": sum(output_tokens) if output_tokens else None,
            }
        ]
        return SimpleNamespace(
            job_id="provider-query-job",
            result=lambda **kw: result,
            total_bytes_processed=1234,
            total_bytes_billed=10 * 1024 * 1024,
            cache_hit=False,
        )

    bigquery.load_table_from_json.side_effect = load
    bigquery.query.side_effect = query
    vertex = Mock()
    vertex.models.generate_content.return_value = types.GenerateContentResponse(
        response_id="provider-response-789",
        model_version="provider-model-version",
        candidates=[
            {
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "category": "billing_dispute",
                                    "summary": "A disputed fee needs review.",
                                }
                            )
                        }
                    ],
                },
                "finish_reason": "STOP",
            }
        ],
        usage_metadata={
            "prompt_token_count": 101,
            "candidates_token_count": 17,
            "thoughts_token_count": 3,
            "cached_content_token_count": 0,
            "total_token_count": 121,
        },
    )
    return workload.CloudClients(
        storage=storage, publisher=publisher, bigquery=bigquery, vertex=vertex
    )


def read_output(tmp_path):
    (manifest_path,) = tmp_path.rglob("manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    directory = manifest_path.parent
    rows = [
        json.loads(line)
        for line in (directory / "observed_usage.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    with (directory / "ai_usage.csv").open(newline="", encoding="utf-8") as handle:
        csv_rows = list(csv.DictReader(handle))
    return manifest, rows, csv_rows


def test_departments_propagate_per_request_without_mislabeling_shared_jobs(
    config_file, tmp_path, cloud_clients
):
    config = workload.WorkloadConfig.from_file(config_file)
    departments = ["finance", "hr", "operations", "sales", "it"]
    response = cloud_clients.vertex.models.generate_content.return_value
    cloud_clients.vertex.models.generate_content.side_effect = [
        response.model_copy(update={"response_id": f"response-{i}"}) for i in range(5)
    ]
    manifest = workload.run_workload(
        config,
        workload.load_documents(None, 5),
        output_dir=tmp_path,
        clients=cloud_clients,
        departments=departments,
        label_tasks=True,
    )
    calls = cloud_clients.vertex.models.generate_content.call_args_list
    assert [call.kwargs["config"].labels["department"] for call in calls] == departments
    assert len({call.kwargs["config"].labels["task_id"] for call in calls}) == 5
    assert (
        "department"
        not in cloud_clients.bigquery.load_table_from_json.call_args.kwargs["job_config"].labels
    )
    _, rows, csv_rows = read_output(tmp_path)
    for department, row, event in zip(departments, csv_rows, manifest["requests"], strict=True):
        metadata = json.loads(row["metadata_json"])
        assert metadata["department"] == department
        assert metadata["project"] == config.project
        assert metadata["request_labels"]["department"] == department
        snapshot = json.loads(
            (Path(manifest["output_dir"]) / event["artifacts"]["gemini_request"]).read_text()
        )
        assert snapshot["config"]["labels"]["department"] == department
    for call, department in zip(
        cloud_clients.publisher.publish.call_args_list, departments, strict=True
    ):
        assert call.kwargs["department"] == department


def test_invalid_department_is_rejected_before_any_cloud_operations(
    config_file, tmp_path, cloud_clients
):
    with pytest.raises(ValueError, match="Department IDs"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
            departments=["Finance team"],
        )
    cloud_clients.vertex.models.generate_content.assert_not_called()
    cloud_clients.storage.get_bucket.assert_not_called()


def test_execution_uses_stored_document_and_provider_measurements(
    config_file, tmp_path, cloud_clients, monkeypatch
):
    monkeypatch.setattr(
        workload,
        "time",
        SimpleNamespace(perf_counter=Mock(side_effect=[20.0, 20.125]), monotonic=time.monotonic),
    )
    config = workload.WorkloadConfig.from_file(config_file)
    text = "My account was charged twice for the same payment."
    manifest = workload.run_workload(
        config,
        [workload.Document("case-1", text)],
        output_dir=tmp_path,
        clients=cloud_clients,
    )
    assert manifest["status"] == "complete"
    assert manifest["project"] == config.project
    assert manifest["model"] == config.model
    cloud_clients.vertex.models.generate_content.assert_called_once()
    arguments = cloud_clients.vertex.models.generate_content.call_args.kwargs
    assert text in str(arguments["contents"])
    assert arguments["model"] == config.model
    assert arguments["config"].max_output_tokens == 256
    assert arguments["config"].labels["run_id"] == manifest["run_id"]
    assert arguments["config"].thinking_config.thinking_level.value == "MINIMAL"
    assert any(
        blob.data == text.encode("utf-8")
        for blob in cloud_clients.storage.get_bucket.return_value.blobs.values()
    )
    assert any(
        item["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
        for item in manifest["storage_objects"]
    )
    saved, rows, csv_rows = read_output(tmp_path)
    assert saved["status"] == "complete"
    assert len(rows) == len(csv_rows) == 1
    row = rows[0]
    assert row["input_tokens"] == 101
    assert row["output_tokens"] == 17
    assert row["successful"] is True
    assert csv_rows[0]["source_system"] == "gcp-vertex-ai"
    assert csv_rows[0]["source_record_id"] == "provider-response-789"
    assert csv_rows[0]["evidence_class"] == "OBSERVED"
    assert row["latency_ms"] == 125.0
    metadata = json.loads(csv_rows[0]["metadata_json"])
    assert metadata["model_version"] == "provider-model-version"
    assert metadata["provider_usage"]["thoughts_token_count"] == 3
    assert metadata["pubsub_message_id"] == "provider-message-456"
    assert metadata["synthetic_input"] is True
    payload = cloud_clients.publisher.publish.call_args.args[1]
    assert "A disputed fee needs review." in payload.decode("utf-8")
    assert {job["job_id"] for job in manifest["bigquery_jobs"]} == {
        "provider-load-job",
        "provider-query-job",
    }
    query = cloud_clients.bigquery.query.call_args.kwargs
    assert query["location"] == "EU"
    assert query["job_config"].use_query_cache is False
    assert query["job_config"].maximum_bytes_billed == 10 * 1024 * 1024
    assert query["job_retry"] is None
    assert "lab_ai_requests_v1" in cloud_clients.bigquery.query.call_args.args[0]


def test_missing_token_metadata_remains_unknown(config_file, tmp_path, cloud_clients):
    cloud_clients.vertex.models.generate_content.return_value.usage_metadata = None
    workload.run_workload(
        workload.WorkloadConfig.from_file(config_file),
        [workload.Document("case-1", "A fee dispute.")],
        output_dir=tmp_path,
        clients=cloud_clients,
    )
    manifest, rows, csv_rows = read_output(tmp_path)
    assert rows[0].get("input_tokens") is None
    assert rows[0].get("output_tokens") is None
    assert csv_rows[0]["input_tokens"] == ""
    assert csv_rows[0]["output_tokens"] == ""
    assert manifest["verification"]["input_tokens"] is None
    assert manifest["verification"]["input_tokens_missing_count"] == 1


def test_inference_failure_stops_and_saves_actual_attempt(config_file, tmp_path, cloud_clients):
    cloud_clients.vertex.models.generate_content.side_effect = RuntimeError("provider unavailable")
    with pytest.raises(RuntimeError, match="provider unavailable"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 2),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    cloud_clients.vertex.models.generate_content.assert_called_once()
    cloud_clients.publisher.publish.assert_not_called()
    manifest, rows, _ = read_output(tmp_path)
    assert manifest["status"] == "failed"
    assert len(rows) == 1
    assert rows[0]["successful"] is False
    assert rows[0].get("input_tokens") is None
    assert rows[0].get("output_tokens") is None


def test_downstream_failure_preserves_observed_model_usage(config_file, tmp_path, cloud_clients):
    cloud_clients.publisher.publish.return_value.result.side_effect = RuntimeError(
        "publish failed"
    )
    with pytest.raises(RuntimeError, match="publish failed"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    manifest, rows, _ = read_output(tmp_path)
    assert manifest["status"] == "failed"
    assert rows[0]["input_tokens"] == 101
    assert rows[0]["output_tokens"] == 17
    assert rows[0]["successful"] is True
    assert "provider-response-789" in json.dumps(manifest)


@pytest.mark.parametrize("tokens", [0, -1, 2049])
def test_output_token_bounds_before_cloud_operations(config_file, tmp_path, cloud_clients, tokens):
    with pytest.raises(ValueError):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            max_output_tokens=tokens,
            clients=cloud_clients,
        )
    cloud_clients.storage.get_bucket.assert_not_called()
    cloud_clients.vertex.models.generate_content.assert_not_called()


def test_denied_sink_is_detected_before_inference(config_file, tmp_path, cloud_clients):
    cloud_clients.bigquery.create_table.side_effect = RuntimeError("table access denied")
    with pytest.raises(RuntimeError, match="table access denied"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    cloud_clients.vertex.models.generate_content.assert_not_called()


def test_invalid_model_result_preserves_usage_without_success(
    config_file, tmp_path, cloud_clients
):
    response = cloud_clients.vertex.models.generate_content.return_value
    response.candidates[0].content.parts[0].text = "unparseable JSON"
    with pytest.raises((ValueError, RuntimeError)):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    manifest, rows, _ = read_output(tmp_path)
    assert manifest["status"] == "failed"
    assert rows[0]["input_tokens"] == 101
    assert rows[0]["successful"] is False
    cloud_clients.publisher.publish.assert_not_called()


def test_each_real_execution_has_its_own_task_and_importable_usage_row(
    config_file, tmp_path, cloud_clients
):
    response = cloud_clients.vertex.models.generate_content.return_value
    cloud_clients.vertex.models.generate_content.side_effect = [
        response,
        response.model_copy(update={"response_id": "provider-response-second"}),
    ]
    workload.run_workload(
        workload.WorkloadConfig.from_file(config_file),
        workload.load_documents(None, 2),
        output_dir=tmp_path,
        clients=cloud_clients,
    )
    _, _, csv_rows = read_output(tmp_path)
    assert len({row["task_id"] for row in csv_rows}) == 2
    assert len({row["usage_id"] for row in csv_rows}) == 2
    assert {row["source_record_id"] for row in csv_rows} == {
        "provider-response-789",
        "provider-response-second",
    }
    (csv_path,) = tmp_path.rglob("ai_usage.csv")
    report = validate_csv(csv_path, "usage")
    assert report.ok, report.errors
    assert report.rows_checked == 2
    assert cloud_clients.vertex.models.generate_content.call_count == 2


def test_download_hash_mismatch_stops_before_inference(
    config_file, tmp_path, cloud_clients, monkeypatch
):
    monkeypatch.setattr(
        MemoryBlob, "download_as_bytes", lambda self, **kwargs: b"unexpected changed bytes"
    )
    with pytest.raises(RuntimeError, match="SHA-256"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    cloud_clients.vertex.models.generate_content.assert_not_called()
    cloud_clients.publisher.publish.assert_not_called()
    manifest, rows, csv_rows = read_output(tmp_path)
    assert manifest["status"] == "failed"
    assert rows == []
    assert csv_rows == []
    assert len(manifest["storage_objects"]) == 1


def test_bigquery_mismatch_does_not_report_completed_workload(
    config_file, tmp_path, cloud_clients
):
    cloud_clients.bigquery.query.side_effect = None
    cloud_clients.bigquery.query.return_value = SimpleNamespace(
        job_id="provider-mismatched-query",
        total_bytes_processed=1234,
        total_bytes_billed=10 * 1024 * 1024,
        cache_hit=False,
        result=lambda **kwargs: [
            {"requests": 0, "successes": 0, "input_tokens": None, "output_tokens": None}
        ],
    )
    with pytest.raises(RuntimeError, match="BigQuery verification"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    manifest, rows, _ = read_output(tmp_path)
    assert manifest["status"] == "failed"
    assert rows[0]["input_tokens"] == 101
    assert rows[0]["pubsub_message_id"] == "provider-message-456"
    assert manifest["bigquery_jobs"][-1]["job_id"] == "provider-mismatched-query"


def test_bigquery_token_mismatch_does_not_pass_count_only_verification(
    config_file, tmp_path, cloud_clients
):
    cloud_clients.bigquery.query.side_effect = None
    cloud_clients.bigquery.query.return_value = SimpleNamespace(
        job_id="provider-token-mismatch",
        total_bytes_processed=1234,
        total_bytes_billed=10 * 1024 * 1024,
        cache_hit=False,
        result=lambda **kwargs: [
            {"requests": 1, "successes": 1, "input_tokens": 999, "output_tokens": 17}
        ],
    )
    with pytest.raises(RuntimeError, match="BigQuery input_tokens"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    manifest, rows, _ = read_output(tmp_path)
    assert manifest["status"] == "failed"
    assert rows[0]["input_tokens"] == 101


def test_cleanup_failures_preserve_original_inference_error(
    config_file, tmp_path, cloud_clients, monkeypatch, capsys
):
    monkeypatch.setattr(workload, "create_clients", Mock(return_value=cloud_clients))
    cloud_clients.vertex.models.generate_content.side_effect = RuntimeError(
        "original inference failure"
    )
    cloud_clients.vertex.close.side_effect = RuntimeError("vertex close failure")
    cloud_clients.publisher.stop.side_effect = RuntimeError("publisher stop failure")
    with pytest.raises(RuntimeError, match="original inference failure"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
        )
    cloud_clients.vertex.close.assert_called_once()
    cloud_clients.publisher.stop.assert_called_once()
    cloud_clients.storage.close.assert_called_once()
    cloud_clients.bigquery.close.assert_called_once()
    manifest, rows, _ = read_output(tmp_path)
    assert manifest["status"] == "failed"
    assert "original inference failure" in manifest["error"]
    assert rows[0]["successful"] is False
    warnings = capsys.readouterr().err
    assert "vertex close failure" in warnings
    assert "publisher stop failure" in warnings


def test_pipeline_records_live_stages_and_actual_payload_artifacts(
    config_file, tmp_path, cloud_clients, monkeypatch
):
    original_upload = MemoryBlob.upload_from_string

    def observe_upload(blob, data, **kwargs):
        (manifest,) = tmp_path.rglob("manifest.json")
        live = json.loads(manifest.read_text(encoding="utf-8"))
        event = live["requests"][0]
        if "/inputs/" in blob.name:
            assert event["stages"][-1]["name"] == "input_upload"
            assert event["stages"][-1]["status"] == "running"
            assert event["inference_attempted"] is False
        original_upload(blob, data, **kwargs)

    monkeypatch.setattr(MemoryBlob, "upload_from_string", observe_upload)
    response = cloud_clients.vertex.models.generate_content.return_value

    def observe_inference(**kwargs):
        (manifest,) = tmp_path.rglob("manifest.json")
        live = json.loads(manifest.read_text(encoding="utf-8"))
        event = live["requests"][0]
        assert event["stages"][-1]["name"] == "gemini"
        assert event["stages"][-1]["status"] == "running"
        assert event["inference_attempted"] is True
        request_path = manifest.parent / event["artifacts"]["gemini_request"]
        snapshot = json.loads(request_path.read_text(encoding="utf-8"))
        assert snapshot["contents"] == kwargs["contents"]
        assert snapshot["model"] == kwargs["model"]
        assert snapshot["config"] == kwargs["config"].model_dump(mode="json", exclude_none=True)
        return response

    cloud_clients.vertex.models.generate_content.side_effect = observe_inference
    text = "Please investigate the duplicate €45 fee."
    manifest = workload.run_workload(
        workload.WorkloadConfig.from_file(config_file),
        [workload.Document("case-1", text)],
        output_dir=tmp_path,
        clients=cloud_clients,
    )
    directory = Path(manifest["output_dir"])
    event = manifest["requests"][0]
    assert manifest["schema_version"] == 2
    assert [stage["name"] for stage in event["stages"]] == [
        "input_upload",
        "input_download",
        "gemini",
        "result_upload",
        "pubsub",
    ]
    assert [stage["name"] for stage in manifest["stages"]] == ["bigquery_load", "bigquery_query"]
    for stage in [*event["stages"], *manifest["stages"]]:
        assert stage["status"] == "complete"
        assert stage["started_at"] <= stage["completed_at"]
        assert stage["duration_ms"] >= 0
    artifacts = event["artifacts"]
    assert (directory / artifacts["input"]).read_bytes() == text.encode("utf-8")
    assert (directory / artifacts["downloaded"]).read_bytes() == text.encode("utf-8")
    request_bytes = (directory / artifacts["gemini_request"]).read_bytes()
    request = json.loads(request_bytes)
    assert event["request_payload_bytes"] == len(request_bytes)
    assert event["prompt_utf8_bytes"] == len(request["contents"].encode("utf-8"))
    assert "not SDK wire or TLS bytes" in event["request_payload_measurement"]
    assert json.loads(
        (directory / artifacts["gemini_response"]).read_text(encoding="utf-8")
    ) == response.model_dump(mode="json")
    assert (
        directory / artifacts["pubsub_payload"]
    ).read_bytes() == cloud_clients.publisher.publish.call_args.args[1]
    submitted = json.loads(
        (directory / manifest["artifacts"]["bigquery_submitted_rows"]).read_text(encoding="utf-8")
    )
    assert submitted == cloud_clients.bigquery.load_table_from_json.call_args.args[0]
    verification = json.loads(
        (directory / manifest["artifacts"]["bigquery_verification"]).read_text(encoding="utf-8")
    )
    assert verification == [
        {"requests": 1, "successes": 1, "input_tokens": 101, "output_tokens": 17}
    ]
    assert not list(directory.rglob("*.tmp"))


def test_failed_upload_is_visible_without_fabricating_an_ai_invocation(
    config_file, tmp_path, cloud_clients, monkeypatch
):
    def fail_upload(*args, **kwargs):
        raise RuntimeError("upload rejected")

    monkeypatch.setattr(MemoryBlob, "upload_from_string", fail_upload)
    with pytest.raises(RuntimeError, match="upload rejected"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    manifest, rows, csv_rows = read_output(tmp_path)
    assert manifest["status"] == "failed"
    assert len(manifest["requests"]) == 1
    event = manifest["requests"][0]
    assert event["status"] == "failed"
    assert event["inference_attempted"] is False
    assert event["stages"][0]["status"] == "failed"
    assert "upload rejected" in event["stages"][0]["error"]
    assert rows == csv_rows == []
    cloud_clients.vertex.models.generate_content.assert_not_called()


def test_failed_inference_preserves_request_snapshot_and_stage_error(
    config_file, tmp_path, cloud_clients
):
    cloud_clients.vertex.models.generate_content.side_effect = RuntimeError("permission denied")
    with pytest.raises(RuntimeError, match="permission denied"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    manifest, rows, _ = read_output(tmp_path)
    event = manifest["requests"][0]
    stage = event["stages"][-1]
    assert stage["name"] == "gemini"
    assert stage["status"] == "failed"
    assert stage["completed_at"]
    assert "permission denied" in stage["error"]
    assert event["inference_attempted"] is True
    assert "gemini_request" in event["artifacts"]
    assert "gemini_response" not in event["artifacts"]
    assert len(rows) == 1


def test_atomic_write_retries_transient_windows_sharing_error(tmp_path, monkeypatch):
    target = tmp_path / "manifest.json"
    target.write_bytes(b"old complete snapshot")
    original_replace = Path.replace
    attempts = []

    def transient_replace(source, destination):
        attempts.append((source, destination))
        if len(attempts) == 1:
            assert target.read_bytes() == b"old complete snapshot"
            raise PermissionError("target temporarily held by reader")
        return original_replace(source, destination)

    sleep = Mock()
    monkeypatch.setattr(Path, "replace", transient_replace)
    monkeypatch.setattr(workload.time, "sleep", sleep)
    workload._atomic_write(target, b"new complete snapshot")
    assert target.read_bytes() == b"new complete snapshot"
    assert len(attempts) == 2
    sleep.assert_called_once_with(0.01)
    assert not (tmp_path / "manifest.json.tmp").exists()


def test_persistent_atomic_write_failure_is_bounded_before_cloud_usage(
    config_file, tmp_path, cloud_clients, monkeypatch
):
    original_replace = Path.replace
    attempts = []

    def denied_csv_replace(source, destination):
        if Path(destination).name == "ai_usage.csv":
            attempts.append(source)
            raise PermissionError("persistent file lock")
        return original_replace(source, destination)

    sleep = Mock()
    monkeypatch.setattr(Path, "replace", denied_csv_replace)
    monkeypatch.setattr(workload.time, "sleep", sleep)
    with pytest.raises(PermissionError, match="persistent file lock"):
        workload.run_workload(
            workload.WorkloadConfig.from_file(config_file),
            workload.load_documents(None, 1),
            output_dir=tmp_path,
            clients=cloud_clients,
        )
    assert len(attempts) == 5
    assert [call.args[0] for call in sleep.call_args_list] == [0.01, 0.02, 0.04, 0.08]
    assert sum(call.args[0] for call in sleep.call_args_list) < 1
    (manifest_path,) = tmp_path.rglob("manifest.json")
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["requests"] == []
    assert (manifest_path.parent / "observed_usage.jsonl").read_bytes() == b""
    cloud_clients.storage.get_bucket.assert_not_called()
    cloud_clients.vertex.models.generate_content.assert_not_called()
