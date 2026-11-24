import csv
import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("google.cloud.bigquery")

from focus_fixtures import cost_row

from sunstone.billing.gcp_focus import (
    download_gcp_focus_export,
    estimate_gcp_focus_download,
    find_latest_download,
    has_same_charge_rows,
    ingest_source_system,
    landing_path,
)
from sunstone.focus_dataset import focus_csv_bytes, validate_focus_data

TABLE = "project-test.billing.gcp_billing_export_focus_ABCDEF"


def query_client(rows):
    class Results(list):
        schema = [SimpleNamespace(name=key) for key in rows[0]]

    job = SimpleNamespace(
        job_id="job-1",
        total_bytes_processed=100,
        total_bytes_billed=1000,
        result=lambda: Results(rows),
    )
    client = Mock()
    client.query.return_value = job
    return client


def test_export_reads_real_line_items_with_bounded_query_and_preserves_details(
    tmp_path, provenance_run
):
    row = cost_row("1.2")
    row["BilledCost"] = Decimal(row["BilledCost"])
    row["ChargePeriodStart"] = datetime(2026, 11, 12, 12, tzinfo=UTC)
    row["x_Credits"] = [{"Amount": Decimal("-0.001234567890123"), "Type": "PROMOTION"}]
    row["x_CostType"] = "regular"
    client = query_client([row, row])
    output, metadata = download_gcp_focus_export(
        TABLE,
        "2026-11",
        tmp_path / "source.csv",
        provenance_run=provenance_run,
        client=client,
        sub_account="project-123",
        maximum_bytes_billed=123456,
    )
    sql = client.query.call_args.args[0]
    assert "SELECT *" in sql
    assert "SUM(" not in sql
    assert "cost_type =" not in sql
    assert "SubAccountId = @sub_account" in sql
    config = client.query.call_args.kwargs["job_config"]
    assert config.maximum_bytes_billed == 123456
    assert [parameter.value for parameter in config.query_parameters] == [
        datetime(2026, 11, 1, tzinfo=UTC),
        datetime(2026, 12, 1, tzinfo=UTC),
        "project-123",
    ]
    assert validate_focus_data(output.read_bytes(), "1.2").ok
    with output.open(newline="", encoding="utf-8") as handle:
        records = list(csv.DictReader(handle))
    assert len(records) == 2
    assert records[0]["BilledCost"] == "0.01234567890123456789"
    assert json.loads(records[0]["x_Credits"])[0]["Amount"] == "-0.001234567890123"
    assert records[0]["SkuId"] == "sku-test-input"
    details = json.loads(metadata.read_text())
    assert details["SourceTable"] == TABLE
    assert details["SourceSystem"] == f"gcp-focus:{TABLE}:project=project-123"
    assert details["SnapshotKey"] == "billing-month:2026-11"
    assert details["RecordCount"] == 2
    assert details["FocusVersion"] == "1.2"
    assert details["QueryJobId"] == "job-1"


@pytest.mark.parametrize(
    "table,period", [("x`; DROP TABLE costs", "2026-11"), (TABLE, "2026-13"), (TABLE, "bad")]
)
def test_bad_query_inputs_never_contact_gcp(table, period, tmp_path, provenance_run):
    client = Mock()
    with pytest.raises(ValueError):
        download_gcp_focus_export(
            table, period, tmp_path / "source.csv", provenance_run=provenance_run, client=client
        )
    client.query.assert_not_called()


def test_prior_evidence_is_not_overwritten(tmp_path, provenance_run):
    path = tmp_path / "original.csv"
    path.write_bytes(b"original evidence")
    client = Mock()
    with pytest.raises(FileExistsError):
        download_gcp_focus_export(
            TABLE, "2026-11", path, provenance_run=provenance_run, client=client
        )
    assert path.read_bytes() == b"original evidence"
    client.query.assert_not_called()


def test_failed_or_nonfocus_export_leaves_no_landing_artifacts(tmp_path, provenance_run):
    output = tmp_path / "invalid.csv"
    client = query_client([{"BilledCost": "1.0"}])
    with pytest.raises(ValueError, match="failed ingestion checks"):
        download_gcp_focus_export(
            TABLE, "2026-11", output, provenance_run=provenance_run, client=client
        )
    assert not list(tmp_path.iterdir())


def test_december_billing_window_advances_year(tmp_path, provenance_run):
    client = query_client([cost_row("1.2")])
    download_gcp_focus_export(
        TABLE, "2026-12", tmp_path / "december.csv", provenance_run=provenance_run, client=client
    )
    parameters = client.query.call_args.kwargs["job_config"].query_parameters
    assert parameters[1].value == datetime(2027, 1, 1, tzinfo=UTC)


def test_partial_metadata_failure_removes_only_this_exports_artifacts(
    tmp_path, monkeypatch, provenance_run
):
    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("sunstone.billing.gcp_focus.json.dump", fail)
    with pytest.raises(OSError, match="disk full"):
        download_gcp_focus_export(
            TABLE,
            "2026-11",
            tmp_path / "failed.csv",
            provenance_run=provenance_run,
            client=query_client([cost_row("1.2")]),
        )
    assert not list(tmp_path.iterdir())


def test_provider_billing_boundaries_are_not_required_to_equal_utc_midnight(
    tmp_path, provenance_run
):
    row = cost_row("1.2")
    row.update(BillingPeriodStart="2026-11-01T07:00:00Z", BillingPeriodEnd="2026-12-01T08:00:00Z")
    client = query_client([row])
    path, _ = download_gcp_focus_export(
        TABLE, "2026-11", tmp_path / "pacific.csv", provenance_run=provenance_run, client=client
    )
    sql = client.query.call_args.args[0]
    assert "BillingPeriodStart >= @start AND BillingPeriodStart < @end" in sql
    assert "BillingPeriodEnd =" not in sql
    record = next(csv.DictReader(path.open(encoding="utf-8")))
    assert record["BillingPeriodStart"] == row["BillingPeriodStart"]
    assert record["BillingPeriodEnd"] == row["BillingPeriodEnd"]


def test_native_google_value_gaps_preserve_raw_values_and_warn(tmp_path, provenance_run):
    row = cost_row("1.2")
    row.update(PricingCategory="standard", BillingAccountType="", PublisherName="")
    path, metadata = download_gcp_focus_export(
        TABLE,
        "2026-11",
        tmp_path / "google.csv",
        provenance_run=provenance_run,
        client=query_client([row]),
    )
    record = next(csv.DictReader(path.open(encoding="utf-8")))
    assert record["PricingCategory"] == "standard"
    assert record["BillingAccountType"] == ""
    assert record["PublisherName"] == ""
    assert any(
        "value conformance gaps" in text
        for text in json.loads(metadata.read_text())["ProviderConformanceWarnings"]
    )
    assert not validate_focus_data(path.read_bytes(), "1.2").ok


def test_native_profile_does_not_accept_arbitrary_pricing_category(tmp_path, provenance_run):
    row = cost_row("1.2")
    row["PricingCategory"] = "invented"
    with pytest.raises(ValueError, match="PricingCategory"):
        download_gcp_focus_export(
            TABLE,
            "2026-11",
            tmp_path / "invalid.csv",
            provenance_run=provenance_run,
            client=query_client([row]),
        )


def test_a_free_dry_run_comes_first_and_both_steps_are_recorded(tmp_path, provenance_run):
    from sunstone.provenance import read_provenance_events

    client = query_client([cost_row("1.2")])  # the fake job reports 100 bytes processed
    _, metadata_path = download_gcp_focus_export(
        TABLE, "2026-11", tmp_path / "source.csv", provenance_run=provenance_run, client=client
    )

    dry_run, real_query = client.query.call_args_list
    assert dry_run.kwargs["job_config"].dry_run is True
    assert real_query.kwargs["job_config"].dry_run is not True
    assert (
        dry_run.args[0] == real_query.args[0]
    )  # the dry run estimates exactly the query that then runs
    metadata = json.loads(metadata_path.read_text())
    assert metadata["EstimatedBytesProcessed"] == 100
    assert metadata["ProvenanceRunId"] == provenance_run.run_id
    events = read_provenance_events(provenance_run.events_path)
    assert [(event.event_type, event.status) for event in events] == [
        ("api_request", "success"),
        ("file_download", "success"),
    ]
    assert events[0].source == f"BigQuery dry run on {TABLE}"
    assert (events[1].row_count, events[1].sha256, events[1].billing_period) == (
        1,
        metadata["SourceSha256"],
        "2026-11",
    )


def test_a_query_estimated_over_the_cap_is_refused_before_it_runs(tmp_path, provenance_run):
    client = query_client([cost_row("1.2")])  # the dry run estimates 100 bytes

    with pytest.raises(ValueError, match="would scan 100 bytes, more than the cap of 99 bytes"):
        download_gcp_focus_export(
            TABLE,
            "2026-11",
            tmp_path / "source.csv",
            provenance_run=provenance_run,
            client=client,
            maximum_bytes_billed=99,
        )

    assert client.query.call_count == 1  # only the dry run
    assert not list(tmp_path.iterdir())


def test_a_failed_download_is_recorded_as_a_failure_event(tmp_path, provenance_run):
    from sunstone.provenance import read_provenance_events

    with pytest.raises(ValueError, match="failed ingestion checks"):
        download_gcp_focus_export(
            TABLE,
            "2026-11",
            tmp_path / "invalid.csv",
            provenance_run=provenance_run,
            client=query_client([{"BilledCost": "1.0"}]),
        )

    download_event = read_provenance_events(provenance_run.events_path)[-1]
    assert (download_event.event_type, download_event.status) == ("file_download", "failure")
    assert "failed ingestion checks" in download_event.error_message


def test_landing_path_names_the_provider_billing_period_and_download_time(
    tmp_path, provenance_run
):
    downloaded_at = datetime(2026, 11, 17, 18, 5, 29, tzinfo=UTC)

    assert landing_path(tmp_path, "2026-11", downloaded_at) == (
        tmp_path / "gcp" / "2026-11" / "gcp-focus_2026-11_20261117T180529Z.csv"
    )


def test_the_ingest_source_system_name_stays_as_earlier_loads_used_it(provenance_run):
    # Loading replaces rows by source system and month; a new name here would load re-downloaded months twice.
    assert ingest_source_system(TABLE, "project-123") == f"gcp-focus:{TABLE}:project=project-123"
    assert ingest_source_system(TABLE, None) == f"gcp-focus:{TABLE}:project=*"


def test_rows_in_a_different_order_are_the_same_charges_but_a_changed_amount_is_not():
    first, second = cost_row("1.2"), {**cost_row("1.2"), "SkuId": "sku-other"}
    header = list(first)

    def csv_of(rows):
        return focus_csv_bytes(header, rows)

    assert has_same_charge_rows(csv_of([first, second]), csv_of([second, first]))
    changed = {**second, "BilledCost": "9.99"}
    assert not has_same_charge_rows(csv_of([first, second]), csv_of([first, changed]))


def test_the_latest_download_is_found_by_its_download_time(tmp_path):
    folder = tmp_path / "gcp" / "2026-11"
    folder.mkdir(parents=True)
    for name in (
        "gcp-focus_2026-11_20261101T000000Z.csv",
        "gcp-focus_2026-11_20261115T000000Z.csv",
    ):
        (folder / name).write_text("BilledCost\n", encoding="utf-8")

    assert find_latest_download(tmp_path, "2026-11").name.endswith("20261115T000000Z.csv")
    assert find_latest_download(tmp_path, "2026-10") is None


def test_an_unchanged_month_saves_nothing_and_records_the_billed_query(tmp_path, provenance_run):
    from sunstone.provenance import read_provenance_events

    rows = [cost_row("1.2"), {**cost_row("1.2"), "SkuId": "sku-other"}]
    earlier, _ = download_gcp_focus_export(
        TABLE,
        "2026-11",
        tmp_path / "first.csv",
        provenance_run=provenance_run,
        client=query_client(rows),
    )

    landed = download_gcp_focus_export(
        TABLE,
        "2026-11",
        tmp_path / "second.csv",
        provenance_run=provenance_run,
        client=query_client(list(reversed(rows))),
        previous_download=earlier,
    )

    assert landed is None
    assert not (tmp_path / "second.csv").exists()
    last_event = read_provenance_events(provenance_run.events_path)[-1]
    assert (last_event.event_type, last_event.row_count) == ("api_request", 2)


def test_a_dry_run_estimate_queries_nothing_for_real(provenance_run):
    client = query_client([cost_row("1.2")])

    estimated = estimate_gcp_focus_download(
        TABLE, "2026-11", provenance_run=provenance_run, client=client
    )

    assert estimated == 100
    [call] = client.query.call_args_list
    assert call.kwargs["job_config"].dry_run is True
