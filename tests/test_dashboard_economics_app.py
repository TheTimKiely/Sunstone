import csv
import hashlib
import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest
from test_dashboard_economics import economics_audit

from sunstone.config import REPO_ROOT
from workloads.dashboard import economics_data

APP = REPO_ROOT / "src/workloads/dashboard/app.py"


@pytest.fixture(autouse=True)
def isolated_reads(monkeypatch):
    import streamlit as st

    st.cache_data.clear()
    mock = Mock(side_effect=AssertionError("PostgreSQL must only be queried when selected"))
    monkeypatch.setattr(economics_data, "read_postgres", mock)
    # The data status and CloudWatch usage panels read PostgreSQL too; give them nothing.
    monkeypatch.setattr(economics_data, "read_billing_status", lambda *args: [])
    monkeypatch.setattr(economics_data, "read_provider_usage_metrics", lambda *args: [])
    monkeypatch.setattr("workloads.dashboard.pricing_view.read_catalog", lambda *args: {})
    yield mock
    st.cache_data.clear()


def open_page(monkeypatch, root, page):
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(root))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(root / "no-runs"))
    app = AppTest.from_file(str(APP), default_timeout=20).run()
    app.switch_page(f"app_pages/{page}.py").run()
    app.text_input(key=page + ":project").set_value("project-test").run()
    app.text_input(key=page + ":period").set_value("2026-11").run()
    if page == "billing":
        # The Billing page starts on PostgreSQL; these tests read the downloaded audit.
        app.sidebar.segmented_control(key="billing:source").set_value("Downloaded audit").run()
    return app


def text(app):
    return "\n".join(
        str(element.value)
        for kind in (
            "title",
            "subheader",
            "caption",
            "markdown",
            "info",
            "warning",
            "error",
            "code",
        )
        for element in app.get(kind)
    )


@pytest.mark.parametrize(
    "page,first_metric",
    [("billing", "Billed cost"), ("usage", "Cloud services"), ("telemetry", "Services")],
)
def test_overview_precedes_charts_and_instructions_stay_collapsed(
    monkeypatch, economics_audit, page, first_metric
):
    root, _, _ = economics_audit
    app = open_page(monkeypatch, root, page)
    assert not app.exception
    assert app.main.metric[0].label == first_metric
    elements = list(app.main)
    assert next(i for i, item in enumerate(elements) if item.type == "metric") < next(
        i for i, item in enumerate(elements) if item.type == "echarts_chart"
    )
    assert app.sidebar.text_input(key=page + ":project").value == "project-test"
    assert app.sidebar.text_input(key=page + ":period").value == "2026-11"
    assert not app.main.text_input
    if page != "telemetry":
        assert app.sidebar.segmented_control(key=page + ":source").value == "Downloaded audit"
        assert not app.main.segmented_control
    expander = next(item for item in app.expander if item.label == "Add or refresh this data")
    assert expander.proto.expanded is False
    assert elements.index(expander) > max(
        i for i, item in enumerate(elements) if item.type == "echarts_chart"
    )
    assert "--ingest" in "\n".join(str(item.value) for item in app.code)


def test_exact_source_records_are_loaded_when_details_open(monkeypatch, economics_audit):
    root, _, _ = economics_audit
    app = open_page(monkeypatch, root, "billing")
    # Cost by provider, cost by charge category, usage before credits and Service totals,
    # not the full raw fact table.
    assert len(app.dataframe) == 4
    service_totals = next(
        item.value
        for item in app.dataframe
        if "Service" in item.value and "Billed cost" in item.value
    )
    assert "USD 0.01234567890123456789" in service_totals["Billed cost"].tolist()
    app.session_state["billing:records"] = True
    app.run()
    assert not app.exception
    raw = next(item.value for item in app.dataframe if "source_filename" in item.value)
    assert raw.iloc[0]["billed_cost"] == "0.01234567890123456789"
    assert raw.iloc[0]["source_filename"] == "provider-focus.csv"
    assert raw.iloc[0]["source_sha256"]
    app.session_state["billing:records"] = False
    app.run()
    assert not any("source_filename" in item.value for item in app.dataframe)


def test_usage_exposes_all_service_meters_without_mixing_units(monkeypatch, economics_audit):
    from focus_fixtures import cost_row

    root, directory, report = economics_audit
    rows = [
        cost_row("1.2"),
        {
            **cost_row("1.2"),
            "ServiceName": "Cloud Storage",
            "SkuId": "storage-bytes",
            "ConsumedQuantity": "2048",
            "ConsumedUnit": "Bytes",
        },
    ]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    raw = buffer.getvalue().encode()
    (directory / "provider-focus.csv").write_bytes(raw)
    report["focus"]["sha256"] = hashlib.sha256(raw).hexdigest()
    (directory / "audit.json").write_text(json.dumps(report))
    app = open_page(monkeypatch, root, "usage")
    assert not app.exception
    assert app.metric[0].label == "Cloud services" and app.metric[0].value == "2"
    assert [metric.label for metric in app.metric[:4]] == [
        "Cloud services",
        "SKUs reported",
        "Cost and usage line items",
        "Application requests",
    ]
    meters = next(item.value for item in app.dataframe if "Consumed quantity" in item.value)
    assert set(meters["Consumed unit"]) == {"Tokens", "Bytes"}
    assert len(meters) == 2
    assert (
        dict(zip(meters["Consumed unit"], meters["Consumed quantity"], strict=True))["Bytes"]
        == "2,048"
    )
    assert {"Service name", "SKU ID", "Consumed quantity", "Consumed unit"}.issubset(
        meters.columns
    )
    assert "Consumed quantity by service and SKU" in text(app) and "Consumption over time" in text(
        app
    )
    assert not any(
        label in text(app)
        for label in ["Usage meters", "Reported quantities", "Explore a usage meter"]
    )
    app.selectbox(key="usage:service-filter").set_value("Cloud Storage").run()
    meter_chart = next(
        item for item in app.get("echarts_chart") if "Consumed quantity" in item.proto.alt
    )
    assert "Bytes" in meter_chart.proto.alt
    app.selectbox(key="usage:service-filter").set_value("Vertex AI").run()
    meter_chart = next(
        item for item in app.get("echarts_chart") if "Consumed quantity" in item.proto.alt
    )
    assert "Tokens" in meter_chart.proto.alt
    app.session_state["usage:requests"] = True
    app.run()
    assert any(
        "test-request" in item.value.get("usage_id", []).tolist()
        for item in app.dataframe
        if "usage_id" in item.value
    )


def test_sku_card_counts_identifiers_while_consumption_keeps_units_separate(
    monkeypatch, economics_audit
):
    from focus_fixtures import cost_row

    root, directory, report = economics_audit
    base = cost_row("1.2")
    rows = [base, {**base, "ConsumedUnit": "tokens"}, base]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(base))
    writer.writeheader()
    writer.writerows(rows)
    raw = buffer.getvalue().encode()
    (directory / "provider-focus.csv").write_bytes(raw)
    report["focus"]["sha256"] = hashlib.sha256(raw).hexdigest()
    (directory / "audit.json").write_text(json.dumps(report))
    app = open_page(monkeypatch, root, "usage")
    assert not app.exception and not app.error
    assert next(metric.value for metric in app.metric if metric.label == "SKUs reported") == "1"
    assert (
        next(metric.value for metric in app.metric if metric.label == "Cost and usage line items")
        == "3"
    )
    consumption = next(item.value for item in app.dataframe if "Consumed quantity" in item.value)
    assert set(consumption["Consumed unit"]) == {"Tokens", "tokens"}
    assert len(consumption) == 2


def test_empty_billing_does_not_draw_zero_cost_graphs(monkeypatch, economics_audit):
    root, directory, report = economics_audit
    (directory / "provider-focus.csv").unlink()
    report["focus"]["status"] = "EMPTY"
    (directory / "audit.json").write_text(json.dumps(report))
    app = open_page(monkeypatch, root, "billing")
    assert not app.exception
    assert "Missing billing data does not mean zero cost" in text(app)
    assert "Not available" in [metric.value for metric in app.metric]
    assert not app.get("echarts_chart")
    assert "--telemetry" not in "\n".join(str(item.value) for item in app.code)


def test_postgres_source_loads_only_on_selection_and_refreshes(
    monkeypatch, economics_audit, isolated_reads
):
    root, directory, report = economics_audit
    isolated_reads.side_effect = None
    isolated_reads.return_value = {
        "source": "PostgreSQL imports",
        "costs": [],
        "usage": [],
        "unattributed_usage": 2,
    }
    app = open_page(monkeypatch, root, "usage")
    isolated_reads.assert_not_called()
    app.get("button_group")[0].set_value("PostgreSQL imports").run()
    assert not app.exception
    # On PostgreSQL imports the AWS checkbox is enabled, so both ticked providers are read.
    isolated_reads.assert_called_once_with(
        "project-test", "2026-11", ("Google Cloud", "AWS"), None
    )
    assert "older GCP application record" in text(app)
    app.run()
    isolated_reads.assert_called_once()
    app.button(key="usage:refresh").click().run()
    assert isolated_reads.call_count == 2


def test_billing_starts_on_postgresql_and_combines_the_ticked_providers(
    monkeypatch, economics_audit, isolated_reads
):
    root, _, _ = economics_audit
    isolated_reads.side_effect = None
    isolated_reads.return_value = {
        "source": "PostgreSQL imports",
        "costs": [
            {
                "provider": provider,
                "billing_currency": "USD",
                "billed_cost": billed,
                "effective_cost": billed,
                "list_cost": billed,
                "service_name": service,
                "charge_period_start": "2026-11-02T00:00:00Z",
            }
            for provider, billed, service in [
                ("AWS", "10.00", "Amazon Bedrock"),
                ("Google Cloud", "2.50", "Vertex AI"),
            ]
        ],
        "usage": [],
        "unattributed_usage": 0,
    }
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(root))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(root / "no-runs"))
    app = AppTest.from_file(str(APP), default_timeout=20).run()
    app.switch_page("app_pages/billing.py").run()
    app.text_input(key="billing:project").set_value("project-test").run()
    app.text_input(key="billing:period").set_value("2026-11").run()

    assert not app.exception
    assert app.sidebar.segmented_control(key="billing:source").value == "PostgreSQL imports"
    isolated_reads.assert_called_with("project-test", "2026-11", ("Google Cloud", "AWS"), None)
    by_provider = next(item.value for item in app.dataframe if "Provider" in item.value)
    assert by_provider["Provider"].tolist() == ["AWS", "Google Cloud"]
    assert by_provider["Billed cost"].tolist() == ["USD 10", "USD 2.5"]

    app.checkbox(key="billing:provider:Google Cloud").uncheck().run()
    isolated_reads.assert_called_with("project-test", "2026-11", ("AWS",), None)
    app.text_input(key="billing:aws-account").set_value("123456789012").run()
    isolated_reads.assert_called_with("project-test", "2026-11", ("AWS",), "123456789012")

    app.sidebar.segmented_control(key="billing:source").set_value("Downloaded audit").run()
    assert app.checkbox(key="billing:provider:AWS").disabled


def test_telemetry_service_filters_coverage_and_audit_details(
    monkeypatch, economics_audit, isolated_reads
):
    root, directory, report = economics_audit
    monitoring = json.loads((directory / "cloud-monitoring.json").read_text())

    def compute_series(instance):
        return {
            "metricKind": "GAUGE",
            "metric": {"labels": {}},
            "resource": {
                "type": "gce_instance",
                "labels": {"project_id": "project-test", "instance_id": instance},
            },
            "points": [
                {"interval": {"endTime": "2026-11-13T21:01:00Z"}, "value": {"doubleValue": 0.25}}
            ],
        }

    monitoring["metrics"].extend(
        [
            {
                "metric_type": "compute.googleapis.com/instance/cpu/utilization",
                "status": "FOUND",
                "time_series": [compute_series("vm-a"), compute_series("vm-b")],
            },
            {
                "metric_type": "storage.googleapis.com/storage/total_bytes",
                "status": "EMPTY",
                "time_series": [],
            },
            {
                "metric_type": "serviceruntime.googleapis.com/api/request_count",
                "status": "ERROR",
                "time_series": [],
            },
        ]
    )
    monitoring.update(status="PARTIAL", errors=["API permission denied"])
    raw = json.dumps(monitoring).encode()
    (directory / "cloud-monitoring.json").write_bytes(raw)
    report["cloud_monitoring"]["sha256"] = hashlib.sha256(raw).hexdigest()
    (directory / "audit.json").write_text(json.dumps(report))
    app = open_page(monkeypatch, root, "telemetry")
    assert not app.exception
    assert app.metric[0].value == "2 / 6"
    assert next(item for item in app.metric if item.label == "Collection issues").value == "1"
    assert not app.dataframe  # Detailed tables are deferred until opened.
    app.pills(key="telemetry:service").set_value("Compute").run()
    assert len(app.get("echarts_chart")) == 1
    series = app.multiselect[0]
    assert len(series.options) == 2 and "vm-a" in series.options[0]
    series.set_value([series.value[1]]).run()
    assert "1 of 2 series shown" in text(app)
    app.pills(key="telemetry:service").set_value("Storage").run()
    assert not app.get("echarts_chart")
    assert "No measured points" in text(app)
    app.session_state["telemetry:details"] = True
    app.run()
    coverage = next(item.value for item in app.dataframe if "Status" in item.value)
    assert {"EMPTY", "ERROR", "NOT COLLECTED", "FOUND"} <= set(coverage["Status"])
    assert "API permission denied" in text(app)
    raw_points = next(item.value for item in app.dataframe if "Resource" in item.value)
    assert any("vm-a" in value for value in raw_points["Resource"])
    app.session_state["telemetry:audits"] = True
    app.run()
    assert any(
        "Database" in item.value and "INGESTED" in item.value["Database"].tolist()
        for item in app.dataframe
    )
    isolated_reads.assert_not_called()


def test_invalid_database_connection_is_actionable_and_does_not_crash(
    monkeypatch, economics_audit, isolated_reads
):
    root, directory, report = economics_audit
    isolated_reads.side_effect = RuntimeError("Database is unavailable")
    app = open_page(monkeypatch, root, "billing")
    app.get("button_group")[0].set_value("PostgreSQL imports").run()
    assert not app.exception
    assert "Database is unavailable" in text(app)
    assert "sunstone db init" in text(app)


def test_billing_shows_the_data_status_of_each_provider(monkeypatch, economics_audit):
    from datetime import UTC, datetime

    from sunstone import billing_status as bs

    def status(provider: str, findings: tuple) -> bs.MonthStatus:
        return bs.MonthStatus(
            provider=provider,
            billing_period="2026-11",
            status=bs.OPEN,
            data_through=datetime(2026, 11, 24, 8, tzinfo=UTC),
            loaded_at=datetime(2026, 11, 24, 17, tzinfo=UTC),
            loaded_file_name="file.csv",
            row_count=394,
            billed_cost_by_currency={},
            findings=findings,
        )

    statuses = [
        status("aws", (bs.Finding(bs.OK, "394 rows, as the load recorded."),)),
        status("gcp", (bs.Finding(bs.ATTENTION, "A newer download has not been loaded."),)),
    ]
    monkeypatch.setattr(economics_data, "read_billing_status", lambda *args: statuses)
    monkeypatch.setattr(
        economics_data,
        "read_postgres",
        lambda *args: {"source": "PostgreSQL imports", "costs": [], "usage": []},
    )
    root, _, _ = economics_audit
    monkeypatch.setenv("SUNSTONE_AUDIT_DIRS", str(root))
    monkeypatch.setenv("SUNSTONE_RUNS_DIR", str(root / "no-runs"))
    app = AppTest.from_file(str(APP), default_timeout=20).run()
    app.switch_page("app_pages/billing.py").run()
    app.text_input(key="billing:project").set_value("project-test").run()
    app.text_input(key="billing:period").set_value("2026-11").run()

    assert not app.exception
    table = next(item.value for item in app.dataframe if "Needs attention" in item.value)
    assert table["Provider"].tolist() == ["AWS", "Google Cloud"]
    assert table["Status"].tolist() == ["Open (provisional)"] * 2
    assert table["Needs attention"].tolist() == ["No", "Yes"]
    assert any("needs attention" in warning.value for warning in app.warning)


def test_usage_shows_aws_quantities_and_bedrock_usage_on_postgresql(monkeypatch, economics_audit):
    from datetime import UTC, datetime
    from decimal import Decimal

    aws_meter = {
        "provider": "AWS",
        "billing_currency": "USD",
        "billed_cost": "0.0365",
        "effective_cost": "0.0365",
        "service_name": "Amazon Bedrock Service",
        "sku_id": "USE2-kimi-input-tokens",
        "consumed_quantity": "0.321",
        "consumed_unit": "1000 Tokens",
        "charge_category": "Usage",
        "charge_period_start": "2026-11-16T00:00:00Z",
        "charge_period_end": "2026-11-17T00:00:00Z",
    }
    monkeypatch.setattr(
        economics_data,
        "read_postgres",
        lambda *args: {"source": "PostgreSQL imports", "costs": [aws_meter], "usage": []},
    )
    usage_rows = [
        {
            "region_id": "us-east-2",
            "model_id": "anthropic.claude-3-haiku-20240307-v1:0",
            "metric_name": name,
            "metric_unit": unit,
            "period_start": datetime(2026, 11, 24, 17, tzinfo=UTC),
            "metric_value": Decimal(value),
        }
        for name, unit, value in (
            ("Invocations", "Count", "11"),
            ("InputTokenCount", "Tokens", "2420"),
            ("OutputTokenCount", "Tokens", "1100"),
        )
    ]
    monkeypatch.setattr(economics_data, "read_provider_usage_metrics", lambda *args: usage_rows)
    root, _, _ = economics_audit
    app = open_page(monkeypatch, root, "usage")
    app.sidebar.segmented_control(key="usage:source").set_value("PostgreSQL imports").run()

    assert not app.exception
    meters = next(item.value for item in app.dataframe if "Consumed quantity" in item.value)
    assert meters["Provider"].tolist() == ["AWS"]
    bedrock = next(item.value for item in app.dataframe if "Model" in item.value)
    assert bedrock["Calls"].tolist() == ["11"]
    assert bedrock["Input tokens"].tolist() == ["2,420"]
    assert "Amazon Bedrock usage from CloudWatch" in text(app)


def test_usage_says_how_to_create_the_cloudwatch_table_when_it_is_missing(
    monkeypatch, economics_audit
):
    monkeypatch.setattr(
        economics_data,
        "read_postgres",
        lambda *args: {"source": "PostgreSQL imports", "costs": [], "usage": []},
    )
    monkeypatch.setattr(economics_data, "read_provider_usage_metrics", lambda *args: None)
    root, _, _ = economics_audit
    app = open_page(monkeypatch, root, "usage")
    app.sidebar.segmented_control(key="usage:source").set_value("PostgreSQL imports").run()

    assert not app.exception
    assert "sunstone db init" in text(app)
