"""Spend: the total cost of AI by division or project and cost category, one division or
project in detail, and then the bills: AI spend next to the rest of the cloud bill, by month
and by service.

The only page with filters: months, divisions and providers, in the sidebar. Every other page
covers the whole company and every provider since AI started.
"""

import ai_value_metrics as metrics
import answers
import dashboard_data
import pandas as pd
import plotly.express as px
import streamlit as st
import total_cost_of_ai as tca
import value_calculations
from ai_value_charts import WHOLE_DOLLAR, build_total_cost_of_ai_by_group_chart
from page_sections import (
    PLOTLY_CHART_CONFIG,
    SINGLE_PANEL_CHART_HEIGHT,
    render_panel,
)

# One division's or project's use cases: two to four bars, so a shorter chart than the page's.
ONE_GROUP_CHART_HEIGHT = 300


def choose_filters_in_sidebar(tables: dict[str, pd.DataFrame]) -> dashboard_data.Filters:
    """Months, divisions and providers. Each keeps its choice for the whole session
    (persist_state), so it is still set when you come back from another page."""
    st.sidebar.header("Filters")
    first_month, last_month = st.sidebar.select_slider(
        "Months",
        options=dashboard_data.months_with_charges(tables),
        value=dashboard_data.default_range(tables),
        format_func=lambda month: month.strftime("%b %Y"),
        key="filter-months",
        persist_state="session",
        help="Limits spend and usage.",
    )
    last_task_month = dashboard_data.months_with_tasks(tables)[-1]
    if last_month > last_task_month:
        st.sidebar.caption(
            f"Months after {last_task_month:%B %Y} hold billing data only: the company's "
            "operations data ends there."
        )
    divisions = tables["divisions"].set_index("division_id")["division_name"]
    division_ids = st.sidebar.pills(
        "Divisions",
        list(divisions.index),
        selection_mode="multi",
        default=list(divisions.index),
        format_func=divisions.get,
        key="filter-divisions",
        persist_state="session",
    )
    providers = sorted(tables["billing_charges"]["ServiceProviderName"].unique())
    chosen_providers = st.sidebar.pills(
        "Providers",
        providers,
        selection_mode="multi",
        default=providers,
        key="filter-providers",
        persist_state="session",
        help="FOCUS ProviderName. Limits the bill.",
    )
    for label, chosen in [("division", division_ids), ("provider", chosen_providers)]:
        if not chosen:
            st.warning(f"Choose at least one {label} in the sidebar.")
            st.stop()
    return dashboard_data.Filters(
        first_month=first_month,
        last_month=last_month,
        division_ids=tuple(division_ids),
        providers=tuple(chosen_providers),
    )


def show_one_group(
    by_group: pd.DataFrame,
    by_use_case: pd.DataFrame,
    tables: dict[str, pd.DataFrame],
    group_by: metrics.GroupBy,
    filters: dashboard_data.Filters,
) -> None:
    """One division or project, chosen from a list: its total cost of AI in a sentence, by cost
    category with where each comes from, and by use case."""
    group_word = group_by.label.lower()
    st.subheader(f"Look at one {group_word}, {filters.range_label}")
    group_name = st.selectbox(
        group_by.label,
        [name for name in by_group.index if name != tca.NOT_TIED_TO_A_USE_CASE],
        key=f"spend-one-{group_word}",
    )
    if group_name is None:
        return
    group_costs = by_group.loc[group_name]
    st.markdown(
        answers.spend_sentence(
            group_costs, filters.month_count, filters.range_label, for_whom=group_name
        )
    )
    st.caption(
        f"By cost category: billed cost from {filters.providers_label}, and staff cost. The "
        f'figures for {group_name} are the sum of its use cases, below. "How a use case gets '
        "it\" says how each use case's share is counted."
    )
    st.dataframe(
        answers.cost_categories_table(group_costs),
        hide_index=True,
        # The amount next to its cost category, so it is not off the edge of a narrow window.
        column_order=[
            "Cost category",
            "Cost type",
            "Amount (USD)",
            "Where it comes from",
            "How a use case gets it",
        ],
        column_config={"Amount (USD)": st.column_config.NumberColumn(format="%,.0f")},
        key=f"spend-one-{group_word}-cost-categories",
    )
    use_case_costs = dashboard_data.use_cases_of_group(by_use_case, tables, group_by, group_name)
    st.caption(
        f"The use cases of {group_name}, by cost category, {filters.range_label}. Billed cost "
        "and staff cost, as above."
    )
    st.plotly_chart(
        build_total_cost_of_ai_by_group_chart(use_case_costs, ONE_GROUP_CHART_HEIGHT),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        key=f"spend-one-{group_word}-use-cases-chart",
    )
    st.dataframe(
        use_case_costs,
        column_config={
            "_index": st.column_config.TextColumn("Use case", width="medium"),
            **{
                column: st.column_config.NumberColumn(f"{column} (USD)", format="%,.0f")
                for column in use_case_costs.columns
            },
        },
        key=f"spend-one-{group_word}-use-cases",
    )


filters = choose_filters_in_sidebar(dashboard_data.load_company_tables())
spend_tables = dashboard_data.spend_tables(filters)
charges = spend_tables["billing_charges"]

group_by_label = (
    st.segmented_control(
        "Group by", list(metrics.GROUP_BY_OPTIONS), default="Division", key="spend-group-by"
    )
    or "Division"
)
group_by = metrics.GROUP_BY_OPTIONS[group_by_label]
group_word = group_by.label.lower()

# The total cost of AI ----------------------------------------------------------------------
st.subheader(f"Total cost of AI by {group_word} and cost category, {filters.range_label}")
st.caption(
    "Billed cost of AI seats, AI model usage and cloud services that support AI, from "
    f"{filters.providers_label}, and staff cost of staff time on AI (hours from timesheets and "
    f"Jira at each person's hourly cost), {filters.range_label}. A {group_word}'s figures are "
    "the sum of its use cases. Costs that all use cases share (training, looking after the AI "
    "tools, and cloud services for no one use case) are spread by each use case's share of AI "
    "spend."
)
cost_of_ai_by_use_case = value_calculations.total_cost_of_ai_by_use_case(spend_tables)
cost_of_ai_by_group = dashboard_data.total_cost_of_ai_by_group(
    cost_of_ai_by_use_case, spend_tables, group_by
)
if cost_of_ai_by_group.empty:
    # A project is shown when a chosen division owns it (dashboard_data._with_divisions).
    st.info(
        "None of the chosen divisions has an AI use case."
        if group_by.label == "Division"
        else "None of the chosen divisions owns a project with an AI use case."
    )
elif cost_of_ai_by_group.to_numpy().sum() < WHOLE_DOLLAR:
    st.info(f"There is no cost of AI in {filters.range_label}.")
else:
    st.plotly_chart(
        build_total_cost_of_ai_by_group_chart(cost_of_ai_by_group, SINGLE_PANEL_CHART_HEIGHT),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        key="spend-total-cost-of-ai-by-group",
    )
    with st.expander("Show the numbers"):
        dollars = {
            column: st.column_config.NumberColumn(f"{column} (USD)", format="%,.0f")
            for column in [*cost_of_ai_by_group.index, dashboard_data.TOTAL_COST_OF_AI]
        }
        st.dataframe(
            dashboard_data.cost_category_by_group(cost_of_ai_by_group),
            hide_index=True,
            column_config=dollars,
        )

    show_one_group(cost_of_ai_by_group, cost_of_ai_by_use_case, spend_tables, group_by, filters)

    with st.expander("Every use case, by cost category"):
        st.caption(
            f"The same costs, {filters.range_label}, one row per use case of the chosen "
            "divisions. Billed cost and staff cost, as above."
        )
        st.dataframe(
            dashboard_data.total_cost_of_ai_by_use_case(cost_of_ai_by_use_case, spend_tables),
            hide_index=True,
            column_config={
                column: st.column_config.NumberColumn(f"{column} (USD)", format="%,.0f")
                for column in [*cost_of_ai_by_use_case.columns, dashboard_data.TOTAL_COST_OF_AI]
            },
        )

# The bills ---------------------------------------------------------------------------------
st.divider()
st.subheader(f"The bills: AI spend and the rest of the cloud bill, {filters.range_label}")
st.caption(
    "AI spend is the AI vendor's bill: the AI seats and AI model usage above. These views show "
    "it next to the rest of the cloud bill."
)
settings_row = st.container(horizontal=True)
spend_scope = (
    settings_row.segmented_control(
        "Spend includes",
        metrics.SPEND_SCOPE_OPTIONS,
        default=metrics.SPEND_SCOPE_OPTIONS[0],
        key="spend-scope",
    )
    or metrics.SPEND_SCOPE_OPTIONS[0]
)
cost_basis = (
    settings_row.segmented_control(
        "Cost basis for the monthly and service views",
        dashboard_data.COST_BASIS_OPTIONS,
        default=dashboard_data.COST_BASIS_OPTIONS[0],
        key="spend-cost-basis",
        help=dashboard_data.COST_BASIS_HELP,
    )
    or dashboard_data.COST_BASIS_OPTIONS[0]
)

# The spend panel counts the months of the AI period that fall in the chosen range.
render_panel(
    metrics.build_ai_spend_panel(spend_tables, group_by, spend_scope),
    location="spend",
    chart_height=SINGLE_PANEL_CHART_HEIGHT,
    scope=f"Billed cost, the AI-period months within {filters.range_label}, "
    f"{filters.providers_label}. Charges with no division tag or allocation rule are Untagged",
)
ai_credits_usd = dashboard_data.ai_credits_usd(charges)
if ai_credits_usd:
    credits_text = f"${ai_credits_usd:,.2f}" if ai_credits_usd >= 0.01 else "less than $0.01"
    st.caption(
        f"Credits took {credits_text} off AI spend in {filters.range_label}. AI spend is "
        "billed cost, so it is already after them. With the cost basis set to usage before "
        "credits, the monthly and service views below show AI usage without them."
    )

st.subheader(f"Spend by month: AI and other cloud, {filters.range_label}")
st.caption(f"{cost_basis}, {filters.range_label}, {filters.providers_label}.")
monthly = dashboard_data.monthly_spend(charges, cost_basis)
st.plotly_chart(
    px.bar(
        monthly,
        x="Month",
        y="Amount (USD)",
        color="Provider",
        pattern_shape="Kind",
        height=SINGLE_PANEL_CHART_HEIGHT,
    ).update_layout(xaxis_title=None, yaxis_tickformat="$,.0f", legend_title=None),
    config=PLOTLY_CHART_CONFIG,
    key="spend-monthly",
)

st.subheader(f"Spend by service, {filters.range_label}")
st.caption(
    f"{cost_basis} per FOCUS ProviderName and ServiceName, {filters.range_label}, "
    f"{filters.providers_label}. AI: the service counts as AI (sunstone/ai_services.py). "
    "Cloud services that support AI: see the next table."
)
st.dataframe(
    dashboard_data.spend_by_service(charges, cost_basis),
    hide_index=True,
    column_config={"Amount (USD)": st.column_config.NumberColumn(format="dollar")},
)

st.subheader(f"Cloud services that support AI, {filters.range_label}")
st.caption(
    f"{cost_basis} per use case, FOCUS ProviderName and ServiceName, {filters.range_label}, "
    f"{filters.providers_label}. A cloud service supports AI when its charge is allocated to an "
    "AI use case, by its use_case tag or an allocation rule, but it is not an AI service "
    "itself: the function that calls the model, and the storage, queues and logs around it."
)
cloud_supporting_ai = dashboard_data.cloud_services_supporting_ai(
    charges, spend_tables["use_cases"], cost_basis
)
if cloud_supporting_ai.empty:
    st.info(f"No cloud charges in {filters.range_label} are allocated to an AI use case.")
else:
    st.dataframe(
        cloud_supporting_ai,
        hide_index=True,
        column_config={"Amount (USD)": st.column_config.NumberColumn(format="dollar")},
    )

with st.expander(f"The charges behind this page ({len(charges):,} rows)"):
    st.dataframe(charges, hide_index=True)
dashboard_data.show_sql("billing_charges", "timesheet_entries", "ai_work_items")
