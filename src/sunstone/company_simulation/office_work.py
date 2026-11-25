"""The divisions' own work: Customer Support (Zendesk), Marketing briefs and content
(Salesforce), Engineering and Finance Operations (Jira). Sales work comes with its deals and
Marketing's lead qualification with its leads (sales.py).

Each week, for each employee: how many tasks (the weekly volume law: the division's monthly rate
as a weekly rate, the week's calendar, the division's momentum, over-dispersed noise), which
types (the division's shares), and when (the division's work pattern).

In the AI period, the no-AI group is drawn within each week's block of tasks of one type, keeping
it at NO_AI_SHARE; Support tasks instead follow their customer's group, so a customer's support
is wholly with or wholly without AI.

Engineering's code reviews find defects, some caught and some found later; Finance's invoice and
expense checks find payment errors, some caught and some found later (UC-ENG-02, UC-FIN-01).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.calendar import calendar_factor, draw_moments
from sunstone.company_simulation.company import (
    AI_PERIOD,
    HOLDOUT,
    MONTHLY_TASKS_PER_EMPLOYEE,
    NOT_APPLICABLE,
    TASK_TYPES_BY_DIVISION,
    employees_in_division,
)
from sunstone.company_simulation.context import WeekContext, parse_time, time_text
from sunstone.company_simulation.customers import active_customers
from sunstone.company_simulation.tasks import WORK_PATTERN_BY_DIVISION, create_task
from sunstone.company_simulation.volumes import (
    draw_weekly_count,
    expected_weekly_count,
    next_momentum,
)

WEEKS_PER_MONTH = 52 / 12
DEFECT_FOUND_LATER_DAYS = (5, 30)  # inclusive: when a missed defect turns up
PAYMENT_ERROR_FOUND_LATER_DAYS = (10, 45)  # inclusive
DEFECT_REWORK_HOURS_SPREAD = 0.5
PAYMENT_ERROR_AMOUNT_SPREAD = 0.8
CATCH_RATE_LIMITS = (0.02, 0.98)


def simulate_office_work(context: WeekContext) -> None:
    for division_id in TASK_TYPES_BY_DIVISION:
        _simulate_division(context, division_id)


def _simulate_division(context: WeekContext, division_id: str) -> None:
    rng = context.rng(f"work:{division_id}")
    pattern = context.pattern(WORK_PATTERN_BY_DIVISION[division_id])
    task_types = TASK_TYPES_BY_DIVISION[division_id]
    shares = [share for _, _, share in task_types]
    momentum = next_momentum(
        rng, context.state.momentum.get(division_id, 0.0), context.parameters.weekly_volume
    )
    context.state.momentum[division_id] = momentum
    expected = expected_weekly_count(
        MONTHLY_TASKS_PER_EMPLOYEE[division_id] / WEEKS_PER_MONTH,
        1.0,
        calendar_factor(context.week, pattern),
        momentum,
    )

    # Plan the week: who does each task, its type and when it starts.
    planned = []
    for employee in employees_in_division(division_id):
        count = draw_weekly_count(rng, expected, context.parameters.weekly_volume)
        type_numbers = rng.choice(len(task_types), size=count, p=shares)
        moments = draw_moments(rng, context.week, pattern, count)
        planned += [
            {"employee": employee, "type_number": int(number), "created_at": moment}
            for number, moment in zip(type_numbers, moments, strict=True)
        ]
    planned.sort(key=lambda task: task["created_at"])
    _assign_groups(context, rng, division_id, planned, len(task_types))

    for task in planned:
        task_type, typical_hours, _ = task_types[task["type_number"]]
        created = create_task(
            context,
            rng,
            task["employee"],
            task_type,
            typical_hours,
            task["created_at"],
            task["group"],
            customer_id=task.get("customer_id", ""),
        )
        if task_type == "Code review" and created["quality_status"] != "abandoned":
            _find_defects(context, rng, created)
        if created["use_case_id"] == "UC-FIN-01" and created["quality_status"] != "abandoned":
            _find_payment_errors(context, rng, created)


def _assign_groups(
    context: WeekContext,
    rng: np.random.Generator,
    division_id: str,
    planned: list[dict[str, Any]],
    type_count: int,
) -> None:
    """Each planned task's no-AI group (and, for Support, its customer)."""
    for task in planned:
        task["group"] = NOT_APPLICABLE
    if division_id == "DIV-SUPPORT":
        customers = active_customers(context, context.week.start)
        for task in planned:
            customer = customers[int(rng.integers(len(customers)))]
            task["customer_id"] = customer["customer_id"]
            if context.measurement_period(task["created_at"]) == AI_PERIOD:
                task["group"] = customer["assignment_group"]
        return
    for type_number in range(type_count):
        block = [
            task
            for task in planned
            if task["type_number"] == type_number
            and context.measurement_period(task["created_at"]) == AI_PERIOD
        ]
        for task, is_holdout in zip(block, _holdout_within_block(rng, len(block)), strict=True):
            task["group"] = HOLDOUT if is_holdout else "ai_supported"


def _holdout_within_block(rng: np.random.Generator, task_count: int) -> np.ndarray:
    """Pick the no-AI tasks at random from a block of similar tasks, keeping their share at
    NO_AI_SHARE (the fraction left over is decided by chance)."""
    expected = task_count * settings.NO_AI_SHARE
    holdout_count = int(expected) + int(rng.random() < expected % 1)
    is_holdout = np.zeros(task_count, dtype=bool)
    is_holdout[:holdout_count] = True
    rng.shuffle(is_holdout)
    return is_holdout


def _find_defects(context: WeekContext, rng: np.random.Generator, review: dict) -> None:
    """Defects in the code a review looked at. A review with AI catches a different share (the
    drawn catch rate lift). A missed defect turns up 5 to 30 days later, costing rework."""
    catch_rate = settings.DEFECT_CATCH_RATE_WITHOUT_AI + (
        context.drivers["UC-ENG-02"].catch_rate_lift if review["ai_was_used"] else 0.0
    )
    completed_at = parse_time(review["completed_at"])
    for _ in range(int(rng.poisson(settings.DEFECTS_PER_REVIEW_MEAN))):
        was_caught = bool(rng.random() < float(np.clip(catch_rate, *CATCH_RATE_LIMITS)))
        found_at = completed_at
        if not was_caught:
            found_at += pd.Timedelta(
                days=int(rng.integers(DEFECT_FOUND_LATER_DAYS[0], DEFECT_FOUND_LATER_DAYS[1] + 1))
            )
        defect = {
            "defect_id": f"DEF-{context.state.take_id('defect'):05d}",
            "code_review_task_id": review["task_id"],
            "was_caught_in_review": was_caught,
            "rework_hours_if_not_caught": round(
                float(
                    rng.lognormal(
                        np.log(settings.REWORK_HOURS_PER_MISSED_DEFECT_MEDIAN),
                        DEFECT_REWORK_HOURS_SPREAD,
                    )
                ),
                1,
            ),
            "found_at": time_text(found_at),
        }
        context.write_when("defects", found_at, defect)


def _find_payment_errors(context: WeekContext, rng: np.random.Generator, check: dict) -> None:
    """Payment errors in the invoices and expense reports a check looked at, caught or found
    10 to 45 days later (UC-FIN-01)."""
    catch_rate = settings.PAYMENT_ERROR_CATCH_RATE_WITHOUT_AI + (
        context.drivers["UC-FIN-01"].catch_rate_lift if check["ai_was_used"] else 0.0
    )
    completed_at = parse_time(check["completed_at"])
    for _ in range(int(rng.poisson(settings.PAYMENT_ERRORS_PER_CHECK_MEAN))):
        was_caught = bool(rng.random() < float(np.clip(catch_rate, *CATCH_RATE_LIMITS)))
        found_at = completed_at
        if not was_caught:
            found_at += pd.Timedelta(
                days=int(
                    rng.integers(
                        PAYMENT_ERROR_FOUND_LATER_DAYS[0], PAYMENT_ERROR_FOUND_LATER_DAYS[1] + 1
                    )
                )
            )
        error = {
            "payment_error_id": f"PAY-{context.state.take_id('payment_error'):05d}",
            "task_id": check["task_id"],
            "error_amount_usd": round(
                float(
                    rng.lognormal(
                        np.log(settings.PAYMENT_ERROR_AMOUNT_MEDIAN_USD),
                        PAYMENT_ERROR_AMOUNT_SPREAD,
                    )
                ),
                2,
            ),
            "was_caught": was_caught,
            "found_at": time_text(found_at),
        }
        context.write_when("payment_errors", found_at, error)
