import csv
import json
import re
from datetime import UTC, datetime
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
            modified=datetime.now(UTC),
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
                "occurred_at": datetime(2026, 11, 13, 21, tzinfo=UTC),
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
        "sync",
        "gcp",
        "--telemetry",
        "--local-only",
        "--billing-period",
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

    import sunstone.billing.gcp_audit as module
    from sunstone.cli import app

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
            "sync",
            "gcp",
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


# --no-load keeps these tests away from any database; the --load test adds --load later.
GCP_DOWNLOAD = ["billing", "download", "gcp", "--no-load"]


@pytest.fixture
def gcp_config(tmp_path, monkeypatch):
    """A config.toml with a [gcp] section, with landed files sent to tmp_path/raw."""
    config = tmp_path / "config.toml"
    config.write_text(
        f'[gcp]\nquery_project = "{PROJECT}"\ntable = "{FOCUS}"\nmaximum_bytes_billed = 5_000_000\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))
    return config


def fake_gcp_download(monkeypatch, row_count=3, unchanged=False):
    """Replace the BigQuery download; returns the calls it received."""
    calls = []

    def fake_download(table, billing_period, output, **options):
        calls.append(
            {"table": table, "billing_period": billing_period, "output": output, **options}
        )
        if unchanged:
            return None
        metadata = output.with_suffix(".csv.metadata.json")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("BilledCost\n", encoding="utf-8")
        metadata.write_text(json.dumps({"RecordCount": row_count}), encoding="utf-8")
        return output, metadata

    monkeypatch.setattr("sunstone.billing.gcp_focus.download_gcp_focus_export", fake_download)
    return calls


def test_download_prints_a_load_command_that_needs_only_the_file(
    tmp_path, gcp_config, monkeypatch
):
    from typer.testing import CliRunner

    from sunstone.cli import app

    fake_gcp_download(monkeypatch)
    result = CliRunner().invoke(
        app,
        [
            *GCP_DOWNLOAD,
            "--billing-period",
            "2026-11",
            "--sub-account",
            PROJECT,
            "--config",
            str(gcp_config),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Saved billing period 2026-11:" in result.output
    assert "(3 rows)" in result.output
    landed = next((tmp_path / "raw" / "gcp" / "2026-11").glob("*.csv"))
    assert f"sunstone billing load '{landed}'" in result.output
    assert "--source-system" not in result.output  # the metadata file records it


def test_load_downloads_and_loads_the_google_cloud_month_in_one_command(
    tmp_path, gcp_config, monkeypatch
):
    from contextlib import contextmanager

    from typer.testing import CliRunner

    from sunstone import cli

    fake_gcp_download(monkeypatch)
    loads = []

    @contextmanager
    def no_database():
        yield object()

    def recorded_load(conn, path, **options):
        loads.append({"path": path, **options})
        return 3

    monkeypatch.setattr(cli, "connection", no_database)
    monkeypatch.setattr(cli, "ingest_focus", recorded_load)
    result = CliRunner().invoke(
        cli.app,
        [
            *GCP_DOWNLOAD,
            "--billing-period",
            "2026-11",
            "--sub-account",
            PROJECT,
            "--load",
            "--config",
            str(gcp_config),
        ],
    )
    assert result.exit_code == 0, result.output
    [load] = loads
    assert load["source_system"] == f"gcp-focus:{FOCUS}:project={PROJECT}"
    assert load["snapshot_key"] == "billing-month:2026-11"
    assert load["version"] == "1.2"
    assert "Ingested 3 FOCUS 1.2" in result.output


def test_download_takes_missing_options_from_config_toml_and_lands_under_raw_data(
    tmp_path, gcp_config, monkeypatch
):
    from typer.testing import CliRunner

    from sunstone.cli import app

    calls = fake_gcp_download(monkeypatch)
    result = CliRunner().invoke(
        app,
        [
            *GCP_DOWNLOAD,
            "--billing-period",
            "2026-11",
            "--maximum-bytes-billed",
            "7000000",
            "--config",
            str(gcp_config),
        ],
    )
    assert result.exit_code == 0, result.output
    [call] = calls
    assert (call["table"], call["query_project"]) == (FOCUS, PROJECT)  # from config.toml
    assert call["maximum_bytes_billed"] == 7_000_000  # the command-line option wins
    assert call["output"].parent == tmp_path / "raw" / "gcp" / "2026-11"
    assert call["output"].name.startswith("gcp-focus_2026-11_")
    assert call["provenance_run"].run_id
    assert call["previous_download"] is None  # nothing was downloaded before


def test_download_uses_the_current_month_by_default(gcp_config, monkeypatch):
    from typer.testing import CliRunner

    from sunstone.cli import app

    calls = fake_gcp_download(monkeypatch)
    monkeypatch.setattr("sunstone.cli.current_billing_period", lambda: "2026-10")
    result = CliRunner().invoke(app, [*GCP_DOWNLOAD, "--config", str(gcp_config)])
    assert result.exit_code == 0, result.output
    assert calls[0]["billing_period"] == "2026-10"


def test_an_unchanged_month_is_not_saved_again_unless_forced(tmp_path, gcp_config, monkeypatch):
    from typer.testing import CliRunner

    from sunstone.cli import app

    earlier = tmp_path / "raw" / "gcp" / "2026-11" / "gcp-focus_2026-11_20261101T000000Z.csv"
    earlier.parent.mkdir(parents=True)
    earlier.write_text("BilledCost\n", encoding="utf-8")
    calls = fake_gcp_download(monkeypatch, unchanged=True)
    command = [*GCP_DOWNLOAD, "--billing-period", "2026-11", "--config", str(gcp_config)]

    result = CliRunner().invoke(app, command)

    assert result.exit_code == 0, result.output
    assert calls[0]["previous_download"] == earlier
    assert "Billing period 2026-11 is unchanged since the last download" in result.output
    assert "sunstone billing load" not in result.output

    CliRunner().invoke(app, [*command, "--force"])
    assert calls[1]["previous_download"] is None  # --force saves it regardless


def test_a_dry_run_only_estimates_the_query(gcp_config, monkeypatch):
    from typer.testing import CliRunner

    from sunstone.cli import app

    calls = fake_gcp_download(monkeypatch)
    monkeypatch.setattr(
        "sunstone.billing.gcp_focus.estimate_gcp_focus_download",
        lambda table, billing_period, **options: 12 * 1024 * 1024,
    )
    result = CliRunner().invoke(
        app,
        [*GCP_DOWNLOAD, "--billing-period", "2026-11", "--dry-run", "--config", str(gcp_config)],
    )
    assert result.exit_code == 0, result.output
    assert "Dry run: would download billing period 2026-11 from BigQuery" in result.output
    assert calls == []


def test_a_month_with_no_charges_exits_with_2(gcp_config, monkeypatch):
    from typer.testing import CliRunner

    from sunstone.cli import app

    fake_gcp_download(monkeypatch, row_count=0)
    result = CliRunner().invoke(
        app, [*GCP_DOWNLOAD, "--billing-period", "2026-11", "--config", str(gcp_config)]
    )
    assert result.exit_code == 2
    assert "No Google Cloud FOCUS charges for billing period 2026-11 yet." in result.output


def test_download_without_a_table_or_config_file_fails_with_exit_code_1(tmp_path):
    from typer.testing import CliRunner

    from sunstone.cli import app

    result = CliRunner().invoke(
        app,
        [
            "billing",
            "download",
            "gcp",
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
    from sunstone.billing.gcp_audit import sync_billing_gcp, sync_usage_gcp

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
        result = CliRunner().invoke(app, ["billing", "sync", "gcp", option])
        assert result.exit_code == 2


def test_cli_usage_defaults_to_no_telemetry(audit_setup, monkeypatch):
    from typer.testing import CliRunner

    import sunstone.billing.gcp_audit as module
    from sunstone.cli import app

    original = module.sync_gcp

    def run(**kwargs):
        kwargs["client"] = AuditClient(billing_rows=1)
        return original(**kwargs)

    monkeypatch.setattr(module, "sync_gcp", run)
    result = CliRunner().invoke(
        app,
        [
            "usage",
            "sync",
            "gcp",
            "--config",
            str(audit_setup["config_path"]),
            "--output-dir",
            str(audit_setup["output_root"]),
            "--billing-period",
            "2026-11",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Operational telemetry: not requested" in result.output
    assert "Application telemetry CSV:" not in result.output


@pytest.mark.parametrize(
    "command",
    [["billing", "sync", "gcp"], ["usage", "sync", "gcp"], ["pricing", "sync", "gcp"]],
)
def test_every_sync_command_takes_a_billing_period_and_refuses_a_malformed_one(command):
    from typer.testing import CliRunner

    from sunstone.cli import app

    result = CliRunner().invoke(app, [*command, "--billing-period", "2026-13"])
    assert result.exit_code == 2
    without_colour = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    message_words = " ".join(re.sub(r"[─-╿]", " ", without_colour).split())
    assert "'2026-13' is not a billing month in the form YYYY-MM" in message_words
