"""A unit of work in a work system (Zendesk, Salesforce, Jira), with what AI did to it.

Every source system builds its work items here, so the AI effect model is applied the same way
everywhere (see ai_effects.py):

1. whether AI was used: the task's no-AI group, then the use case's adoption that month;
2. effort: the task's size (type and complexity) with a lognormal spread; with AI, usable output
   replaces part of the work and checking it adds review time;
3. elapsed time: hands-on time plus waiting, counted in the division's working hours, so it
   stretches over nights and weekends (calendar.add_working_time);
4. rework, abandonment, quality score, AI requests, and the ship date of code.

A task is written in the week it is completed. Its rework is a separate task, done 1 to 20
days later; code that ships after the week it was completed is written again with its ship date.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.ai_effects import (
    AI_SUPPORTED,
    hands_on_hours_with_ai,
    quality_score_mean,
    rework_rate,
    waiting_hours_with_ai,
)
from sunstone.company_simulation.ai_usage import create_requests
from sunstone.company_simulation.calendar import Week, add_working_time
from sunstone.company_simulation.company import (
    COMPLEXITY_HOURS_MULTIPLIER,
    COMPLEXITY_LEVELS,
    COMPLEXITY_SHARES,
    DIVISIONS,
    MEAN_WAITING_HOURS_BY_DIVISION,
    PROJECT_BY_DIVISION,
    QUALITY_RATED_SHARE_BY_DIVISION,
    SOURCE_RECORD_PREFIX_BY_DIVISION,
)
from sunstone.company_simulation.context import WeekContext, parse_time, time_text
from sunstone.company_simulation.use_cases import USE_CASE_ID_BY_TASK_TYPE

# Which work pattern (parameters.toml) each division's work follows.
WORK_PATTERN_BY_DIVISION = {
    "DIV-SALES": "sales",
    "DIV-MKT": "marketing",
    "DIV-SUPPORT": "support",
    "DIV-ENG": "engineering",
    "DIV-FINOPS": "finance",
}
WORK_SYSTEM_BY_DIVISION = {
    division["division_id"]: division["work_system"] for division in DIVISIONS
}
SHIPPING_TASK_TYPES = ("Bug fix", "New feature")
QUALITY_SCORE_SPREAD = 0.8
HANDS_ON_HOURS_SPREAD = 0.25  # lognormal sigma of a task's hours around its typical size
MINIMUM_HANDS_ON_HOURS = 0.05
REWORK_MEAN_WAITING_HOURS = 4.0


def create_task(
    context: WeekContext,
    rng: np.random.Generator,
    employee: dict[str, Any],
    task_type: str,
    typical_hands_on_hours: float,
    created_at: pd.Timestamp,
    assignment_group: str,
    customer_id: str = "",
    deal_id: str = "",
    lead_id: str = "",
) -> dict[str, Any]:
    """Create one task started at created_at, and hold it, its rework and its AI requests until
    the weeks they happen in. Returns the task's row."""
    division_id = employee["division_id"]
    use_case_id = USE_CASE_ID_BY_TASK_TYPE[task_type]
    drivers = context.drivers[use_case_id]
    pattern = context.pattern(WORK_PATTERN_BY_DIVISION[division_id])
    ai_month = context.ai_month_number(created_at)

    ai_was_used = assignment_group == AI_SUPPORTED and bool(
        rng.random() < drivers.adoption_rate_in(ai_month)
    )
    complexity = str(rng.choice(COMPLEXITY_LEVELS, p=COMPLEXITY_SHARES))
    needed_rework = bool(rng.random() < rework_rate(drivers, ai_was_used, ai_month))
    task_size_hours = typical_hands_on_hours * COMPLEXITY_HOURS_MULTIPLIER[complexity]
    hours_without_ai = task_size_hours * float(rng.lognormal(0.0, HANDS_ON_HOURS_SPREAD))
    hands_on_hours = hours_without_ai
    waiting_hours = float(rng.exponential(MEAN_WAITING_HOURS_BY_DIVISION[division_id]))
    if ai_was_used:
        hands_on_hours = hands_on_hours_with_ai(drivers, hours_without_ai, task_size_hours)
        waiting_hours = waiting_hours_with_ai(drivers, waiting_hours)
    hands_on_hours = max(MINIMUM_HANDS_ON_HOURS, round(hands_on_hours, 2))

    quality_score = None
    if rng.random() < QUALITY_RATED_SHARE_BY_DIVISION[division_id]:
        mean = quality_score_mean(drivers, ai_was_used, needed_rework)
        quality_score = int(np.clip(round(rng.normal(mean, QUALITY_SCORE_SPREAD)), 1, 5))
    is_abandoned = bool(rng.random() < settings.ABANDONED_SHARE)
    if is_abandoned:
        quality_status, needed_rework = "abandoned", False  # abandoned work is not reworked
    else:
        quality_status = "after_rework" if needed_rework else "first_time"

    completed_at = add_working_time(created_at, hands_on_hours + waiting_hours, pattern)
    task = {
        "task_id": f"TASK-{context.state.take_id('task'):06d}",
        "source_system": WORK_SYSTEM_BY_DIVISION[division_id],
        "source_record_id": _source_record_id(context, division_id),
        "division_id": division_id,
        "project_id": PROJECT_BY_DIVISION[division_id],
        "employee_id": employee["employee_id"],
        "task_type": task_type,
        "use_case_id": use_case_id,
        "complexity": complexity,
        "created_at": time_text(created_at),
        "completed_at": time_text(completed_at),
        "hands_on_hours": hands_on_hours,
        "hours_without_ai": round(hours_without_ai, 2),  # for realized savings, not written
        "needed_rework": needed_rework,
        "quality_score": quality_score,
        "measurement_period": context.measurement_period(created_at),
        "assignment_group": assignment_group,
        "ai_was_used": ai_was_used,
        "customer_id": customer_id,
        "deal_id": deal_id,
        "lead_id": lead_id,
        "quality_status": quality_status,
        "rework_of_task_id": "",
        "shipped_at": None,
        "ai_request_count": 0,
    }
    if ai_was_used:
        task["ai_request_count"] = len(create_requests(context, rng, task, drivers))
    _write_completed_task(context, rng, task)
    if needed_rework:
        _create_rework(context, rng, task, pattern)
    return task


def _source_record_id(context: WeekContext, division_id: str) -> str:
    """The work system's own record number, such as ZD-1042, counting per division."""
    number = context.state.take_id(f"source_record:{division_id}")
    return f"{SOURCE_RECORD_PREFIX_BY_DIVISION[division_id]}-{number}"


def _write_completed_task(context: WeekContext, rng: np.random.Generator, task: dict) -> None:
    """Write the task when it is completed; code also gets its ship date, written again when
    it ships after the week it was completed."""
    completed_at = parse_time(task["completed_at"])
    if task["task_type"] not in SHIPPING_TASK_TYPES or task["quality_status"] == "abandoned":
        context.write_when("tasks", completed_at, task)
        return
    ship_delay = pd.Timedelta(
        days=int(rng.integers(settings.SHIP_DELAY_DAYS[0], settings.SHIP_DELAY_DAYS[1] + 1))
    )
    shipped_at = completed_at + ship_delay
    if shipped_at < Week.containing(completed_at).end:
        task["shipped_at"] = time_text(shipped_at)
        context.write_when("tasks", completed_at, task)
    else:
        context.write_when("tasks", completed_at, task)
        context.write_when("tasks", shipped_at, {**task, "shipped_at": time_text(shipped_at)})


def _create_rework(
    context: WeekContext, rng: np.random.Generator, original: dict, pattern
) -> None:
    """The rework of a task: a separate cost record, 1 to 20 days after the task was completed,
    in the same use case, group and measurement period, so its cost counts against the
    original (decision 2). Rework of work done with AI is done with AI too, with its own AI
    requests."""
    delay = pd.Timedelta(
        days=int(rng.integers(settings.REWORK_DELAY_DAYS[0], settings.REWORK_DELAY_DAYS[1] + 1))
    )
    # Rework starts at the next working moment after the delay.
    created_at = add_working_time(parse_time(original["completed_at"]) + delay, 0.0, pattern)
    hands_on_hours = max(
        MINIMUM_HANDS_ON_HOURS, round(original["hands_on_hours"] * settings.REWORK_HOURS_SHARE, 2)
    )
    waiting_hours = float(rng.exponential(REWORK_MEAN_WAITING_HOURS))
    completed_at = add_working_time(created_at, hands_on_hours + waiting_hours, pattern)
    rework = {
        **original,
        "task_id": f"TASK-{context.state.take_id('task'):06d}",
        "source_record_id": _source_record_id(context, original["division_id"]),
        "created_at": time_text(created_at),
        "completed_at": time_text(completed_at),
        "hands_on_hours": hands_on_hours,
        "hours_without_ai": hands_on_hours,
        "needed_rework": False,
        "quality_score": None,
        "quality_status": "",  # a rework record is a cost row, not a unit
        "rework_of_task_id": original["task_id"],
        "shipped_at": None,
        "ai_request_count": 0,
    }
    if rework["ai_was_used"]:  # rework on AI-supported work is done with AI too
        drivers = context.drivers[rework["use_case_id"]]
        rework["ai_request_count"] = len(create_requests(context, rng, rework, drivers))
    context.write_when("tasks", completed_at, rework)
