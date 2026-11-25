"""Timesheets: the hours each person worked on their project in a week.

A normal week is drawn around 38.5 hours (to the half hour, between 24 and 40). A public holiday
on a weekday takes its working day off the week, as it would on a real timesheet.
"""

from __future__ import annotations

import numpy as np

from sunstone.company_simulation.calendar import is_holiday
from sunstone.company_simulation.company import EMPLOYEES, PROJECT_BY_DIVISION
from sunstone.company_simulation.context import WeekContext, date_text

TYPICAL_WEEKLY_HOURS = 38.5
WEEKLY_HOURS_SPREAD = 2.0
WEEKLY_HOURS_LIMITS = (24.0, 40.0)
HOURS_PER_WORKING_DAY = 8.0


def simulate_timesheets(context: WeekContext) -> None:
    rng = context.rng("timesheets")
    weekday_holidays = sum(1 for day in context.week.days if day.weekday() < 5 and is_holiday(day))
    for employee in EMPLOYEES:
        hours = float(
            np.clip(
                np.round(rng.normal(TYPICAL_WEEKLY_HOURS, WEEKLY_HOURS_SPREAD) * 2) / 2,
                *WEEKLY_HOURS_LIMITS,
            )
        )
        hours = max(0.0, hours - HOURS_PER_WORKING_DAY * weekday_holidays)
        context.rows.setdefault("timesheet_entries", []).append(
            {
                "timesheet_entry_id": f"TS-{context.state.take_id('timesheet_entry'):06d}",
                "employee_id": employee["employee_id"],
                "project_id": PROJECT_BY_DIVISION[employee["division_id"]],
                "week_start_date": date_text(context.week.start),
                "hours_worked": hours,
            }
        )
