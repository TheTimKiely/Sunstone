"""Tests for the example company's mapping from CSV text to typed values and periods."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from sunstone.example_company import (
    boolean_or_none,
    latest_generation_directory,
    measurement_periods_from_tasks,
    utc_timestamp_or_none,
)
from sunstone.provenance import (
    ProvenanceRun,
    read_provenance_events,
    record_file_generation,
    record_file_load,
)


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


def test_latest_generation_directory_picks_the_newest(tmp_path: Path) -> None:
    for name in ("20261124T100000Z", "20261125T090000Z"):
        (tmp_path / "synthetic" / name).mkdir(parents=True)

    assert latest_generation_directory(tmp_path).name == "20261125T090000Z"


def test_latest_generation_directory_says_to_generate_first(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="sunstone example generate"):
        latest_generation_directory(tmp_path)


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
