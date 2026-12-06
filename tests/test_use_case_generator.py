"""The committed synthetic data meets the use-case rules it was generated under."""

from __future__ import annotations

import json
import sys

import pandas as pd
import pytest

from sunstone.config import REPO_ROOT

METRICS_DASHBOARD_DIR = REPO_ROOT / "src" / "workloads" / "metrics_dashboard"
sys.path.insert(0, str(METRICS_DASHBOARD_DIR))

import value_calculations as vc  # noqa: E402
from validate_synthetic_data import TABLE_NAMES, load_tables  # noqa: E402

# The example company as `sunstone example advance` assembles it (seed 20261143).
DATA_DIR = REPO_ROOT / "tests" / "data" / "example_company"


def committed_tables() -> dict[str, pd.DataFrame]:
    return load_tables(DATA_DIR)


def test_each_value_level_appears_twice_in_different_divisions_with_the_recorded_seed() -> None:
    summary = json.loads((DATA_DIR / "generation_summary.json").read_text(encoding="utf-8"))
    headline = vc.headline_values(committed_tables(), vc.SEAT_SPLIT_BY_REQUESTS)

    assert vc.levels_meet_the_rule(headline)
    recorded = {use_case_id: info["level"] for use_case_id, info in summary["use_cases"].items()}
    assert headline.set_index("use_case_id")["level"].to_dict() == recorded
    assert summary["label"] == "Synthetic: effects assigned at random."
    assert summary["seed"] in summary["seeds_tried"]


def test_one_use_case_improves_and_another_declines() -> None:
    summary = json.loads((DATA_DIR / "generation_summary.json").read_text(encoding="utf-8"))

    assert summary["improving_use_case"] != summary["declining_use_case"]


def test_the_five_outcome_values_have_ranges_and_decisions() -> None:
    outcomes = vc.outcome_values(committed_tables())

    assert set(outcomes["use_case_id"]) == {
        "UC-SUPPORT-01",
        "UC-SUPPORT-02",
        "UC-SALES-01",
        "UC-SALES-02",
        "UC-MKT-02",
    }
    assert (outcomes["range_low_usd"] <= outcomes["range_high_usd"]).all()
    deal_won = outcomes[outcomes["credit_method"] == vc.CREDIT_SHAPLEY]
    # The Shapley credits and the equal split divide the same total.
    assert deal_won["likely_value_usd"].sum() == pytest.approx(
        deal_won["equal_split_likely_usd"].sum()
    )


def test_every_table_is_present() -> None:
    assert all((DATA_DIR / f"{name}.csv").exists() for name in TABLE_NAMES)


def test_every_use_case_gets_savings_a_verdict_and_how_sure() -> None:
    savings = vc.use_case_savings(committed_tables())

    assert len(savings) == 10
    assert savings[["hours_saved", "savings_minus_ai_cost_usd"]].notna().all().all()
    assert set(savings["verdict"]) <= {
        vc.PAYS_FOR_ITSELF,
        vc.COSTS_MORE_THAN_IT_SAVES,
        vc.TOO_EARLY_TO_TELL,
    }
    # Savings minus AI cost is staff time saved plus other savings, less AI spend.
    assert savings["savings_minus_ai_cost_usd"].to_numpy() == pytest.approx(
        (
            savings["staff_time_saved_usd"]
            + savings["other_savings_usd"]
            - savings["ai_spend_usd"]
        ).to_numpy()
    )
    # Only invoice checking and code review have an other saving.
    with_other_savings = savings.loc[savings["other_savings_kind"] != "", "use_case_id"]
    assert set(with_other_savings) == {"UC-FIN-01", "UC-ENG-02"}
