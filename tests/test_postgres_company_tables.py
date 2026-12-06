"""The value calculations give the same results from PostgreSQL as from the CSV files.

Loads the generator's committed CSV files into a disposable database (set
SUNSTONE_TEST_DATABASE_URL), reads them back with sunstone.company_tables, and runs every
value calculation the AI value explorer shows on both. Only the company's data is loaded, so
the two sources hold the same charges.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys

import numpy as np
import pandas as pd
import pytest

psycopg = pytest.importorskip("psycopg")
from company_database import GENERATED_DATA, company_database  # noqa: E402

from sunstone.company_tables import read_company_tables  # noqa: E402
from sunstone.config import REPO_ROOT  # noqa: E402

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))
import ai_value_metrics as metrics  # noqa: E402
import value_calculations as calculations  # noqa: E402
from use_case_panels import outcome_value_table, unit_economics_table  # noqa: E402

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

# Charges are added up in a different row order from each source, so sums of floats can
# differ in the last digits; anything larger is a real difference.
RELATIVE_TOLERANCE = 1e-9
SEAT_SPLIT_METHODS = [calculations.SEAT_SPLIT_BY_REQUESTS, calculations.SEAT_SPLIT_EQUAL]


@pytest.fixture(scope="module")
def tables_from_both_sources(tmp_path_factory: pytest.TempPathFactory):
    with company_database(tmp_path_factory.mktemp("company")) as settings:
        with psycopg.connect(settings.database_url) as conn:
            from_database = metrics.prepare_input_tables(read_company_tables(conn))
        yield metrics.load_input_tables(GENERATED_DATA), from_database


def _sorted(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.sort_values(list(frame.columns)).reset_index(drop=True)


def test_every_table_but_the_bill_is_identical(tables_from_both_sources) -> None:
    from_files, from_database = tables_from_both_sources
    for table_name in metrics.TABLE_NAMES:
        if table_name == "billing_charges":
            continue
        pd.testing.assert_frame_equal(
            _sorted(from_files[table_name]),
            _sorted(from_database[table_name]),
            obj=table_name,
        )


def test_the_bill_has_the_same_charges_and_tags(tables_from_both_sources) -> None:
    from_files, from_database = tables_from_both_sources
    # Tags is JSON text, whose key order and spacing differ between the sources; compare
    # its parsed values instead.
    columns = [name for name in from_files["billing_charges"].columns if name != "Tags"]

    def comparable(charges: pd.DataFrame) -> pd.DataFrame:
        parsed_tags = charges["Tags"].map(json.loads).map(lambda tags: sorted(tags.items()))
        return _sorted(charges[columns].assign(Tags=parsed_tags.map(str)))

    pd.testing.assert_frame_equal(
        comparable(from_files["billing_charges"]),
        comparable(from_database["billing_charges"]),
        check_exact=False,
        rtol=RELATIVE_TOLERANCE,
    )


def test_the_ai_period_start_is_the_same(tables_from_both_sources) -> None:
    from_files, from_database = tables_from_both_sources
    assert calculations.ai_period_start(from_files) == pd.Timestamp("2026-05-01")
    assert calculations.ai_period_start(from_database) == pd.Timestamp("2026-05-01")


@pytest.mark.parametrize("seat_split_method", SEAT_SPLIT_METHODS)
def test_headline_values_and_unit_economics_are_the_same(
    tables_from_both_sources, seat_split_method: str
) -> None:
    from_files, from_database = tables_from_both_sources
    for calculation in (
        calculations.headline_values,
        calculations.monthly_unit_economics,
        unit_economics_table,
    ):
        pd.testing.assert_frame_equal(
            calculation(from_files, seat_split_method),
            calculation(from_database, seat_split_method),
            check_exact=False,
            rtol=RELATIVE_TOLERANCE,
            obj=calculation.__name__,
        )


@pytest.mark.parametrize("evidence_level", [0.8, 0.9, 0.95])
def test_outcome_values_are_the_same(tables_from_both_sources, evidence_level: float) -> None:
    from_files, from_database = tables_from_both_sources
    pd.testing.assert_frame_equal(
        outcome_value_table(from_files, evidence_level),
        outcome_value_table(from_database, evidence_level),
        check_exact=False,
        rtol=RELATIVE_TOLERANCE,
    )


def _assert_same_panel(panel_from_files, panel_from_database) -> None:
    assert panel_from_files.title == panel_from_database.title
    pd.testing.assert_frame_equal(
        panel_from_files.amounts_by_group,
        panel_from_database.amounts_by_group,
        check_exact=False,
        rtol=RELATIVE_TOLERANCE,
        obj=panel_from_files.panel_id,
    )


def test_every_dashboard_panel_is_the_same(tables_from_both_sources) -> None:
    """Every panel, for every setting the dashboard offers."""
    from_files, from_database = tables_from_both_sources
    for group_by in metrics.GROUP_BY_OPTIONS.values():
        for scope in metrics.SPEND_SCOPE_OPTIONS:
            _assert_same_panel(
                metrics.build_ai_spend_panel(from_files, group_by, scope),
                metrics.build_ai_spend_panel(from_database, group_by, scope),
            )
        for basis in metrics.COMPARISON_BASIS_OPTIONS:
            for measure in metrics.OPERATIONAL_MEASURES:
                _assert_same_panel(
                    metrics.build_operational_impact_panel(from_files, group_by, measure, basis),
                    metrics.build_operational_impact_panel(
                        from_database, group_by, measure, basis
                    ),
                )
            _assert_same_panel(
                metrics.build_value_captured_panel(from_files, group_by, basis),
                metrics.build_value_captured_panel(from_database, group_by, basis),
            )
            _assert_same_panel(
                metrics.build_net_value_panel(from_files, group_by, basis),
                metrics.build_net_value_panel(from_database, group_by, basis),
            )


def test_the_five_answers_are_the_same(tables_from_both_sources) -> None:
    """The rules behind the dashboard's five questions give the same answers from either source."""
    from_files, from_database = tables_from_both_sources
    pd.testing.assert_frame_equal(
        calculations.use_case_savings(from_files),
        calculations.use_case_savings(from_database),
        check_exact=False,
        rtol=RELATIVE_TOLERANCE,
    )
    pd.testing.assert_frame_equal(
        calculations.cash_saved(from_files),
        calculations.cash_saved(from_database),
        check_exact=False,
        rtol=RELATIVE_TOLERANCE,
    )
    for effect in (calculations.effect_on_renewals, calculations.effect_on_deals):
        from_files_effect, from_database_effect = effect(from_files), effect(from_database)
        for field in dataclasses.fields(from_files_effect):
            in_files = getattr(from_files_effect, field.name)
            in_database = getattr(from_database_effect, field.name)
            if isinstance(in_files, str):
                assert in_files == in_database, f"{effect.__name__}: {field.name}"
            else:
                assert np.allclose(in_files, in_database, rtol=RELATIVE_TOLERANCE), (
                    f"{effect.__name__}: {field.name}"
                )
