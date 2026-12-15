"""Spend: what the bills say, added up by group or by day, week or month.

Amounts are exact Decimals summed from one FOCUS cost column at a time (the cost basis), so
alternative cost measures are never added together. Every charge must be in one billing
currency. A charge with no amount in the chosen column makes its group's amount missing
(None), never zero, and is counted, so a partial total is never shown as a whole one.

Which charges are AI, and which cloud charges support AI, is defined once, in
total_cost_of_ai (ai_charges and charges_supporting_ai).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

import pandas as pd

from sunstone.metric_core.results import CostBasis
from sunstone.metric_core.total_cost_of_ai import ai_charges, charges_supporting_ai
from sunstone.metrics import NOT_REPORTED, exact_decimal_sum

UNTAGGED = "Untagged"  # a charge with no division, project or use case: its own row


class SpendScope(StrEnum):
    """Which charges count."""

    AI = "ai"  # AI seats and AI model usage: the AI services' charges
    AI_AND_SUPPORTING_CLOUD = "ai_and_supporting_cloud"  # plus cloud services that support AI
    ALL_CLOUD = "all_cloud"  # every charge on the bills


SCOPE_METRIC = {
    SpendScope.AI: "ai_spend",
    SpendScope.AI_AND_SUPPORTING_CLOUD: "cloud_supporting_ai_spend",
    SpendScope.ALL_CLOUD: "all_cloud_spend",
}


class SpendGrouping(StrEnum):
    """What to add spend up by."""

    PROVIDER = "provider"
    SERVICE = "service"
    DIVISION = "division"  # a team
    PROJECT = "project"
    USE_CASE = "use_case"


# The charge column (Sunstone's custom allocation columns, or FOCUS) each grouping reads.
GROUPING_COLUMN = {
    SpendGrouping.PROVIDER: "ServiceProviderName",
    SpendGrouping.SERVICE: "ServiceName",
    SpendGrouping.DIVISION: "division_id",
    SpendGrouping.PROJECT: "project_id",
    SpendGrouping.USE_CASE: "use_case_id",
}
ALLOCATION_GROUPINGS = (SpendGrouping.DIVISION, SpendGrouping.PROJECT, SpendGrouping.USE_CASE)


class Granularity(StrEnum):
    DAY = "day"
    WEEK = "week"  # ISO weeks, Monday to Sunday
    MONTH = "month"


@dataclass(frozen=True)
class AmountOfCharges:
    """The sum of one cost column over some charges."""

    amount: Decimal | None  # None when there are no charges or any lacks the amount
    charge_count: int
    charges_missing_amount: int


@dataclass(frozen=True)
class GroupSpend:
    group_id: str | None  # None for Untagged, or a service whose name was not reported
    group_name: str
    provider: str | None  # for services: who bills it
    spend: AmountOfCharges
    share_of_total: float | None  # the group's amount over the total in scope


@dataclass(frozen=True)
class SpendInTimeBucket:
    start: date
    end: date  # the first day after the bucket
    is_partial: bool  # the period starts or ends inside the bucket
    spend: AmountOfCharges


@dataclass(frozen=True)
class SpendChange:
    previous_start: date
    previous_end: date
    previous: AmountOfCharges
    change_amount: Decimal | None
    change_ratio: float | None  # None when the previous amount is missing, zero or negative


def charges_in_scope(charges: pd.DataFrame, scope: SpendScope) -> pd.DataFrame:
    """The charges that count for this scope."""
    if scope is SpendScope.ALL_CLOUD:
        return charges
    is_ai = ai_charges(charges)
    if scope is SpendScope.AI:
        return charges[is_ai]
    return charges[is_ai | charges_supporting_ai(charges)]


def charges_in_range(charges: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    """Charges whose charge period starts on or after start and before end (UTC)."""
    charge_start = charges["charge_period_start"]
    return charges[(charge_start >= pd.Timestamp(start)) & (charge_start < pd.Timestamp(end))]


def require_one_currency(charges: pd.DataFrame) -> str | None:
    """The charges' one billing currency (None when there are no charges)."""
    currencies = sorted(charges["BillingCurrency"].dropna().unique())
    if len(currencies) > 1:
        raise ValueError(
            f"The charges are in more than one billing currency ({', '.join(currencies)}); "
            "Sunstone has no agreed conversion, so it cannot add them."
        )
    return currencies[0] if currencies else None


def total_of(charges: pd.DataFrame, cost_basis: CostBasis) -> AmountOfCharges:
    """The exact sum of the cost basis column over the charges."""
    values = charges[cost_basis.value]
    missing = int(values.isna().sum())
    amount = None if missing or values.empty else exact_decimal_sum(values)
    return AmountOfCharges(
        amount=amount, charge_count=len(charges), charges_missing_amount=missing
    )


def share(part: Decimal | None, whole: Decimal | None) -> float | None:
    """part over whole, or None when either is missing or the whole is not above zero."""
    if part is None or whole is None or whole <= 0:
        return None
    return float(part / whole)


def spend_by_group(
    charges: pd.DataFrame,
    cost_basis: CostBasis,
    grouping: SpendGrouping,
    names: Mapping[str, str],
) -> list[GroupSpend]:
    """Spend per group, largest first; groups with a missing amount last.

    names maps a division, project or use case ID to its name; an ID without a name is shown as
    itself. Charges with no allocation are one Untagged group. Services are grouped by provider
    and FOCUS ServiceName.
    """
    require_one_currency(charges)
    whole = total_of(charges, cost_basis).amount
    column = GROUPING_COLUMN[grouping]
    keys = charges[column].where(charges[column].notna(), None)
    providers = charges["ServiceProviderName"]
    groups: list[GroupSpend] = []
    if grouping is SpendGrouping.SERVICE:
        grouped = charges.groupby([providers, keys.fillna(NOT_REPORTED)], dropna=False)
        for (provider, service), rows in grouped:
            spend = total_of(rows, cost_basis)
            groups.append(
                GroupSpend(
                    group_id=None if service == NOT_REPORTED else str(service),
                    group_name=str(service),
                    provider=str(provider),
                    spend=spend,
                    share_of_total=share(spend.amount, whole),
                )
            )
    else:
        for key, rows in charges.groupby(keys.fillna(UNTAGGED), dropna=False):
            is_untagged = grouping in ALLOCATION_GROUPINGS and key == UNTAGGED
            spend = total_of(rows, cost_basis)
            groups.append(
                GroupSpend(
                    group_id=None if is_untagged else str(key),
                    group_name=UNTAGGED if is_untagged else names.get(str(key), str(key)),
                    provider=None,
                    spend=spend,
                    share_of_total=share(spend.amount, whole),
                )
            )
    return sorted(
        groups,
        key=lambda group: (group.spend.amount is None, -(group.spend.amount or Decimal(0))),
    )


def time_buckets(
    start: date, end: date, granularity: Granularity
) -> list[tuple[date, date, bool]]:
    """The days, ISO weeks or calendar months from start up to end, each cut to the period:
    (bucket start, bucket end, whether it was cut)."""
    buckets = []
    bucket_start = start
    while bucket_start < end:
        if granularity is Granularity.DAY:
            full_start, full_end = bucket_start, bucket_start + timedelta(days=1)
        elif granularity is Granularity.WEEK:
            full_start = bucket_start - timedelta(days=bucket_start.weekday())
            full_end = full_start + timedelta(days=7)
        else:
            full_start = bucket_start.replace(day=1)
            full_end = first_day_of_next_month(full_start)
        bucket_end = min(full_end, end)
        is_partial = full_start < start or full_end > end
        buckets.append((bucket_start, bucket_end, is_partial))
        bucket_start = bucket_end
    return buckets


def spend_by_time(
    charges: pd.DataFrame,
    cost_basis: CostBasis,
    granularity: Granularity,
    start: date,
    end: date,
) -> list[SpendInTimeBucket]:
    """Spend per day, ISO week or month from start up to end. A bucket with no charges has no
    amount (None) and a charge count of zero: no charge was loaded for it."""
    require_one_currency(charges)
    return [
        SpendInTimeBucket(
            start=bucket_start,
            end=bucket_end,
            is_partial=is_partial,
            spend=total_of(charges_in_range(charges, bucket_start, bucket_end), cost_basis),
        )
        for bucket_start, bucket_end, is_partial in time_buckets(start, end, granularity)
    ]


def first_day_of_next_month(day: date) -> date:
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def previous_period(start: date, end: date) -> tuple[date, date]:
    """The period of the same length just before: the same number of calendar months when the
    period is whole months, otherwise the same number of days."""
    if start.day == 1 and end.day == 1:
        months = (end.year - start.year) * 12 + end.month - start.month
        month_index = start.year * 12 + start.month - 1 - months
        return date(month_index // 12, month_index % 12 + 1, 1), start
    return start - (end - start), start


def change_against_previous_period(
    charges: pd.DataFrame, cost_basis: CostBasis, start: date, end: date
) -> SpendChange:
    """Spend in the period against the previous period of the same length."""
    previous_start, previous_end = previous_period(start, end)
    current = total_of(charges_in_range(charges, start, end), cost_basis)
    previous = total_of(charges_in_range(charges, previous_start, previous_end), cost_basis)
    change_amount = (
        None
        if current.amount is None or previous.amount is None
        else current.amount - previous.amount
    )
    return SpendChange(
        previous_start=previous_start,
        previous_end=previous_end,
        previous=previous,
        change_amount=change_amount,
        change_ratio=share(change_amount, previous.amount),
    )
