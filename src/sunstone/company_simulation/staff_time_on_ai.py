"""Staff time on AI: training, looking after the AI tools, and building the use cases.

Part of the total cost of AI (docs/total_cost_of_ai_plan.md). The FinOps Foundation counts
people's time as the largest and least visible part of what AI costs: someone has to learn the
tools, look after them, and build and maintain each use case. This module simulates that time,
in the sources a real company would read it from:

- **Training** and **looking after the AI tools** are logged in the timesheets, each on its
  own AI enablement project (time code): AI training, and looking after the AI tools. They come
  out of the person's normal week: their usual timesheet line is shortened by the same hours
  (timesheets.py), so their weekly hours, and the ledger's labor expense, do not change.
- **Building and looking after the use cases** is logged by the engineers in Jira, in its own
  Jira project (issues AI-1, AI-2, ...): one issue a week per engineer, for one use case, with
  the hours worked (the ai_work_items table). Each issue belongs to its use case's project.

The values and their sources are in parameters.toml ([staff_time_on_ai]). Each part draws from
its own random stream, and numbers its records with its own counters, so the rest of the
company's data, IDs included, is exactly as it would be without this module.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from sunstone.company_simulation.calendar import Week
from sunstone.company_simulation.company import (
    AI_TOOL_CARE_PROJECT,
    AI_TRAINING_PROJECT,
    EMPLOYEES,
)
from sunstone.company_simulation.context import WeekContext, date_text
from sunstone.company_simulation.randomness import company_stream
from sunstone.company_simulation.use_cases import USE_CASE_BY_ID, USE_CASES

AI_WORK_ITEMS = "ai_work_items"  # the table of Jira issues for building and looking after
JIRA = "Jira"
AI_JIRA_PROJECT_KEY = "AI"  # the Jira project the engineers log AI work in: AI-1, AI-2, ...
BUILD_USE_CASE = "Build use case"
LOOK_AFTER_USE_CASE = "Look after use case"
HOURS_STEP = 0.5  # timesheets and Jira issues log hours to the half hour


def weeks_into_ai_period(context: WeekContext) -> int | None:
    """0 for the first full week of the AI period, 1 for the next, and so on; None before it.

    A week that starts before the AI period's first day is not counted, so the first week's
    hours fall in the AI period's first month."""
    first_week = Week.containing(context.ai_period_start)
    if first_week.start < context.ai_period_start:
        first_week = first_week.next()
    if context.week.start < first_week.start:
        return None
    return (context.week.start - first_week.start).days // 7


def ai_enablement_hours(context: WeekContext) -> dict[str, dict[str, float]]:
    """The hours each person spends this week on training and looking after the AI tools, by
    AI enablement project, for their timesheet: {employee_id: {project_id: hours}}. People with
    no such hours this week are left out."""
    week_number = weeks_into_ai_period(context)
    if week_number is None:
        return {}
    hours: dict[str, dict[str, float]] = {}
    training = context.parameters.training
    for employee_id, training_week in training_week_by_employee(context).items():
        if training_week == week_number:
            hours.setdefault(employee_id, {})[AI_TRAINING_PROJECT["project_id"]] = (
                training.hours_per_person
            )

    tools = context.parameters.looking_after_tools
    rng = context.rng("looking after the AI tools")
    tool_hours = _to_half_hours(rng.normal(tools.weekly_hours, tools.weekly_hours_spread))
    if tool_hours > 0:
        person = _employees_of(tools.division_id)[0]["employee_id"]
        hours.setdefault(person, {})[AI_TOOL_CARE_PROJECT["project_id"]] = tool_hours
    return hours


def training_week_by_employee(context: WeekContext) -> dict[str, int]:
    """The week of the AI period (0 for the first) in which each person is trained.

    Drawn once for the whole company, from the company seed alone, so every week of the
    simulation gets the same answer."""
    weeks_to_train_in = context.parameters.training.weeks_to_train_in
    rng = company_stream(context.state.company_seed, "AI training weeks")
    training_weeks = rng.integers(0, weeks_to_train_in, size=len(EMPLOYEES))
    return {
        employee["employee_id"]: int(week)
        for employee, week in zip(EMPLOYEES, training_weeks, strict=True)
    }


def simulate_ai_work_items(context: WeekContext) -> None:
    """The engineers' Jira issues for building and looking after the use cases this week.

    In the first building_weeks of the AI period the issues are "Build use case"; after that,
    "Look after use case". Each engineer logs one issue a week, for one use case drawn at random
    (each equally likely), with their half of the team's weekly hours drawn around the mean."""
    week_number = weeks_into_ai_period(context)
    if week_number is None:
        return
    building = context.parameters.building_use_cases
    is_building = week_number < building.building_weeks
    team_hours = (
        building.weekly_hours_while_building if is_building else building.weekly_hours_after
    )
    engineers = _employees_of(building.division_id)
    mean_hours = team_hours / len(engineers)
    use_case_ids = [use_case.use_case_id for use_case in USE_CASES]
    rng = context.rng("Jira AI work")
    for engineer in engineers:
        hours = _to_half_hours(
            rng.normal(mean_hours, mean_hours * building.weekly_hours_spread_share)
        )
        use_case_id = str(rng.choice(use_case_ids))
        if hours == 0:
            continue
        context.rows.setdefault(AI_WORK_ITEMS, []).append(
            _ai_work_item(context, engineer, use_case_id, is_building, hours)
        )


def _ai_work_item(
    context: WeekContext,
    engineer: dict[str, Any],
    use_case_id: str,
    is_building: bool,
    hours: float,
) -> dict[str, Any]:
    issue_number = context.state.take_id("source_record:ai_work")
    return {
        "work_item_id": f"AIW-{context.state.take_id('ai_work_item'):06d}",
        "source_system": JIRA,
        "source_record_id": f"{AI_JIRA_PROJECT_KEY}-{issue_number}",
        "division_id": engineer["division_id"],
        "project_id": USE_CASE_BY_ID[use_case_id].project,
        "employee_id": engineer["employee_id"],
        "use_case_id": use_case_id,
        "work_type": BUILD_USE_CASE if is_building else LOOK_AFTER_USE_CASE,
        "week_start_date": date_text(context.week.start),
        "hours_worked": hours,
    }


def _employees_of(division_id: str) -> list[dict[str, Any]]:
    employees = [employee for employee in EMPLOYEES if employee["division_id"] == division_id]
    if not employees:
        raise ValueError(f"parameters.toml names division {division_id}, which has no employees")
    return employees


def _to_half_hours(hours: float) -> float:
    """Hours rounded to the half hour, never below zero."""
    return float(max(0.0, np.round(hours / HOURS_STEP) * HOURS_STEP))
