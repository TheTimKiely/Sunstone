import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("google.cloud.bigquery")

from focus_fixtures import cost_row
from sunstone.billing.gcp_audit import USAGE_COLUMNS, local_usage, merge_usage, sync_gcp

PROJECT = "project-test"
FOCUS = f"{PROJECT}.immutable.gcp_billing_export_focus_ACCOUNT"


class EmptyMonitoring:
    def get(self, *args, **kwargs):
        return SimpleNamespace(status_code=200, json=lambda: {})


def usage_row():
    row = dict.fromkeys(USAGE_COLUMNS, "")
    row.update(
        usage_id="usage-real-test",
        use_case_id="UC-TEST",
        workload_id="WL-TEST",
        provider="gcp",
        model_id="gemini-test",
        successful="true",
        source_system="gcp-vertex-ai",
        source_record_id="provider-response-test",
        occurred_at="2026-11-13T21:00:00+00:00",
        input_tokens="164",
        output_tokens="35",
        evidence_class="OBSERVED",
        metadata_json='{"run_id":"run-1"}',
    )
    return row


@pytest.fixture
def audit_setup(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"gcp_project": PROJECT, "gcp_billing_dataset": "usage"}))
    root = tmp_path / "runs"
    run = root / "run-1"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text(
        json.dumps({"project": PROJECT, "run_id": "run-1", "status": "complete"})
    )
    with (run / "ai_usage.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=USAGE_COLUMNS)
        writer.writeheader()
        writer.writerow(usage_row())
    return {
        "config_path": config,
        "usage_root": root,
        "output_root": tmp_path / "audits",
        "period": "2026-11",
        "emit": lambda line: None,
        "domain": "usage",
        "telemetry": True,
        "monitoring_session": EmptyMonitoring(),
    }


class Rows(list):
    def __init__(self, rows, headers=()):
        super().__init__(rows)
        self.schema = [SimpleNamespace(name=name) for name in headers]


class AuditClient:
    def __init__(self, *, billing_rows=0, discovered=True, cloud_usage=True):
        self.billing_rows, self.discovered, self.cloud_usage = (
            billing_rows,
            discovered,
            cloud_usage,
        )
        self.calls = []

    def get_table(self, table):
        return SimpleNamespace(
            table_id=table.split(".")[-1],
            location="US",
            num_rows=self.billing_rows,
            modified=datetime.now(timezone.utc),
        )

    def list_datasets(self, **kwargs):
        return [
            SimpleNamespace(project=PROJECT, dataset_id=name, reference=name)
            for name in ("usage", "immutable")
        ]

    def list_tables(self, reference):
        return (
            [SimpleNamespace(table_id="gcp_billing_export_focus_ACCOUNT")]
            if self.discovered and reference == "immutable"
            else []
        )

    def query(self, sql, **kwargs):
        self.calls.append((sql, kwargs))
        if "lab_ai_requests" in sql:
            row = {
                **usage_row(),
                "occurred_at": datetime(2026, 11, 13, 21, tzinfo=timezone.utc),
                "successful": True,
            }
            result = Rows([row] if self.cloud_usage else [])
        elif "COUNT(*) AS project_rows" in sql:
            result = Rows([{"project_rows": self.billing_rows, "period_rows": self.billing_rows}])
        else:
            assert sql.startswith("SELECT *")
            row = cost_row("1.2")
            row["SubAccountId"] = PROJECT
            result = Rows([row] if self.billing_rows else [], row)
        return SimpleNamespace(
            job_id=f"job-{len(self.calls)}",
            total_bytes_billed=10 * 1024 * 1024,
            total_bytes_processed=100,
            result=lambda **options: result,
        )


class GooglePreviewClient(AuditClient):
    """Actual Google table gaps observed in the user's metadata-only probe."""

    def query(self, sql, **kwargs):
        job = super().query(sql, **kwargs)
        if sql.startswith("SELECT *"):
            row = cost_row("1.2")
            for field in ("BillingAccountName", "InvoiceIssuerName", "ServiceCategory"):
                del row[field]
            job.result = lambda **options: Rows([row] if self.billing_rows else [], row)
        return job


def test_local_usage_includes_failed_unknown_tokens_without_inventing_zero(audit_setup):
    path = audit_setup["usage_root"] / "run-1/ai_usage.csv"
    row = {**usage_row(), "successful": "false", "input_tokens": "", "output_tokens": ""}
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=USAGE_COLUMNS)
        writer.writeheader()
        writer.writerow(row)
    summary, rows = local_usage(audit_setup["usage_root"], PROJECT, "2026-11")
    assert summary["records"] == 1 and summary["failed"] == 1
    assert summary["input_tokens"] == {"known_total": 0, "missing_count": 1}


def test_local_only_never_creates_cloud_client_or_contacts_database(audit_setup, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Cloud client must not be initialized")

    monkeypatch.setattr("google.cloud.bigquery.Client", forbidden)
    report = sync_gcp(**audit_setup, local_only=True)
    assert report["status"] == "LOCAL_ONLY"
    assert report["application_usage"]["records"] == 1
    assert Path(report["application_usage"]["csv"]).exists()
    assert (
        json.loads(Path(report["report_path"]).read_text())["application_usage"]["successful"] == 1
    )


def test_usage_replicas_deduplicate_timezone_spelling_and_numeric_format():
    row = usage_row()
    copy = {**row, "occurred_at": "2026-11-13T21:00:00Z", "input_tokens": 164, "successful": True}
    rows, duplicates = merge_usage([[row], [copy]])
    assert len(rows) == 1 and duplicates == 1
    with pytest.raises(ValueError, match="Conflicting replicas"):
        merge_usage([[row], [{**row, "input_tokens": "999"}]])


def test_empty_billing_is_distinct_from_real_usage_and_does_not_clear_database(audit_setup):
    report = sync_gcp(**audit_setup, client=AuditClient())
    assert report["status"] == "PROVIDER_DATA_UNAVAILABLE"
    assert report["cloud_usage"]["records"] == 1
    assert report["application_usage"]["records"] == 1  # Not local + BigQuery = two requests.
    assert report["focus"]["table"] == FOCUS
    assert report["focus"]["status"] == "EMPTY"
    assert report["database"]["cost_ingested"] == 0
    assert not list(Path(report["directory"]).glob("provider-focus*"))
    assert "does not establish whether operational activity occurred" in " ".join(
        report["diagnoses"]
    )


def test_download_preserves_provider_focus_and_tracks_shared_budget(audit_setup):
    client = AuditClient(billing_rows=1)
    report = sync_gcp(**audit_setup, client=client, maximum_bytes_billed=100 * 1024 * 1024)
    assert report["status"] == "COMPLETE", report["errors"]
    assert report["focus"]["status"] == "DOWNLOADED"
    assert report["focus"]["records"] == 1
    assert report["focus"]["version"] == "1.2"
    with Path(report["focus"]["csv"]).open(newline="") as handle:
        [row] = list(csv.DictReader(handle))
    assert row["BilledCost"] == cost_row("1.2")["BilledCost"]
    assert report["query_bytes_billed"] == 30 * 1024 * 1024
    # The FOCUS download's free dry run (third call) estimates without spending the shared budget.
    assert [kwargs["job_config"].maximum_bytes_billed for _, kwargs in client.calls] == [
        100 * 1024 * 1024,
        90 * 1024 * 1024,
        80 * 1024 * 1024,
        80 * 1024 * 1024,
    ]
    assert [kwargs["job_config"].dry_run is True for _, kwargs in client.calls] == [
        False,
        False,
        True,
        False,
    ]
    assert report["provenance_run_id"]
    assert report["database"]["status"] == "NOT_REQUESTED"


def test_no_focus_export_is_configuration_diagnosis_not_no_usage(audit_setup):
    report = sync_gcp(**audit_setup, client=AuditClient(discovered=False))
    assert report["focus"]["status"] == "NO_VISIBLE_EXPORT"
    assert report["application_usage"]["records"] == 1


def test_native_google_preview_gaps_are_recorded_without_inventing_fields(audit_setup):
    report = sync_gcp(**audit_setup, client=GooglePreviewClient(billing_rows=1))
    assert report["status"] == "COMPLETE", report["errors"]
    assert any(
        "InvoiceIssuerName" in message for message in report["focus"]["conformance_warnings"]
    )
    metadata = json.loads(Path(report["focus"]["metadata"]).read_text())
    assert metadata["SourceProfile"] == "gcp-native-focus-1.2"
    with Path(report["focus"]["csv"]).open(newline="") as handle:
        [row] = list(csv.DictReader(handle))
    assert "InvoiceIssuerName" not in row


def test_permissions_failure_is_not_reported_as_empty_billing(audit_setup):
    client = AuditClient()
    client.list_datasets = lambda **kwargs: (_ for _ in ()).throw(PermissionError("access denied"))
    report = sync_gcp(**audit_setup, client=client)
    assert report["status"] == "PARTIAL"
    assert report["focus"]["status"] == "DISCOVERY_INCOMPLETE"
    assert "access denied" in " ".join(report["errors"])
    assert report["application_usage"]["records"] == 1


def test_query_budget_exhaustion_is_an_error_and_never_no_usage(audit_setup):
    report = sync_gcp(
        **audit_setup, client=AuditClient(billing_rows=1), maximum_bytes_billed=10 * 1024 * 1024
    )
    assert report["status"] == "PARTIAL"
    assert any("budget exhausted" in error for error in report["errors"])
    assert report["focus"]["status"] == "ERROR"


def test_ambiguous_accounts_require_explicit_focus_selection(audit_setup):
    client = AuditClient()
    client.list_tables = lambda reference: [
        SimpleNamespace(table_id="gcp_billing_export_focus_A"),
        SimpleNamespace(table_id="gcp_billing_export_focus_B"),
    ]
    report = sync_gcp(**audit_setup, client=client)
    assert report["status"] == "PARTIAL"
    assert report["focus"]["status"] == "AMBIGUOUS"


def test_partial_errors_keep_local_usage_artifact(audit_setup):
    client = AuditClient()
    client.get_table = lambda name: (_ for _ in ()).throw(RuntimeError("connection failed"))
    report = sync_gcp(**audit_setup, client=client)
    assert report["status"] == "PARTIAL"
    assert Path(report["application_usage"]["csv"]).exists()


def test_other_invoice_period_is_reported_explicitly(audit_setup):
    client = AuditClient(billing_rows=1)
    original = client.query

    def query(sql, **kwargs):
        job = original(sql, **kwargs)
        if "COUNT(*) AS project_rows" in sql:
            job.result = lambda **options: Rows(
                [
                    {
                        "project_rows": 5,
                        "period_rows": 0,
                        "first_billing_period": "2026-10-01",
                        "last_billing_period": "2026-10-01",
                    }
                ]
            )
        return job

    client.query = query
    report = sync_gcp(**audit_setup, client=client)
    assert report["focus"]["status"] == "OTHER_PERIOD"
    assert any("other invoice periods" in text for text in report["diagnoses"])


def test_rejects_invalid_inputs_before_any_query(audit_setup):
    with pytest.raises(ValueError, match="cannot be combined"):
        sync_gcp(**audit_setup, local_only=True, ingest=True)


def test_cli_local_check_is_usable_without_placeholder_paths(audit_setup):
    from typer.testing import CliRunner
    from sunstone.cli import app

    args = [
        "usage",
        "sync-gcp",
        "--telemetry",
        "--local-only",
        "--period",
        "2026-11",
        "--config",
        str(audit_setup["config_path"]),
        "--usage-root",
        str(audit_setup["usage_root"]),
        "--output-dir",
        str(audit_setup["output_root"]),
    ]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert "1 attempts" in result.output
    assert "LOCAL_ONLY" in result.output
    assert "Application telemetry CSV:" in result.output


def test_cli_partial_audit_has_nonzero_exit_code(audit_setup, monkeypatch):
    from typer.testing import CliRunner
    from sunstone.cli import app
    import sunstone.billing.gcp_audit as module

    original = module.sync_gcp

    def run(**kwargs):
        kwargs["client"] = AuditClient()
        kwargs["client"].list_datasets = lambda **options: (_ for _ in ()).throw(
            PermissionError("not authorized")
        )
        return original(**kwargs)

    monkeypatch.setattr(module, "sync_gcp", run)
    result = CliRunner().invoke(
        app,
        [
            "billing",
            "sync-gcp",
            "--config",
            str(audit_setup["config_path"]),
            "--output-dir",
            str(audit_setup["output_root"]),
            "--billing-period",
            "2026-11",
        ],
    )
    assert result.exit_code == 3
    assert "not authorized" in result.output


def test_standalone_download_prints_a_complete_import_command_with_the_sidecar(
    tmp_path, monkeypatch
):
    from typer.testing import CliRunner
    from sunstone.cli import app

    output = tmp_path / "my export.csv"
    metadata = tmp_path / "my export.csv.metadata.json"
    monkeypatch.setattr(
        "sunstone.billing.gcp_focus.download_gcp_focus_export",
        lambda *args, **kwargs: (output, metadata),
    )
    result = CliRunner().invoke(
        app,
        [
            "billing",
            "download-gcp-focus",
            "--table",
            FOCUS,
            "--query-project",
            PROJECT,
            "--maximum-bytes-billed",
            "1000000000",
            "--billing-period",
            "2026-11",
            "--sub-account",
            PROJECT,
            "--output",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "sunstone ingest cost" in result.output
    assert f"--metadata '{metadata}'" in result.output
    assert f"--source-system 'gcp-focus:{FOCUS}:project={PROJECT}'" in result.output
    assert "billing-month:2026-11" in result.output


def test_download_takes_missing_options_from_config_toml_and_lands_under_raw_data(
    tmp_path, monkeypatch
):
    from typer.testing import CliRunner
    from sunstone.cli import app

    config = tmp_path / "config.toml"
    config.write_text(
        f'[gcp]\nquery_project = "{PROJECT}"\ntable = "{FOCUS}"\nmaximum_bytes_billed = 5_000_000\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))
    calls = []

    def fake_download(table, billing_period, output, **options):
        calls.append(
            {"table": table, "billing_period": billing_period, "output": output, **options}
        )
        return output, output.with_suffix(".csv.metadata.json")

    monkeypatch.setattr("sunstone.billing.gcp_focus.download_gcp_focus_export", fake_download)
    result = CliRunner().invoke(
        app,
        [
            "billing",
            "download-gcp-focus",
            "--billing-period",
            "2026-11",
            "--maximum-bytes-billed",
            "7000000",
            "--config",
            str(config),
        ],
    )
    assert result.exit_code == 0, result.output
    [call] = calls
    assert (call["table"], call["query_project"]) == (FOCUS, PROJECT)  # from config.toml
    assert call["maximum_bytes_billed"] == 7_000_000  # the command-line option wins
    assert call["output"].parent == tmp_path / "raw" / "gcp" / "2026-11"
    assert call["output"].name.startswith("gcp-focus_2026-11_")
    assert call["provenance_run"].run_id


def test_download_without_a_table_or_config_file_fails_with_exit_code_1(tmp_path):
    from typer.testing import CliRunner
    from sunstone.cli import app

    result = CliRunner().invoke(
        app,
        [
            "billing",
            "download-gcp-focus",
            "--billing-period",
            "2026-11",
            "--config",
            str(tmp_path / "missing.toml"),
        ],
    )
    assert result.exit_code == 1
    assert "Copy config.example.toml to config.toml" in result.stderr


@pytest.mark.parametrize("domain", ["usage", "billing"])
def test_default_commands_do_not_read_any_telemetry_source(audit_setup, monkeypatch, domain):
    from sunstone.billing.gcp_audit import sync_usage_gcp, sync_billing_gcp

    def forbidden(*args, **kwargs):
        raise AssertionError("Telemetry must not be accessed without --telemetry")

    monkeypatch.setattr("sunstone.billing.gcp_audit.local_usage", forbidden)
    monkeypatch.setattr("sunstone.gcp_telemetry.collect_monitoring", forbidden)
    client = AuditClient(billing_rows=1)
    original = client.get_table

    def get_table(name):
        assert "lab_ai_requests" not in name
        return original(name)

    client.get_table = get_table
    options = {
        key: value
        for key, value in audit_setup.items()
        if key not in {"domain", "telemetry", "monitoring_session"}
    }
    command = sync_usage_gcp if domain == "usage" else sync_billing_gcp
    report = command(**options, client=client)
    assert report["status"] == "COMPLETE", report["errors"]
    assert report["telemetry"]["status"] == "NOT_REQUESTED"
    assert "application_usage" not in report
    assert "local_usage" not in report
    assert "cloud_usage" not in report
    assert "cloud_monitoring" not in report
    assert not list(Path(report["directory"]).glob("ai_usage.csv"))
    assert all("lab_ai_requests" not in query for query, _ in client.calls)
    if domain == "usage":
        [meter] = report["provider_usage"]["meters"]
        assert meter["ConsumedQuantity"] == "1000.12345678901234567890"
        assert meter["BilledCost"] == "0.01234567890123456789"
    else:
        assert "provider_usage" not in report
        assert report["billing_summary"]["cost_totals"][0]["currency"] == "USD"


def test_telemetry_flag_calls_monitoring_and_persists_raw_metrics(audit_setup):
    class Monitoring:
        def __init__(self):
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"timeSeries": [{"points": [{"value": {"int64Value": "2"}}]}]},
            )

    monitoring = Monitoring()
    options = {**audit_setup, "monitoring_session": monitoring}
    report = sync_gcp(**options, client=AuditClient())
    assert report["telemetry"]["status"] == "COMPLETE"
    assert report["cloud_monitoring"]["status"] == "FOUND"
    assert len(monitoring.calls) == len(
        __import__("sunstone.gcp_telemetry", fromlist=["METRICS"]).METRICS
    )
    assert Path(report["cloud_monitoring"]["path"]).exists()
    assert report["application_usage"]["records"] == 1
    with Path(report["application_usage"]["csv"]).open(newline="") as handle:
        [row] = list(csv.DictReader(handle))
    assert json.loads(row["metadata_json"])["sunstone_project_id"] == PROJECT


def test_billing_cli_rejects_telemetry_options():
    from typer.testing import CliRunner
    from sunstone.cli import app

    for option in ("--telemetry", "--local-only", "--usage-root"):
        result = CliRunner().invoke(app, ["billing", "sync-gcp", option])
        assert result.exit_code == 2


def test_cli_usage_defaults_to_no_telemetry(audit_setup, monkeypatch):
    from typer.testing import CliRunner
    from sunstone.cli import app
    import sunstone.billing.gcp_audit as module

    original = module.sync_gcp

    def run(**kwargs):
        kwargs["client"] = AuditClient(billing_rows=1)
        return original(**kwargs)

    monkeypatch.setattr(module, "sync_gcp", run)
    result = CliRunner().invoke(
        app,
        [
            "usage",
            "sync-gcp",
            "--config",
            str(audit_setup["config_path"]),
            "--output-dir",
            str(audit_setup["output_root"]),
            "--period",
            "2026-11",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Operational telemetry: not requested" in result.output
    assert "Application telemetry CSV:" not in result.output
