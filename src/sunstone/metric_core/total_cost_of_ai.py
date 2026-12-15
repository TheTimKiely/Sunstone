"""The total cost of AI: everything the company pays to use AI, by cost category.

The AI vendor's bill (AI spend) is only part of what AI costs. The FinOps Foundation's Total
Cost of AI (https://www.finops.org/wg/total-cost-of-ai-tca/) also counts the cloud services
around each use case, and people's time, which it calls the largest and least visible part. The
plan, with its sources and decisions, is docs/total_cost_of_ai_plan.md.

A **cost category** says what the money paid for. Every amount belongs to exactly one, and each
is measured with one cost type:

    Cost category                                     Cost type    Where it comes from
    AI seats                                          billed cost  the AI vendor's bill
    AI model usage                                    billed cost  the AI vendor's and clouds' bills
    Cloud services that support AI                    billed cost  the cloud bill
    Staff time: training                              staff cost   timesheets, time code PRJ-AI-01
    Staff time: looking after the AI tools            staff cost   timesheets, time code PRJ-AI-02
    Staff time: building and looking after use cases  staff cost   Jira issues, one per use case

Billed cost is FOCUS BilledCost, so credits are already taken off. Staff cost is hours times
the person's hourly cost (pay, benefits and overhead), the same way staff time saved is valued.
A cost category is not FOCUS's ChargeCategory (usage, purchase, credit, tax, adjustment).

Left out, and said so on the dashboard: time people spend working with AI (the hours saved
already subtract it), one-time outside purchases (there are none in the data), and idle and
committed waste, which belongs to the later work on usage and optimization (an unused seat is
still counted, under AI seats).

Each use case's share (cost_by_use_case): costs whose source names the use case go straight to
it. The bill's AI seats and AI model usage are split between use cases: seats by each person's
AI requests, usage by the AI usage on each use case's tasks. Everything else is a shared cost
(training, looking after the AI tools, and cloud services not tied to one use case), spread by
each use case's share of AI spend (decision 3 in the plan). So the use cases add up to the
whole total, and each division's or project's figures are the sum of its use cases
(cost_by_group).
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from sunstone.ai_services import is_ai_service
from sunstone.company_simulation.company import AI_TOOL_CARE_PROJECT, AI_TRAINING_PROJECT

logger = logging.getLogger("total_cost_of_ai")

# The AI vendor's seat service, as its bill names it: one charge per person per month.
AI_SEAT_SERVICE_NAME = "AI Assistant Seats"

AI_SEATS = "AI seats"
AI_MODEL_USAGE = "AI model usage"
CLOUD_SUPPORTING_AI = "Cloud services that support AI"
STAFF_TIME_TRAINING = "Staff time: training"
STAFF_TIME_LOOKING_AFTER_TOOLS = "Staff time: looking after the AI tools"
STAFF_TIME_USE_CASES = "Staff time: building and looking after use cases"
COST_CATEGORIES = (
    AI_SEATS,
    AI_MODEL_USAGE,
    CLOUD_SUPPORTING_AI,
    STAFF_TIME_TRAINING,
    STAFF_TIME_LOOKING_AFTER_TOOLS,
    STAFF_TIME_USE_CASES,
)
BILLED_COST = "Billed cost"
STAFF_COST = "Staff cost"
COST_TYPE_BY_CATEGORY = {
    AI_SEATS: BILLED_COST,
    AI_MODEL_USAGE: BILLED_COST,
    CLOUD_SUPPORTING_AI: BILLED_COST,
    STAFF_TIME_TRAINING: STAFF_COST,
    STAFF_TIME_LOOKING_AFTER_TOOLS: STAFF_COST,
    STAFF_TIME_USE_CASES: STAFF_COST,
}
# Where each cost category's amounts come from, in words for the dashboard.
SOURCE_BY_CATEGORY = {
    AI_SEATS: "The AI vendor's bill: one seat charge per person per month",
    AI_MODEL_USAGE: "The AI vendor's bill, and Amazon Bedrock and Vertex AI on the cloud bills",
    CLOUD_SUPPORTING_AI: "The cloud bills: charges for an AI use case that are not AI services",
    STAFF_TIME_TRAINING: "Timesheets: the AI training time code",
    STAFF_TIME_LOOKING_AFTER_TOOLS: "Timesheets: the Looking after the AI tools time code",
    STAFF_TIME_USE_CASES: "Jira: the engineers' AI issues, each for one use case",
}
# How each cost category reaches a use case (cost_by_use_case), in words for the dashboard.
HOW_A_USE_CASE_GETS_EACH_CATEGORY = {
    AI_SEATS: "Its share of each seat, by the person's AI requests",
    AI_MODEL_USAGE: "Its share of the usage charges, by the AI usage on its tasks",
    CLOUD_SUPPORTING_AI: "Its own charges, and a share of the rest, by AI spend",
    STAFF_TIME_TRAINING: "A share, by AI spend",
    STAFF_TIME_LOOKING_AFTER_TOOLS: "A share, by AI spend",
    STAFF_TIME_USE_CASES: "Its own Jira issues",
}
# The timesheet time codes for staff time on AI that is for no one use case.
STAFF_TIME_CATEGORY_BY_TIME_CODE = {
    AI_TRAINING_PROJECT["project_id"]: STAFF_TIME_TRAINING,
    AI_TOOL_CARE_PROJECT["project_id"]: STAFF_TIME_LOOKING_AFTER_TOOLS,
}
# A row of cost_by_use_case for shared costs that could not be spread: there was no AI spend to
# spread them by. It keeps every dollar in the total rather than dropping it.
NOT_TIED_TO_A_USE_CASE = "Not tied to a use case"
# Amounts smaller than this are rounding, not money: half a cent.
HALF_A_CENT = 0.005
COST_COLUMNS = ["month", "use_case_id", "cost_category", "amount_usd"]


# --------------------------------------------------------------------------
# Which charges are AI, and which support it
# --------------------------------------------------------------------------
def ai_charges(charges: pd.DataFrame) -> pd.Series:
    """Whether each charge is for an AI service, as True or False per row.

    What counts as AI is defined once, in sunstone.ai_services: by ServiceCategory, or by
    name for services such as Amazon Bedrock that AWS files under "Other".
    """
    return pd.Series(
        [
            is_ai_service(category, name)
            for category, name in zip(
                charges["ServiceCategory"].where(charges["ServiceCategory"].notna(), None),
                charges["ServiceName"],
                strict=True,
            )
        ],
        index=charges.index,
        dtype=bool,
    )


def charges_supporting_ai(charges: pd.DataFrame) -> pd.Series:
    """Whether each charge is for a cloud service that supports AI, as True or False per row.

    A cloud service supports AI when its charge is allocated to an AI use case but the service
    is not an AI service itself: the function that calls the model, the storage, queues and
    logs around it. The FinOps Foundation's total cost of AI counts these as shared or
    use-case infrastructure (docs/total_cost_of_ai_plan.md). Every use case in Sunstone is an
    AI use case, so a charge with a use case (its own use_case tag, or an allocation rule's)
    belongs to one.
    """
    return charges["use_case_id"].notna() & ~ai_charges(charges)


# --------------------------------------------------------------------------
# Every cost of AI, as recorded
# --------------------------------------------------------------------------
def billed_cost_of_ai(charges: pd.DataFrame) -> pd.DataFrame:
    """AI seats, AI model usage and cloud services that support AI, from the bill: one row per
    charge, in COST_COLUMNS. Billed cost. The use case is the charge's own, if it has one."""
    is_ai = ai_charges(charges)
    kept = is_ai | charges_supporting_ai(charges)
    rows = charges[kept]
    is_seat = rows["ServiceName"] == AI_SEAT_SERVICE_NAME
    category = np.where(
        is_seat, AI_SEATS, np.where(is_ai[kept], AI_MODEL_USAGE, CLOUD_SUPPORTING_AI)
    )
    return pd.DataFrame(
        {
            "month": rows["charge_period_start"].dt.to_period("M").dt.start_time,
            "use_case_id": rows["use_case_id"],
            "cost_category": category,
            "amount_usd": rows["BilledCost"].astype(float),
        }
    )


def staff_cost_of_ai(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Staff time on AI at each person's hourly cost: one row per timesheet line or Jira issue,
    in COST_COLUMNS plus hours. Staff cost.

    Training and looking after the AI tools come from the timesheets, on their time codes, and
    are for no one use case. Building and looking after the use cases comes from the engineers'
    Jira issues, each for one use case. A week's hours count in the month the week starts.
    """
    employees = tables["employees"].set_index("employee_id")
    timesheets = tables["timesheet_entries"]
    on_ai = timesheets[timesheets["project_id"].isin(STAFF_TIME_CATEGORY_BY_TIME_CODE)]
    work_items = tables["ai_work_items"]
    unknown_use_cases = sorted(
        set(work_items["use_case_id"]) - set(tables["use_cases"]["use_case_id"])
    )
    if unknown_use_cases:
        raise ValueError(
            f"Jira AI work items name use case(s) {unknown_use_cases} that are not in the "
            "use_cases table"
        )
    staff_time = pd.concat(
        [
            pd.DataFrame(
                {
                    "week_start_date": on_ai["week_start_date"],
                    "employee_id": on_ai["employee_id"],
                    "use_case_id": None,
                    "cost_category": on_ai["project_id"].map(STAFF_TIME_CATEGORY_BY_TIME_CODE),
                    "hours": on_ai["hours_worked"].astype(float),
                }
            ),
            pd.DataFrame(
                {
                    "week_start_date": work_items["week_start_date"],
                    "employee_id": work_items["employee_id"],
                    "use_case_id": work_items["use_case_id"],
                    "cost_category": STAFF_TIME_USE_CASES,
                    "hours": work_items["hours_worked"].astype(float),
                }
            ),
        ],
        ignore_index=True,
    )
    hourly_cost = staff_time["employee_id"].map(employees["loaded_hourly_rate_usd"])
    unpriced = sorted(staff_time.loc[hourly_cost.isna(), "employee_id"].unique())
    if unpriced:
        raise ValueError(f"No hourly cost in the employees table for employee(s) {unpriced}")
    month = pd.to_datetime(staff_time["week_start_date"]).dt.to_period("M").dt.start_time
    return pd.DataFrame(
        {
            "month": month,
            "use_case_id": staff_time["use_case_id"],
            "cost_category": staff_time["cost_category"],
            "amount_usd": staff_time["hours"] * hourly_cost.astype(float),
            "hours": staff_time["hours"],
        }
    )


def total_cost_of_ai(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Every cost of AI as its source records it: one row per month, use case (empty when the
    source names none) and cost category, with amount_usd. Billed cost for the bill's
    categories, staff cost for staff time (COST_TYPE_BY_CATEGORY).

    Covers whatever the tables cover: limit spend, usage and staff time on AI to a range first
    (sunstone.company_tables.with_spend_and_usage_in_range).
    """
    billed = billed_cost_of_ai(tables["billing_charges"])
    staff = staff_cost_of_ai(tables)
    costs = pd.concat([billed, staff[COST_COLUMNS]], ignore_index=True)
    totals = costs.groupby(
        ["month", "use_case_id", "cost_category"], dropna=False, as_index=False
    )["amount_usd"].sum()
    logger.info(
        "Total cost of AI: $%.2f from %d charges (billed cost) and $%.2f from %d timesheet "
        "lines and Jira issues (%.1f hours at staff cost), in %d rows by month, use case and "
        "cost category.",
        billed["amount_usd"].sum(),
        len(billed),
        staff["amount_usd"].sum(),
        len(staff),
        staff["hours"].sum(),
        len(totals),
    )
    return totals


def total_by_cost_category(costs: pd.DataFrame) -> pd.Series:
    """The total of each cost category, in COST_CATEGORIES order, zero where there is none."""
    totals = costs.groupby("cost_category")["amount_usd"].sum()
    return totals.reindex(list(COST_CATEGORIES), fill_value=0.0)


# --------------------------------------------------------------------------
# Each use case's share
# --------------------------------------------------------------------------
def cost_by_use_case(
    costs: pd.DataFrame,
    use_case_ids: list[str],
    seat_cost_by_use_case: pd.Series,
    usage_cost_by_use_case: pd.Series,
) -> pd.DataFrame:
    """Each use case's total cost of AI: one row per use case, one column per cost category.

    costs: total_cost_of_ai. seat_cost_by_use_case: the bill's AI seats, already split between
    use cases by each person's AI requests. usage_cost_by_use_case: the AI usage on each use
    case's tasks, used only as the key to split the bill's AI model usage.

    A cost whose source names a use case goes to it. AI seats and AI model usage are split as
    above. The rest is shared, and spread by each use case's share of AI spend (AI seats and
    AI model usage). If there is no AI spend to spread by, the shared costs stay in a row of
    their own, NOT_TIED_TO_A_USE_CASE, so the rows still add up to the total.
    """
    by_use_case = pd.DataFrame(0.0, index=pd.Index(use_case_ids), columns=list(COST_CATEGORIES))
    is_direct = costs["use_case_id"].isin(use_case_ids)
    direct = costs[is_direct].pivot_table(
        index="use_case_id", columns="cost_category", values="amount_usd", aggfunc="sum"
    )
    by_use_case = by_use_case.add(direct, fill_value=0.0)[list(COST_CATEGORIES)]
    not_tied = total_by_cost_category(costs[~is_direct])

    seat_split = seat_cost_by_use_case.reindex(use_case_ids, fill_value=0.0)
    by_use_case[AI_SEATS] += seat_split
    shared = not_tied.copy()
    shared[AI_SEATS] = not_tied[AI_SEATS] - seat_split.sum()
    usage_key = usage_cost_by_use_case.reindex(use_case_ids, fill_value=0.0)
    if usage_key.sum() > 0:
        by_use_case[AI_MODEL_USAGE] += not_tied[AI_MODEL_USAGE] * usage_key / usage_key.sum()
        shared[AI_MODEL_USAGE] = 0.0

    ai_spend = by_use_case[AI_SEATS] + by_use_case[AI_MODEL_USAGE]
    shared = shared[shared.abs() >= HALF_A_CENT]
    if ai_spend.sum() > 0:
        for category, amount in shared.items():
            by_use_case[category] += amount * ai_spend / ai_spend.sum()
        logger.info(
            "Spread $%.2f of shared costs across %d use cases by their share of AI spend "
            "(billed cost of AI seats and AI model usage, $%.2f): %s.",
            shared.sum(),
            len(use_case_ids),
            ai_spend.sum(),
            ", ".join(f"{category} ${amount:,.2f}" for category, amount in shared.items())
            or "none",
        )
    elif not shared.empty:
        by_use_case.loc[NOT_TIED_TO_A_USE_CASE] = shared.reindex(
            list(COST_CATEGORIES), fill_value=0.0
        )
        logger.warning(
            "No AI spend to spread $%.2f of shared costs by, so they are shown as %s: %s.",
            shared.sum(),
            NOT_TIED_TO_A_USE_CASE,
            ", ".join(f"{category} ${amount:,.2f}" for category, amount in shared.items()),
        )
    by_use_case.index.name = "use_case_id"
    return by_use_case


def cost_by_group(
    by_use_case: pd.DataFrame, use_cases: pd.DataFrame, group_column: str
) -> pd.DataFrame:
    """Each division's or project's total cost of AI: the sum of its use cases
    (cost_by_use_case), one row per division or project, one column per cost category.

    group_column is the use_cases column that names each use case's group: "division" (a
    division_id) or "project" (a project_id). Every use case belongs to one division and one
    project, so the groups add up to the whole total either way, and shared costs reach a
    project the same way they reach a division: through its use cases.
    NOT_TIED_TO_A_USE_CASE stays a row of its own.
    """
    group_by_use_case = use_cases.set_index("use_case_id")[group_column]
    groups = by_use_case.index.map(lambda use_case_id: group_by_use_case.get(use_case_id))
    groups = groups.fillna(NOT_TIED_TO_A_USE_CASE)
    by_group = by_use_case.groupby(groups).sum()
    by_group.index.name = group_column
    return by_group
