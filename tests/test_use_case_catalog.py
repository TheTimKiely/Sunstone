"""The ten use cases of the mock AI value dashboard: each task type belongs to exactly one."""

from __future__ import annotations

import sys

import pandas as pd

from sunstone.config import REPO_ROOT

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
METRICS_DASHBOARD_DIR = REPO_ROOT / "src" / "workloads" / "metrics_dashboard"
sys.path.insert(0, str(METRICS_DASHBOARD_DIR))

import generate_synthetic_data  # noqa: E402

from sunstone.company_simulation.use_cases import (  # noqa: E402
    USE_CASE_ID_BY_TASK_TYPE,
    USE_CASES,
    use_cases_table,
)


def generator_task_types() -> set[str]:
    division_task_types = {
        task_type
        for task_types in generate_synthetic_data.TASK_TYPES_BY_DIVISION.values()
        for task_type, _, _ in task_types
    }
    # Sales tasks come from deals, and lead qualification tasks one per lead.
    lead_qualification = {"Lead qualification"}
    return division_task_types | set(generate_synthetic_data.SALES_TASK_HOURS) | lead_qualification


def test_every_task_type_belongs_to_exactly_one_use_case() -> None:
    listed = [task_type for use_case in USE_CASES for task_type in use_case.task_types]

    assert len(listed) == len(set(listed)), "a task type is listed under two use cases"
    assert set(listed) == generator_task_types()
    assert set(USE_CASE_ID_BY_TASK_TYPE) == generator_task_types()


def test_two_use_cases_per_division() -> None:
    divisions = pd.Series([use_case.division for use_case in USE_CASES])

    assert len(USE_CASES) == 10
    assert divisions.value_counts().to_dict() == {
        "DIV-SUPPORT": 2,
        "DIV-SALES": 2,
        "DIV-MKT": 2,
        "DIV-ENG": 2,
        "DIV-FINOPS": 2,
    }


def test_the_committed_use_cases_file_matches_the_catalogue() -> None:
    committed = pd.read_csv(
        REPO_ROOT / "tests" / "data" / "example_company" / "use_cases.csv", keep_default_na=False
    )

    # realization_rate is drawn per seed by the generator, so it is not part of the fixed catalogue.
    assert committed["realization_rate"].between(0, 1).all()
    pd.testing.assert_frame_equal(
        committed.drop(columns=["realization_rate"]), use_cases_table(), check_dtype=False
    )
