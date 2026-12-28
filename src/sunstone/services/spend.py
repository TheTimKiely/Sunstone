"""Spend services: what did we spend, and where; how is spend moving."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime

import pandas as pd
from pydantic import BaseModel, Field

from sunstone.billing_status import PROVISIONAL_STATUSES, ChargeSummary, billing_month_status
from sunstone.data_access.sunstone_data import SunstoneData
from sunstone.local_time import local_today
from sunstone.metric_core import spend, value_calculations
from sunstone.metric_core.results import (
    Assumption,
    CostBasis,
    DecimalText,
    Period,
    SunstoneResult,
    decimal_text,
)
from sunstone.metric_core.spend import Granularity, SpendGrouping, SpendScope
from sunstone.services.input_errors import InputNotUnderstoodError, choose_option
from sunstone.services.next_steps import ResultFacts
from sunstone.services.periods import (
    last_full_month,
    last_full_months,
    make_period,
    period_as_input,
    resolve_period,
)
from sunstone.services.result_envelope import result_of
from sunstone.services.service_call_log import logged_service_call

logger = logging.getLogger(__name__)

DEFAULT_TREND_MONTHS = 6
GROUP_BY_MODEL = "model"
SHARE_DECIMALS = 1  # shares and changes are percentages rounded to 0.1

SCOPE_IN_WORDS = {
    SpendScope.AI: "AI services: AI seats and AI model usage",
    SpendScope.AI_AND_SUPPORTING_CLOUD: "AI services plus the cloud services that support them",
    SpendScope.ALL_CLOUD: "every charge on the bills",
}
COST_BASIS_IN_WORDS = {
    CostBasis.LIST_COST: "ListCost: the public price, before any discount",
    CostBasis.CONTRACTED_COST: "ContractedCost: the negotiated price, before commitment discounts",
    CostBasis.BILLED_COST: "BilledCost: what the invoice shows",
    CostBasis.EFFECTIVE_COST: "EffectiveCost: after discounts, commitments spread over their term",
}


class SpendGroupRow(BaseModel):
    group: str = Field(description="The provider, service, team, project or use case.")
    group_id: str | None = Field(description="Its ID; none for Untagged.")
    provider: str | None = Field(default=None, description="For services: who bills it.")
    amount: DecimalText | None = Field(description="None when a charge lacks the cost column.")
    share_of_total_percent: float | None
    charges: int
    charges_missing_amount: int


class SpendSummary(BaseModel):
    scope: str
    group_by: str
    currency: str | None
    total: DecimalText | None
    charges: int
    previous_period: Period
    previous_total: DecimalText | None
    change: DecimalText | None
    change_percent: float | None
    rows: list[SpendGroupRow]


class SpendTrendRow(BaseModel):
    start: date
    end: date = Field(description="The first day after the bucket.")
    label: str
    amount: DecimalText | None = Field(description="None when no charge is loaded for it.")
    charges: int
    is_partial: bool = Field(
        description="The period starts or ends inside this day, week or month."
    )


class SpendTrend(BaseModel):
    scope: str
    granularity: str
    currency: str | None
    total: DecimalText | None
    previous_period: Period
    previous_total: DecimalText | None
    change: DecimalText | None
    change_percent: float | None
    rows: list[SpendTrendRow]


def _percent(ratio: float | None) -> float | None:
    return None if ratio is None else round(ratio * 100, SHARE_DECIMALS)


def _today(today: date | None) -> date:
    return today or local_today()


def _ai_period_start_of(data: SunstoneData) -> Callable[[], date]:
    """Reads the AI period's first day from the company's tables, only when called."""

    def read() -> date:
        return value_calculations.ai_period_start(data.company_tables()).date()

    return read


def _spend_caveats(
    data: SunstoneData,
    charges_in_period: pd.DataFrame,
    period: Period,
    cost_basis: CostBasis,
    now: datetime,
) -> list[str]:
    """Provisional months, real against synthetic charges, missing amounts, and data that
    stops before the period ends."""
    caveats = []
    if charges_in_period.empty:
        return [f"No charges in scope are loaded for {period.label}."]
    months_in_period = set(charges_in_period["billing_period"])
    provisional = []
    months = data.billing_months()
    for month in months[months["billing_period"].isin(months_in_period)].itertuples(index=False):
        status = billing_month_status(
            ChargeSummary(
                row_count=int(month.row_count),
                invoiced_row_count=int(month.invoiced_row_count),
                billing_period_end=month.billing_period_end,
                data_through=month.data_through,
                charge_days=frozenset(),
                billed_cost_by_currency={},
            ),
            now,
        )
        if status in PROVISIONAL_STATUSES:
            provisional.append(f"{month.ServiceProviderName} {month.billing_period}")
    if provisional:
        caveats.append(
            "Provisional: no invoice is recorded yet for "
            + ", ".join(sorted(provisional))
            + ", so the provider can still add or correct charges."
        )
    synthetic = charges_in_period["is_example_company"].astype(bool)
    if synthetic.all():
        caveats.append("All of these charges are the example company's synthetic bill.")
    elif synthetic.any():
        real_providers = sorted(set(charges_in_period.loc[~synthetic, "ServiceProviderName"]))
        caveats.append(
            f"{int(synthetic.sum())} of {len(synthetic)} charges are the example company's "
            f"synthetic bill; the other {int((~synthetic).sum())} are real charges loaded from "
            f"{', '.join(real_providers)} exports."
        )
    missing = int(charges_in_period[cost_basis.value].isna().sum())
    if missing:
        caveats.append(
            f"{missing} charges have no {cost_basis.value}, so totals that include them are "
            "missing rather than understated. Try cost_basis BilledCost or EffectiveCost."
        )
    latest_charge = charges_in_period["charge_period_start"].max()
    if pd.Timestamp(period.end) - latest_charge > pd.Timedelta(days=2):
        caveats.append(
            f"Charges are loaded only through {latest_charge:%Y-%m-%d}, before the period ends."
        )
    return caveats


def _assumptions(scope: SpendScope, cost_basis: CostBasis) -> list[Assumption]:
    return [
        Assumption(statement="Which charges count", value=SCOPE_IN_WORDS[scope]),
        Assumption(statement="Cost basis", value=COST_BASIS_IN_WORDS[cost_basis]),
        Assumption(
            statement="AI services are",
            value='ServiceCategory "AI and Machine Learning", or a ServiceName containing '
            "Amazon Bedrock or Vertex AI",
        ),
        Assumption(
            statement="Periods",
            value="The UTC days providers bill, by ChargePeriodStart; the start day is included, "
            "the end day is not",
        ),
        Assumption(
            statement="Precision",
            value="Amounts are exact sums, never rounded; percentages are rounded to 0.1",
        ),
    ]


@logged_service_call
def summarize_spend(
    period: str | None = None,
    group_by: str = SpendGrouping.PROVIDER,
    cost_basis: str = CostBasis.EFFECTIVE_COST,
    scope: str = SpendScope.AI,
    *,
    data: SunstoneData,
    today: date | None = None,
) -> SunstoneResult[SpendSummary]:
    """What we spent, and where: spend per provider, service, team, project or use case, with
    each group's share and the change against the previous period of the same length."""
    if str(group_by) == GROUP_BY_MODEL:
        raise InputNotUnderstoodError(
            "The bills cannot be grouped by model: providers bill AI per service (such as "
            "Amazon Bedrock), not per model. Spend by model is planned (get_token_usage). Try "
            "group_by='service' to see each AI service."
        )
    grouping = choose_option(SpendGrouping, group_by, "way to group spend", "group_by='provider'")
    basis = choose_option(CostBasis, cost_basis, "FOCUS cost column", "cost_basis='EffectiveCost'")
    spend_scope = choose_option(SpendScope, scope, "spend scope", "scope='ai'")
    today = _today(today)
    resolved = resolve_period(
        period,
        default=last_full_month(today),
        today=today,
        ai_period_start=_ai_period_start_of(data),
    )
    snapshot = data.snapshot()
    in_scope = spend.charges_in_scope(data.charges(), spend_scope)
    in_period = spend.charges_in_range(in_scope, resolved.start, resolved.end)
    currency = spend.require_one_currency(in_period)
    names = data.group_names()
    groups = spend.spend_by_group(
        in_period, basis, grouping, dict(zip(names["id"], names["name"], strict=True))
    )
    total = spend.total_of(in_period, basis)
    change = spend.change_against_previous_period(in_scope, basis, resolved.start, resolved.end)
    previous = make_period(change.previous_start, change.previous_end)
    answer = SpendSummary(
        scope=spend_scope.value,
        group_by=grouping.value,
        currency=currency,
        total=decimal_text(total.amount),
        charges=total.charge_count,
        previous_period=previous,
        previous_total=decimal_text(change.previous.amount),
        change=decimal_text(change.change_amount),
        change_percent=_percent(change.change_ratio),
        rows=[
            SpendGroupRow(
                group=group.group_name,
                group_id=group.group_id,
                provider=group.provider,
                amount=decimal_text(group.spend.amount),
                share_of_total_percent=_percent(group.share_of_total),
                charges=group.spend.charge_count,
                charges_missing_amount=group.spend.charges_missing_amount,
            )
            for group in groups
        ],
    )
    caveats = _spend_caveats(data, in_period, resolved, basis, datetime.now(UTC))
    untagged = [row for row in answer.rows if row.group_id is None and row.group == spend.UNTAGGED]
    if untagged:
        caveats.append(
            f"Untagged spend ({untagged[0].amount} {currency}, "
            f"{untagged[0].share_of_total_percent}% of the total) has no tag or allocation rule; "
            "it is shown as its own row, not spread over the groups."
        )
    return result_of(
        "summarize_spend",
        inputs={
            "period": [resolved.start.isoformat(), resolved.end.isoformat()],
            "group_by": grouping.value,
            "cost_basis": basis.value,
            "scope": spend_scope.value,
        },
        snapshot=snapshot,
        answer=answer,
        unit=currency or "USD",
        period=resolved,
        cost_basis=basis,
        assumptions=_assumptions(spend_scope, basis),
        caveats=caveats,
        facts=ResultFacts(
            service="summarize_spend",
            period=period_as_input(resolved),
            spend_change_ratio=change.change_ratio,
            main_metric=spend.SCOPE_METRIC[spend_scope],
        ),
    )


def _bucket_label(start: date, end: date, granularity: Granularity) -> str:
    if granularity is Granularity.MONTH:
        return f"{start:%B %Y}"
    if granularity is Granularity.WEEK:
        year, week, _ = start.isocalendar()
        return f"{year}-W{week:02d}"
    return start.isoformat()


@logged_service_call
def get_spend_trend(
    period: str | None = None,
    granularity: str = Granularity.MONTH,
    cost_basis: str = CostBasis.EFFECTIVE_COST,
    scope: str = SpendScope.AI,
    *,
    data: SunstoneData,
    today: date | None = None,
) -> SunstoneResult[SpendTrend]:
    """How spend is moving: one amount per day, ISO week or month, and the change against the
    previous period of the same length."""
    step = choose_option(Granularity, granularity, "granularity", "granularity='month'")
    basis = choose_option(CostBasis, cost_basis, "FOCUS cost column", "cost_basis='EffectiveCost'")
    spend_scope = choose_option(SpendScope, scope, "spend scope", "scope='ai'")
    today = _today(today)
    resolved = resolve_period(
        period,
        default=last_full_months(today, DEFAULT_TREND_MONTHS),
        today=today,
        ai_period_start=_ai_period_start_of(data),
    )
    snapshot = data.snapshot()
    in_scope = spend.charges_in_scope(data.charges(), spend_scope)
    in_period = spend.charges_in_range(in_scope, resolved.start, resolved.end)
    currency = spend.require_one_currency(in_period)
    buckets = spend.spend_by_time(in_period, basis, step, resolved.start, resolved.end)
    total = spend.total_of(in_period, basis)
    change = spend.change_against_previous_period(in_scope, basis, resolved.start, resolved.end)
    answer = SpendTrend(
        scope=spend_scope.value,
        granularity=step.value,
        currency=currency,
        total=decimal_text(total.amount),
        previous_period=make_period(change.previous_start, change.previous_end),
        previous_total=decimal_text(change.previous.amount),
        change=decimal_text(change.change_amount),
        change_percent=_percent(change.change_ratio),
        rows=[
            SpendTrendRow(
                start=bucket.start,
                end=bucket.end,
                label=_bucket_label(bucket.start, bucket.end, step),
                amount=decimal_text(bucket.spend.amount),
                charges=bucket.spend.charge_count,
                is_partial=bucket.is_partial,
            )
            for bucket in buckets
        ],
    )
    caveats = _spend_caveats(data, in_period, resolved, basis, datetime.now(UTC))
    empty = [row.label for row in answer.rows if row.charges == 0]
    if empty and not in_period.empty:
        caveats.append(
            f"No charges are loaded for {len(empty)} of the {len(answer.rows)} {step.value}s "
            f"(such as {empty[0]}): their amount is shown as missing, not zero."
        )
    if any(row.is_partial for row in answer.rows):
        caveats.append(
            f"The first or last {step.value} is cut by the period, so it covers fewer days."
        )
    return result_of(
        "get_spend_trend",
        inputs={
            "period": [resolved.start.isoformat(), resolved.end.isoformat()],
            "granularity": step.value,
            "cost_basis": basis.value,
            "scope": spend_scope.value,
        },
        snapshot=snapshot,
        answer=answer,
        unit=currency or "USD",
        period=resolved,
        cost_basis=basis,
        assumptions=_assumptions(spend_scope, basis),
        caveats=caveats,
        facts=ResultFacts(
            service="get_spend_trend",
            period=period_as_input(resolved),
            spend_change_ratio=change.change_ratio,
            main_metric="spend_change",
        ),
    )
