"""Sales and marketing in Salesforce: leads, their qualification, deals and the work on them.

Each week:
1. Leads arrive (weekly volume law, marketing's work pattern). Marketing qualifies each one
   with a lead qualification task (UC-MKT-02), in the lead's own no-AI group.
2. A qualified lead becomes a deal 1 to 5 days later, with its own no-AI groups for proposals
   and quotes (UC-SALES-01) and follow-ups (UC-SALES-02); each of the three groups is 50%
   (resolution 1). The deal's close date, price, discount and outcome are set when it opens;
   the outcome's chance is the base win rate plus the lift of each AI use case that was on.
3. Deals bunch at quarter end: some due early in a new quarter are pulled into the old one, and
   deals closing in the last weeks of a quarter get a deeper discount (parameters.toml).
4. The deal's proposal, quotes and follow-ups are spread between its opening and its close.
5. When a deal closes it is written again with its outcome; a won deal adds a customer.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.ai_effects import AI_SUPPORTED, won_probability
from sunstone.company_simulation.calendar import (
    calendar_factor,
    draw_moment_between,
    draw_moments,
    is_working_day,
)
from sunstone.company_simulation.company import (
    BASELINE,
    DAYS_FROM_QUALIFIED_LEAD_TO_DEAL,
    DISCOUNT_PERCENT_LOWER_WITH_PROPOSAL_AI,
    DISCOUNT_PERCENT_MEAN,
    EXISTING_CUSTOMER_COUNT,
    HOLDOUT,
    LEAD_QUALIFICATION_HOURS,
    NOT_APPLICABLE,
    PROJECT_BY_DIVISION,
    SALES_CYCLE_DAYS_MEAN,
    SALES_CYCLE_DAYS_SHORTER_WITH_FOLLOW_UP_AI,
    SALES_TASK_HOURS,
    employees_in_division,
)
from sunstone.company_simulation.context import WeekContext, date_text, time_text
from sunstone.company_simulation.customers import add_customer_from_won_deal
from sunstone.company_simulation.tasks import create_task
from sunstone.company_simulation.volumes import (
    draw_weekly_count,
    expected_weekly_count,
    next_momentum,
)

OPEN_DEALS = "open_deals"
DEALS_TO_OPEN = "deals_to_open"  # qualified leads waiting to become deals
WEEKS_PER_MONTH = 52 / 12
SALES_CYCLE_DAYS_SPREAD = 9
MINIMUM_SALES_CYCLE_DAYS = 10
LIST_PRICE_MEDIAN_USD = 11_500
LIST_PRICE_SPREAD = 0.35
DISCOUNT_PERCENT_SPREAD = 4.0
MAXIMUM_DISCOUNT_PERCENT = 30
COST_TO_DELIVER_SHARE = (0.35, 0.04, 0.2, 0.5)  # mean, spread, lowest, highest
QUOTES_PER_DEAL = (1, 2)  # inclusive
FOLLOW_UPS_PER_DEAL = (2, 4)  # inclusive
LEAD_COLUMNS = (
    "lead_id",
    "created_at",
    "qualification_task_id",
    "was_qualified",
    "deal_id",
    "lead_qualification_assignment_group",
    "measurement_period",
)
DEAL_COLUMNS = (
    "deal_id",
    "customer_id",
    "lead_id",
    "employee_id",
    "project_id",
    "created_date",
    "close_date",
    "deal_outcome",
    "list_price_usd",
    "discount_percent",
    "deal_amount_usd",
    "cost_to_deliver_usd",
    "deal_margin_usd",
    "measurement_period",
    "assignment_group",
    "lead_qualification_assignment_group",
    "proposal_and_quote_assignment_group",
    "follow_up_assignment_group",
)


def draw_no_ai_group(rng: np.random.Generator, measurement_period: str, no_ai_share: float) -> str:
    """not_applicable before AI; in the AI period, the no-AI group with the given chance."""
    if measurement_period == BASELINE:
        return NOT_APPLICABLE
    return HOLDOUT if rng.random() < no_ai_share else AI_SUPPORTED


def deal_assignment_group(lead_group: str, proposal_group: str, follow_up_group: str) -> str:
    """ai_supported when all three AI tools were on, holdout when all three were off, else mixed."""
    groups = {lead_group, proposal_group, follow_up_group}
    if groups == {AI_SUPPORTED}:
        return AI_SUPPORTED
    if groups == {HOLDOUT}:
        return HOLDOUT
    return NOT_APPLICABLE if groups == {NOT_APPLICABLE} else "mixed"


def simulate_sales(context: WeekContext) -> None:
    rng = context.rng("sales")
    _close_deals(context)
    # Leads first, so a lead qualified early in the week whose deal is due within the week
    # opens it this week.
    _receive_leads(context, rng)
    _open_deals(context, rng)


def _receive_leads(context: WeekContext, rng: np.random.Generator) -> None:
    pattern = context.pattern("marketing")
    momentum = next_momentum(
        rng, context.state.momentum.get("leads", 0.0), context.parameters.weekly_volume
    )
    context.state.momentum["leads"] = momentum
    expected = expected_weekly_count(
        settings.LEADS_PER_MONTH / WEEKS_PER_MONTH,
        1.0,
        calendar_factor(context.week, pattern),
        momentum,
    )
    count = draw_weekly_count(rng, expected, context.parameters.weekly_volume)
    marketers = employees_in_division("DIV-MKT")
    for created_at in sorted(draw_moments(rng, context.week, pattern, count)):
        period = context.measurement_period(created_at)
        lead_group = draw_no_ai_group(rng, period, settings.DEAL_WON_NO_AI_SHARE)
        lead = {
            "lead_id": f"LEAD-{context.state.take_id('lead'):05d}",
            "created_at": time_text(created_at),
            "qualification_task_id": "",
            "was_qualified": bool(rng.random() < settings.LEAD_QUALIFICATION_RATE),
            "deal_id": "",
            "lead_qualification_assignment_group": lead_group,
            "measurement_period": period,
        }
        task = create_task(
            context,
            rng,
            marketers[int(rng.integers(len(marketers)))],
            "Lead qualification",
            LEAD_QUALIFICATION_HOURS,
            created_at,
            lead_group,
            lead_id=lead["lead_id"],
        )
        lead["qualification_task_id"] = task["task_id"]
        context.rows.setdefault("leads", []).append(dict(lead))
        if lead["was_qualified"]:
            days = int(
                rng.integers(
                    DAYS_FROM_QUALIFIED_LEAD_TO_DEAL[0], DAYS_FROM_QUALIFIED_LEAD_TO_DEAL[1] + 1
                )
            )
            opens_on = created_at.normalize() + pd.Timedelta(days=days)
            context.state.records.setdefault(DEALS_TO_OPEN, []).append(
                {"opens_on": date_text(opens_on), "lead": lead}
            )


def _open_deals(context: WeekContext, rng: np.random.Generator) -> None:
    """Open the deals of qualified leads due this week, and plan the work on them."""
    waiting = []
    for item in context.state.records.get(DEALS_TO_OPEN, []):
        opens_on = pd.Timestamp(item["opens_on"])
        if opens_on >= context.week.end:
            waiting.append(item)
            continue
        deal = _new_deal(context, rng, item["lead"], opens_on)
        context.state.records.setdefault(OPEN_DEALS, []).append(deal)
        context.rows.setdefault("sales_deals", []).append(_deal_row(deal))
        lead = {**item["lead"], "deal_id": deal["deal_id"]}
        context.rows.setdefault("leads", []).append(lead)
        _plan_deal_work(context, rng, deal)
    context.state.records[DEALS_TO_OPEN] = waiting


def _new_deal(
    context: WeekContext, rng: np.random.Generator, lead: dict, created: pd.Timestamp
) -> dict[str, Any]:
    period = context.measurement_period(created)
    lead_group = lead["lead_qualification_assignment_group"]
    proposal_group = draw_no_ai_group(rng, period, settings.DEAL_WON_NO_AI_SHARE)
    follow_up_group = draw_no_ai_group(rng, period, settings.DEAL_WON_NO_AI_SHARE)
    cycle_days_mean = SALES_CYCLE_DAYS_MEAN - (
        SALES_CYCLE_DAYS_SHORTER_WITH_FOLLOW_UP_AI if follow_up_group == AI_SUPPORTED else 0
    )
    cycle_days = max(
        MINIMUM_SALES_CYCLE_DAYS, int(round(rng.normal(cycle_days_mean, SALES_CYCLE_DAYS_SPREAD)))
    )
    close_date = _pull_to_quarter_end(
        context, rng, created, created + pd.Timedelta(days=cycle_days)
    )
    list_price = float(round(rng.lognormal(np.log(LIST_PRICE_MEDIAN_USD), LIST_PRICE_SPREAD), -2))
    discount_mean = DISCOUNT_PERCENT_MEAN - (
        DISCOUNT_PERCENT_LOWER_WITH_PROPOSAL_AI if proposal_group == AI_SUPPORTED else 0
    )
    if _days_to_quarter_end(close_date) < context.parameters.sales.pull_window_days:
        discount_mean += context.parameters.sales.extra_discount_percent
    discount = float(
        np.clip(
            np.round(rng.normal(discount_mean, DISCOUNT_PERCENT_SPREAD) * 2) / 2,
            0,
            MAXIMUM_DISCOUNT_PERCENT,
        )
    )
    mean_share, spread, lowest, highest = COST_TO_DELIVER_SHARE
    amount = round(list_price * (1 - discount / 100), 2)
    cost_to_deliver = round(
        list_price * float(np.clip(rng.normal(mean_share, spread), lowest, highest)), 2
    )
    is_won = bool(
        rng.random()
        < won_probability(lead_group, proposal_group, follow_up_group, context.drivers)
    )
    sellers = employees_in_division("DIV-SALES")
    return {
        "deal_id": f"DEAL-{context.state.take_id('deal'):04d}",
        "customer_id": f"CUST-{EXISTING_CUSTOMER_COUNT + context.state.take_id('prospect'):04d}",
        "lead_id": lead["lead_id"],
        "employee_id": sellers[int(rng.integers(len(sellers)))]["employee_id"],
        "project_id": PROJECT_BY_DIVISION["DIV-SALES"],
        "created_date": date_text(created),
        "close_date": None,
        "deal_outcome": "Open",
        "list_price_usd": list_price,
        "discount_percent": discount,
        "deal_amount_usd": amount,
        "cost_to_deliver_usd": cost_to_deliver,
        "deal_margin_usd": round(amount - cost_to_deliver, 2),
        "measurement_period": period,
        "assignment_group": deal_assignment_group(lead_group, proposal_group, follow_up_group),
        "lead_qualification_assignment_group": lead_group,
        "proposal_and_quote_assignment_group": proposal_group,
        "follow_up_assignment_group": follow_up_group,
        # Kept in the state until the deal closes, not written:
        "expected_close_date": date_text(close_date),
        "is_won": is_won,
    }


def _quarter_end(day: pd.Timestamp) -> pd.Timestamp:
    """The first day of the next quarter."""
    return pd.Timestamp(day).to_period("Q").end_time.normalize() + pd.Timedelta(days=1)


def _days_to_quarter_end(day: pd.Timestamp) -> int:
    return (_quarter_end(day) - pd.Timestamp(day).normalize()).days


def _pull_to_quarter_end(
    context: WeekContext,
    rng: np.random.Generator,
    created: pd.Timestamp,
    close_date: pd.Timestamp,
) -> pd.Timestamp:
    """A deal due in the first days of a quarter is, by the given chance, closed on one of the
    last working days of the quarter before, if any of them falls after the deal opened."""
    sales = context.parameters.sales
    quarter_start = pd.Timestamp(close_date).to_period("Q").start_time
    if (
        close_date - quarter_start
    ).days >= sales.pull_window_days or rng.random() >= sales.pull_share:
        return close_date
    last_working_days = [
        day
        for day in pd.date_range(
            quarter_start - pd.Timedelta(days=7), quarter_start - pd.Timedelta(days=1)
        )
        if is_working_day(day) and day > created
    ]
    if not last_working_days:
        return close_date
    return last_working_days[int(rng.integers(len(last_working_days)))]


def _plan_deal_work(context: WeekContext, rng: np.random.Generator, deal: dict) -> None:
    """The proposal, quotes and follow-ups on a deal, spread between its opening and its close.
    Each follows the deal's group for its use case; work on a baseline deal done in the AI
    period gets a group of its own."""
    group_column_by_task_type = {
        "Proposal drafted": "proposal_and_quote_assignment_group",
        "Price quote": "proposal_and_quote_assignment_group",
        "Customer follow-up": "follow_up_assignment_group",
    }
    task_types = (
        ["Proposal drafted"]
        + ["Price quote"] * int(rng.integers(QUOTES_PER_DEAL[0], QUOTES_PER_DEAL[1] + 1))
        + ["Customer follow-up"]
        * int(rng.integers(FOLLOW_UPS_PER_DEAL[0], FOLLOW_UPS_PER_DEAL[1] + 1))
    )
    seller = next(
        employee
        for employee in employees_in_division("DIV-SALES")
        if employee["employee_id"] == deal["employee_id"]
    )
    opened, closes = pd.Timestamp(deal["created_date"]), pd.Timestamp(deal["expected_close_date"])
    for task_type in task_types:
        created_at = draw_moment_between(rng, opened, closes, context.pattern("sales"))
        period = context.measurement_period(created_at)
        deal_group = deal[group_column_by_task_type[task_type]]
        if period == BASELINE:
            group = NOT_APPLICABLE
        elif deal_group != NOT_APPLICABLE:
            group = deal_group
        else:
            group = draw_no_ai_group(rng, period, settings.NO_AI_SHARE)
        create_task(
            context,
            rng,
            seller,
            task_type,
            SALES_TASK_HOURS[task_type],
            created_at,
            group,
            customer_id=deal["customer_id"],
            deal_id=deal["deal_id"],
        )


def _close_deals(context: WeekContext) -> None:
    """Close the deals due this week: write their outcome; a won deal adds a customer."""
    still_open = []
    for deal in context.state.records.get(OPEN_DEALS, []):
        if pd.Timestamp(deal["expected_close_date"]) >= context.week.end:
            still_open.append(deal)
            continue
        deal["close_date"] = deal["expected_close_date"]
        deal["deal_outcome"] = "Won" if deal["is_won"] else "Lost"
        context.rows.setdefault("sales_deals", []).append(_deal_row(deal))
        if deal["is_won"]:
            add_customer_from_won_deal(context, deal)
    context.state.records[OPEN_DEALS] = still_open


def _deal_row(deal: dict[str, Any]) -> dict[str, Any]:
    return {column: deal[column] for column in DEAL_COLUMNS}
