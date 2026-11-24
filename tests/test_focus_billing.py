import hashlib
import json
import re
from decimal import Decimal

import pytest
from bulk_fakes import RecordingConnection as Mock
from bulk_fakes import mapped_inserts
from focus_fixtures import FOCUS_14_COLUMNS, cost_row, csv_bytes, supplemental_row, write_csv
from typer.testing import CliRunner

from sunstone import cli
from sunstone.focus_dataset import columns, validate_focus_data
from sunstone.provider_billing import TRANSFORMATION_VERSION, ingest_focus


def inserts(conn, table):
    return [values for _, values in mapped_inserts(conn, table)]


def test_catalog_matches_published_release_datasets():
    assert set(columns("1.4")) == set(FOCUS_14_COLUMNS)
    assert len(FOCUS_14_COLUMNS) == 65
    assert [len(columns(version)) for version in ("1.0", "1.1", "1.2", "1.3", "1.4")] == [
        43,
        50,
        57,
        63,
        65,
    ]
    assert len(columns("1.4", "billing_period")) == 6
    assert len(columns("1.4", "contract_commitment")) == 30
    assert len(columns("1.4", "invoice_detail")) == 22
    assert "ProviderName" not in columns("1.3")


@pytest.mark.parametrize("version", ["1.0", "1.1", "1.2", "1.3", "1.4"])
def test_full_provider_file_needs_no_sunstone_extensions(version, tmp_path):
    row = cost_row(version)
    row["x_ProviderCredits"] = '[{"Amount":"-0.001","Type":"PROMOTION"}]'
    path = write_csv(tmp_path / "provider.csv", [row])
    conn = Mock()
    assert (
        ingest_focus(
            conn, path, version=version, source_system="provider-test", snapshot_key="2026-11"
        )
        == 1
    )
    [fact] = inserts(conn, "fact_cost")
    assert fact["provider_name"] == "Google Cloud"
    assert fact["billed_cost"] == Decimal(row["BilledCost"])
    assert fact["effective_cost"] == Decimal(row["EffectiveCost"])
    assert fact["evidence_class"] == "FINANCIAL"
    assert fact["use_case_id"] == "UC-UNALLOCATED"
    assert fact["workload_id"] is None
    assert json.loads(fact["source_payload"]) == row
    assert fact["focus_version"] == version
    [batch] = inserts(conn, "ingestion_batch")
    assert batch["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert batch["transformation_version"] == TRANSFORMATION_VERSION
    assert batch["record_count"] == 1
    conn.commit.assert_called_once()


@pytest.mark.parametrize("dataset", ["billing_period", "contract_commitment", "invoice_detail"])
def test_supporting_datasets_preserve_every_field_separately_from_cost(dataset, tmp_path):
    row = supplemental_row(dataset)
    path = write_csv(tmp_path / "supporting.csv", [row])
    conn = Mock()
    assert (
        ingest_focus(
            conn,
            path,
            version="1.4",
            source_system="test",
            snapshot_key="2026-11",
            dataset=dataset,
        )
        == 1
    )
    assert len(inserts(conn, "focus_" + dataset)) == 1
    assert (
        inserts(conn, "fact_cost") == []
    )  # Invoice/commitment totals must never be counted again as expense.
    assert json.loads(inserts(conn, "focus_" + dataset)[0]["source_payload"]) == row


def test_identical_billing_rows_remain_distinct_but_reimport_is_stable(tmp_path):
    row = cost_row()
    path = write_csv(tmp_path / "rows.csv", [row, row])
    conn = Mock()
    ingest_focus(conn, path, version="1.4", source_system="test", snapshot_key="2026-11")
    ingest_focus(conn, path, version="1.4", source_system="test", snapshot_key="2026-11")
    first, second, third, fourth = inserts(conn, "fact_cost")
    assert first["cost_id"] != second["cost_id"]
    assert first["cost_id"] == third["cost_id"]
    assert second["cost_id"] == fourth["cost_id"]
    assert first["ingestion_batch_id"] != third["ingestion_batch_id"]
    deletions = [call for call in conn.execute.call_args_list if call.args[0].startswith("DELETE")]
    assert len(deletions) == 2
    assert all(
        "provider_snapshot_id = %s AND ingestion_batch_id <> %s" in call.args[0]
        for call in deletions
    )


def test_explicit_attribution_and_metadata_bytes_are_preserved(tmp_path):
    row = cost_row()
    row["x_SunstoneUseCaseId"] = "UC-SOURCE"
    path = write_csv(tmp_path / "source.csv", [row])
    metadata = tmp_path / "metadata.json"
    raw = b'\xef\xbb\xbf{ "FocusVersion":"1.4", "x_Provider":"test" }\r\n'
    metadata.write_bytes(raw)
    conn = Mock()
    ingest_focus(
        conn,
        path,
        version="1.4",
        source_system="test",
        snapshot_key="2026-11",
        use_case_id="UC-EXPLICIT",
        workload_id="WL-EXPLICIT",
        metadata_path=metadata,
    )
    [fact] = inserts(conn, "fact_cost")
    assert (fact["use_case_id"], fact["workload_id"]) == ("UC-EXPLICIT", "WL-EXPLICIT")
    [batch] = inserts(conn, "ingestion_batch")
    assert batch["source_metadata_sha256"] == hashlib.sha256(raw).hexdigest()
    assert batch["source_metadata_filename"] == "metadata.json"
    assert json.loads(batch["source_metadata"])["FocusVersion"] == "1.4"


@pytest.mark.parametrize(
    "field,value",
    [
        ("BilledCost", "NaN"),
        ("EffectiveCost", "Infinity"),
        ("ListCost", "abc"),
        ("BillingCurrency", ""),
        ("ServiceProviderName", " "),
        ("Tags", "[]"),
        ("Tags", '{"a":NaN}'),
        ("ChargeCategory", "MadeUp"),
        ("ChargePeriodStart", "2026-11-12T12:00:00"),
        ("ChargePeriodEnd", "2026-11-12T11:00:00Z"),
        ("ContractApplied", '{"Elements":[{"ContractId":"c"}]}'),
        ("AllocatedMethodDetails", '{"Elements":[{"AllocatedRatio":1.1}]}'),
    ],
)
def test_invalid_provider_data_is_rejected_before_any_database_write(field, value, tmp_path):
    row = cost_row()
    row[field] = value
    path = write_csv(tmp_path / "invalid.csv", [row])
    conn = Mock()
    with pytest.raises(ValueError, match=field.split("Period")[0]):
        ingest_focus(conn, path, version="1.4", source_system="test", snapshot_key="month")
    conn.execute.assert_not_called()


def test_negative_credits_null_quantities_and_non_dollar_currencies_are_valid():
    row = cost_row()
    row.update(
        ChargeCategory="Credit",
        BilledCost="-123.000000000123456789",
        EffectiveCost="-120",
        BillingCurrency="JPY",
        ConsumedQuantity="",
        PricingQuantity="",
        PricingUnit="",
        Tags="",
    )
    report = validate_focus_data(csv_bytes([row]), "1.4")
    assert report.ok, report.errors


def test_point_in_time_charge_preserves_existing_period_semantics():
    row = cost_row()
    row.update(ChargeCategory="Tax", ChargePeriodEnd=row["ChargePeriodStart"])
    report = validate_focus_data(csv_bytes([row]), "1.4")
    assert report.ok, report.errors


@pytest.mark.parametrize("data", [b"BilledCost,BilledCost\n1,1\n", b"BilledCost\n1,2\n", b"\xff"])
def test_malformed_csv_is_rejected(data):
    assert not validate_focus_data(data, "1.4").ok


def test_missing_mandatory_column_is_not_silently_treated_as_subset():
    row = cost_row()
    del row["InvoiceIssuerName"]
    report = validate_focus_data(csv_bytes([row]), "1.4")
    assert not report.ok
    assert "InvoiceIssuerName" in report.errors[0]


def test_newer_or_unavailable_datasets_are_not_relabelled():
    with pytest.raises(ValueError, match="Unsupported FOCUS version"):
        columns("1.5")
    with pytest.raises(ValueError, match="does not define"):
        columns("1.2", "invoice_detail")


def test_snapshot_failure_rolls_back_metadata_rows_and_replacement(tmp_path):
    path = write_csv(tmp_path / "rows.csv", [cost_row()])
    conn = Mock()

    def fail(sql, *args):
        if "INSERT INTO sunstone.fact_cost" in sql:
            raise RuntimeError("database error")

    conn.execute.side_effect = fail
    with pytest.raises(RuntimeError, match="database error"):
        ingest_focus(conn, path, version="1.4", source_system="test", snapshot_key="month")
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_empty_snapshot_requires_intentional_clear(tmp_path):
    path = write_csv(tmp_path / "empty.csv", [], headers=FOCUS_14_COLUMNS)
    conn = Mock()
    with pytest.raises(ValueError, match="Empty snapshot"):
        ingest_focus(conn, path, version="1.4", source_system="test", snapshot_key="month")
    conn.execute.assert_not_called()
    assert (
        ingest_focus(
            conn, path, version="1.4", source_system="test", snapshot_key="month", allow_empty=True
        )
        == 0
    )


def test_focus_validate_cli_reports_schema_scope_and_cost_requires_snapshot(tmp_path):
    path = write_csv(tmp_path / "focus.csv", [cost_row()])
    runner = CliRunner()
    result = runner.invoke(cli.app, ["focus", "validate", str(path), "--focus-version", "1.4"])
    assert result.exit_code == 0, result.output
    assert "ingestion schema=OK" in result.output
    assert "official FOCUS Validator" in result.output
    result = runner.invoke(cli.app, ["billing", "load", str(path), "--focus-version", "1.4"])
    # A file with no metadata file beside it needs its source system and snapshot key.
    assert result.exit_code == 2
    without_colour = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    message_words = " ".join(re.sub(r"[─-╿]", " ", without_colour).split())
    assert "so pass --source-system, --snapshot-key" in message_words


@pytest.mark.parametrize(
    "metadata",
    [
        {"FocusVersion": "1.2"},
        {"RecordCount": 2},
        {"SourceSha256": "wrong-file"},
        {"SnapshotMode": "delta"},
        {"SourceSystem": "another-source"},  # recorded by `sunstone billing download`
        {"SnapshotKey": "another-month"},
    ],
)
def test_mismatched_or_delta_export_metadata_never_replaces_a_snapshot(metadata, tmp_path):
    path = write_csv(tmp_path / "billing.csv", [cost_row()])
    sidecar = tmp_path / "source.metadata.json"
    sidecar.write_text(json.dumps(metadata), encoding="utf-8")
    conn = Mock()
    with pytest.raises(ValueError):
        ingest_focus(
            conn,
            path,
            version="1.4",
            source_system="test",
            snapshot_key="month",
            metadata_path=sidecar,
        )
    conn.execute.assert_not_called()


def test_large_provider_extension_is_not_cut_off_by_csv_field_limit():
    row = cost_row()
    row["x_LargeDetails"] = json.dumps({"details": "x" * 200_000})
    report = validate_focus_data(csv_bytes([row]), "1.4")
    assert report.ok, report.errors


def test_autocommit_connection_cannot_create_a_partial_snapshot(tmp_path):
    path = write_csv(tmp_path / "billing.csv", [cost_row()])
    conn = Mock(autocommit=True)
    with pytest.raises(ValueError, match="autocommit=False"):
        ingest_focus(conn, path, version="1.4", source_system="test", snapshot_key="month")
    conn.execute.assert_not_called()


def test_google_profile_does_not_weaken_generic_focus_or_allow_missing_costs():
    row = cost_row("1.2")
    for field in ("BillingAccountName", "InvoiceIssuerName", "ServiceCategory"):
        del row[field]
    assert not validate_focus_data(csv_bytes([row]), "1.2").ok
    report = validate_focus_data(csv_bytes([row]), "1.2", source_profile="gcp-native-focus-1.2")
    assert report.ok and report.warnings
    del row["EffectiveCost"]
    assert not validate_focus_data(
        csv_bytes([row]), "1.2", source_profile="gcp-native-focus-1.2"
    ).ok
