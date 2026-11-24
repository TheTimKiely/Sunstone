"""Calculation rules for the mock AI value dashboard, on small hand-checkable examples."""

from __future__ import annotations

import sys

import numpy as np
import pandas as pd
import pytest

from sunstone.config import REPO_ROOT

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))

import value_calculations as vc  # noqa: E402

MAY = pd.Timestamp("2026-05-01")
JUNE = pd.Timestamp("2026-06-01")


# --- Small example tables -----------------------------------------------------------------------
def use_cases() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "use_case_id": ["UC-A", "UC-B"],
            "division": ["DIV-X", "DIV-X"],
            "headline_value_rule": ["cost_avoided", "cost_avoided"],
            "realization_rate": [0.5, 0.5],
            "outcome_credit_group": ["", ""],
            "outcome_metric": ["", ""],
            "evidence_level": [0.9, 0.9],
        }
    )


def task(task_id: str, **values) -> dict:
    defaults = {
        "task_id": task_id,
        "task_type": "Type A",
        "employee_id": "EMP-1",
        "use_case_id": "UC-A",
        "assignment_group": "ai_supported",
        "measurement_period": "ai_period",
        "quality_status": "first_time",
        "completed_at": "2026-05-10 12:00:00",
        "hands_on_hours": 1.0,
        "rework_of_task_id": "",
        "ai_request_count": 0,
    }
    return {**defaults, **values}


def example_tables(tasks: list[dict], usage: dict[str, float] | None = None) -> dict:
    """One employee at $50 an hour, with a $40 AI seat in May 2026."""
    return {
        "use_cases": use_cases(),
        "employees": pd.DataFrame(
            {"employee_id": ["EMP-1"], "division_id": ["DIV-X"], "loaded_hourly_rate_usd": [50.0]}
        ),
        "tasks": pd.DataFrame(tasks),
        "ai_usage_events": pd.DataFrame(
            {"task_id": list((usage or {}).keys()), "usage_cost_usd": list((usage or {}).values())}
        ),
        "billing_charges": pd.DataFrame(
            {
                "ServiceName": ["AI Assistant Seats"],
                "Tags": ['{"division":"DIV-X","employee":"EMP-1"}'],
                "BillingPeriodStart": ["2026-05-01T00:00:00Z"],
                "BilledCost": [40.0],
            }
        ),
    }


# --- Rework is counted once, and its cost stays in the original's month (decision 2) ------------
def test_a_reworked_unit_counts_once_and_its_rework_cost_counts_in_the_original_month() -> None:
    tables = example_tables(
        [
            task(
                "T1",
                quality_status="after_rework",
                hands_on_hours=2.0,
                completed_at="2026-05-30 12:00:00",
            ),
            # The fix is done in June, but belongs to T1 and to May.
            task(
                "T2",
                quality_status=None,
                rework_of_task_id="T1",
                hands_on_hours=1.0,
                completed_at="2026-06-10 12:00:00",
            ),
            task("T3", completed_at="2026-06-05 12:00:00"),
        ],
        usage={"T2": 0.5},  # regenerated AI output on the rework also counts
    )

    monthly = vc.monthly_unit_costs(tables, vc.SEAT_SPLIT_BY_REQUESTS).set_index(
        ["use_case_id", "month"]
    )

    may = monthly.loc[("UC-A", MAY)]
    assert may["units"] == 1
    assert may["first_time_units"] == 0
    assert may["labor_cost_usd"] == pytest.approx(150.0)  # 2 h + 1 h of rework at $50
    assert may["ai_usage_cost_usd"] == pytest.approx(0.5)
    june = monthly.loc[("UC-A", JUNE)]
    assert (june["units"], june["labor_cost_usd"]) == (1, pytest.approx(50.0))


def test_abandoned_and_value_lost_tasks_are_not_units_but_their_costs_stay_in() -> None:
    tables = example_tables(
        [
            task("T1"),
            task("T2", quality_status="abandoned"),
            task("T3", quality_status="value_lost"),
        ]
    )

    may = (
        vc.monthly_unit_costs(tables, vc.SEAT_SPLIT_BY_REQUESTS)
        .set_index(["use_case_id", "month"])
        .loc[("UC-A", MAY)]
    )

    assert may["units"] == 1
    assert may["labor_cost_usd"] == pytest.approx(150.0)


def test_first_pass_rate() -> None:
    assert vc.first_pass_rate(first_time_units=3, units=4) == 0.75
    assert np.isnan(vc.first_pass_rate(first_time_units=0, units=0))


# --- Seat cost split (decision 5) ----------------------------------------------------------------
def seat_example(request_counts: tuple) -> dict:
    return example_tables(
        [
            task("T1", use_case_id="UC-A", ai_request_count=request_counts[0]),
            task("T2", use_case_id="UC-B", ai_request_count=request_counts[1]),
        ]
    )


def seat_shares(tables: dict, method: str) -> pd.DataFrame:
    return vc.seat_costs(tables, method).set_index("use_case_id")


def test_the_seat_is_split_by_ai_requests() -> None:
    shares = seat_shares(seat_example((3, 1)), vc.SEAT_SPLIT_BY_REQUESTS)

    assert shares.loc["UC-A", "seat_cost_usd"] == pytest.approx(30.0)
    assert shares.loc["UC-B", "seat_cost_usd"] == pytest.approx(10.0)
    assert set(shares["method_used"]) == {vc.SEAT_SPLIT_BY_REQUESTS}


def test_the_equal_split_is_used_and_labelled_when_request_counts_are_missing() -> None:
    shares = seat_shares(seat_example((3, None)), vc.SEAT_SPLIT_BY_REQUESTS)

    assert shares["seat_cost_usd"].tolist() == pytest.approx([20.0, 20.0])
    assert set(shares["method_used"]) == {vc.SEAT_SPLIT_EQUAL_FALLBACK}


def test_the_equal_split_divides_the_seat_between_the_use_cases_sharing_it() -> None:
    shares = seat_shares(seat_example((3, 1)), vc.SEAT_SPLIT_EQUAL)

    assert shares["seat_cost_usd"].tolist() == pytest.approx([20.0, 20.0])
    assert set(shares["method_used"]) == {vc.SEAT_SPLIT_EQUAL}


# --- Realization rate (decision 4) and value levels (decision 7) --------------------------------
def test_realization_scales_saved_labor_but_extra_hours_count_in_full() -> None:
    assert vc.apply_realization(100.0, 0.4) == pytest.approx(40.0)
    assert vc.apply_realization(-100.0, 0.4) == pytest.approx(-100.0)


@pytest.mark.parametrize(
    ("return_per_ai_dollar", "level"),
    [
        (3.0, "great"),
        (2.99, "medium"),
        (1.0, "medium"),
        (0.99, "low"),
        (0.0, "low"),
        (-0.01, "negative"),
    ],
)
def test_return_levels(return_per_ai_dollar: float, level: str) -> None:
    assert vc.return_level(return_per_ai_dollar) == level


def test_each_level_must_appear_twice_in_different_divisions() -> None:
    levels = ["great", "great", "medium", "medium", "low", "low", "negative", "negative"]
    headline = pd.DataFrame({"level": levels, "division_id": ["D1", "D2"] * 4})
    assert vc.levels_meet_the_rule(headline)

    same_division = headline.assign(division_id=["D1", "D1", "D1", "D2", "D1", "D2", "D1", "D2"])
    assert not vc.levels_meet_the_rule(same_division)  # both "great" use cases are in D1


# --- Shapley split of the "deal won" lift (decision 6) -------------------------------------------
PLAYERS = ("lead", "proposal", "follow_up")


def cells(win_rate) -> dict:
    """The eight on/off combinations, with a win rate given by a function of the three flags."""
    return {
        (lead, proposal, follow_up): win_rate(lead, proposal, follow_up)
        for lead in (False, True)
        for proposal in (False, True)
        for follow_up in (False, True)
    }


def test_shapley_credits_for_separate_effects_are_each_use_cases_own_lift() -> None:
    credits = vc.shapley_credits(
        cells(lambda lead, proposal, follow_up: 0.30 + 0.10 * lead + 0.05 * proposal), PLAYERS
    )

    assert credits == pytest.approx({"lead": 0.10, "proposal": 0.05, "follow_up": 0.0})


def test_identical_effects_get_equal_credit_and_credits_add_up_to_the_total_lift() -> None:
    def win_rate(lead, proposal, follow_up):
        together_bonus = 0.02 if lead and proposal and follow_up else 0.0
        return 0.30 + 0.05 * (lead + proposal + follow_up) + together_bonus

    credits = vc.shapley_credits(cells(win_rate), PLAYERS)

    assert (
        credits["lead"]
        == pytest.approx(credits["proposal"])
        == pytest.approx(credits["follow_up"])
    )
    assert sum(credits.values()) == pytest.approx(0.17)  # all three on minus all off


def test_credits_add_up_to_the_total_lift_with_uneven_interactions() -> None:
    win_rates = dict(
        zip(
            cells(lambda *flags: 0).keys(),
            [0.21, 0.31, 0.41, 0.33, 0.20, 0.41, 0.27, 0.62],
            strict=True,
        )
    )

    credits = vc.shapley_credits(win_rates, PLAYERS)

    assert sum(credits.values()) == pytest.approx(0.62 - 0.21)


def test_shapley_works_element_by_element_on_bootstrap_resamples() -> None:
    resamples = cells(lambda lead, proposal, follow_up: np.array([0.3, 0.4]) + 0.1 * lead)

    credits = vc.shapley_credits(resamples, PLAYERS)

    assert credits["lead"] == pytest.approx([0.1, 0.1])


def test_a_missing_combination_is_an_error_not_a_guess() -> None:
    deals = pd.DataFrame(
        {
            "deal_outcome": ["Won", "Lost"],
            "lead_qualification_assignment_group": ["ai_supported", "holdout"],
            "proposal_and_quote_assignment_group": ["ai_supported", "holdout"],
            "follow_up_assignment_group": ["ai_supported", "holdout"],
        }
    )

    with pytest.raises(ValueError, match="Shapley credits need all eight"):
        vc.deal_won_cells({"sales_deals": deals})


# --- Outcome value and the headline inclusion rule ---------------------------------------------
# One division's AI period, starting 1 May 2026, as the database holds it.
AI_PERIOD_FROM_MAY = pd.DataFrame(
    {"period_type": ["baseline", "ai"], "period_start": ["2025-11-01", "2026-05-01"]}
)


def test_the_ai_period_start_comes_from_the_measurement_periods() -> None:
    assert vc.ai_period_start({"measurement_periods": AI_PERIOD_FROM_MAY}) == pd.Timestamp(
        "2026-05-01"
    )


def test_without_measurement_periods_the_ai_period_starts_in_the_first_ai_task_month() -> None:
    tasks = pd.DataFrame(
        {
            "division_id": ["DIV-SALES", "DIV-SALES", "DIV-ENG"],
            "measurement_period": ["baseline", "ai_period", "ai_period"],
            "created_at": ["2026-04-30 09:00:00", "2026-05-04 09:00:00", "2026-05-12 10:00:00"],
        }
    )

    assert vc.ai_period_start({"tasks": tasks}) == pd.Timestamp("2026-05-01")


def test_divisions_with_different_ai_period_starts_are_refused() -> None:
    periods = pd.DataFrame(
        {"period_type": ["ai", "ai"], "period_start": ["2026-05-01", "2026-06-01"]}
    )
    with pytest.raises(ValueError, match="one AI period start"):
        vc.ai_period_start({"measurement_periods": periods})


def test_renewal_outcome_value_is_rate_change_times_customers_times_margin() -> None:
    subscriptions = pd.DataFrame(
        {
            "renewal_date": ["2026-06-01"] * 8,
            "renewal_outcome": [
                "Renewed",
                "Renewed",
                "Renewed",
                "Cancelled",
                "Renewed",
                "Renewed",
                "Cancelled",
                "Cancelled",
            ],
            "assignment_group": ["ai_supported"] * 4 + ["holdout"] * 4,
            "annual_margin_usd": [1000.0] * 8,
        }
    )

    outcome = vc.renewal_outcome(
        {"customer_subscriptions": subscriptions, "measurement_periods": AI_PERIOD_FROM_MAY}
    )

    # (3/4 renewed with AI - 2/4 without) x 4 customers x $1,000 margin
    assert outcome["likely_usd"] == pytest.approx(1000.0)


def test_a_clear_gain_is_added_to_the_headline() -> None:
    decision = vc.inclusion_decision(likely_usd=100.0, low_usd=20.0, high_usd=180.0)
    assert (decision.included, decision.headline_adjustment_usd, decision.warning_flag) == (
        True,
        100.0,
        False,
    )


def test_an_unclear_gain_is_not_added() -> None:
    decision = vc.inclusion_decision(likely_usd=50.0, low_usd=-10.0, high_usd=110.0)
    assert (decision.included, decision.headline_adjustment_usd, decision.warning_flag) == (
        False,
        0.0,
        False,
    )


def test_a_clear_loss_is_subtracted_from_the_headline() -> None:
    decision = vc.inclusion_decision(likely_usd=-100.0, low_usd=-180.0, high_usd=-20.0)
    assert (decision.included, decision.headline_adjustment_usd, decision.warning_flag) == (
        True,
        -100.0,
        False,
    )


def test_an_unclear_loss_only_raises_the_flag() -> None:
    decision = vc.inclusion_decision(likely_usd=-50.0, low_usd=-110.0, high_usd=10.0)
    assert (decision.included, decision.headline_adjustment_usd, decision.warning_flag) == (
        False,
        0.0,
        True,
    )


@pytest.mark.parametrize("sign", [1, -1])
def test_a_higher_evidence_level_is_stricter_for_gains_and_losses_alike(sign: int) -> None:
    samples = sign * np.random.default_rng(1).normal(50.0, 30.0, size=2000)

    loose = vc.inclusion_decision(sign * 50.0, *vc.range_for_evidence_level(samples, 0.50))
    strict = vc.inclusion_decision(sign * 50.0, *vc.range_for_evidence_level(samples, 0.99))

    assert loose.included
    assert not strict.included
