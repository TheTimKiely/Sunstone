import csv
import hashlib
import io
import json
from decimal import Decimal

import pytest

from focus_fixtures import cost_row
from sunstone.billing.gcp_audit import USAGE_COLUMNS
from workloads.dashboard import economics_data as data


def usage_row():
    row = dict.fromkeys(USAGE_COLUMNS, "")
    row.update(
        usage_id="test-request",
        use_case_id="UC-TEST",
        workload_id="WL-TEST",
        provider="gcp",
        model_id="test-model",
        successful="true",
        source_system="gcp-vertex-ai",
        source_record_id="test-response",
        evidence_class="OBSERVED",
        occurred_at="2026-11-13T21:00:00Z",
        input_tokens="164",
        output_tokens="35",
        latency_ms="120.5",
        metadata_json="{}",
    )
    return row


@pytest.fixture
def economics_audit(tmp_path):
    root = tmp_path / "audits"
    directory = root / "20261114T220000Z-test"
    directory.mkdir(parents=True)

    def write_csv(name, rows):
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        raw = output.getvalue().encode()
        (directory / name).write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    cost = cost_row("1.2")
    report = {
        "command": "usage",
        "project": "project-test",
        "billing_period": "2026-11",
        "started_at": "2026-11-14T22:00:00Z",
        "finished_at": "2026-11-14T22:01:00Z",
        "status": "COMPLETE",
        "focus": {"status": "DOWNLOADED", "sha256": write_csv("provider-focus.csv", [cost])},
        "application_usage": {"sha256": write_csv("ai_usage.csv", [usage_row()])},
        "database": {"status": "INGESTED", "cost_ingested": 1, "usage_ingested": 1},
        "billing_tables": [],
        "diagnoses": [],
        "errors": [],
    }
    monitoring = {
        "status": "FOUND",
        "metrics": [
            {
                "metric_type": "aiplatform.googleapis.com/publisher/online_serving/token_count",
                "time_series": [
                    {
                        "metric": {"labels": {"type": "input"}},
                        "resource": {"labels": {"model_user_id": "gemini-test"}},
                        "metricKind": "DELTA",
                        "points": [
                            {
                                "interval": {"endTime": "2026-11-13T21:01:00Z"},
                                "value": {"int64Value": "164"},
                            }
                        ],
                    }
                ],
            }
        ],
        "errors": [],
    }
    raw = json.dumps(monitoring).encode()
    (directory / "cloud-monitoring.json").write_bytes(raw)
    report["cloud_monitoring"] = {"status": "FOUND", "sha256": hashlib.sha256(raw).hexdigest()}
    (directory / "audit.json").write_text(json.dumps(report))
    return root, directory, report


def test_download_sources_are_selected_once_not_added_across_repeated_audits(economics_audit):
    root, directory, report = economics_audit
    snapshot = data.downloaded_data(
        data.select_audits(data.discover_audits([root, root]), "project-test", "2026-11")
    )
    assert len(snapshot["costs"]) == len(snapshot["usage"]) == 1
    assert snapshot["costs"][0]["billed_cost"] == "0.01234567890123456789"
    assert not data.select_audits(data.discover_audits([root]), "other-project", "2026-11")


def test_modified_file_is_not_silently_graphed(economics_audit):
    root, directory, report = economics_audit
    (directory / "provider-focus.csv").write_text("replaced")
    with pytest.raises(ValueError, match="SHA-256"):
        data.downloaded_data(data.discover_audits([root]))


def test_absent_billing_stays_unknown_even_when_requests_exist(economics_audit):
    root, directory, report = economics_audit
    (directory / "provider-focus.csv").unlink()
    report["focus"]["status"] = "EMPTY"
    (directory / "audit.json").write_text(json.dumps(report))
    snapshot = data.downloaded_data(data.discover_audits([root]))
    assert snapshot["costs"] == []
    assert len(snapshot["usage"]) == 1
    assert data.total([]) is None
    assert data.total([None, ""]) is None
    assert data.total(["0"]) == Decimal(0)


def test_cost_charts_keep_currencies_credits_and_precision_separate():
    rows = [
        {
            "billing_currency": "USD",
            "billed_cost": "0.123456789012345678901234567890",
            "effective_cost": "0.1",
            "charge_period_start": "2026-11-13T00:00:00Z",
            "service_name": "Vertex AI",
        },
        {
            "billing_currency": "USD",
            "billed_cost": "-0.02",
            "effective_cost": "-0.02",
            "charge_period_start": "2026-11-13T00:00:00Z",
            "service_name": "Vertex AI",
        },
        {
            "billing_currency": "EUR",
            "billed_cost": "999",
            "effective_cost": "999",
            "charge_period_start": "2026-11-13T00:00:00Z",
            "service_name": "Other",
        },
    ]
    assert data.total(row["billed_cost"] for row in rows[:2]) == Decimal(
        "0.103456789012345678901234567890"
    )
    daily, services = data.cost_series(rows, "USD")
    assert daily[0]["Effective cost"] == pytest.approx(0.08)
    assert services == [{"Service": "Vertex AI", "Effective cost": pytest.approx(0.08)}]


def test_monitoring_series_with_different_labels_are_never_merged():
    def series(region):
        return {
            "metric": {"labels": {"type": "input", "region": region}},
            "resource": {"labels": {"model_user_id": "gemini"}},
            "points": [
                {"interval": {"endTime": "2026-11-13T00:00:00Z"}, "value": {"int64Value": "1"}}
            ],
        }

    points = data.monitoring_points(
        {"metrics": [{"metric_type": "tokens", "time_series": [series("a"), series("b")]}]}
    )
    assert points[0]["Series"] != points[1]["Series"]


def test_malformed_audits_remain_diagnosable(tmp_path):
    directory = tmp_path / "bad"
    directory.mkdir()
    (directory / "audit.json").write_text("{")
    [audit] = data.discover_audits([tmp_path])
    assert audit.error


def test_compute_gauge_preserves_fraction_and_service_unit():
    points = data.monitoring_points(
        {
            "metrics": [
                {
                    "metric_type": "compute.googleapis.com/instance/cpu/utilization",
                    "time_series": [
                        {
                            "metricKind": "GAUGE",
                            "resource": {"labels": {"instance_id": "vm-1"}},
                            "points": [
                                {
                                    "interval": {"endTime": "2026-11-13T00:00:00Z"},
                                    "value": {"doubleValue": 0.25},
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )
    assert points[0]["Service"] == "Compute"
    assert points[0]["Unit"] == "fraction"
    assert points[0]["Kind"] == "GAUGE"
    assert points[0]["Value"] == 0.25


def test_download_normalizes_all_four_cost_measures_without_losing_source_columns(economics_audit):
    root, _, _ = economics_audit
    [row] = data.downloaded_data(data.discover_audits([root]))["costs"]
    for normalized, provider in (
        ("list_cost", "ListCost"),
        ("contracted_cost", "ContractedCost"),
        ("billed_cost", "BilledCost"),
        ("effective_cost", "EffectiveCost"),
    ):
        assert row[normalized] == row[provider] == cost_row("1.2")[provider]


@pytest.mark.parametrize(
    "resource_key,resource_type",
    [
        ("instance_id", "gce_instance"),
        ("bucket_name", "gcs_bucket"),
        ("topic_id", "pubsub_topic"),
        ("model_user_id", "aiplatform.googleapis.com/PublisherModel"),
    ],
)
def test_monitoring_labels_identify_resource_before_repeated_project(resource_key, resource_type):
    def series(name, type_name=resource_type):
        return {
            "metric": {"labels": {"response_code": "200", "method": "read"}},
            "resource": {
                "type": type_name,
                "labels": {"project_id": "same-project", resource_key: name},
            },
            "points": [
                {"interval": {"endTime": "2026-11-13T00:00:00Z"}, "value": {"int64Value": "1"}}
            ],
        }

    first, second = series("resource-one"), series("resource-two")
    points = data.monitoring_points(
        {"metrics": [{"metric_type": "metric-test", "time_series": [first, second]}]}
    )
    assert points[0]["Series"].startswith("resource-one / method=read / response_code=200")
    assert points[1]["Series"].startswith("resource-two /")
    assert points[0]["Series"] != points[1]["Series"]
    assert json.loads(points[0]["Resource"]) == first["resource"]["labels"]
    assert json.loads(points[0]["Labels"]) == first["metric"]["labels"]
    assert points[0]["Resource type"] == resource_type
    reordered = data.monitoring_points(
        {"metrics": [{"metric_type": "metric-test", "time_series": [second, first]}]}
    )
    assert reordered[1]["Series"] == points[0]["Series"]
    other_type = data.monitoring_points(
        {
            "metrics": [
                {
                    "metric_type": "metric-test",
                    "time_series": [series("resource-one", "other-resource-type")],
                }
            ]
        }
    )
    assert other_type[0]["Series"] != points[0]["Series"]
