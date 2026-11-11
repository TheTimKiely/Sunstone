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


def test_infer_domain():
    assert infer_domain(Path("some_ai_usage.csv")) == "usage"
    assert infer_domain(Path("focus_cost.csv")) == "cost"
    assert infer_domain(Path("labor_extract.csv")) == "labor"
