"""The company's customers: subscriptions, yearly renewals, and their AI group.

At the start of the simulation the company has EXISTING_CUSTOMER_COUNT customers who subscribed
in earlier years; won deals add new ones. Each renews once a year on the anniversary of its
start. Whether it renews is drawn when the renewal comes: at the base rate before AI, and in the
AI period at the base rate for the no-AI group and with both Support use cases' lift for the
AI-supported group (ai_effects.renewal_rate_with_support_ai).

When the AI period starts, every customer still subscribed is placed wholly in one group, with
NO_AI_SHARE of them in the no-AI group; customers who join later are placed at random with the
same share. Support tickets follow their customer's group.

A customer row is written when the customer is first seen, when its group is set, and when it
renews or cancels. It describes the customer's latest renewal; next_renewal_date, kept only in
the state, says when the next one is due.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.ai_effects import AI_SUPPORTED, renewal_rate_with_support_ai
from sunstone.company_simulation.company import (
    CANCELLATION_REASONS,
    COST_OF_SALES_SHARE_OF_REVENUE,
    EXISTING_CUSTOMER_COUNT,
    HOLDOUT,
    NOT_APPLICABLE,
)
from sunstone.company_simulation.context import WeekContext, date_text

CUSTOMERS = "customers"  # the state's list of every customer
FIRST_YEAR_OF_EXISTING_CUSTOMERS = 2022
MONTHLY_RECURRING_REVENUE_MEDIAN_USD = 850
MONTHLY_RECURRING_REVENUE_SPREAD = 0.45
TABLE_COLUMNS = (
    "customer_id",
    "subscription_start_date",
    "monthly_recurring_revenue_usd",
    "renewal_date",
    "renewal_outcome",
    "cancellation_date",
    "cancellation_reason",
    "assignment_group",
    "annual_margin_usd",
)


def existing_customers(rng: np.random.Generator, simulation_start: pd.Timestamp) -> list[dict]:
    """The customers who subscribed before the simulation starts, each with its next renewal."""
    customers = []
    for number in range(1, EXISTING_CUSTOMER_COUNT + 1):
        while True:
            start = pd.Timestamp(
                year=int(
                    rng.integers(FIRST_YEAR_OF_EXISTING_CUSTOMERS, simulation_start.year + 1)
                ),
                month=int(rng.integers(1, 13)),
                day=int(rng.integers(1, 29)),
            )
            if start < simulation_start:
                break
        monthly_revenue = float(
            round(
                rng.lognormal(
                    np.log(MONTHLY_RECURRING_REVENUE_MEDIAN_USD), MONTHLY_RECURRING_REVENUE_SPREAD
                ),
                -1,
            )
        )
        customers.append(
            new_customer(f"CUST-{number:04d}", start, monthly_revenue, simulation_start)
        )
    return customers


def new_customer(
    customer_id: str,
    start: pd.Timestamp,
    monthly_revenue_usd: float,
    not_before: pd.Timestamp,
    assignment_group: str = NOT_APPLICABLE,
) -> dict[str, Any]:
    """A customer, with its first renewal after not_before."""
    next_renewal = start + pd.DateOffset(years=1)
    while next_renewal < not_before:
        next_renewal += pd.DateOffset(years=1)
    return {
        "customer_id": customer_id,
        "subscription_start_date": date_text(start),
        "monthly_recurring_revenue_usd": monthly_revenue_usd,
        "renewal_date": date_text(next_renewal),
        "renewal_outcome": "Pending",
        "cancellation_date": None,
        "cancellation_reason": "",
        "assignment_group": assignment_group,
        "annual_margin_usd": round(
            monthly_revenue_usd * 12 * (1 - COST_OF_SALES_SHARE_OF_REVENUE), 2
        ),
        "next_renewal_date": date_text(next_renewal),  # kept in the state only
    }


def write_customer(context: WeekContext, customer: dict[str, Any]) -> None:
    context.rows.setdefault("customer_subscriptions", []).append(
        {column: customer[column] for column in TABLE_COLUMNS}
    )


def active_customers(context: WeekContext, on: pd.Timestamp) -> list[dict[str, Any]]:
    """Customers subscribed on that day."""
    day = date_text(on)
    return [
        customer
        for customer in context.state.records[CUSTOMERS]
        if customer["subscription_start_date"] <= day
        and (customer["cancellation_date"] is None or customer["cancellation_date"] > day)
    ]


def place_customers_in_ai_groups(context: WeekContext) -> None:
    """In the week the AI period starts: every customer still subscribed goes wholly into the
    AI-supported or the no-AI group, NO_AI_SHARE of them in the no-AI group."""
    start = context.ai_period_start
    if not context.week.start <= start < context.week.end:
        return
    rng = context.rng("customers")
    customers = active_customers(context, start)
    is_holdout = np.zeros(len(customers), dtype=bool)
    is_holdout[: round(len(customers) * settings.NO_AI_SHARE)] = True
    rng.shuffle(is_holdout)
    for customer, holdout in zip(customers, is_holdout, strict=True):
        customer["assignment_group"] = HOLDOUT if holdout else AI_SUPPORTED
        write_customer(context, customer)


def renew_customers(context: WeekContext) -> None:
    """Decide the renewals due this week."""
    rng = context.rng("customers")
    week_start, week_end = date_text(context.week.start), date_text(context.week.end)
    for customer in context.state.records[CUSTOMERS]:
        due = customer["next_renewal_date"]
        if customer["cancellation_date"] is not None or not week_start <= due < week_end:
            continue
        in_ai_period = pd.Timestamp(due) >= context.ai_period_start
        rate = (
            renewal_rate_with_support_ai(context.drivers)
            if in_ai_period and customer["assignment_group"] == AI_SUPPORTED
            else settings.RENEWAL_RATE_WITHOUT_AI
        )
        customer["renewal_date"] = due
        if rng.random() < rate:
            customer["renewal_outcome"] = "Renewed"
            customer["next_renewal_date"] = date_text(pd.Timestamp(due) + pd.DateOffset(years=1))
        else:
            customer["renewal_outcome"] = "Cancelled"
            customer["cancellation_date"] = due
            customer["cancellation_reason"] = str(rng.choice(CANCELLATION_REASONS))
        write_customer(context, customer)


def add_customer_from_won_deal(context: WeekContext, deal: dict[str, Any]) -> None:
    """A won deal's prospect becomes a customer on the close date, at a twelfth of the deal a
    month. In the AI period it is placed in a group at random."""
    close = pd.Timestamp(deal["close_date"])
    group = NOT_APPLICABLE
    if close >= context.ai_period_start:
        rng = context.rng("customers")
        group = HOLDOUT if rng.random() < settings.NO_AI_SHARE else AI_SUPPORTED
    customer = new_customer(
        deal["customer_id"], close, round(deal["deal_amount_usd"] / 12, 2), close, group
    )
    context.state.records[CUSTOMERS].append(customer)
    write_customer(context, customer)
