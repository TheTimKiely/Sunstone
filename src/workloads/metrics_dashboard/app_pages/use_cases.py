"""Use cases: questions 2 and 3 for each AI use case, one row each, and the chosen one by month.

Everything here covers the whole company and every provider, since AI started. The figures
come from answers.py and value_calculations.py; this page only lays them out.
"""

import answers
import dashboard_data
import streamlit as st
from ai_value_charts import build_cost_per_piece_by_month_chart
from page_sections import PLOTLY_CHART_CONFIG

TREND_CHART_HEIGHT = 380

five_answers = dashboard_data.five_answers()
savings = five_answers.savings
period = five_answers.period_label

st.markdown(
    f"Every AI use case, from {period}, since AI started, against its comparison group: the "
    "same kind of work, in the same months, done without AI. AI spend is billed cost of AI "
    f"seats and AI usage, from {five_answers.providers_label}."
)

table = savings[
    [
        "Use case",
        "Team",
        "pieces_with_ai",
        "pieces_without_ai",
        "hours_saved",
        "staff_time_saved_usd",
        "other_savings_usd",
        "ai_spend_usd",
        "savings_minus_ai_cost_usd",
        "verdict",
        "how_sure",
    ]
]
chosen = st.dataframe(
    table,
    hide_index=True,
    on_select="rerun",
    selection_mode="single-row",
    key="use-cases-table",
    column_config={
        "pieces_with_ai": st.column_config.NumberColumn("Pieces of work with AI"),
        "pieces_without_ai": st.column_config.NumberColumn(
            "Pieces of work without AI", help="The comparison group's finished pieces of work."
        ),
        "hours_saved": st.column_config.NumberColumn("Hours saved", format="%,.0f"),
        "staff_time_saved_usd": st.column_config.NumberColumn(
            "Staff time saved (USD)", format="%,.0f"
        ),
        "other_savings_usd": st.column_config.NumberColumn(
            "Other savings (USD)",
            format="%,.0f",
            help="Payment errors caught (invoice and expense checking) or rework avoided "
            "(code review), against the comparison group.",
        ),
        "ai_spend_usd": st.column_config.NumberColumn(
            "AI spend, billed cost (USD)", format="%,.0f"
        ),
        "savings_minus_ai_cost_usd": st.column_config.NumberColumn(
            "Savings minus AI cost (USD)", format="%,.0f"
        ),
        "verdict": st.column_config.TextColumn("Verdict"),
        "how_sure": st.column_config.TextColumn("How sure"),
    },
)
st.caption(
    f"Hours saved, {period}: hours per piece of work in the comparison group, minus hours per "
    "piece with AI, times the pieces done with AI; redoing counts. Staff time saved: the same "
    "at the hourly cost (pay, benefits and overhead) of each person who did the work. Savings "
    "minus AI cost: staff time saved plus other savings, minus AI spend. "
    f"{answers.HOW_SURE_EXPLAINED}"
)

# The chosen row, or the first use case until a row is chosen.
chosen_rows = chosen.selection.rows
use_case = savings.iloc[chosen_rows[0] if chosen_rows else 0]
with st.container(border=True):
    st.subheader(f"{use_case['Use case']} ({use_case['Team']})")
    if not chosen_rows:
        st.caption("Choose a row in the table to see another use case.")
    st.markdown(answers.use_case_sentence(use_case))
    monthly = dashboard_data.cost_per_piece_by_month()
    st.plotly_chart(
        build_cost_per_piece_by_month_chart(
            monthly[monthly["use_case_id"] == use_case["use_case_id"]], TREND_CHART_HEIGHT
        ),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        alt=f"Line chart of the cost per piece of work by month for {use_case['Use case']}, "
        "with AI and without.",
        key="use-cases-cost-per-piece",
    )
    st.caption(
        f"Cost per piece of work, {period}: the month's staff cost, plus with AI its AI spend "
        "(billed cost of AI usage and the month's share of AI seats), divided by the pieces of "
        "work finished that month. Work still in progress has no month yet and is left out."
    )

tasks = dashboard_data.whole_company_in_ai_period()["tasks"]
with st.expander(f"The tasks behind this page ({len(tasks):,} rows)"):
    st.dataframe(tasks, hide_index=True)
dashboard_data.show_sql(
    "tasks", "employees", "ai_usage_events", "billing_charges", "payment_errors", "defects"
)
