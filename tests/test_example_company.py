"""Tests for the example company's mapping from CSV text to typed values and periods."""

from __future__ import annotations

import csv
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from sunstone.company_simulation.advance import latest_company_directory
from sunstone.example_company import (
    boolean_or_none,
    focus_charge_from_generated_charge,
    measurement_periods_from_tasks,
    prepare_focus_bill,
    utc_timestamp_or_none,
)
from sunstone.focus_dataset import validate_focus_data
from sunstone.provenance import (
    ProvenanceRun,
    read_provenance_events,
    record_file_generation,
    record_file_load,
)
from sunstone.provider_billing import metadata_path_for


def test_boolean_or_none_reads_the_generators_booleans() -> None:
    assert boolean_or_none("True") is True
    assert boolean_or_none("False") is False
    assert boolean_or_none("") is None
    with pytest.raises(ValueError, match="True or False"):
        boolean_or_none("yes")


def test_utc_timestamp_or_none_treats_times_without_a_zone_as_utc() -> None:
    assert utc_timestamp_or_none("2025-11-03 08:32:00") == datetime(2025, 11, 3, 8, 32, tzinfo=UTC)
    assert utc_timestamp_or_none("") is None


def _task(task_id: str, division_id: str, created_at: str, period: str) -> dict[str, str]:
    return {
        "task_id": task_id,
        "division_id": division_id,
        "created_at": created_at,
        "measurement_period": period,
    }


def test_rework_done_after_its_period_does_not_stretch_the_period() -> None:
    late_rework = {
        **_task("T3", "DIV-SALES", "2026-05-12 09:00:00", "baseline"),
        "rework_of_task_id": "T2",
    }
    tasks = [_task("T2", "DIV-SALES", "2026-04-30 17:00:00", "baseline"), late_rework]

    (baseline,) = measurement_periods_from_tasks(tasks)

    assert baseline["period_end"] == date(2026, 5, 1)


def test_measurement_periods_cover_whole_months_end_exclusive() -> None:
    tasks = [
        _task("T1", "DIV-SALES", "2025-11-03 08:00:00", "baseline"),
        _task("T2", "DIV-SALES", "2026-04-30 17:00:00", "baseline"),
        _task("T3", "DIV-SALES", "2026-05-01 09:00:00", "ai_period"),
        _task("T4", "DIV-SALES", "2026-12-15 09:00:00", "ai_period"),
    ]

    periods = measurement_periods_from_tasks(tasks)

    assert [
        (p["measurement_period_id"], p["period_type"], p["period_start"], p["period_end"])
        for p in periods
    ] == [
        ("DIV-SALES:ai", "ai", date(2026, 5, 1), date(2027, 1, 1)),
        ("DIV-SALES:baseline", "baseline", date(2025, 11, 1), date(2026, 5, 1)),
    ]


def test_measurement_periods_refuse_a_task_without_a_creation_time() -> None:
    with pytest.raises(ValueError, match="T9"):
        measurement_periods_from_tasks([_task("T9", "DIV-SALES", "", "baseline")])


def test_the_latest_assembled_company_is_loaded(tmp_path: Path) -> None:
    for name in ("20261124T100000Z", "20261125T090000Z"):
        (tmp_path / "synthetic" / name).mkdir(parents=True)
        (tmp_path / "synthetic" / name / "tasks.csv").write_text("task_id\n", encoding="utf-8")
    (tmp_path / "synthetic" / "20261126T090000Z").mkdir()  # a FOCUS-only folder, no tasks

    assert latest_company_directory(tmp_path).name == "20261125T090000Z"


def test_loading_before_advancing_says_to_advance_first(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="sunstone example advance"):
        latest_company_directory(tmp_path)


def test_a_load_of_a_generated_file_links_to_its_generation(tmp_path: Path) -> None:
    provenance_run = ProvenanceRun.start(tmp_path / "events.jsonl")
    csv_path = tmp_path / "divisions.csv"
    csv_path.write_text("division_id,division_name\nDIV-SALES,Sales\n", encoding="utf-8")

    generation = record_file_generation(
        provenance_run,
        generator="generate_synthetic_data.py",
        file_path=csv_path,
        row_count=1,
        generation_parameters={"RandomSeed": 20261122},
        duration_seconds=1.0,
    )
    load = record_file_load(
        provenance_run,
        source_path=csv_path,
        destination_table="sunstone.dim_division",
        source_system="sunstone-example:divisions.csv",
        snapshot_key="20261124T100000Z",
        dataset="example_company",
        focus_version=None,
        billing_period=None,
        row_count=1,
        duration_seconds=0.5,
    )

    assert load is not None
    assert load.provider == "sunstone"
    assert load.inputs == (generation.event_id,)
    events = read_provenance_events(tmp_path / "events.jsonl")
    assert [event.event_type for event in events] == ["file_generation", "file_load"]
    assert json.loads(json.dumps(events[0].request_parameters))["RandomSeed"] == 20261122
    assert events[0].sha256 == events[1].sha256
    assert Decimal(events[0].size_bytes) == csv_path.stat().st_size


GENERATED_CHARGE = {
    "ChargePeriodStart": "2025-11-01T00:00:00Z",
    "ChargePeriodEnd": "2025-11-02T00:00:00Z",
    "BillingPeriodStart": "2025-11-01T00:00:00Z",
    "ServiceProviderName": "Google Cloud",
    "ServiceCategory": "Analytics",
    "ServiceName": "BigQuery",
    "ChargeCategory": "Usage",
    "ChargeDescription": "Bytes scanned",
    "ConsumedQuantity": "120.5",
    "ConsumedUnit": "GB",
    "BilledCost": "0.7531",
    "EffectiveCost": "0.7531",
    "BillingCurrency": "USD",
    "Tags": '{"division":"DIV-MKT","project":"PRJ-SALES-01"}',
}


def test_a_generated_charge_becomes_a_focus_row_with_its_values_unchanged() -> None:
    row = focus_charge_from_generated_charge(GENERATED_CHARGE)

    assert row["ProviderName"] == "Google Cloud"
    assert row["BillingAccountId"] == "google-cloud-billing-account"
    assert row["BillingPeriodEnd"] == "2025-12-01T00:00:00Z"
    assert row["ChargeFrequency"] == "Usage-Based"
    # No discounts in the generated bill: all four cost types are the billed amount.
    assert {
        row[name] for name in ("BilledCost", "EffectiveCost", "ListCost", "ContractedCost")
    } == {"0.7531"}
    assert row["Tags"] == GENERATED_CHARGE["Tags"]


def test_the_bill_is_written_as_valid_focus_per_month_and_traced(tmp_path: Path) -> None:
    generation_directory = tmp_path / "raw" / "synthetic" / "20261124T100000Z"
    generation_directory.mkdir(parents=True)
    december_charge = {
        **GENERATED_CHARGE,
        "ChargePeriodStart": "2025-12-05T00:00:00Z",
        "ChargePeriodEnd": "2025-12-06T00:00:00Z",
        "BillingPeriodStart": "2025-12-01T00:00:00Z",
        "BilledCost": "2.5",
        "EffectiveCost": "2.5",
    }
    bill_path = generation_directory / "billing_charges.csv"
    with bill_path.open("w", encoding="utf-8", newline="") as bill_file:
        writer = csv.DictWriter(bill_file, fieldnames=list(GENERATED_CHARGE))
        writer.writeheader()
        writer.writerows([GENERATED_CHARGE, december_charge])
    provenance_run = ProvenanceRun.start(tmp_path / "events.jsonl")
    generation = record_file_generation(
        provenance_run,
        generator="generate_synthetic_data.py",
        file_path=bill_path,
        row_count=2,
        generation_parameters={},
        duration_seconds=1.0,
    )

    focus_paths = prepare_focus_bill(generation_directory, tmp_path / "prepared", provenance_run)

    assert [path.name for path in focus_paths] == [
        "sunstone-focus_2025-11_20261124T100000Z.csv",
        "sunstone-focus_2025-12_20261124T100000Z.csv",
    ]
    for focus_path in focus_paths:
        assert validate_focus_data(focus_path.read_bytes(), "1.2").ok
        metadata = json.loads(metadata_path_for(focus_path).read_text(encoding="utf-8"))
        assert metadata["RecordCount"] == 1
        assert metadata["SnapshotKey"].startswith("billing-month:")
    transformations = [
        event
        for event in read_provenance_events(tmp_path / "events.jsonl")
        if event.event_type == "transformation"
    ]
    assert [event.inputs for event in transformations] == [(generation.event_id,)] * 2
