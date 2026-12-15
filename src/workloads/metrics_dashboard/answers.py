"""The dashboard's five answers: the figures behind each question, and their words.

The rules come from value_calculations.py (savings, cash saved, renewals and deals) and
total_cost_of_ai.py (what AI costs, by cost category). This module only puts them together and
words them, so the pages have nothing to calculate: the Summary gives one sentence per
question, and the Use cases and Sales and renewals pages give the detail.

The answers always cover the whole company and every provider, from the first month of the AI
period to the last month with operations data (docs/dashboard_five_questions_plan.md).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import ai_value_metrics as metrics
import pandas as pd

from sunstone.metric_core import total_cost_of_ai as tca
from sunstone.metric_core import value_calculations as vc

logger = logging.getLogger("answers")

# The five questions, in the order the Summary answers them.
SPEND_QUESTION = "How much are we spending on AI?"
WORK_QUESTION = "What is it doing for us?"
SAVINGS_QUESTION = "Is it paying for itself?"
CASH_QUESTION = "Has it saved real money yet?"
SALES_AND_RENEWALS_QUESTION = "Is it helping sales and keeping customers?"

HOW_SURE_EXPLAINED = (
    f"How sure: the comparison was re-run {vc.BOOTSTRAP_RESAMPLES:,} times, each time drawing "
    "the work (or customers, or deals) at random from what we have. Clear: at least "
    f"{vc.CLEAR_SHARE_OF_RERUNS:.0%} of re-runs give the same answer. Likely: at least "
    f"{vc.LIKELY_SHARE_OF_RERUNS:.0%}. Otherwise it is too early to tell."
)

HOW_SURE_SENTENCES = {
    vc.CLEAR: "That is clear.",
    vc.LIKELY: "That is likely, but not yet clear.",
    vc.TOO_EARLY_TO_TELL: "It is too early to tell.",
}

# Amounts closer to zero than this read as "about the same" (half a customer, half a deal,
# half an hour): rounded to whole numbers, they would read as zero anyway.
ABOUT_THE_SAME = 0.5


@dataclass(frozen=True, eq=False)
class FiveAnswers:
    """Everything the Summary shows, for the whole company and every provider."""

    period_label: str  # such as "May to November 2026"
    providers_label: str  # such as "AWS, Example AI Vendor and Google Cloud"
    team_names: list[str]  # in the company's reporting order, for colours and chart order
    total_cost_of_ai_by_month: pd.DataFrame  # Month, Cost category, Amount (USD)
    # value_calculations.total_cost_of_ai_by_use_case: one row per use case, one column per
    # cost category
    total_cost_of_ai_by_use_case: pd.DataFrame
    savings: pd.DataFrame  # value_calculations.use_case_savings, plus Use case and Team
    cash: pd.DataFrame  # value_calculations.cash_saved, plus Team
    cash_by_month: pd.DataFrame  # value_calculations.cash_saved_by_month, plus Team
    renewals: vc.RenewalEffect
    deals: vc.DealEffect

    @property
    def total_cost_of_ai_by_category(self) -> pd.Series:
        """Each cost category's total, in total_cost_of_ai.COST_CATEGORIES order."""
        totals = self.total_cost_of_ai_by_month.groupby("Cost category")["Amount (USD)"].sum()
        return totals.reindex(list(tca.COST_CATEGORIES), fill_value=0.0)

    @property
    def total_cost_of_ai_usd(self) -> float:
        """Billed cost of AI seats, AI model usage and the cloud services that support AI, and
        staff cost of staff time on AI."""
        return float(self.total_cost_of_ai_by_month["Amount (USD)"].sum())

    @property
    def ai_spend_usd(self) -> float:
        """AI seats and AI model usage: billed cost."""
        totals = self.total_cost_of_ai_by_category
        return float(totals[tca.AI_SEATS] + totals[tca.AI_MODEL_USAGE])

    @property
    def months_of_ai_cost(self) -> int:
        return self.total_cost_of_ai_by_month["Month"].nunique()

    @property
    def pieces_with_ai(self) -> int:
        return int(self.savings["pieces_with_ai"].sum())

    @property
    def hours_saved(self) -> float:
        return float(self.savings["hours_saved"].sum())

    @property
    def savings_minus_ai_cost_usd(self) -> float:
        """Staff time saved and other savings of every use case, minus the total cost of AI."""
        return float(
            self.savings["staff_time_saved_usd"].sum()
            + self.savings["other_savings_usd"].sum()
            - self.total_cost_of_ai_usd
        )

    @property
    def use_case_verdicts(self) -> list[tuple[str, str]]:
        return list(zip(self.savings["verdict"], self.savings["how_sure"], strict=True))

    @property
    def cash_saved_by_month_and_team(self) -> pd.DataFrame:
        """Cash saved (USD), one row per month and one column per team, with all teams."""
        table = self.cash_by_month.pivot_table(
            index="month_start_date", columns="Team", values="cash_saved_usd", aggfunc="sum"
        )
        table = table[[team for team in self.team_names if team in table.columns]]
        table["All teams"] = table.sum(axis=1)
        table.index = table.index.strftime("%B %Y")
        table.index.name = "Month"
        return table

    @property
    def rates_with_and_without_ai(self) -> pd.DataFrame:
        """Question 5's two rates, with AI and without: one row per measure."""
        return pd.DataFrame(
            {
                "Measure": ["Renewal rate", "Deal win rate"],
                "With AI": [
                    self.renewals.renewal_rate_with_ai,
                    self.deals.win_rate_with_ai_tools,
                ],
                "Without AI": [
                    self.renewals.renewal_rate_without_ai,
                    self.deals.win_rate_with_no_ai_tool,
                ],
            }
        )

    @property
    def hours_saved_by_team(self) -> pd.DataFrame:
        """Team and Hours saved, in the company's reporting order."""
        hours = self.savings.groupby("Team")["hours_saved"].sum()
        hours = hours.reindex([team for team in self.team_names if team in hours.index])
        return hours.rename("Hours saved").reset_index()


def names_in_words(names: list[str]) -> str:
    """Names joined for a sentence: "A", "A and B", "A, B and C"."""
    if len(names) <= 1:
        return names[0] if names else "none"
    return ", ".join(names[:-1]) + " and " + names[-1]


def _total_cost_of_ai_by_month(costs: pd.DataFrame) -> pd.DataFrame:
    """total_cost_of_ai.total_cost_of_ai added up by month and cost category."""
    by_month = costs.groupby(["month", "cost_category"], as_index=False)["amount_usd"].sum()
    return by_month.rename(
        columns={"month": "Month", "cost_category": "Cost category", "amount_usd": "Amount (USD)"}
    )


def five_answers(tables: dict[str, pd.DataFrame]) -> FiveAnswers:
    """The five answers from the company's tables, with spend and usage already limited to the
    AI period (company_tables.with_spend_and_usage_in_range)."""
    divisions = tables["divisions"]
    team_name_by_division = divisions.set_index("division_id")["division_name"]
    use_case_names = tables["use_cases"].set_index("use_case_id")["name"]
    charges = tables["billing_charges"]

    savings = vc.use_case_savings(tables)
    savings.insert(1, "Use case", savings["use_case_id"].map(use_case_names))
    savings.insert(2, "Team", savings["division_id"].map(team_name_by_division))
    cash = vc.cash_saved(tables)
    cash = cash.loc[[team for team in divisions["division_id"] if team in cash.index]]
    cash = cash.reset_index()
    cash.insert(1, "Team", cash["division_id"].map(team_name_by_division))
    cash_by_month = vc.cash_saved_by_month(tables)
    cash_by_month.insert(1, "Team", cash_by_month["division_id"].map(team_name_by_division))

    answers = FiveAnswers(
        period_label=vc.ai_period_label(tables),
        providers_label=names_in_words(sorted(charges["ServiceProviderName"].unique())),
        team_names=divisions["division_name"].tolist(),
        total_cost_of_ai_by_month=_total_cost_of_ai_by_month(tca.total_cost_of_ai(tables)),
        total_cost_of_ai_by_use_case=vc.total_cost_of_ai_by_use_case(tables),
        savings=savings,
        cash=cash,
        cash_by_month=cash_by_month,
        renewals=vc.effect_on_renewals(tables),
        deals=vc.effect_on_deals(tables),
    )
    logger.info(
        "Five answers for %s: total cost of AI $%.0f (AI spend $%.0f, billed cost); %d pieces "
        "of work with AI, %.0f hours saved; savings minus the total cost of AI $%.0f; cash "
        "saved $%.0f.",
        answers.period_label,
        answers.total_cost_of_ai_usd,
        answers.ai_spend_usd,
        answers.pieces_with_ai,
        answers.hours_saved,
        answers.savings_minus_ai_cost_usd,
        answers.cash["cash_saved_usd"].sum(),
    )
    return answers


# --------------------------------------------------------------------------
# The sentences
# --------------------------------------------------------------------------
def dollars(amount: float) -> str:
    """Whole dollars. Rounded first, so a few cents below zero read as $0 rather than -$0."""
    return metrics.format_amount(round(amount), is_dollars=True)


def spend_sentence(
    total_by_cost_category: pd.Series, months: int, period_label: str, for_whom: str = ""
) -> str:
    """total_by_cost_category: each cost category's total (FiveAnswers), or one division's or
    project's. for_whom names that division or project; leave it empty for the whole company."""
    total = total_by_cost_category.sum()
    ai_spend = total_by_cost_category[[tca.AI_SEATS, tca.AI_MODEL_USAGE]].sum()
    cloud = total_by_cost_category[tca.CLOUD_SUPPORTING_AI]
    staff_time = total - ai_spend - cloud
    for_whom_words = f" for {for_whom}" if for_whom else ""
    return (
        f"The total cost of AI{for_whom_words} from {period_label} was **{dollars(total)}**, about "
        f"**{dollars(total / months)}** a month: **{dollars(ai_spend)}** of AI seats and model "
        f"usage (billed cost), **{dollars(cloud)}** of cloud services that support AI (billed "
        f"cost), and **{dollars(staff_time)}** of staff time on AI (staff cost)."
    )


def cloud_and_ai_spend_sentence(spend_by_kind: pd.Series, period_label: str, for_whom: str) -> str:
    """One bar of the Cloud and AI spend chart and what it is made of, billed cost.
    spend_by_kind: that division's or project's amount per kind of spend
    (metrics.cloud_and_ai_spend_of_group). for_whom names the division or project."""
    ai_spend = spend_by_kind[[tca.AI_SEATS, tca.AI_MODEL_USAGE]].sum()
    return (
        f"The cloud and AI spend for {for_whom} from {period_label} was "
        f"**{dollars(spend_by_kind.sum())}** (billed cost): **{dollars(ai_spend)}** of AI seats "
        f"and model usage, **{dollars(spend_by_kind[tca.CLOUD_SUPPORTING_AI])}** of cloud "
        "services that support AI, and "
        f"**{dollars(spend_by_kind[metrics.OTHER_CLOUD_SPEND])}** of other cloud."
    )


def work_sentence(pieces_with_ai: int, hours_saved: float) -> str:
    finished = f"AI helped finish **{pieces_with_ai:,}** pieces of work"
    if hours_saved >= ABOUT_THE_SAME:
        return f"{finished} and saved about **{hours_saved:,.0f} hours** of staff time."
    if hours_saved <= -ABOUT_THE_SAME:
        return (
            f"{finished}, but they took about **{-hours_saved:,.0f} hours** more staff time "
            "than the same work without AI."
        )
    return f"{finished}, in about the same staff time as the same work without AI."


def _clauses_in_words(clauses: list[str]) -> str:
    """Clauses joined for a sentence: "a", "a and b", "a, b, and c"."""
    if len(clauses) <= 2:
        return " and ".join(clauses)
    return ", ".join(clauses[:-1]) + ", and " + clauses[-1]


def _use_cases_in_words(count: int, verdict: str) -> str:
    """ "pays for itself" or "pay for themselves", and the like, to agree with the count."""
    if verdict == vc.PAYS_FOR_ITSELF:
        return "pays for itself" if count == 1 else "pay for themselves"
    return "costs more than it saves" if count == 1 else "cost more than they save"


def savings_sentence(
    use_case_verdicts: list[tuple[str, str]], savings_minus_ai_cost_usd: float
) -> str:
    """use_case_verdicts: each use case's verdict and how sure, as use_case_savings gives them."""
    clauses = []
    for verdict in (vc.PAYS_FOR_ITSELF, vc.COSTS_MORE_THAN_IT_SAVES):
        for how_sure, adverb in ((vc.CLEAR, "clearly"), (vc.LIKELY, "likely")):
            count = use_case_verdicts.count((verdict, how_sure))
            if count:
                clauses.append(f"**{count}** {adverb} {_use_cases_in_words(count, verdict)}")
    too_early = sum(verdict == vc.TOO_EARLY_TO_TELL for verdict, _ in use_case_verdicts)
    if too_early:
        clauses.append(f"for **{too_early}** it is too early to tell")
    together = (
        f"Together they saved **{dollars(savings_minus_ai_cost_usd)}** more than the total cost "
        "of AI."
        if savings_minus_ai_cost_usd >= 0
        else f"Together they cost **{dollars(-savings_minus_ai_cost_usd)}** more than they "
        "saved, once the total cost of AI is counted."
    )
    return (
        f"Of our {len(use_case_verdicts)} AI use cases, {_clauses_in_words(clauses)}. {together}"
    )


def cash_sentence(
    overtime_and_contractor_saving_usd: float, avoided_hire_saving_usd: float
) -> str:
    if overtime_and_contractor_saving_usd >= 0:
        change = f"**{dollars(overtime_and_contractor_saving_usd)} lower**"
    else:
        change = f"**{dollars(-overtime_and_contractor_saving_usd)} higher**"
    sentence = f"Overtime and contractor spend is {change} than before AI."
    if avoided_hire_saving_usd > 0:
        sentence += (
            f" Planned hires that were not needed saved another "
            f"**{dollars(avoided_hire_saving_usd)}**."
        )
    return sentence


def renewals_sentence(renewals: vc.RenewalEffect) -> str:
    groups = (
        f"({renewals.renewal_rate_with_ai:.0%} renewed with AI support, "
        f"{renewals.renewal_rate_without_ai:.0%} without; {renewals.customers_with_ai:,} and "
        f"{renewals.customers_without_ai:,} customers)"
    )
    return (
        f"{_renewal_change(renewals.extra_customers_renewed)} {groups}. "
        f"{HOW_SURE_SENTENCES[renewals.how_sure]}"
    )


def _renewal_change(extra: float) -> str:
    if abs(extra) < ABOUT_THE_SAME:
        return "About as many customers renewed with AI support as without"
    return f"About **{change_in_words(extra)} customers renewed** than we would expect without AI"


def deals_sentence(deals: vc.DealEffect) -> str:
    extra = deals.extra_deals_won
    rates = (
        f"Deals worked with AI tools were won **{deals.win_rate_with_ai_tools:.0%}** of the "
        f"time, against **{deals.win_rate_with_no_ai_tool:.0%}** with none "
        f"({deals.deals_with_ai_tools:,} and {deals.deals_with_no_ai_tool:,} deals)"
    )
    if extra >= ABOUT_THE_SAME:
        change = f"about {extra:,.0f} more won than expected without AI"
    elif extra <= -ABOUT_THE_SAME:
        change = f"about {-extra:,.0f} fewer won than expected without AI"
    else:
        change = "about as many won as expected without AI"
    return f"{rates}: {change}. {HOW_SURE_SENTENCES[deals.how_sure]}"


# --------------------------------------------------------------------------
# The detail pages: Use cases, and Sales and renewals
# --------------------------------------------------------------------------
# "9 in 10", from the share of re-runs a range holds.
RERUN_RANGE_IN_WORDS = f"{round(vc.RERUN_RANGE_SHARE * 10)} in 10 re-runs"
VERDICT_SENTENCES = {
    vc.PAYS_FOR_ITSELF: "It pays for itself",
    vc.COSTS_MORE_THAN_IT_SAVES: "It costs more than it saves",
}


def use_case_sentence(use_case: pd.Series) -> str:
    """One row of use_case_savings in words: time per piece of work, and whether it pays."""
    time_per_piece = (
        f"A piece of work took **{use_case['hours_per_piece_with_ai']:.2f} hours** with AI and "
        f"**{use_case['hours_per_piece_without_ai']:.2f} hours** without "
        f"({use_case['pieces_with_ai']:,} and {use_case['pieces_without_ai']:,} pieces of work)."
    )
    savings = (
        "Savings minus the total cost of AI: "
        f"**{dollars(use_case['savings_minus_ai_cost_usd'])}**."
    )
    share = f"{use_case['share_of_reruns_agreeing']:.0%} of re-runs agree"
    if use_case["verdict"] == vc.TOO_EARLY_TO_TELL:
        pays = f"It is too early to tell whether it pays for itself: only {share}."
    else:
        pays = (
            f"{VERDICT_SENTENCES[use_case['verdict']]}, and that is "
            f"{use_case['how_sure'].lower()}: {share}."
        )
    return f"{time_per_piece} {savings} {pays}"


def cost_categories_table(total_by_cost_category: pd.Series) -> pd.DataFrame:
    """Each cost category with its cost type, where it comes from, how a use case gets it, and
    its total (FiveAnswers.total_cost_of_ai_by_category)."""
    return pd.DataFrame(
        {
            "Cost category": list(tca.COST_CATEGORIES),
            "Cost type": [tca.COST_TYPE_BY_CATEGORY[category] for category in tca.COST_CATEGORIES],
            "Where it comes from": [
                tca.SOURCE_BY_CATEGORY[category] for category in tca.COST_CATEGORIES
            ],
            "How a use case gets it": [
                tca.HOW_A_USE_CASE_GETS_EACH_CATEGORY[category] for category in tca.COST_CATEGORIES
            ],
            "Amount (USD)": [
                float(total_by_cost_category[category]) for category in tca.COST_CATEGORIES
            ],
        }
    )


def cost_of_ai_table(cost_of_ai: pd.Series) -> pd.DataFrame:
    """One use case's row of total_cost_of_ai_by_use_case as a table: each cost category with
    its cost type, amount, and how the use case gets it."""
    return pd.DataFrame(
        {
            "Cost category": list(tca.COST_CATEGORIES),
            "Cost type": [tca.COST_TYPE_BY_CATEGORY[category] for category in tca.COST_CATEGORIES],
            "Amount (USD)": [float(cost_of_ai[category]) for category in tca.COST_CATEGORIES],
            "How it is counted": [
                tca.HOW_A_USE_CASE_GETS_EACH_CATEGORY[category] for category in tca.COST_CATEGORIES
            ],
        }
    )


def change_in_words(change: float) -> str:
    """A count against what we would expect: "5 more", "23 fewer" or "no more".

    A half rounds up, so that a change of ABOUT_THE_SAME or more never reads as "0 more"
    (Python's round() and format() round a half to the even number, 0).
    """
    count = math.floor(abs(change) + 0.5)
    if count == 0:
        return "no more"
    return f"{count:,} more" if change > 0 else f"{count:,} fewer"


def renewals_detail_sentence(renewals: vc.RenewalEffect) -> str:
    return (
        f"{_renewal_change(renewals.extra_customers_renewed)}, worth "
        f"**{dollars(renewals.margin_of_extra_customers_usd)}** in a year of their margin. "
        f"{HOW_SURE_SENTENCES[renewals.how_sure]}"
    )


def renewals_range_sentence(renewals: vc.RenewalEffect) -> str:
    low, high = vc.range_of_reruns(renewals.reruns_extra_customers_renewed)
    low_usd, high_usd = vc.range_of_reruns(renewals.reruns_margin_of_extra_customers_usd)
    return (
        f"In {RERUN_RANGE_IN_WORDS}, anywhere from {change_in_words(low)} to "
        f"{change_in_words(high)} customers renewed than we would expect, worth "
        f"{dollars(low_usd)} to {dollars(high_usd)}."
    )


def deals_detail_sentence(deals: vc.DealEffect) -> str:
    extra = deals.extra_deals_won
    if abs(extra) < ABOUT_THE_SAME:
        change = "About as many deals were won with AI tools as we would expect without them"
    else:
        change = (
            f"About **{change_in_words(extra)} deals were won** with AI tools than we would "
            "expect without them"
        )
    return (
        f"{change}, worth **{dollars(deals.margin_of_extra_deals_usd)}** at "
        f"{dollars(deals.margin_per_won_deal_usd)} of margin a won deal. "
        f"{HOW_SURE_SENTENCES[deals.how_sure]}"
    )


def deals_range_sentence(deals: vc.DealEffect) -> str:
    low, high = vc.range_of_reruns(deals.reruns_extra_deals_won)
    return (
        f"In {RERUN_RANGE_IN_WORDS}, anywhere from {change_in_words(low)} to "
        f"{change_in_words(high)} deals were won than we would expect."
    )


def renewal_groups(renewals: vc.RenewalEffect) -> pd.DataFrame:
    """Each group's size and renewal rate, for renewals decided in the AI period."""
    customers = [renewals.customers_with_ai, renewals.customers_without_ai]
    rates = [renewals.renewal_rate_with_ai, renewals.renewal_rate_without_ai]
    return pd.DataFrame(
        {
            "Customers (renewed or cancelled)": customers,
            # The rate is renewed customers over customers, so this gives back the count.
            "Renewed": [round(rate * count) for rate, count in zip(rates, customers, strict=True)],
            "Renewal rate": rates,
        },
        index=pd.Index(["With AI support", "Without AI (comparison group)"], name="Customers"),
    )


def deal_groups(deals: vc.DealEffect) -> pd.DataFrame:
    """Each group's size and win rate, for deals closed in the AI period."""
    closed = [deals.deals_with_ai_tools, deals.deals_with_no_ai_tool]
    rates = [deals.win_rate_with_ai_tools, deals.win_rate_with_no_ai_tool]
    return pd.DataFrame(
        {
            "Deals closed (won or lost)": closed,
            # The rate is won deals over closed deals, so this gives back the count.
            "Won": [round(rate * count) for rate, count in zip(rates, closed, strict=True)],
            "Win rate": rates,
        },
        index=pd.Index(["With at least one AI tool", "With no AI tool"], name="Deals"),
    )


def outcome_shares_table(shares: pd.DataFrame, use_case_names: pd.Series) -> pd.DataFrame:
    """value_calculations.how_outcomes_are_shared with plain headings and use case names."""
    return pd.DataFrame(
        {
            "Outcome": shares["outcome"],
            "Use case": shares["use_case_id"].map(use_case_names),
            "Shared": shares["shared"],
            "Extra customers or deals": shares["extra"],
            "A year of margin (USD)": shares["margin_usd"],
        }
    )
