import csv
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from sunstone.config import REPO_ROOT
from sunstone.validation import infer_domain, validate_csv


SAMPLE = REPO_ROOT / "data" / "sample"


def test_sample_usage_validates():
    report = validate_csv(SAMPLE / "ai_usage.csv", "usage")
    assert report.ok, report.errors
    assert report.rows_checked == 3


def test_sample_cost_validates():
    report = validate_csv(SAMPLE / "focus_cost.csv", "cost")
    assert report.ok, report.errors
    assert report.rows_checked == 3


def test_sample_labor_validates():
    report = validate_csv(SAMPLE / "labor.csv", "labor")
    assert report.ok, report.errors
    assert report.rows_checked == 6


def test_complaints_crm_sample_validates():
    path = SAMPLE / "complaints_crm_labor.csv"
    report = validate_csv(path, "labor")
    assert report.ok, report.errors
    assert report.rows_checked == 12
    assert infer_domain(path) == "labor"


def test_complaints_crm_sample_has_paired_case_measurements():
    with (SAMPLE / "complaints_crm_labor.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    cases = defaultdict(list)
    for row in rows:
        cases[row["task_id"]].append(row)
        assert row["use_case_id"] == "UC-COMPLAINT-TRIAGE"
        assert row["workload_id"] == "WL-COMPLAINT-TRIAGE-01"
        assert row["source_system"] == "sample-complaints-crm"
        assert row["notes"].startswith("SYNTHETIC controlled replay;")

    assert len(cases) == 6
    for measurements in cases.values():
        assert len(measurements) == 2
        assert {row["measurement_context"] for row in measurements} == {"BASELINE", "AI_ASSISTED"}
        assert len({row["experiment_id"] for row in measurements}) == 1

    totals = {
        context: sum(
            (
                Decimal(row["minutes_spent"])
                for row in rows
                if row["measurement_context"] == context
            ),
            Decimal("0"),
        )
        for context in ("BASELINE", "AI_ASSISTED")
    }
    assert totals == {"BASELINE": Decimal("90"), "AI_ASSISTED": Decimal("45")}
    assert (totals["BASELINE"] - totals["AI_ASSISTED"]) / 60 == Decimal("0.75")


def test_complaints_crm_sample_ids_do_not_overwrite_existing_samples():
    def records(filename):
        with (SAMPLE / filename).open(newline="", encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    rows = records("complaints_crm_labor.csv")
    existing = records("labor.csv")
    ids = {row["labor_id"] for row in rows}
    source_keys = {(row["source_system"], row["source_record_id"]) for row in rows}
    assert len(ids) == len(rows)
    assert len(source_keys) == len(rows)
    assert ids.isdisjoint(row["labor_id"] for row in existing)
    assert source_keys.isdisjoint(
        (row["source_system"], row["source_record_id"]) for row in existing
    )


def test_infer_domain():
    assert infer_domain(Path("some_ai_usage.csv")) == "usage"
    assert infer_domain(Path("focus_cost.csv")) == "cost"
    assert infer_domain(Path("labor_extract.csv")) == "labor"
