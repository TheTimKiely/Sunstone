"""The company's cloud and AI bill for a week, one charge per day per line, in the FOCUS layout.

Three kinds of charge:
- Cloud usage (AWS and Google Cloud): each project's daily cost per service, growing about 1% a
  month, with day-to-day noise, and lower at weekends for compute and analytics (parameters.toml,
  [cloud_bill]; the factors are normalized so a week costs the same as without them). About a
  tenth of the charges carry no tags, as on a real bill.
- AI usage (the AI vendor's Model API): each day's charges are the exact sum of that day's AI
  requests, by division, model, and input or output tokens, so the bill and the usage log always
  reconcile.
- AI seats: a monthly purchase per employee, billed on the first of each month from the start of
  the AI period.
- Cloud services that support AI (AWS): from the start of the AI period, a search index and logs
  the use cases need around the model, each charge tagged with its use case (parameters.toml,
  [cloud_supporting_ai]). They draw from their own random stream, so the other charges are the
  same as without them.

Charges are written in the week of their day; a seat charge in the week of the first of the month.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

import pandas as pd

from sunstone.company_simulation.company import (
    AI_SEAT_MONTHLY_PRICE_USD_BY_DIVISION,
    AI_VENDOR_NAME,
    CLOUD_MONTHLY_GROWTH_RATE,
    CLOUD_SERVICE_LINES,
    CLOUD_USAGE_WEIGHT_BY_PROJECT,
    EMPLOYEES,
    MICRO_USD_PER_USD,
    PROJECT_BY_DIVISION,
    PROJECTS,
    UNTAGGED_CLOUD_CHARGE_SHARE,
)
from sunstone.company_simulation.context import WeekContext, time_text
from sunstone.company_simulation.use_cases import USE_CASE_BY_ID, USE_CASES

DAILY_COST_SPREAD = 0.15  # lognormal sigma of a day's cost around its expected cost
AI_SERVICE_CATEGORY = "AI and Machine Learning"
BILLING_CURRENCY = "USD"
WEEKEND_DAYS = (5, 6)
DAYS_PER_WEEK = 7
COLUMNS = (
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "BillingPeriodStart",
    "ServiceProviderName",
    "ServiceCategory",
    "ServiceName",
    "ChargeCategory",
    "ChargeDescription",
    "ConsumedQuantity",
    "ConsumedUnit",
    "BilledCost",
    "EffectiveCost",
    "BillingCurrency",
    "Tags",
)
# The cloud services that support AI, as (provider, FOCUS ServiceCategory, ServiceName,
# ChargeDescription, ConsumedUnit).
SEARCH_INDEX_LINE = (
    "AWS",
    "Analytics",
    "Amazon OpenSearch Service",
    "Search index of past answers, one instance",
    "Hours",
)
LOGS_LINE = (
    "AWS",
    "Management and Governance",
    "Amazon CloudWatch",
    "Logs of AI requests, data ingested",
    "GB",
)
HOURS_PER_DAY = 24  # the search index is one instance, running all day, every day
LOG_INGESTION_USD_PER_GB = 0.50  # AWS's public price for ingesting CloudWatch logs


def focus_tags(**labels: str) -> str:
    return json.dumps(labels, separators=(",", ":"))


def simulate_bill(context: WeekContext) -> None:
    _cloud_usage_charges(context)
    _ai_usage_charges(context)
    _ai_seat_charges(context)
    _cloud_charges_supporting_ai(context)


def _charge(
    record_key: str,
    day_start: pd.Timestamp,
    day_end: pd.Timestamp,
    provider: str,
    category: str,
    service: str,
    charge_category: str,
    description: str,
    quantity: float,
    unit: str,
    cost: float,
    tags: str,
) -> dict[str, Any]:
    """One FOCUS charge row. The generated bill has no discounts or credits, so effective cost
    equals billed cost. record_key identifies the charge within the bill and is not written."""
    return {
        "record_key": record_key,
        "ChargePeriodStart": time_text(day_start),
        "ChargePeriodEnd": time_text(day_end),
        "BillingPeriodStart": time_text(day_start.to_period("M").start_time),
        "ServiceProviderName": provider,
        "ServiceCategory": category,
        "ServiceName": service,
        "ChargeCategory": charge_category,
        "ChargeDescription": description,
        "ConsumedQuantity": quantity,
        "ConsumedUnit": unit,
        "BilledCost": cost,
        "EffectiveCost": cost,
        "BillingCurrency": BILLING_CURRENCY,
        "Tags": tags,
    }


def _weekday_multiplier(context: WeekContext, category: str, day: pd.Timestamp) -> float:
    """A day's cost relative to the week's average day, for this service category."""
    weekend = context.parameters.cloud_bill.weekend_factor_by_service_category.get(category, 1.0)
    average_day = (DAYS_PER_WEEK - len(WEEKEND_DAYS) + len(WEEKEND_DAYS) * weekend) / DAYS_PER_WEEK
    return (weekend if day.weekday() in WEEKEND_DAYS else 1.0) / average_day


def _cloud_usage_charges(context: WeekContext) -> None:
    rng = context.rng("bill")
    first_day = pd.Timestamp(context.parameters.simulation.first_day_of_data)
    charges = context.rows.setdefault("billing_charges", [])
    for day in context.week.days:
        months_since_start = (day.year - first_day.year) * 12 + day.month - first_day.month
        growth = (1 + CLOUD_MONTHLY_GROWTH_RATE) ** months_since_start
        for project in PROJECTS:
            weight = CLOUD_USAGE_WEIGHT_BY_PROJECT[project["project_id"]]
            for (
                provider,
                category,
                service,
                description,
                unit,
                unit_price,
                daily_cost,
            ) in CLOUD_SERVICE_LINES:
                cost = round(
                    daily_cost
                    * weight
                    * growth
                    * _weekday_multiplier(context, category, day)
                    * float(rng.lognormal(0.0, DAILY_COST_SPREAD)),
                    4,
                )
                is_untagged = rng.random() < UNTAGGED_CLOUD_CHARGE_SHARE
                tags = (
                    "{}"
                    if is_untagged
                    else focus_tags(division=project["division_id"], project=project["project_id"])
                )
                charges.append(
                    _charge(
                        f"{day.date()}|{project['project_id']}|{service}",
                        day,
                        day + pd.Timedelta(days=1),
                        provider,
                        category,
                        service,
                        "Usage",
                        description,
                        round(cost / unit_price, 2),
                        unit,
                        cost,
                        tags,
                    )
                )


def _ai_usage_charges(context: WeekContext) -> None:
    """Each day's AI charges: the sum of that day's requests, by division, model and direction."""
    division_by_employee = {
        employee["employee_id"]: employee["division_id"] for employee in EMPLOYEES
    }
    totals: dict[tuple, list[int]] = defaultdict(lambda: [0, 0])
    for request in context.rows.get("ai_usage_events", []):
        day = pd.Timestamp(request["event_timestamp"]).normalize()
        division_id = division_by_employee[request["employee_id"]]
        for direction, tokens, cost in (
            ("Input", request["input_tokens"], request["input_cost_micro_usd"]),
            ("Output", request["output_tokens"], request["output_cost_micro_usd"]),
        ):
            total = totals[(day, division_id, request["model_name"], direction)]
            total[0] += tokens
            total[1] += cost
    charges = context.rows.setdefault("billing_charges", [])
    for (day, division_id, model_name, direction), (tokens, cost_micro_usd) in sorted(
        totals.items()
    ):
        project_id = PROJECT_BY_DIVISION[division_id]
        charges.append(
            _charge(
                f"{day.date()}|{division_id}|{model_name}|{direction}",
                day,
                day + pd.Timedelta(days=1),
                AI_VENDOR_NAME,
                AI_SERVICE_CATEGORY,
                "Model API",
                "Usage",
                f"{direction} tokens, {model_name.lower()}",
                tokens,
                "Tokens",
                cost_micro_usd / MICRO_USD_PER_USD,
                focus_tags(division=division_id, project=project_id),
            )
        )


def _ai_seat_charges(context: WeekContext) -> None:
    """A month's seat for every employee, billed on the first of the month in the AI period."""
    charges = context.rows.setdefault("billing_charges", [])
    for day in context.week.days:
        if day.day != 1 or day < context.ai_period_start.to_period("M").start_time:
            continue
        month_end = day + pd.offsets.MonthBegin(1)
        for employee in EMPLOYEES:
            division_id = employee["division_id"]
            charges.append(
                _charge(
                    f"{day.date()}|seat|{employee['employee_id']}",
                    day,
                    month_end,
                    AI_VENDOR_NAME,
                    AI_SERVICE_CATEGORY,
                    "AI Assistant Seats",
                    "Purchase",
                    "AI assistant seat, monthly",
                    1,
                    "Seats",
                    AI_SEAT_MONTHLY_PRICE_USD_BY_DIVISION[division_id],
                    focus_tags(
                        division=division_id,
                        project=PROJECT_BY_DIVISION[division_id],
                        employee=employee["employee_id"],
                    ),
                )
            )


def _cloud_charges_supporting_ai(context: WeekContext) -> None:
    """Each day's charges for the cloud services that support AI, from the AI period's start.

    The search index is one instance running all day, so it costs the same every day; the logs
    grow and shrink with the day's AI requests, drawn around their typical daily cost. Each
    charge is tagged with the use case it serves (the use_case tag), and its division and
    project, so the allocation counts it as a cloud service that supports AI, not other cloud."""
    settings = context.parameters.cloud_supporting_ai
    rng = context.rng("cloud services supporting AI")
    charges = context.rows.setdefault("billing_charges", [])
    for day in context.week.days:
        if day < context.ai_period_start:
            continue
        for use_case_id in settings.search_index_use_case_ids:
            charges.append(
                _supporting_ai_charge(
                    day,
                    use_case_id,
                    SEARCH_INDEX_LINE,
                    HOURS_PER_DAY,
                    settings.search_index_daily_cost_usd,
                )
            )
        for use_case in USE_CASES:
            cost = round(
                settings.logs_daily_cost_usd_per_use_case
                * float(rng.lognormal(0.0, DAILY_COST_SPREAD)),
                4,
            )
            charges.append(
                _supporting_ai_charge(
                    day,
                    use_case.use_case_id,
                    LOGS_LINE,
                    round(cost / LOG_INGESTION_USD_PER_GB, 2),
                    cost,
                )
            )


def _supporting_ai_charge(
    day: pd.Timestamp,
    use_case_id: str,
    line: tuple[str, str, str, str, str],
    quantity: float,
    cost: float,
) -> dict[str, Any]:
    provider, category, service, description, unit = line
    use_case = USE_CASE_BY_ID[use_case_id]
    return _charge(
        f"{day.date()}|{use_case_id}|{service}",
        day,
        day + pd.Timedelta(days=1),
        provider,
        category,
        service,
        "Usage",
        description,
        quantity,
        unit,
        cost,
        focus_tags(division=use_case.division, project=use_case.project, use_case=use_case_id),
    )
