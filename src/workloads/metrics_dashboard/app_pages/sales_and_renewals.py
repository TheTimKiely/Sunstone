"""Sales and renewals: question 5 in full, with each group's size and rate, the range of the
answer, and its margin in dollars.

Reported by outcome, not by use case, and never added to the savings on the other pages.
Everything here covers the whole company, since AI started. The figures come from answers.py
and value_calculations.py; this page only lays them out.
"""

import answers
import dashboard_data
import streamlit as st
from ai_value_charts import build_reruns_chart
from page_sections import PLOTLY_CHART_CONFIG

RERUNS_CHART_HEIGHT = 320

five_answers = dashboard_data.five_answers()
renewals = five_answers.renewals
deals = five_answers.deals
period = five_answers.period_label

st.markdown(
    f"The whole company, from {period}, since AI started. Margin is shown in dollars here, and "
    "is never added to the savings on the other pages: these outcomes have many causes, and AI "
    "is one of them."
)

with st.container(border=True):
    st.subheader("Customers renewed")
    st.markdown(answers.renewals_detail_sentence(renewals))
    st.dataframe(
        answers.renewal_groups(renewals),
        column_config={"Renewal rate": st.column_config.NumberColumn(format="percent")},
    )
    st.markdown(answers.renewals_range_sentence(renewals))
    st.plotly_chart(
        build_reruns_chart(
            renewals.reruns_extra_customers_renewed,
            renewals.extra_customers_renewed,
            "Extra customers renewed",
            RERUNS_CHART_HEIGHT,
        ),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        alt="Histogram of the extra customers renewed in each re-run, with zero and the answer "
        "from our data marked.",
        key="sales-and-renewals-renewal-reruns",
    )
    st.caption(
        f"Renewals decided (renewed or cancelled) from {period}: customers whose support used AI "
        "against those whose support did not. Extra customers renewed: the difference in "
        "renewal rate times the customers with AI support. A year of their margin: at the mean "
        f"annual margin of those customers. {renewals.pending_renewals:,} renewals are still "
        f"pending and left out. {answers.HOW_SURE_EXPLAINED}"
    )

with st.container(border=True):
    st.subheader("Deals won")
    st.markdown(answers.deals_detail_sentence(deals))
    st.dataframe(
        answers.deal_groups(deals),
        column_config={"Win rate": st.column_config.NumberColumn(format="percent")},
    )
    st.markdown(answers.deals_range_sentence(deals))
    st.plotly_chart(
        build_reruns_chart(
            deals.reruns_extra_deals_won,
            deals.extra_deals_won,
            "Extra deals won",
            RERUNS_CHART_HEIGHT,
        ),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        alt="Histogram of the extra deals won in each re-run, with zero and the answer from our "
        "data marked.",
        key="sales-and-renewals-deal-reruns",
    )
    st.caption(
        f"Deals closed (won or lost) from {period}. The AI tools are lead scoring, proposal "
        "drafting and follow-up drafting. Extra deals won: the deals won with AI tools beyond "
        "what the win rate with no AI tool predicts for them, worked out for each combination "
        "of tools separately. Their margin is at the mean margin of a won deal. "
        f"{answers.HOW_SURE_EXPLAINED}"
    )

with st.expander("How each outcome is shared between use cases"):
    use_case_names = five_answers.savings.set_index("use_case_id")["Use case"]
    st.dataframe(
        answers.outcome_shares_table(dashboard_data.outcome_shares(), use_case_names),
        hide_index=True,
        column_config={
            "Extra customers or deals": st.column_config.NumberColumn(format="%.1f"),
            "A year of margin (USD)": st.column_config.NumberColumn(format="%,.0f"),
        },
    )
    st.caption(
        "Renewals are shared equally between the two Support use cases, which both serve the "
        "same customers. Deals won are shared between the three sales tools by Shapley values: "
        "each tool's added win rate, averaged over every order in which the tools could be "
        "switched on. Either way the shares add up to the whole outcome. How we worked this out "
        "explains both."
    )

tables = dashboard_data.whole_company_in_ai_period()
for table_name, label in [
    ("customer_subscriptions", "customer subscriptions"),
    ("sales_deals", "sales deals"),
]:
    with st.expander(f"The {label} behind this page ({len(tables[table_name]):,} rows)"):
        st.dataframe(tables[table_name], hide_index=True)
dashboard_data.show_sql("customer_subscriptions", "sales_deals", "measurement_periods")
