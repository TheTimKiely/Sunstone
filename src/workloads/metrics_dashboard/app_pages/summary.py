"""Summary: five plain questions about AI spend, each with one sentence and one chart.

Everything here covers the whole company and every provider, since AI started, so the sidebar
has no filters on this page. The figures come from answers.py, which takes its rules
from value_calculations.py; this page only lays them out.
"""

import answers
import dashboard_data
import plotly.graph_objects as go
import streamlit as st
import value_calculations as vc
from ai_value_charts import (
    COST_MORE_COLOUR,
    SAVED_COLOUR,
    TOO_EARLY_COLOUR,
    build_ai_spend_by_month_chart,
    build_cash_saved_by_team_chart,
    build_hours_saved_by_team_chart,
    build_rates_with_and_without_ai_chart,
    build_savings_minus_ai_cost_chart,
)
from page_sections import PLOTLY_CHART_CONFIG

SUMMARY_CHART_HEIGHT = 340
COLOUR_BY_VERDICT = {
    vc.PAYS_FOR_ITSELF: SAVED_COLOUR,
    vc.COSTS_MORE_THAN_IT_SAVES: COST_MORE_COLOUR,
    vc.TOO_EARLY_TO_TELL: TOO_EARLY_COLOUR,
}


def show_answer(
    question: str, sentence: str, chart: go.Figure, chart_description: str, scope: str
) -> None:
    """One question: its answer in a sentence, the chart beneath it, and what it covers."""
    st.subheader(question)
    st.markdown(sentence)
    st.plotly_chart(
        chart,
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        alt=chart_description,
        key=f"summary-{question}",
    )
    st.caption(scope)


five_answers = dashboard_data.five_answers()
data_as_of = dashboard_data.load_data_as_of()
last_loaded = data_as_of["last_loaded_at"].max() if len(data_as_of) else None
period = five_answers.period_label
st.markdown(
    f"The whole company and every provider ({five_answers.providers_label}), from {period}, "
    "since AI started. Data as of "
    + (f"{last_loaded:%Y-%m-%d %H:%M} UTC." if last_loaded is not None else "(nothing loaded).")
)

with st.container(border=True):
    show_answer(
        answers.SPEND_QUESTION,
        answers.spend_sentence(five_answers.ai_spend_usd, five_answers.months_of_ai_spend, period),
        build_ai_spend_by_month_chart(
            five_answers.ai_spend_by_month_and_team, five_answers.team_names, SUMMARY_CHART_HEIGHT
        ),
        f"Bar chart of AI spend by month from {period}, each bar split by team.",
        f"AI spend is billed cost (FOCUS BilledCost) of AI seats and AI usage, {period}, from "
        f"{five_answers.providers_label}. {answers.NOT_TIED_TO_A_TEAM}: AI charges with no team tag or "
        f"allocation rule, {answers.dollars(five_answers.ai_spend_not_tied_to_a_team_usd)} in this period.",
    )

with st.container(border=True):
    show_answer(
        answers.WORK_QUESTION,
        answers.work_sentence(five_answers.pieces_with_ai, five_answers.hours_saved),
        build_hours_saved_by_team_chart(five_answers.hours_saved_by_team, SUMMARY_CHART_HEIGHT),
        "Bar chart of hours of staff time saved by each team; below zero, the work took longer "
        "with AI.",
        f"Hours saved, {period}: for each use case, the hours a piece of work takes in the "
        "comparison group (the same kind of work, in the same months, done without AI), minus "
        "the hours it takes with AI, times the pieces done with AI. Redoing work counts. Below "
        "zero, the work took longer with AI.",
    )

with st.container(border=True):
    show_answer(
        answers.SAVINGS_QUESTION,
        answers.savings_sentence(
            five_answers.use_case_verdicts, five_answers.savings_minus_ai_cost_usd
        ),
        build_savings_minus_ai_cost_chart(
            five_answers.savings, COLOUR_BY_VERDICT, SUMMARY_CHART_HEIGHT + 60
        ),
        "Bar chart of savings minus AI cost for each AI use case, largest first, coloured by "
        "whether it pays for itself, costs more than it saves, or is too early to tell.",
        f"Savings minus AI cost, {period}: staff time saved (hours saved at the hourly cost of "
        "the person who did the work) plus other savings (payment errors caught, rework "
        f"avoided), minus AI spend (billed cost of AI seats and usage, {five_answers.providers_label})."
        f" {answers.HOW_SURE_EXPLAINED}",
    )

with st.container(border=True):
    show_answer(
        answers.CASH_QUESTION,
        answers.cash_sentence(
            five_answers.cash["overtime_and_contractor_saving_usd"].sum(),
            five_answers.cash["avoided_hire_saving_usd"].sum(),
        ),
        build_cash_saved_by_team_chart(five_answers.cash, SUMMARY_CHART_HEIGHT),
        "Bar chart of cash saved by each team; below zero, the team spent more on overtime and "
        "contractors than before AI.",
        f"Cash saved, {period}: overtime and contractor spend below the team's average month "
        "before AI, plus planned hires that were not needed. This is what happened to spending, "
        "not proof that AI caused it: busy seasons and people leaving move overtime too.",
    )
    with st.expander("Cash saved by month"):
        st.dataframe(
            five_answers.cash_saved_by_month_and_team,
            # Whole dollars, as everywhere else on the page; the currency is in each heading.
            column_config={
                column: st.column_config.NumberColumn(f"{column} (USD)", format="%,.0f")
                for column in five_answers.cash_saved_by_month_and_team.columns
            },
        )

with st.container(border=True):
    renewals = five_answers.renewals
    show_answer(
        answers.SALES_AND_RENEWALS_QUESTION,
        answers.renewals_sentence(renewals) + "\n\n" + answers.deals_sentence(five_answers.deals),
        build_rates_with_and_without_ai_chart(
            five_answers.rates_with_and_without_ai, SUMMARY_CHART_HEIGHT
        ),
        "Bar chart of the renewal rate and the deal win rate, with AI next to without AI.",
        f"Renewals decided (renewed or cancelled) from {period}: customers whose support used AI "
        f"against those whose support did not ({renewals.pending_renewals:,} still pending, left "
        f"out). Deals closed from {period}: worked with at least one AI tool against none. "
        "Shown as counts, and never added to the savings above. "
        f"{answers.HOW_SURE_EXPLAINED}",
    )

dashboard_data.show_sql(
    "billing_charges",
    "ai_usage_events",
    "tasks",
    "employees",
    "payment_errors",
    "defects",
    "overtime_and_contractor_spend",
    "headcount_plan",
    "customer_subscriptions",
    "sales_deals",
    "measurement_periods",
)
