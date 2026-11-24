"""Every Sunstone metric, defined once. The dashboard and reports call these; they never
recalculate a metric themselves.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC
from decimal import Decimal, localcontext
from typing import Any

ZERO = Decimal("0")
NOT_REPORTED = "Not reported"  # shown when a charge has no ServiceName


def _d(value: Decimal | int | float | str) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def cost_per_successful_outcome(
    total_cost_amount: Decimal | int | float | str,
    successful_outcomes: int,
) -> Decimal | None:
    """All consumed cost stays in the numerator, including failed attempts."""
    if successful_outcomes <= 0:
        return None
    return _d(total_cost_amount) / Decimal(successful_outcomes)


def capacity_hours_released(
    baseline_minutes_per_task: Decimal | int | float | str,
    assisted_minutes_per_task: Decimal | int | float | str,
    task_volume: int = 1,
) -> Decimal:
    """Operational capacity released; this is not cash savings."""
    if task_volume < 0:
        raise ValueError("task_volume cannot be negative")
    delta_minutes = _d(baseline_minutes_per_task) - _d(assisted_minutes_per_task)
    return (delta_minutes * Decimal(task_volume)) / Decimal(60)


def capacity_value(
    capacity_hours: Decimal | int | float | str,
    loaded_hourly_rate: Decimal | int | float | str,
) -> Decimal:
    """Economic capacity value, normally CALCULATED/BENCHMARK rather than FINANCIAL."""
    return _d(capacity_hours) * _d(loaded_hourly_rate)


def roi(
    realized_value: Decimal | int | float | str,
    total_cost_amount: Decimal | int | float | str,
) -> Decimal | None:
    """ROI based on realized value. Modeled scenarios should be labeled MODELED upstream."""
    cost = _d(total_cost_amount)
    if cost == 0:
        return None
    return (_d(realized_value) - cost) / cost


def expected_loss(
    probability: Decimal | int | float | str,
    impact: Decimal | int | float | str,
) -> Decimal:
    p = _d(probability)
    if p < 0 or p > 1:
        raise ValueError("probability must be between 0 and 1")
    return p * _d(impact)


def risk_adjusted_net_value(
    realized_value: Decimal | int | float | str,
    total_cost_amount: Decimal | int | float | str,
    expected_loss_avoided: Decimal | int | float | str = ZERO,
    expected_incremental_loss: Decimal | int | float | str = ZERO,
) -> Decimal:
    """Economic arithmetic only; risk-appetite/prohibited-risk gates remain separate."""
    return (
        _d(realized_value)
        + _d(expected_loss_avoided)
        - _d(total_cost_amount)
        - _d(expected_incremental_loss)
    )


# --------------------------------------------------------------------------------------------
# Provider billing metrics
#
# These take FOCUS charge rows as the dashboard reads them: dicts with snake_case FOCUS
# columns (billing_currency, billed_cost, effective_cost, list_cost, service_name,
# charge_period_start) plus "provider" (AWS or Google Cloud). Amounts arrive as text or
# Decimal and are summed exactly with Decimal. Every metric refuses rows in more than one
# BillingCurrency, because amounts in different currencies must never be added together.
# A metric over no amounts is None ("not available"), never 0: missing billing data does not
# mean zero cost. Credits and refunds are negative and stay negative.
# --------------------------------------------------------------------------------------------


def decimal_value(value: Any) -> Decimal | None:
    """One amount or quantity as an exact Decimal; None when it is blank or missing."""
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
    except ArithmeticError as exc:
        raise ValueError(f"Invalid numeric value: {value}") from exc
    if not number.is_finite():
        raise ValueError("A financial/usage value is not finite")
    return number


def exact_decimal_sum(values: Iterable[Any]) -> Decimal | None:
    """The exact sum of the non-blank values, or None when there are none.

    The Decimal precision is raised to fit every digit, so long provider amounts (such as
    0.01234567890123456789) are never rounded.
    """
    numbers = [value for raw in values if (value := decimal_value(raw)) is not None]
    if not numbers:
        return None
    with localcontext() as context:
        context.prec = max(
            28,
            max(max(0, n.adjusted() + 1) for n in numbers)
            + max(max(0, -int(n.as_tuple().exponent)) for n in numbers)
            + len(str(len(numbers)))
            + 1,
        )
        return sum(numbers, Decimal(0))


def _require_one_currency(rows: list[dict]) -> None:
    currencies = {row["billing_currency"] for row in rows}
    if len(currencies) > 1:
        raise ValueError(f"Rows mix billing currencies {sorted(currencies)}; total one at a time.")


def billed_cost_total(rows: list[dict]) -> Decimal | None:
    """Total billed cost: the sum of BilledCost over the charges, in one currency.

    Cost type: billed cost, what appears on the invoice after credits and discounts. It is
    the figure to reconcile with the provider's console for a billing period.
    """
    _require_one_currency(rows)
    return exact_decimal_sum(row.get("billed_cost") for row in rows)


def effective_cost_total(rows: list[dict]) -> Decimal | None:
    """Total effective cost: the sum of EffectiveCost over the charges, in one currency.

    Cost type: effective cost, after discounts and with up-front commitments spread over the
    period they cover. It is the fairest basis for comparing what workloads really cost.
    """
    _require_one_currency(rows)
    return exact_decimal_sum(row.get("effective_cost") for row in rows)


def list_cost_total(rows: list[dict]) -> Decimal | None:
    """Total list cost: the sum of ListCost over the charges, in one currency.

    Cost type: list cost, the public on-demand price before any discount. Comparing it with
    billed or effective cost shows how much discounts and commitments are saving.
    """
    _require_one_currency(rows)
    return exact_decimal_sum(row.get("list_cost") for row in rows)


def cost_by_provider(rows: list[dict]) -> list[dict]:
    """Billed cost, effective cost and record count per provider, in one currency.

    Formula: billed_cost_total and effective_cost_total of each provider's charges. Splitting
    by provider shows where cloud spend goes when AWS and Google Cloud are viewed together.
    """
    _require_one_currency(rows)
    totals = []
    for provider in sorted({row["provider"] for row in rows}):
        group = [row for row in rows if row["provider"] == provider]
        totals.append(
            {
                "Provider": provider,
                "Billed cost": billed_cost_total(group),
                "Effective cost": effective_cost_total(group),
                "Records": len(group),
            }
        )
    return totals


def cost_by_provider_and_service(rows: list[dict]) -> list[dict]:
    """Billed cost, effective cost and record count per provider and ServiceName, in one currency.

    Formula: billed_cost_total and effective_cost_total of each (provider, service) group.
    Charges with no ServiceName are grouped as "Not reported". Service-level totals are where
    FinOps starts looking for the biggest costs, such as AI services.
    """
    _require_one_currency(rows)
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        key = (row["provider"], row.get("service_name") or NOT_REPORTED)
        groups.setdefault(key, []).append(row)
    return [
        {
            "Provider": provider,
            "Service": service,
            "Billed cost": billed_cost_total(group),
            "Effective cost": effective_cost_total(group),
            "Records": len(group),
        }
        for (provider, service), group in sorted(groups.items())
    ]


def daily_billed_and_effective_cost(rows: list[dict]) -> list[dict]:
    """Billed and effective cost per day of ChargePeriodStart (UTC date), in one currency.

    Formula: billed_cost_total and effective_cost_total of each day's charges, oldest first.
    The two lines differ when up-front commitments are spread over time.
    """
    _require_one_currency(rows)
    days: dict[str, list[dict]] = {}
    for row in rows:
        day = str(row.get("charge_period_start"))[:10]  # the YYYY-MM-DD part of the timestamp
        days.setdefault(day, []).append(row)
    return [
        {
            "Date": day,
            "Billed cost": billed_cost_total(group),
            "Effective cost": effective_cost_total(group),
        }
        for day, group in sorted(days.items())
    ]


def effective_cost_by_service(rows: list[dict]) -> list[dict]:
    """Effective cost per ServiceName, across providers, in one currency.

    Formula: effective_cost_total of each service's charges. Charges with no ServiceName are
    grouped as "Not reported".
    """
    _require_one_currency(rows)
    services: dict[str, list[dict]] = {}
    for row in rows:
        services.setdefault(row.get("service_name") or NOT_REPORTED, []).append(row)
    return [
        {"Service": service, "Effective cost": effective_cost_total(group)}
        for service, group in sorted(services.items())
    ]


# FOCUS ChargeCategory for charges from consuming resources, such as tokens or storage.
# The other categories are Purchase, Tax, Credit and Adjustment.
CHARGE_CATEGORY_USAGE = "Usage"


def cost_by_charge_category(rows: list[dict]) -> list[dict]:
    """Billed cost, effective cost and record count per provider and ChargeCategory, in one currency.

    Formula: billed_cost_total and effective_cost_total of each (provider, ChargeCategory)
    group. FOCUS ChargeCategory says what kind of charge a row is: Usage, Purchase, Tax,
    Credit (money given back, as negative amounts) or Adjustment. Splitting by it shows how
    much credits offset usage: a bill near zero can hide real usage cost that credits cover,
    and credits run out.
    """
    _require_one_currency(rows)
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        key = (row["provider"], row.get("charge_category") or NOT_REPORTED)
        groups.setdefault(key, []).append(row)
    return [
        {
            "Provider": provider,
            "Charge category": charge_category,
            "Billed cost": billed_cost_total(group),
            "Effective cost": effective_cost_total(group),
            "Records": len(group),
        }
        for (provider, charge_category), group in sorted(groups.items())
    ]


def usage_cost_by_service(rows: list[dict]) -> list[dict]:
    """Effective cost and list cost of Usage charges per provider and ServiceName, in one currency.

    Formula: effective_cost_total and list_cost_total of the rows whose ChargeCategory is
    Usage. In FOCUS, credits are separate Credit rows, so leaving them out gives what each
    service's usage costs before credits: the figure to watch for AI services, because it is
    what they will cost once credits run out.

    Caveat: Google Cloud records free-tier discounts as separate negative Usage rows (for
    example "E2 Instance Ram running with free tier discount"), not as Credit rows, so its
    usage here is already after those discounts. Negative Usage rows are kept, not guessed
    away, because they can also be genuine corrections.
    """
    _require_one_currency(rows)
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if row.get("charge_category") == CHARGE_CATEGORY_USAGE:
            key = (row["provider"], row.get("service_name") or NOT_REPORTED)
            groups.setdefault(key, []).append(row)
    return [
        {
            "Provider": provider,
            "Service": service,
            "Effective cost": effective_cost_total(group),
            "List cost": list_cost_total(group),
            "Records": len(group),
        }
        for (provider, service), group in sorted(groups.items())
    ]


# --------------------------------------------------------------------------------------------
# Provider-reported usage metrics
#
# Hourly rows from sunstone.provider_usage_metric, such as Amazon Bedrock's CloudWatch
# metrics: dicts with region_id, model_id, metric_name, metric_unit, period_start and
# metric_value. They are measured usage (calls and tokens), not costs, and independent of the
# bill, so they can check the bill's ConsumedQuantity. Calls and tokens are different units
# and are never added together: each metric keeps its own column.
# --------------------------------------------------------------------------------------------

# Each Bedrock CloudWatch metric, with the column it is shown under.
USAGE_METRIC_LABELS = {
    "Invocations": "Calls",
    "InputTokenCount": "Input tokens",
    "OutputTokenCount": "Output tokens",
    "CacheReadInputTokenCount": "Cache read tokens",
    "CacheWriteInputTokenCount": "Cache write tokens",
    "InvocationClientErrors": "Client errors",
    "InvocationServerErrors": "Server errors",
    "InvocationThrottles": "Throttled calls",
}


def usage_metric_totals_by_model(rows: list[dict]) -> list[dict]:
    """The total of each provider-reported usage metric per region and model.

    Formula: the sum of metric_value over all hours of each (region_id, model_id,
    metric_name). Not a cost: these are calls and tokens as the provider's monitoring counted
    them. A metric with no data for a model is None ("not reported"), not 0.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        groups.setdefault((row["region_id"], row["model_id"]), []).append(row)
    return [
        {
            "Region": region_id,
            "Model": model_id,
            **{
                label: exact_decimal_sum(
                    row["metric_value"] for row in group if row["metric_name"] == metric_name
                )
                for metric_name, label in USAGE_METRIC_LABELS.items()
            },
        }
        for (region_id, model_id), group in sorted(groups.items())
    ]


def daily_usage_metric(rows: list[dict], model_id: str, metric_name: str) -> list[dict]:
    """One provider-reported usage metric for one model, per UTC day.

    Formula: the sum of metric_value over each day's hours, oldest day first.
    """
    days: dict[str, list[Any]] = {}
    for row in rows:
        if row["model_id"] == model_id and row["metric_name"] == metric_name:
            day = row["period_start"].astimezone(UTC).date().isoformat()
            days.setdefault(day, []).append(row["metric_value"])
    return [
        {"Date": day, "Value": exact_decimal_sum(values)} for day, values in sorted(days.items())
    ]


# --------------------------------------------------------------------------------------------
# AI and cloud spend from real provider charges
# --------------------------------------------------------------------------------------------

# The two cost bases the AI value explorer offers for real charges.
COST_BASIS_USAGE_BEFORE_CREDITS = "Usage before credits"
COST_BASIS_BILLED = "Billed cost"


def ai_and_cloud_spend_by_group(
    rows: list[dict], group_of: Callable[[dict], str], cost_basis: str
) -> list[dict]:
    """AI spend and other cloud spend per group, in one currency.

    Formula, per group (group_of(row) names each charge's group):
    - Billed cost: billed_cost_total of every charge, credits included: what is paid.
    - Usage before credits: effective_cost_total of the Usage charges only. Credits are
      separate Credit rows in FOCUS, so leaving them out gives what the usage costs without
      credits, which is what AI will cost once credits run out.
    A charge is AI spend when sunstone.ai_services.is_ai_service counts its ServiceCategory or
    ServiceName as AI; every other charge is other cloud spend. A group with no amounts of a
    kind gets None ("not reported"), not 0.
    """
    from sunstone.ai_services import is_ai_service

    _require_one_currency(rows)
    if cost_basis == COST_BASIS_USAGE_BEFORE_CREDITS:
        rows = [row for row in rows if row.get("charge_category") == CHARGE_CATEGORY_USAGE]
        total = effective_cost_total
    elif cost_basis == COST_BASIS_BILLED:
        total = billed_cost_total
    else:
        raise ValueError(f"Unknown cost basis {cost_basis!r}")
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(group_of(row), []).append(row)
    result = []
    for group, group_rows in sorted(groups.items()):
        is_ai = [
            is_ai_service(row.get("service_category"), row.get("service_name"))
            for row in group_rows
        ]
        result.append(
            {
                "Group": group,
                "AI spend": total([row for row, ai in zip(group_rows, is_ai, strict=True) if ai]),
                "Other cloud spend": total(
                    [row for row, ai in zip(group_rows, is_ai, strict=True) if not ai]
                ),
                "Records": len(group_rows),
            }
        )
    return result


# --------------------------------------------------------------------------------------------
# Allocation coverage
#
# Rows from sunstone.v_cost_allocated (cost_allocation.read_allocated_charges): each charge
# with provider_name, charge_category, billed_cost, effective_cost, billing_currency,
# allocation_method (tag, rule or untagged) and is_shared_platform.
# --------------------------------------------------------------------------------------------

ALLOCATION_METHOD_LABELS = {
    "tag": "Allocated by tag",
    "rule": "Allocated by rule",
    "untagged": "Untagged",
}
ALL_PROVIDERS = "All providers"


def allocation_coverage(rows: list[dict], cost_basis: str) -> list[dict]:
    """How much spend is allocated to a division, by tag or by rule, and how much is Untagged.

    Allocation coverage is a FinOps data-quality figure: spend by division can be trusted
    only as far as spend is allocated. Formula, per provider and for all providers: the cost
    allocated by tag, by rule and left Untagged, each also as a share of the total. Shared
    platform cost (rule-allocated tooling that serves the whole company) is shown separately
    as part of the rule-allocated cost.

    Cost type: cost_basis is COST_BASIS_BILLED (billed cost, as invoiced after credits) or
    COST_BASIS_USAGE_BEFORE_CREDITS (effective cost of Usage charges).

    Shares are None (not meaningful) unless the total is positive and every part is zero or
    more. A share of a total that credits have netted to nearly nothing, or of parts that
    include negative amounts (credits, or Google Cloud's free-tier discounts recorded as
    negative Usage rows), can come out at thousands of percent, which says nothing.
    """
    _require_one_currency(rows)
    if cost_basis == COST_BASIS_USAGE_BEFORE_CREDITS:
        rows = [row for row in rows if row.get("charge_category") == CHARGE_CATEGORY_USAGE]
        total = effective_cost_total
    elif cost_basis == COST_BASIS_BILLED:
        total = billed_cost_total
    else:
        raise ValueError(f"Unknown cost basis {cost_basis!r}")

    groups = {ALL_PROVIDERS: rows}
    for row in rows:
        groups.setdefault(row["provider_name"], []).append(row)
    result = []
    for provider in [ALL_PROVIDERS, *sorted(name for name in groups if name != ALL_PROVIDERS)]:
        group = groups[provider]
        group_total = total(group) or ZERO
        coverage = {"Provider": provider, "Total": group_total}
        amounts = {
            label: total([row for row in group if row["allocation_method"] == method]) or ZERO
            for method, label in ALLOCATION_METHOD_LABELS.items()
        }
        shares_are_meaningful = group_total > ZERO and all(
            amount >= ZERO for amount in amounts.values()
        )
        for label, amount in amounts.items():
            coverage[label] = amount
            coverage[f"{label} share"] = amount / group_total if shares_are_meaningful else None
        coverage["Shared platform (part of rule)"] = (
            total([row for row in group if row["is_shared_platform"]]) or ZERO
        )
        coverage["Records"] = len(group)
        result.append(coverage)
    return result
