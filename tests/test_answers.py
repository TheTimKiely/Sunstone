"""The Summary page's five answers: their sentences, and that the figures add up.

The sentences are checked on small hand-made figures; the figures themselves on the example
company's committed files (tests/data/example_company), over the AI period as the dashboard
takes it.
"""

from __future__ import annotations

import dataclasses
import sys

import numpy as np
import pandas as pd
import pytest

from sunstone import company_tables
from sunstone.config import REPO_ROOT
from sunstone.metric_core import total_cost_of_ai as tca
from sunstone.metric_core import value_calculations as vc

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))

import ai_value_metrics as metrics  # noqa: E402
import answers  # noqa: E402

EXAMPLE_COMPANY = REPO_ROOT / "tests" / "data" / "example_company"


# --- The sentences --------------------------------------------------------------------------
def test_spend_sentence_gives_the_total_cost_of_ai_a_month_and_its_three_parts() -> None:
    total_by_cost_category = pd.Series(
        {
            tca.AI_SEATS: 1_000.0,
            tca.AI_MODEL_USAGE: 2_000.0,
            tca.CLOUD_SUPPORTING_AI: 500.0,
            tca.STAFF_TIME_TRAINING: 1_000.0,
            tca.STAFF_TIME_LOOKING_AFTER_TOOLS: 500.0,
            tca.STAFF_TIME_USE_CASES: 2_000.0,
        }
    )

    assert answers.spend_sentence(total_by_cost_category, 7, "May to November 2026") == (
        "The total cost of AI from May to November 2026 was **$7,000**, about **$1,000** a "
        "month: **$3,000** of AI seats and model usage (billed cost), **$500** of cloud "
        "services that support AI (billed cost), and **$3,500** of staff time on AI (staff "
        "cost)."
    )


def test_spend_sentence_can_name_the_division_or_project_it_is_for() -> None:
    total_by_cost_category = pd.Series({category: 100.0 for category in tca.COST_CATEGORIES})

    sentence = answers.spend_sentence(
        total_by_cost_category, 6, "June to November 2026", for_whom="Sales"
    )

    assert sentence.startswith(
        "The total cost of AI for Sales from June to November 2026 was **$600**, about "
        "**$100** a month: **$200** of AI seats and model usage"
    )


def test_cloud_and_ai_spend_sentence_gives_the_bar_and_what_it_is_made_of() -> None:
    spend_by_kind = pd.Series(
        {
            tca.AI_SEATS: 1_000.0,
            tca.AI_MODEL_USAGE: 2_000.4,
            tca.CLOUD_SUPPORTING_AI: 99.6,
            metrics.OTHER_CLOUD_SPEND: 6_000.0,
        }
    )

    assert answers.cloud_and_ai_spend_sentence(
        spend_by_kind, "June to November 2026", "Sales"
    ) == (
        "The cloud and AI spend for Sales from June to November 2026 was **$9,100** (billed "
        "cost): **$3,000** of AI seats and model usage, **$100** of cloud services that support "
        "AI, and **$6,000** of other cloud."
    )


def test_work_sentence_says_when_the_work_took_longer() -> None:
    assert answers.work_sentence(2_231, 685.4) == (
        "AI helped finish **2,231** pieces of work and saved about **685 hours** of staff time."
    )
    assert answers.work_sentence(40, -12.0) == (
        "AI helped finish **40** pieces of work, but they took about **12 hours** more staff "
        "time than the same work without AI."
    )
    assert answers.work_sentence(40, 0.2).endswith(
        "in about the same staff time as the same work without AI."
    )


def test_savings_sentence_counts_verdicts_by_how_sure() -> None:
    verdicts = [
        (vc.PAYS_FOR_ITSELF, vc.CLEAR),
        (vc.PAYS_FOR_ITSELF, vc.CLEAR),
        (vc.PAYS_FOR_ITSELF, vc.LIKELY),
        (vc.COSTS_MORE_THAN_IT_SAVES, vc.CLEAR),
        (vc.TOO_EARLY_TO_TELL, vc.TOO_EARLY_TO_TELL),
    ]

    assert answers.savings_sentence(verdicts, 1_234.0) == (
        "Of our 5 AI use cases, **2** clearly pay for themselves, **1** likely pays for itself, "
        "**1** clearly costs more than it saves, and for **1** it is too early to tell. "
        "Together they saved **$1,234** more than the total cost of AI."
    )


def test_savings_sentence_when_ai_costs_more_than_it_saves() -> None:
    verdicts = [(vc.COSTS_MORE_THAN_IT_SAVES, vc.CLEAR), (vc.COSTS_MORE_THAN_IT_SAVES, vc.CLEAR)]

    assert answers.savings_sentence(verdicts, -500.0) == (
        "Of our 2 AI use cases, **2** clearly cost more than they save. "
        "Together they cost **$500** more than they saved, once the total cost of AI is "
        "counted."
    )


def test_cash_sentence_lower_higher_and_hires() -> None:
    assert answers.cash_sentence(3_153.0, 0.0) == (
        "Overtime and contractor spend is **$3,153 lower** than before AI."
    )
    assert answers.cash_sentence(-200.0, 10_000.0) == (
        "Overtime and contractor spend is **$200 higher** than before AI. Planned hires that "
        "were not needed saved another **$10,000**."
    )


def renewal_effect(extra_customers_renewed: float, how_sure: str) -> vc.RenewalEffect:
    return vc.RenewalEffect(
        customers_with_ai=186,
        customers_without_ai=48,
        pending_renewals=95,
        renewal_rate_with_ai=0.952,
        renewal_rate_without_ai=0.833,
        extra_customers_renewed=extra_customers_renewed,
        margin_of_extra_customers_usd=160_000.0,
        reruns_extra_customers_renewed=np.array([]),
        reruns_margin_of_extra_customers_usd=np.array([]),
        share_of_reruns_agreeing=0.98,
        how_sure=how_sure,
    )


def deal_effect(extra_deals_won: float, how_sure: str) -> vc.DealEffect:
    return vc.DealEffect(
        deals_with_ai_tools=131,
        deals_with_no_ai_tool=19,
        win_rate_with_ai_tools=0.328,
        win_rate_with_no_ai_tool=0.316,
        extra_deals_won=extra_deals_won,
        margin_per_won_deal_usd=6_472.0,
        margin_of_extra_deals_usd=10_560.0,
        reruns_extra_deals_won=np.array([]),
        share_of_reruns_agreeing=0.56,
        how_sure=how_sure,
    )


def test_renewals_sentence_gives_counts_rates_group_sizes_and_how_sure() -> None:
    assert answers.renewals_sentence(renewal_effect(22.0, vc.CLEAR)) == (
        "About **22 more customers renewed** than we would expect without AI (95% renewed with "
        "AI support, 83% without; 186 and 48 customers). That is clear."
    )
    assert answers.renewals_sentence(renewal_effect(-3.0, vc.LIKELY)).startswith(
        "About **3 fewer customers renewed**"
    )
    assert answers.renewals_sentence(renewal_effect(-3.0, vc.LIKELY)).endswith(
        "That is likely, but not yet clear."
    )


def test_deals_sentence_gives_win_rates_counts_and_how_sure() -> None:
    assert answers.deals_sentence(deal_effect(1.6, vc.TOO_EARLY_TO_TELL)) == (
        "Deals worked with AI tools were won **33%** of the time, against **32%** with none "
        "(131 and 19 deals): about 2 more won than expected without AI. It is too early to tell."
    )
    assert "about as many won as expected" in answers.deals_sentence(deal_effect(0.2, vc.CLEAR))


def test_names_in_words() -> None:
    assert answers.names_in_words(["AWS"]) == "AWS"
    assert answers.names_in_words(["AWS", "Google Cloud"]) == "AWS and Google Cloud"
    assert answers.names_in_words(["A", "B", "C"]) == "A, B and C"


def test_use_case_sentence_gives_time_per_piece_and_whether_it_pays() -> None:
    use_case = pd.Series(
        {
            "hours_per_piece_with_ai": 1.25,
            "hours_per_piece_without_ai": 2.0,
            "pieces_with_ai": 1_200,
            "pieces_without_ai": 300,
            "savings_minus_ai_cost_usd": 4_321.4,
            "share_of_reruns_agreeing": 0.97,
            "how_sure": vc.CLEAR,
            "verdict": vc.PAYS_FOR_ITSELF,
        }
    )

    assert answers.use_case_sentence(use_case) == (
        "A piece of work took **1.25 hours** with AI and **2.00 hours** without (1,200 and 300 "
        "pieces of work). Savings minus the total cost of AI: **$4,321**. It pays for itself, "
        "and that is clear: 97% of re-runs agree."
    )
    too_early = use_case.copy()
    too_early[["share_of_reruns_agreeing", "how_sure", "verdict"]] = [
        0.6,
        vc.TOO_EARLY_TO_TELL,
        vc.TOO_EARLY_TO_TELL,
    ]
    assert answers.use_case_sentence(too_early).endswith(
        "It is too early to tell whether it pays for itself: only 60% of re-runs agree."
    )


@pytest.mark.parametrize(
    ("change", "words"),
    [(5.2, "5 more"), (-23.0, "23 fewer"), (0.5, "1 more"), (-0.5, "1 fewer"), (0.49, "no more")],
)
def test_change_in_words(change: float, words: str) -> None:
    assert answers.change_in_words(change) == words


def test_range_sentences_give_the_middle_9_in_10_re_runs() -> None:
    renewals = dataclasses.replace(
        renewal_effect(22.0, vc.CLEAR),
        reruns_extra_customers_renewed=np.linspace(-1.0, 9.0, 101),
        reruns_margin_of_extra_customers_usd=np.linspace(-1_000.0, 9_000.0, 101),
    )
    deals = dataclasses.replace(
        deal_effect(1.6, vc.LIKELY), reruns_extra_deals_won=np.linspace(0.0, 20.0, 101)
    )

    assert answers.renewals_range_sentence(renewals) == (
        "In 9 in 10 re-runs, anywhere from 1 fewer to 9 more customers renewed than we would "
        "expect, worth -$500 to $8,500."
    )
    assert answers.deals_range_sentence(deals) == (
        "In 9 in 10 re-runs, anywhere from 1 more to 19 more deals were won than we would expect."
    )


def test_each_groups_size_and_rate() -> None:
    renewals = answers.renewal_groups(renewal_effect(22.0, vc.CLEAR))
    deals = answers.deal_groups(deal_effect(1.6, vc.LIKELY))

    # 95.2% of 186 customers is 177; 83.3% of 48 is 40.
    assert renewals["Renewed"].tolist() == [177, 40]
    # 32.8% of 131 deals is 43; 31.6% of 19 is 6.
    assert deals["Won"].tolist() == [43, 6]


# --- The figures, on the example company ------------------------------------------------------
@pytest.fixture(scope="module")
def five_answers() -> answers.FiveAnswers:
    tables = company_tables.load_input_tables(EXAMPLE_COMPANY)
    return answers.five_answers(company_tables.in_ai_period(tables))


def test_ai_spend_is_the_billed_cost_of_ai_charges_in_the_ai_period(five_answers) -> None:
    tables = company_tables.in_ai_period(company_tables.load_input_tables(EXAMPLE_COMPANY))
    charges = tables["billing_charges"]

    assert five_answers.ai_spend_usd == pytest.approx(
        charges.loc[metrics.ai_charges(charges), "BilledCost"].sum()
    )
    assert five_answers.period_label == vc.ai_period_label(tables)


def test_every_dollar_of_ai_spend_is_in_a_use_case(five_answers) -> None:
    # Usage of tasks still in progress counts, so the use cases add up to the bill. Only
    # charges with no AI usage event behind them (such as rounding on the bill) are left over.
    assert five_answers.savings["ai_spend_usd"].sum() == pytest.approx(
        five_answers.ai_spend_usd, abs=1.0
    )


def test_the_total_cost_of_ai_adds_supporting_cloud_and_staff_time_to_ai_spend(
    five_answers,
) -> None:
    tables = company_tables.in_ai_period(company_tables.load_input_tables(EXAMPLE_COMPANY))
    hourly_cost = tables["employees"].set_index("employee_id")["loaded_hourly_rate_usd"]
    timesheets = tables["timesheet_entries"]
    on_ai = timesheets[timesheets["project_id"].isin(["PRJ-AI-01", "PRJ-AI-02"])]
    work_items = tables["ai_work_items"]
    staff_cost = (on_ai["hours_worked"] * on_ai["employee_id"].map(hourly_cost)).sum() + (
        work_items["hours_worked"] * work_items["employee_id"].map(hourly_cost)
    ).sum()
    charges = tables["billing_charges"]
    supporting = charges["use_case_id"].notna() & ~metrics.ai_charges(charges)
    supporting_cloud = charges.loc[supporting, "BilledCost"].sum()
    totals = five_answers.total_cost_of_ai_by_category

    assert staff_cost > 0 and supporting_cloud > 0
    assert totals[tca.CLOUD_SUPPORTING_AI] == pytest.approx(supporting_cloud)
    assert five_answers.total_cost_of_ai_usd == pytest.approx(
        five_answers.ai_spend_usd + supporting_cloud + staff_cost
    )


def test_the_use_cases_add_up_to_the_total_cost_of_ai(five_answers) -> None:
    # Shared costs are spread across the use cases, so nothing is left over.
    assert five_answers.savings["total_cost_of_ai_usd"].sum() == pytest.approx(
        five_answers.total_cost_of_ai_usd
    )
    assert five_answers.total_cost_of_ai_by_use_case.to_numpy().sum() == pytest.approx(
        five_answers.total_cost_of_ai_usd
    )


def test_savings_minus_ai_cost_is_savings_less_the_total_cost_of_ai(five_answers) -> None:
    savings = five_answers.savings
    assert five_answers.savings_minus_ai_cost_usd == pytest.approx(
        savings["staff_time_saved_usd"].sum()
        + savings["other_savings_usd"].sum()
        - five_answers.total_cost_of_ai_usd
    )


def test_the_charts_add_up_to_the_sentences(five_answers) -> None:
    assert five_answers.hours_saved_by_team["Hours saved"].sum() == pytest.approx(
        five_answers.hours_saved
    )
    by_month = five_answers.cash_saved_by_month_and_team
    assert by_month["All teams"].sum() == pytest.approx(five_answers.cash["cash_saved_usd"].sum())
    assert list(five_answers.rates_with_and_without_ai["Measure"]) == [
        "Renewal rate",
        "Deal win rate",
    ]


def test_every_use_case_has_a_name_and_a_team(five_answers) -> None:
    assert len(five_answers.savings) == 10
    assert five_answers.savings[["Use case", "Team"]].notna().all().all()
    assert set(five_answers.savings["Team"]) <= set(five_answers.team_names)
    assert pd.Index(five_answers.hours_saved_by_team["Team"]).is_unique
