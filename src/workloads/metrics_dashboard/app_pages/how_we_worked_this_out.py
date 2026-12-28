"""How we worked this out: the rules behind every answer in plain words, and where the data
comes from (data status per billing month, allocation coverage, provenance, the tables and the
SQL that reads them).

Covers every provider. The rules are calculated in value_calculations.py and
total_cost_of_ai.py; this page explains them and shows the data, and calculates nothing.
"""

import answers
import dashboard_data
import pandas as pd
import streamlit as st
from evidence_tab import render_evidence_tab
from viewer_time import with_viewer_times

from sunstone import company_tables
from sunstone import metrics as sunstone_metrics
from sunstone.cost_allocation import ALLOCATION_RULES_PATH

if not company_tables.has_operations_data(dashboard_data.load_company_tables()):
    st.info(
        f"{dashboard_data.NO_OPERATIONS_DATA} The rules behind the answers and the total cost "
        "of AI appear once it is loaded. Where the bills come from is below.",
        icon=":material/info:",
    )
else:
    five_answers = dashboard_data.five_answers()

    st.markdown(
        "How each answer on these pages is worked out, and where its data comes from. Every rule "
        "is calculated in one place: `src/sunstone/metric_core/value_calculations.py`, and "
        "`total_cost_of_ai.py` beside it for what AI costs."
    )

    # --- The rules ---------------------------------------------------------------------------
    with st.container(border=True):
        st.subheader("The rules, in plain words")
        st.markdown(
            f"""
- **AI spend**: billed cost (FOCUS `BilledCost`) of AI seats and AI model usage, since AI
  started ({five_answers.period_label}). AI charges with no team tag or allocation rule still
  count.
- **Total cost of AI**: everything AI costs, in six cost categories (the table below): AI
  spend, the cloud services that support AI (billed cost), and staff time on AI (staff cost:
  hours at each person's hourly cost). This is the FinOps Foundation's
  [Total Cost of AI](https://www.finops.org/wg/total-cost-of-ai-tca/). Not counted: time
  people spend working with AI (the hours saved already subtract it), one-time outside
  purchases (there are none), and seats or commitments nobody used, which belong to later work
  on usage and optimization (an unused seat is still counted, under AI seats).
- **Shared costs**: costs for no one use case (training, looking after the AI tools, and cloud
  services for no one use case) are spread across the use cases by each one's share of AI
  spend. A use case with a tenth of the AI spend takes a tenth. So the use cases add up to
  the whole total, and each team's figures are the sum of its use cases.
- **Use case**: one way a team uses AI, such as ticket reply drafting. There are
  {len(five_answers.savings)}.
- **Piece of work**: one finished task that met the quality bar, such as a ticket resolved, a
  proposal sent or an invoice checked. Work that was abandoned or not good enough is not a
  piece of work, but its hours still count, and so does any redoing.
- **Comparison group**: the same kind of work, in the same months, done without AI (a
  holdout). Every use case is measured against its own.
- **Hours saved**: hours per piece of work in the comparison group, minus hours per piece with
  AI, times the pieces of work done with AI.
- **Staff time saved**: the same in dollars, at the hourly cost (pay, benefits and overhead)
  of each person who did the work.
- **Other savings**: money a use case saves directly, apart from time, against the comparison
  group: payment errors caught (invoice and expense checking), and rework avoided by catching
  defects in code review (at the team's average hourly cost).
- **Savings minus the total cost of AI**: staff time saved plus other savings, minus the use
  case's total cost of AI. Above zero, the use case pays for itself.
- **AI seats**: each person's AI seat is split between the use cases they worked on that
  month, by their AI requests. The table below compares this with an equal split.
- **How sure**: {answers.HOW_SURE_EXPLAINED[len("How sure: ") :]}
- **Verdict**: pays for itself, or costs more than it saves, when that is clear or likely;
  otherwise too early to tell.
- **Range**: the middle {answers.RERUN_RANGE_IN_WORDS}: how far an answer could move if the
  work, customers or deals had come out a little differently.
- **Cash saved**: overtime and contractor spend below the team's average month before AI,
  plus planned hires that were not needed (a month of the hire's annual cost for each month).
  It is by team, because each team has one overtime and contractor budget that all its use
  cases share. It is what happened to spending, not proof that AI caused it: busy seasons and
  people leaving move overtime too.
- **Sales and renewals**: the renewal rate of customers whose support used AI, against the
  comparison group; and the deals won with AI tools beyond what the win rate with no AI tool
  predicts. Reported by outcome, with a year of margin, and never added to the savings.
- **Sharing an outcome between use cases**: renewals are shared equally between the two
  Support use cases, which serve the same customers. Deals won are shared between the three
  sales tools by Shapley values: in each combination of tools, each tool's added win rate,
  averaged over every order in which the tools could be switched on.
"""
        )

    with st.container(border=True):
        st.subheader("The total cost of AI, by cost category")
        st.dataframe(
            answers.cost_categories_table(five_answers.total_cost_of_ai_by_category),
            hide_index=True,
            column_config={"Amount (USD)": st.column_config.NumberColumn(format="dollar")},
        )
        st.caption(
            f"Total cost of AI by cost category, {five_answers.period_label}, every provider. A "
            "week's staff time counts in the month the week starts. A cost category says what the "
            "money paid for; it is not FOCUS's ChargeCategory (usage, purchase, credit, tax)."
        )

    with st.container(border=True):
        st.subheader("AI seats: two ways to split them")
        use_cases = five_answers.savings.set_index("use_case_id")[["Use case", "Team"]]
        seats = dashboard_data.seat_cost_by_use_case().set_index("use_case_id")
        st.dataframe(
            use_cases.join(seats).rename(
                columns={
                    "by_ai_requests_usd": "Split by AI requests (used)",
                    "equal_split_usd": "Split equally (for comparison)",
                }
            ),
            hide_index=True,
            column_config={
                column: st.column_config.NumberColumn(
                    f"{column}, billed cost (USD)", format="%,.0f"
                )
                for column in ("Split by AI requests (used)", "Split equally (for comparison)")
            },
        )
        st.caption(
            f"AI seat cost per use case, {five_answers.period_label}. A person who used AI for "
            "only one of their team's use cases puts all of their seat on it when split by AI "
            "requests, and an equal share on each when split equally."
        )


# --- Where the data comes from -----------------------------------------------------------
st.subheader("Where the data comes from")
billing_months = dashboard_data.months_with_charges(dashboard_data.load_company_tables())
billing_month = st.selectbox(
    "Billing month",
    billing_months,
    index=len(billing_months) - 1,
    format_func=lambda month: month.strftime("%B %Y"),
    key="how-billing-month",
    help="The month to check: its data status, its cost by provider and charge category, "
    "Bedrock usage measured by CloudWatch, and how much of its spend is allocated to a team.",
)
billing_period = billing_month.strftime("%Y-%m")
rows = [
    # Label each charge by its FOCUS ProviderName, which every source has.
    {**row, "provider_label": row["provider_name"]}
    for row in dashboard_data.load_provider_charges(billing_period)
]
if rows:
    currencies = sorted({row["billing_currency"] for row in rows})
    currency = (
        currencies[0]
        if len(currencies) == 1
        else st.selectbox("Billing currency", currencies, key="how-currency")
    )
    render_evidence_tab(
        [row for row in rows if row["billing_currency"] == currency], billing_period, currency
    )
else:
    st.info(f"No charges are loaded for {billing_period}.")

with st.container(border=True):
    st.markdown(f"#### Allocation coverage · {billing_period}")
    st.caption(
        "How much spend is allocated to a team: by its own tags, by an allocation rule "
        f"({ALLOCATION_RULES_PATH}), or left Untagged. Usage cost before "
        f"credits, {billing_period}, every provider. A share is n/a when credits or discounts "
        "make it meaningless."
    )
    st.dataframe(
        dashboard_data.allocation_coverage(billing_month),
        hide_index=True,
        column_config={
            **{
                f"{label} share": st.column_config.NumberColumn(format="percent")
                for label in ("Allocated by tag", "Allocated by rule", "Untagged")
            },
            **{
                column: st.column_config.NumberColumn(format="dollar")
                for column in (
                    "Total",
                    "Allocated by tag",
                    "Allocated by rule",
                    "Untagged",
                    "Shared platform (part of rule)",
                )
            },
        },
    )
    st.caption(f"Cost type: {sunstone_metrics.COST_BASIS_USAGE_BEFORE_CREDITS.lower()}.")

with st.container(border=True):
    st.markdown("#### Where each table's data came from")
    st.caption(
        "For each file most recently loaded into a table: when it was loaded, the step that "
        "made the file (downloaded from a provider, transformed, or generated with a seed), "
        "and the step before that. From sunstone.provenance_events: run `sunstone provenance "
        "load` after loading data to bring it up to date."
    )
    trail = dashboard_data.load_provenance_trail()
    if trail.empty:
        st.info("No provenance events are loaded. Run `sunstone provenance load`.")
    else:
        loaded_tables = sorted(trail["loaded_into"].unique())
        chosen_table = st.selectbox("Table", loaded_tables, key="how-provenance-table")
        st.dataframe(
            with_viewer_times(
                trail[trail["loaded_into"] == chosen_table].drop(columns=["loaded_into"])
            ),
            hide_index=True,
        )
    st.markdown("##### Last load of each kind of data")
    st.dataframe(with_viewer_times(dashboard_data.load_data_as_of()), hide_index=True)

# --- The tables and their SQL ------------------------------------------------------------
with st.container(border=True):
    st.markdown("#### The company's tables, and the SQL that reads them")
    st.caption(
        "Every table the answers are worked out from, as read from PostgreSQL, before any "
        "limit to the AI period, with times in UTC as stored. Run the SQL yourself to see the same rows."
    )
    company = dashboard_data.load_company_tables()
    table_name = st.selectbox("Table", list(company_tables.COMPANY_TABLE_QUERIES), key="how-table")
    rows_of_table: pd.DataFrame = company[table_name]
    st.caption(f"{len(rows_of_table):,} rows.")
    st.dataframe(rows_of_table, hide_index=True)
    st.code(company_tables.COMPANY_TABLE_QUERIES[table_name].strip(), language="sql")
