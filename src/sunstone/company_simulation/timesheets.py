"""Timesheets: the hours each person worked on their project in a week.

A normal week is drawn around 38.5 hours (to the half hour, between 24 and 40). A public holiday
on a weekday takes its working day off the week, as it would on a real timesheet.

In the AI period, hours spent on training and looking after the AI tools (staff_time_on_ai.py)
are logged on lines of their own, one per AI enablement project, and taken off the usual line:
the week's total is the same, so the ledger's labor expense does not change. Those lines are
numbered with their own counter (TS-AI-000001), so the usual lines keep their numbers.
"""

from __future__ import annotations

import numpy as np

from sunstone.company_simulation.calendar import is_holiday
from sunstone.company_simulation.company import EMPLOYEES, PROJECT_BY_DIVISION
from sunstone.company_simulation.context import WeekContext, date_text
from sunstone.company_simulation.staff_time_on_ai import ai_enablement_hours

TYPICAL_WEEKLY_HOURS = 38.5
WEEKLY_HOURS_SPREAD = 2.0
WEEKLY_HOURS_LIMITS = (24.0, 40.0)
HOURS_PER_WORKING_DAY = 8.0


def simulate_timesheets(context: WeekContext) -> None:
    rng = context.rng("timesheets")
    hours_on_ai_by_employee = ai_enablement_hours(context)
    weekday_holidays = sum(1 for day in context.week.days if day.weekday() < 5 and is_holiday(day))
    entries = context.rows.setdefault("timesheet_entries", [])
    for employee in EMPLOYEES:
        hours = float(
            np.clip(
                np.round(rng.normal(TYPICAL_WEEKLY_HOURS, WEEKLY_HOURS_SPREAD) * 2) / 2,
                *WEEKLY_HOURS_LIMITS,
            )
        )
        hours = max(0.0, hours - HOURS_PER_WORKING_DAY * weekday_holidays)
        # A week with fewer hours than the AI work (a holiday week) logs only what it has.
        ai_entries = []
        for project_id, project_hours in hours_on_ai_by_employee.get(
            employee["employee_id"], {}
        ).items():
            logged = min(project_hours, hours - sum(hours for _, hours in ai_entries))
            if logged > 0:
                ai_entries.append((project_id, logged))
        entries.append(
            {
                "timesheet_entry_id": f"TS-{context.state.take_id('timesheet_entry'):06d}",
                "employee_id": employee["employee_id"],
                "project_id": PROJECT_BY_DIVISION[employee["division_id"]],
                "week_start_date": date_text(context.week.start),
                "hours_worked": hours - sum(logged for _, logged in ai_entries),
            }
        )
        for project_id, logged in ai_entries:
            entry_number = context.state.take_id("ai_enablement_timesheet_entry")
            entries.append(
                {
                    "timesheet_entry_id": f"TS-AI-{entry_number:06d}",
                    "employee_id": employee["employee_id"],
                    "project_id": project_id,
                    "week_start_date": date_text(context.week.start),
                    "hours_worked": logged,
                }
            )
