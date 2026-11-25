"""The example company, simulated one week at a time.

Sunstone's example company (five divisions, ten AI use cases) has no real business systems,
so its operations are simulated: a week of support tickets, sales activity, engineering and
finance work, timesheets, AI usage and cloud bill at a time, each week continuing from the
state the week before left. docs/weekly_synthetic_data_plan.md explains the approach and the
evidence behind it.

Modules:
- use_cases.py: the ten AI use cases, their task types and value rules
- value_driver_settings.py: the ranges every AI effect is drawn from
- ai_effects.py: how AI changes a task, a deal or a renewal (the value model)
- parameters.toml, parameters.py: calendar profiles and rates, each with its source
- calendar.py: weeks, working days, holidays, and when in a week things happen
- randomness.py: one reproducible random stream per week and source system
- volumes.py: how many events a week has (trend, calendar, momentum, noise)
- state.py: what carries from one week to the next, saved as JSON
"""
