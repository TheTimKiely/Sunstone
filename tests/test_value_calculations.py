"""Calculation rules for the mock AI value dashboard, on small hand-checkable examples."""

from __future__ import annotations

import itertools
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
            "other_savings": ["none", "none"],
            "realization_rate": [0.5, 0.5],
            "outcome_credit_group": ["", ""],
            "outcome_metric": ["", ""],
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
    """One employee at $50 an hour, with a $40 AI seat in May 2026. The AI vendor bills the
    usage in one charge, and there is no other cost of AI: no supporting cloud services and no
    staff time on AI."""
    usage = usage or {}
    return {
        "use_cases": use_cases(),
        "employees": pd.DataFrame(
            {"employee_id": ["EMP-1"], "division_id": ["DIV-X"], "loaded_hourly_rate_usd": [50.0]}
        ),
        "tasks": pd.DataFrame(tasks),
        "ai_usage_events": pd.DataFrame(
            {"task_id": list(usage.keys()), "usage_cost_usd": list(usage.values())}
        ),
        "billing_charges": pd.DataFrame(
            {
                "ServiceCategory": ["AI and Machine Learning", "AI and Machine Learning"],
                "ServiceName": ["AI Assistant Seats", "Model API"],
                "Tags": ['{"division":"DIV-X","employee":"EMP-1"}', '{"division":"DIV-X"}'],
                "BillingPeriodStart": ["2026-05-01T00:00:00Z", "2026-05-01T00:00:00Z"],
                "charge_period_start": [MAY, MAY],
                "use_case_id": [None, None],
                "BilledCost": [40.0, sum(usage.values())],
            }
        ),
        "timesheet_entries": pd.DataFrame(
            columns=["employee_id", "project_id", "week_start_date", "hours_worked"]
        ),
        "ai_work_items": pd.DataFrame(
            columns=["employee_id", "use_case_id", "week_start_date", "hours_worked"]
        ),
    }


# --- Cost per piece of work by month: redoing stays in the original's month ---------------------
def test_redoing_counts_once_and_its_cost_counts_in_the_original_month() -> None:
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
        usage={"T2": 0.5},  # regenerated AI output on the redoing also counts
    )

    monthly = vc.cost_per_piece_by_month(tables).set_index(["use_case_id", "month", "group"])

    may = monthly.loc[("UC-A", MAY, vc.WITH_AI_LABEL)]
    assert may["pieces"] == 1
    assert may["staff_cost_usd"] == pytest.approx(150.0)  # 2 h + 1 h of redoing at $50
    # $0.50 of usage, and half the $40 seat: with no AI requests, it is split equally between
    # the division's two use cases.
    assert may["ai_spend_usd"] == pytest.approx(20.5)
    assert may["cost_per_piece_usd"] == pytest.approx(170.5)
    june = monthly.loc[("UC-A", JUNE, vc.WITH_AI_LABEL)]
    assert (june["pieces"], june["cost_per_piece_usd"]) == (1, pytest.approx(50.0))


def test_abandoned_work_is_not_a_piece_but_its_cost_stays_in_and_work_in_progress_waits() -> None:
    tables = example_tables(
        [
            task("T1"),
            task("T2", quality_status="abandoned"),
            task("T3", quality_status="value_lost"),
            task("T4", quality_status="in_progress", completed_at=None, hands_on_hours=None),
        ]
    )

    monthly = vc.cost_per_piece_by_month(tables)

    assert monthly["month"].tolist() == [MAY]  # the work in progress has no month yet
    assert monthly.loc[0, "pieces"] == 1
    assert monthly.loc[0, "staff_cost_usd"] == pytest.approx(150.0)


def test_the_comparison_group_has_no_ai_spend() -> None:
    tables = example_tables(
        [
            task("T1", ai_request_count=1),
            task("T2", assignment_group="holdout", hands_on_hours=2.0),
        ]
    )

    monthly = vc.cost_per_piece_by_month(tables).set_index("group")

    # With AI: $50 of staff time and the whole $40 seat (UC-A had every AI request).
    assert monthly.loc[vc.WITH_AI_LABEL, "cost_per_piece_usd"] == pytest.approx(90.0)
    assert monthly.loc[vc.WITHOUT_AI_LABEL, "ai_spend_usd"] == 0.0
    assert monthly.loc[vc.WITHOUT_AI_LABEL, "cost_per_piece_usd"] == pytest.approx(100.0)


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


def test_seat_cost_by_use_case_shows_both_splits_side_by_side() -> None:
    seats = vc.seat_cost_by_use_case(seat_example((3, 1))).set_index("use_case_id")

    assert seats.loc["UC-A"].tolist() == pytest.approx([30.0, 20.0])
    assert seats.loc["UC-B"].tolist() == pytest.approx([10.0, 20.0])


# --- The verdict rule the example company's seed is chosen by ------------------------------------
def test_two_verdicts_each_must_appear_in_two_different_divisions() -> None:
    verdicts = (
        [vc.PAYS_FOR_ITSELF] * 2 + [vc.COSTS_MORE_THAN_IT_SAVES] * 2 + [vc.TOO_EARLY_TO_TELL]
    )
    savings = pd.DataFrame({"verdict": verdicts, "division_id": ["D1", "D2", "D1", "D2", "D3"]})
    assert vc.verdicts_meet_the_rule(savings)

    same_division = savings.assign(division_id=["D1", "D1", "D1", "D2", "D3"])
    assert not vc.verdicts_meet_the_rule(same_division)  # both that pay are in D1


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


# --- The five questions: savings, cash saved, and the effect on sales and renewals ---------------
# The rules are in docs/dashboard_five_questions_plan.md, section 4.
def one_use_case(other_savings: str = "none") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "use_case_id": ["UC-A"],
            "division": ["DIV-X"],
            "other_savings": [other_savings],
        }
    )


def savings_example(
    tasks: list[dict],
    other_savings: str = "none",
    usage: dict[str, float] | None = None,
    **extra_tables: pd.DataFrame,
) -> pd.Series:
    """The one use case's savings row. EMP-1 costs $50 an hour and EMP-2 $80, both in DIV-X; EMP-1
    has a $40 AI seat in May 2026, which goes to UC-A as the division's only use case."""
    tables = example_tables(tasks, usage)
    tables["use_cases"] = one_use_case(other_savings)
    tables["employees"] = pd.DataFrame(
        {
            "employee_id": ["EMP-1", "EMP-2"],
            "division_id": ["DIV-X", "DIV-X"],
            "loaded_hourly_rate_usd": [50.0, 80.0],
        }
    )
    tables.update(extra_tables)
    return vc.use_case_savings(tables).iloc[0]


def holdout_task(task_id: str, **values) -> dict:
    return task(task_id, assignment_group="holdout", **values)


def test_hours_and_staff_time_saved_are_per_piece_of_work_times_the_pieces_done_with_ai() -> None:
    savings = savings_example(
        [
            task("T1"),
            task("T2"),
            task("T3", quality_status="abandoned"),  # not a piece, but its hour counts
            holdout_task("T4", hands_on_hours=2.0),
            holdout_task("T5", hands_on_hours=2.0),
        ],
        usage={"T1": 2.0},
    )

    # With AI: 3 hours for 2 pieces = 1.5 an hour each. Without: 4 hours for 2 pieces = 2.0.
    assert (savings["pieces_with_ai"], savings["pieces_without_ai"]) == (2, 2)
    assert savings["hours_saved"] == pytest.approx(1.0)  # (2.0 - 1.5) x 2 pieces
    assert savings["staff_time_saved_usd"] == pytest.approx(50.0)  # 1 hour at $50
    assert savings["ai_spend_usd"] == pytest.approx(42.0)  # the $40 seat and $2 of usage
    assert savings["savings_minus_ai_cost_usd"] == pytest.approx(8.0)


def test_each_persons_own_hourly_cost_is_used_not_a_contractor_rate() -> None:
    savings = savings_example(
        [task("T1"), holdout_task("T2", employee_id="EMP-2")],
        overtime_and_contractor_spend=pd.DataFrame(
            {"division_id": ["DIV-X"], "contractor_cost_usd": [1000.0], "contractor_hours": [10.0]}
        ),
    )

    # One hour each: $80 without AI (EMP-2) against $50 with AI (EMP-1). At a $100 contractor
    # rate for both, the saving would have been zero.
    assert savings["hours_saved"] == pytest.approx(0.0)
    assert savings["staff_time_saved_usd"] == pytest.approx(30.0)


def test_redoing_counts_against_its_piece_at_the_hourly_cost_of_whoever_redid_it() -> None:
    savings = savings_example(
        [
            task("T1", quality_status="after_rework"),
            task("T2", quality_status=None, rework_of_task_id="T1", employee_id="EMP-2"),
            holdout_task("T3", hands_on_hours=2.0),
        ]
    )

    # Both groups took 2 hours for their one piece, but the redoing hour cost $80, not $50.
    assert savings["hours_saved"] == pytest.approx(0.0)
    assert savings["staff_time_saved_usd"] == pytest.approx(100.0 - 130.0)


def test_payment_errors_caught_beyond_the_comparison_group_are_other_savings() -> None:
    savings = savings_example(
        [task("T1"), holdout_task("T2"), holdout_task("T3")],
        other_savings=vc.PAYMENT_ERRORS_CAUGHT,
        payment_errors=pd.DataFrame(
            {
                "task_id": ["T1", "T1", "T2"],
                "error_amount_usd": [100.0, 500.0, 40.0],
                "was_caught": [True, False, True],  # a missed error saves nothing
            }
        ),
    )

    # $100 caught per piece with AI, against $40 over 2 pieces = $20 without, for 1 piece.
    assert savings["other_savings_kind"] == vc.PAYMENT_ERRORS_CAUGHT
    assert savings["other_savings_usd"] == pytest.approx(80.0)
    assert savings["savings_minus_ai_cost_usd"] == pytest.approx(80.0 - 40.0)  # less the seat


def test_rework_avoided_is_defects_caught_at_the_teams_average_hourly_cost() -> None:
    savings = savings_example(
        [task("T1"), holdout_task("T2")],
        other_savings=vc.REWORK_AVOIDED,
        defects=pd.DataFrame(
            {
                "code_review_task_id": ["T1", "T1", "T2"],
                "was_caught_in_review": [True, False, True],
                "rework_hours_if_not_caught": [2.0, 5.0, 1.0],
            }
        ),
    )

    # The team's average hourly cost is ($50 + $80) / 2 = $65: 2 hours caught with AI, 1 without.
    assert savings["other_savings_kind"] == vc.REWORK_AVOIDED
    assert savings["other_savings_usd"] == pytest.approx((2.0 - 1.0) * 65.0)


def test_a_steady_saving_is_clear() -> None:
    savings = savings_example(
        [task(f"A{number}") for number in range(20)]
        + [holdout_task(f"H{number}", hands_on_hours=2.0) for number in range(20)]
    )

    # Every re-run draws pieces that all took 1 hour with AI and 2 without, so all agree.
    assert savings["savings_minus_ai_cost_usd"] == pytest.approx(20 * 50.0 - 40.0)
    assert savings["share_of_reruns_agreeing"] == 1.0
    assert (savings["how_sure"], savings["verdict"]) == (vc.CLEAR, vc.PAYS_FOR_ITSELF)


def test_a_use_case_without_a_comparison_group_is_refused() -> None:
    with pytest.raises(ValueError, match="no finished pieces of work in the holdout group"):
        savings_example([task("T1"), holdout_task("T2", quality_status="abandoned")])


@pytest.mark.parametrize(
    ("share", "label"),
    [
        (1.0, vc.CLEAR),
        (0.95, vc.CLEAR),  # 19 in 20
        (0.949, vc.LIKELY),
        (0.75, vc.LIKELY),  # 3 in 4
        (0.749, vc.TOO_EARLY_TO_TELL),
        (0.0, vc.TOO_EARLY_TO_TELL),
    ],
)
def test_how_sure(share: float, label: str) -> None:
    assert vc.how_sure(share) == label


@pytest.mark.parametrize(
    ("savings_minus_ai_cost", "how_sure", "verdict"),
    [
        (100.0, vc.CLEAR, vc.PAYS_FOR_ITSELF),
        (-5.0, vc.LIKELY, vc.COSTS_MORE_THAN_IT_SAVES),
        (100.0, vc.TOO_EARLY_TO_TELL, vc.TOO_EARLY_TO_TELL),
    ],
)
def test_verdict(savings_minus_ai_cost: float, how_sure: str, verdict: str) -> None:
    assert vc.verdict(savings_minus_ai_cost, how_sure) == verdict


def test_re_runs_agree_when_on_the_same_side_of_zero() -> None:
    reruns = np.array([5.0, -1.0, np.nan, 3.0])  # NaN: a re-run that drew no pieces of work

    assert vc.share_of_reruns_agreeing(10.0, reruns) == 0.5
    assert vc.share_of_reruns_agreeing(-10.0, reruns) == 0.25
    assert vc.share_of_reruns_agreeing(0.0, reruns) == 0.0


def test_cash_saved_is_overtime_and_contractor_spend_below_the_average_month_before_ai() -> None:
    months = pd.to_datetime(["2026-03-01", "2026-04-01", "2026-05-01", "2026-06-01"])
    tables = {
        "measurement_periods": AI_PERIOD_FROM_MAY,
        "overtime_and_contractor_spend": pd.DataFrame(
            {
                "division_id": ["DIV-X"] * 4,
                "month_start_date": months,
                "overtime_cost_usd": [100.0, 100.0, 70.0, 100.0],
                "contractor_cost_usd": [0.0, 20.0, 20.0, 0.0],
            }
        ),
        "headcount_plan": pd.DataFrame(
            {
                "division_id": ["DIV-X"] * 2,
                "month_start_date": months[2:],
                "planned_headcount": [5, 5],
                "actual_headcount": [4, 6],  # one hire not needed in May; June over plan
                "planned_hire_annual_cost_usd": [120_000.0, 120_000.0],
            }
        ),
    }

    cash = vc.cash_saved(tables).loc["DIV-X"]

    # The average month before AI cost $110; May cost $90 and June $100.
    assert cash["overtime_and_contractor_saving_usd"] == pytest.approx(20.0 + 10.0)
    # A month of the $120,000 hire; going over plan in June does not count against it.
    assert cash["avoided_hire_saving_usd"] == pytest.approx(10_000.0)
    assert cash["cash_saved_usd"] == pytest.approx(10_030.0)


def subscriptions_example() -> pd.DataFrame:
    """With AI support 3 of 4 customers renewed; without, 2 of 4; one renewal is still pending."""
    return pd.DataFrame(
        {
            "renewal_date": ["2026-06-01"] * 9,
            "renewal_outcome": ["Renewed"] * 3
            + ["Cancelled"]
            + ["Renewed"] * 2
            + ["Cancelled"] * 2
            + ["Pending"],
            "assignment_group": ["ai_supported"] * 4 + ["holdout"] * 4 + ["ai_supported"],
            "annual_margin_usd": [1000.0] * 9,
        }
    )


def test_extra_customers_renewed_and_a_year_of_their_margin() -> None:
    effect = vc.effect_on_renewals(
        {
            "customer_subscriptions": subscriptions_example(),
            "measurement_periods": AI_PERIOD_FROM_MAY,
        }
    )

    assert (effect.customers_with_ai, effect.customers_without_ai) == (4, 4)
    assert effect.pending_renewals == 1
    assert (effect.renewal_rate_with_ai, effect.renewal_rate_without_ai) == (0.75, 0.5)
    assert effect.extra_customers_renewed == pytest.approx(1.0)  # (0.75 - 0.5) x 4 customers
    assert effect.margin_of_extra_customers_usd == pytest.approx(1000.0)


def deals_example() -> pd.DataFrame:
    """With no AI tool: 4 deals, 1 won. Every other combination of tools: 2 deals, 1 won."""
    rows = []
    for flags in itertools.product(["ai_supported", "holdout"], repeat=3):
        outcomes = (
            ["Won", "Lost", "Lost", "Lost"] if set(flags) == {"holdout"} else ["Won", "Lost"]
        )
        for outcome in outcomes:
            rows.append((*flags, outcome, 1000.0))
    return pd.DataFrame(
        rows, columns=[*vc.DEAL_WON_FLAG_COLUMNS, "deal_outcome", "deal_margin_usd"]
    )


def test_extra_deals_won_are_beyond_what_the_no_ai_win_rate_predicts() -> None:
    effect = vc.effect_on_deals({"sales_deals": deals_example()})

    assert (effect.deals_with_ai_tools, effect.deals_with_no_ai_tool) == (14, 4)
    assert (effect.win_rate_with_ai_tools, effect.win_rate_with_no_ai_tool) == (0.5, 0.25)
    assert effect.extra_deals_won == pytest.approx(7 - 0.25 * 14)  # won, less those predicted
    assert effect.margin_of_extra_deals_usd == pytest.approx(3.5 * 1000.0)


# --- The detail behind the answers: ranges and sharing outcomes between use cases ---------------
def test_the_range_holds_the_middle_9_in_10_re_runs() -> None:
    reruns = np.append(np.linspace(0.0, 100.0, 101), np.nan)  # NaN: a re-run with no work drawn

    assert vc.range_of_reruns(reruns) == pytest.approx((5.0, 95.0))


def test_extra_deals_won_are_shared_by_shapley_values_and_add_up() -> None:
    shares = vc.extra_deals_won_by_use_case({"sales_deals": deals_example()})

    # Every tool does the same, so each gets a third of the 3.5 extra deals: 0.5 from the deals
    # worked with it alone, 0.25 from each pair it is in, and 1/6 from the deals with all three.
    assert shares == pytest.approx(dict.fromkeys(vc.DEAL_WON_PLAYERS, 3.5 / 3))
    assert sum(shares.values()) == pytest.approx(3.5)


def test_renewals_are_shared_equally_and_deals_by_shapley_values() -> None:
    tables = {
        "use_cases": pd.DataFrame(
            {
                "use_case_id": ["UC-SUPPORT-A", "UC-SUPPORT-B", *vc.DEAL_WON_PLAYERS],
                "outcome_credit_group": [vc.CUSTOMER_RENEWAL_GROUP] * 2 + ["deal_won"] * 3,
            }
        ),
        "customer_subscriptions": subscriptions_example(),
        "sales_deals": deals_example(),
        "measurement_periods": AI_PERIOD_FROM_MAY,
    }

    shares = vc.how_outcomes_are_shared(
        tables, vc.effect_on_renewals(tables), vc.effect_on_deals(tables)
    ).set_index("use_case_id")

    # One extra customer renewed, a year of $1,000 margin: half each.
    assert shares.loc["UC-SUPPORT-A", ["extra", "margin_usd"]].tolist() == pytest.approx(
        [0.5, 500.0]
    )
    assert shares.loc["UC-SUPPORT-A", "shared"] == vc.SHARED_EQUALLY
    deals = shares[shares["outcome"] == "Deals won"]
    assert deals["margin_usd"].sum() == pytest.approx(3.5 * 1000.0)
    assert set(deals["shared"]) == {vc.SHARED_BY_SHAPLEY_VALUES}
