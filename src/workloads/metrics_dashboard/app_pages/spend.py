"""Spend: what we spend on AI, where, and whether it is growing, and the total cost of AI by
cost category, team and use case.

Clicking a bar of the AI spend chart drills down: a chart opens under it. With spend set to AI
only, it shows that division's or project's total cost of AI, one column per cost category
(show_drill_down). With cloud and AI, it shows what the clicked bar is made of, one column per
kind of spend, adding up to the bar (show_cloud_and_ai_drill_down).

Clicking a provider's part of the monthly chart opens that provider's spend by month, stacked
by model (AI providers) or service (show_provider_drill_down).

The only page with filters: months, divisions and providers, in the sidebar. Every other page
covers the whole company and every provider since AI started.
"""

import ai_value_metrics as metrics
import answers
import dashboard_data
import pandas as pd
import plotly.express as px
import streamlit as st
from ai_value_charts import (
    WHOLE_DOLLAR,
    build_cloud_and_ai_spend_by_kind_chart,
    build_total_cost_of_ai_by_cost_category_chart,
    build_total_cost_of_ai_by_team_chart,
)
from page_sections import (
    PLOTLY_CHART_CONFIG,
    SINGLE_PANEL_CHART_HEIGHT,
    clicked_provider,
    render_panel,
)

from sunstone import company_tables
from sunstone.metric_core import value_calculations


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
    task_months = company_tables.months_with_tasks(tables)
    if task_months and last_month > task_months[-1]:
        last_task_month = task_months[-1]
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


def show_drill_down(
    group_name: str,
    group_by: metrics.GroupBy,
    cost_of_ai_by_use_case: pd.DataFrame | None,
    spend_tables: dict[str, pd.DataFrame],
    filters: dashboard_data.Filters,
) -> None:
    """The drill-down that opens when a bar of the AI spend chart is clicked, with spend set to
    AI only: that division's or project's total cost of AI, one column per cost category."""
    with st.container(border=True):
        st.markdown(
            f"#### Total cost of AI for {group_name} by cost category, {filters.range_label}"
        )
        if cost_of_ai_by_use_case is None:
            st.info(
                f"{dashboard_data.NO_OPERATIONS_DATA} Choose Cloud and AI to see what the bar is made of."
            )
            return
        if group_name == metrics.UNTAGGED_GROUP:
            st.info(
                "Untagged charges have no division tag or allocation rule, so they belong to no "
                "use case and have no total cost of AI to break down."
            )
            return
        amounts = dashboard_data.total_cost_of_ai_of_group(
            cost_of_ai_by_use_case, spend_tables, group_by, group_name
        )
        if amounts.abs().sum() < WHOLE_DOLLAR:
            st.info(
                f"There is no total cost of AI for {group_name} in {filters.range_label}: no "
                "use case of its own had any cost."
            )
            return
        st.markdown(
            answers.spend_sentence(
                amounts, filters.month_count, filters.range_label, for_whom=group_name
            )
        )
        st.caption(
            f"AI seats and AI model usage are what the {group_name} bar you clicked counts as AI "
            f"spend; the other columns are the rest of what AI costs {group_name}. AI seats, AI "
            f"model usage and cloud services that support AI are billed cost from "
            f"{filters.providers_label}; staff time is staff cost (hours from timesheets and Jira "
            f"at each person's hourly cost). The figures for {group_name} are the sum of its use "
            "cases; costs that all use cases share are spread by each use case's share of AI "
            "spend."
        )
        st.plotly_chart(
            build_total_cost_of_ai_by_cost_category_chart(amounts, SINGLE_PANEL_CHART_HEIGHT),
            theme=None,
            config=PLOTLY_CHART_CONFIG,
            key="spend-drill-down",
        )


def show_cloud_and_ai_drill_down(
    group_name: str, spend_panel: metrics.PanelData, filters: dashboard_data.Filters
) -> None:
    """The drill-down that opens when a bar of the Cloud and AI spend chart is clicked: what
    that bar is made of, one column per kind of spend. The columns add up to the bar, because
    they come from the same charges (metrics.cloud_and_ai_spend_of_group)."""
    with st.container(border=True):
        st.markdown(
            f"#### Cloud and AI spend for {group_name} by kind of spend, {filters.range_label}"
        )
        amounts = metrics.cloud_and_ai_spend_of_group(spend_panel, group_name)
        if amounts.abs().sum() < WHOLE_DOLLAR:
            st.info(f"{group_name} had no cloud or AI spend in {filters.range_label}.")
            return
        st.markdown(
            answers.cloud_and_ai_spend_sentence(amounts, filters.range_label, for_whom=group_name)
        )
        st.caption(
            f"Billed cost from {filters.providers_label}, {months_counted} within "
            f"{filters.range_label}: the same charges as the {group_name} bar you clicked, so "
            "the columns add up to it. AI seats and AI model usage are charges for services "
            "that count as AI (sunstone/ai_services.py); a seat is a monthly licence. A cloud "
            "service supports AI when its charge is allocated to an AI use case, by its "
            "use_case tag or an allocation rule, but it is not an AI service itself. Other "
            "cloud is the rest. Only the charges in this bar are counted, with no share of the "
            "costs that all use cases share, so cloud services that support AI can differ from "
            "the total cost of AI below."
        )
        st.plotly_chart(
            build_cloud_and_ai_spend_by_kind_chart(amounts, SINGLE_PANEL_CHART_HEIGHT),
            theme=None,
            config=PLOTLY_CHART_CONFIG,
            key="spend-cloud-and-ai-drill-down",
        )


def show_provider_drill_down(
    provider: str, charges: pd.DataFrame, cost_basis: str, filters: dashboard_data.Filters
) -> None:
    """The drill-down that opens when a provider's part of the monthly chart is clicked: that
    provider's spend each month, stacked by model or service. Each month's bar adds up to the
    provider's part of the bar clicked, because it comes from the same charges on the same cost
    basis (dashboard_data.provider_spend_by_month)."""
    with st.container(border=True):
        st.markdown(f"#### {provider} spend by month and model or service, {filters.range_label}")
        spend = dashboard_data.provider_spend_by_month(charges, provider, cost_basis)
        st.caption(
            f"{cost_basis}, {filters.range_label}: the same charges as {provider}'s part of the "
            "monthly chart above, so each month adds up to it. A charge counts under the model "
            "the provider names for it (Anthropic and OpenAI); a charge with no model, such as "
            "every cloud charge, counts under its service (FOCUS ServiceName)."
        )
        st.plotly_chart(
            px.bar(
                spend,
                x="Month",
                y="Amount (USD)",
                color=dashboard_data.MODEL_OR_SERVICE,
                height=SINGLE_PANEL_CHART_HEIGHT,
            ).update_layout(xaxis_title=None, yaxis_tickformat="$,.0f", legend_title=None),
            config=PLOTLY_CHART_CONFIG,
            key="spend-monthly-drill-down",
        )


filters = choose_filters_in_sidebar(dashboard_data.load_company_tables())
spend_tables = dashboard_data.spend_tables(filters)
charges = spend_tables["billing_charges"]

settings_row = st.container(horizontal=True)
group_by_label = (
    settings_row.segmented_control(
        "Group by", list(metrics.GROUP_BY_OPTIONS), default="Division", key="spend-group-by"
    )
    or "Division"
)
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
group_by = metrics.GROUP_BY_OPTIONS[group_by_label]

# The spend panel counts the months of the AI period that fall in the chosen range, or every
# month when there is no operations data and so no AI start date on record.
has_operations_data = company_tables.has_operations_data(spend_tables)
months_counted = "the AI-period months" if has_operations_data else "every month"
spend_panel = metrics.build_ai_spend_panel(spend_tables, group_by, spend_scope)
if spend_scope == metrics.SPEND_SCOPE_CLOUD_AND_AI:
    drill_down_hint = "what its cloud and AI spend is made of"
else:
    drill_down_hint = "its total cost of AI by cost category"
clicked_group = render_panel(
    spend_panel,
    location="spend",
    chart_height=SINGLE_PANEL_CHART_HEIGHT,
    scope=f"Billed cost, {months_counted} within {filters.range_label}, "
    f"{filters.providers_label}. Charges with no division tag or allocation rule are Untagged",
    click_hint=f"Click a {group_by.label.lower()}'s bar to see {drill_down_hint}, below. Click "
    "the bar again to close it.",
)
ai_credits_usd = dashboard_data.ai_credits_usd(charges)
if ai_credits_usd:
    credits_text = f"${ai_credits_usd:,.2f}" if ai_credits_usd >= 0.01 else "less than $0.01"
    st.caption(
        f"Credits took {credits_text} off AI spend in {filters.range_label}. AI spend is "
        "billed cost, so it is already after them. With the cost basis set to usage before "
        "credits, the monthly and service views below show AI usage without them."
    )

cost_of_ai_by_use_case = (
    value_calculations.total_cost_of_ai_by_use_case(spend_tables) if has_operations_data else None
)
if clicked_group is not None and spend_scope == metrics.SPEND_SCOPE_CLOUD_AND_AI:
    show_cloud_and_ai_drill_down(clicked_group, spend_panel, filters)
elif clicked_group is not None:
    show_drill_down(clicked_group, group_by, cost_of_ai_by_use_case, spend_tables, filters)

st.subheader(f"Total cost of AI by team and cost category, {filters.range_label}")
st.caption(
    "Billed cost of AI seats, AI model usage and cloud services that support AI, from "
    f"{filters.providers_label}, and staff cost of staff time on AI (hours from timesheets and "
    f"Jira at each person's hourly cost), {filters.range_label}. A team's figures are the sum "
    "of its use cases. Costs that all use cases share (training, looking after the AI tools, "
    "and cloud services for no one use case) are spread by each use case's share of AI spend. "
    "The cost basis choice above does not apply here."
)
cost_of_ai_by_team = (
    None
    if cost_of_ai_by_use_case is None
    else dashboard_data.total_cost_of_ai_by_team(cost_of_ai_by_use_case, spend_tables)
)
if cost_of_ai_by_team is None:
    st.info(dashboard_data.NO_OPERATIONS_DATA)
elif cost_of_ai_by_team.to_numpy().sum() < WHOLE_DOLLAR:
    st.info(f"There is no cost of AI in {filters.range_label}.")
else:
    st.plotly_chart(
        build_total_cost_of_ai_by_team_chart(cost_of_ai_by_team, SINGLE_PANEL_CHART_HEIGHT),
        theme=None,
        config=PLOTLY_CHART_CONFIG,
        key="spend-total-cost-of-ai-by-team",
    )
    dollars = {
        column: st.column_config.NumberColumn(f"{column} (USD)", format="%,.0f")
        for column in cost_of_ai_by_team.index
    }
    st.dataframe(
        dashboard_data.cost_category_by_team(cost_of_ai_by_team),
        hide_index=True,
        column_config={
            **dollars,
            dashboard_data.TOTAL_COST_OF_AI: st.column_config.NumberColumn(
                f"{dashboard_data.TOTAL_COST_OF_AI} (USD)", format="%,.0f"
            ),
        },
    )

    st.subheader(f"Total cost of AI by use case and cost category, {filters.range_label}")
    st.caption(
        f"The same costs as above, {filters.range_label}, one row per use case of the chosen "
        "teams. Billed cost and staff cost, as above."
    )
    st.dataframe(
        dashboard_data.total_cost_of_ai_by_use_case(cost_of_ai_by_use_case, spend_tables),
        hide_index=True,
        column_config={
            column: st.column_config.NumberColumn(f"{column} (USD)", format="%,.0f")
            for column in [*cost_of_ai_by_use_case.columns, dashboard_data.TOTAL_COST_OF_AI]
        },
    )

st.subheader(f"Spend by month: AI and other cloud, {filters.range_label}")
st.caption(f"{cost_basis}, {filters.range_label}, {filters.providers_label}.")
monthly = dashboard_data.monthly_spend(charges, cost_basis)
monthly_click = st.plotly_chart(
    px.bar(
        monthly,
        x="Month",
        y="Amount (USD)",
        color="Provider",
        pattern_shape="Kind",
        custom_data=["Provider"],  # names the provider of a clicked bar (clicked_provider)
        height=SINGLE_PANEL_CHART_HEIGHT,
    ).update_layout(xaxis_title=None, yaxis_tickformat="$,.0f", legend_title=None),
    config=PLOTLY_CHART_CONFIG,
    key="spend-monthly",
    on_select="rerun",
    selection_mode="points",
)
st.caption(
    "Click a provider's part of a bar to see its spend by model or service, below. Click it "
    "again to close it."
)
monthly_clicked_provider = clicked_provider(
    monthly_click.selection.points, list(monthly["Provider"].unique())
)
if monthly_clicked_provider is not None:
    show_provider_drill_down(monthly_clicked_provider, charges, cost_basis, filters)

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
