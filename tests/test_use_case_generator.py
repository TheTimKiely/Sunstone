"""The committed synthetic data meets the use-case rules it was generated under."""

from __future__ import annotations

import json
import sys

import pandas as pd
import pytest

from sunstone.company_simulation.use_cases import NO_OTHER_SAVINGS
from sunstone.config import REPO_ROOT
from sunstone.metric_core import value_calculations as vc

METRICS_DASHBOARD_DIR = REPO_ROOT / "src" / "workloads" / "metrics_dashboard"
sys.path.insert(0, str(METRICS_DASHBOARD_DIR))

from validate_synthetic_data import TABLE_NAMES, load_tables  # noqa: E402

# The example company as `sunstone example advance` assembles it (seed 20261143).
DATA_DIR = REPO_ROOT / "tests" / "data" / "example_company"


def committed_tables() -> dict[str, pd.DataFrame]:
    return load_tables(DATA_DIR)


def test_the_recorded_verdicts_are_the_dashboards_and_meet_the_verdict_rule() -> None:
    summary = json.loads((DATA_DIR / "generation_summary.json").read_text(encoding="utf-8"))
    savings = vc.use_case_savings(committed_tables())

    # The seed was chosen by the older value-level rule, but it meets the verdict rule too.
    assert vc.verdicts_meet_the_rule(savings)
    recorded = {use_case_id: info["verdict"] for use_case_id, info in summary["use_cases"].items()}
    assert savings.set_index("use_case_id")["verdict"].to_dict() == recorded
    assert summary["label"] == "Synthetic: effects assigned at random."
    assert summary["seed"] in summary["seeds_tried"]


def test_one_use_case_improves_and_another_declines() -> None:
    summary = json.loads((DATA_DIR / "generation_summary.json").read_text(encoding="utf-8"))

    assert summary["improving_use_case"] != summary["declining_use_case"]


def test_each_outcome_is_shared_out_in_full_between_its_use_cases() -> None:
    tables = committed_tables()
    renewals = vc.effect_on_renewals(tables)
    deals = vc.effect_on_deals(tables)
    shares = vc.how_outcomes_are_shared(tables, renewals, deals)

    assert set(shares["use_case_id"]) == {
        "UC-SUPPORT-01",
        "UC-SUPPORT-02",
        "UC-SALES-01",
        "UC-SALES-02",
        "UC-MKT-02",
    }
    extra = shares.groupby("outcome")["extra"].sum()
    assert extra["Customers renewed"] == pytest.approx(renewals.extra_customers_renewed)
    assert extra["Deals won"] == pytest.approx(deals.extra_deals_won)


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
    # Savings minus AI cost is staff time saved plus other savings, less the total cost of AI,
    # which is more than AI spend: it adds supporting cloud services and staff time on AI.
    assert savings["savings_minus_ai_cost_usd"].to_numpy() == pytest.approx(
        (
            savings["staff_time_saved_usd"]
            + savings["other_savings_usd"]
            - savings["total_cost_of_ai_usd"]
        ).to_numpy()
    )
    assert (savings["total_cost_of_ai_usd"] > savings["ai_spend_usd"]).all()
    # Only invoice checking and code review have an other saving.
    with_other_savings = savings.loc[
        savings["other_savings_kind"] != NO_OTHER_SAVINGS, "use_case_id"
    ]
    assert set(with_other_savings) == {"UC-FIN-01", "UC-ENG-02"}
