"""The weekly simulation: reproducible, continuous, and showing the patterns it is built on.

Simulates the example company from its warm-up to November 2026 once, then checks the result
against the model: volumes, calendars, no-AI groups, the AI effect, the token tail, quarter ends
and renewals.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.ai_effects import UseCaseDrivers, hands_on_hours_with_ai
from sunstone.company_simulation.calendar import Week, is_close_day, is_working_day
from sunstone.company_simulation.checks import check_week
from sunstone.company_simulation.company import EXISTING_CUSTOMER_COUNT, MONTHLY_TASKS_PER_EMPLOYEE
from sunstone.company_simulation.state import load_state, save_state
from sunstone.company_simulation.week import VALUE_DRIVERS, simulate_week, start_simulation

COMPANY_SEED = 20261122
SIMULATE_UNTIL = "2026-11-23"  # the Monday after the last week simulated
DATA_START, AI_START, AI_DATA_END = "2025-11-01", "2026-05-01", "2026-11-01"


@pytest.fixture(scope="module")
def simulated():
    """Every week's result and the state at the end, from the warm-up to November 2026."""
    state = start_simulation(COMPANY_SEED)
    first_state = state
    results = []
    while state.next_week_start < SIMULATE_UNTIL:
        result, state = simulate_week(state)
        results.append(result)
    return first_state, results, state


def _latest(results, table: str, key: str) -> pd.DataFrame:
    """The latest version of each record across all weeks."""
    rows = {}
    for result in results:
        for row in result.rows.get(table, []):
            rows[row[key]] = row
    return pd.DataFrame(list(rows.values()))


@pytest.fixture(scope="module")
def tasks(simulated) -> pd.DataFrame:
    _, results, _ = simulated
    tasks = _latest(results, "tasks", "task_id")
    tasks["created_at"] = pd.to_datetime(tasks["created_at"])
    return tasks


@pytest.fixture(scope="module")
def drivers(simulated) -> dict[str, UseCaseDrivers]:
    _, _, state = simulated
    return {
        driver["use_case_id"]: UseCaseDrivers(**driver) for driver in state.records[VALUE_DRIVERS]
    }


def _originals_in(tasks: pd.DataFrame, start: str, end: str) -> pd.DataFrame:
    return tasks[
        (tasks["created_at"] >= start)
        & (tasks["created_at"] < end)
        & (tasks["rework_of_task_id"] == "")
    ]


# --- Reproducible and continuous -------------------------------------------------------------


def test_a_week_simulated_again_from_its_saved_state_is_identical(
    simulated, tmp_path: Path
) -> None:
    first_state, results, _ = simulated
    _, state = simulate_week(first_state)
    state = load_state(save_state(state, tmp_path))  # through a file, as between real runs

    again, _ = simulate_week(state)

    for table, frame in results[1].tables.items():
        pd.testing.assert_frame_equal(again.tables[table], frame, obj=table)


def test_the_first_week_writes_the_existing_customers(simulated) -> None:
    _, results, _ = simulated
    assert len(results[0].tables["customer_subscriptions"]) == EXISTING_CUSTOMER_COUNT


def test_the_checks_catch_office_work_on_a_weekend(simulated) -> None:
    _, results, state = simulated
    week = results[-1].week
    rows = {
        table: [dict(row) for row in table_rows] for table, table_rows in results[-1].rows.items()
    }
    engineering = next(task for task in rows["tasks"] if task["division_id"] == "DIV-ENG")
    engineering["created_at"] = (week.start + pd.Timedelta(days=5, hours=10)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    problems = check_week(week, rows, state)

    assert any("office work started on a weekend" in problem for problem in problems)


def test_every_task_reports_the_requests_it_made(simulated, tasks) -> None:
    _, results, _ = simulated
    requests = _latest(results, "ai_usage_events", "usage_event_id")
    counts = requests["task_id"].value_counts()

    completed_with_ai = tasks[tasks["ai_was_used"] & (tasks["rework_of_task_id"] == "")]
    made = completed_with_ai["task_id"].map(counts).fillna(0).astype(int)
    # Requests of tasks completed after the last week are still held, so compare where all are in.
    assert (made <= completed_with_ai["ai_request_count"]).all()
    assert (made == completed_with_ai["ai_request_count"]).mean() > 0.97


# --- Volumes and calendar --------------------------------------------------------------------


@pytest.mark.parametrize("division_id", ["DIV-SUPPORT", "DIV-ENG", "DIV-FINOPS"])
def test_monthly_volumes_match_the_company_rates(tasks, division_id: str) -> None:
    originals = _originals_in(tasks, DATA_START, AI_DATA_END)
    per_month = (originals["division_id"] == division_id).sum() / 12

    assert per_month == pytest.approx(2 * MONTHLY_TASKS_PER_EMPLOYEE[division_id], rel=0.1)


def test_support_is_busiest_midweek_with_some_weekend_tickets(tasks) -> None:
    support = _originals_in(tasks, DATA_START, AI_DATA_END)
    support = support[support["division_id"] == "DIV-SUPPORT"]
    by_day = support["created_at"].dt.day_of_week.value_counts()

    assert by_day[2] > by_day[4] > by_day[5] > 0  # Wednesday > Friday > Saturday > none


def test_office_work_stops_on_thanksgiving(tasks) -> None:
    thanksgiving = tasks[tasks["created_at"].dt.normalize() == pd.Timestamp("2025-11-27")]

    assert set(thanksgiving["division_id"]) <= {"DIV-SUPPORT"}


def test_finance_is_busier_on_month_end_close_days(tasks) -> None:
    finance = _originals_in(tasks, DATA_START, AI_DATA_END)
    finance = finance[finance["division_id"] == "DIV-FINOPS"]
    per_day = finance.groupby(finance["created_at"].dt.normalize()).size()
    working_days = [day for day in pd.date_range(DATA_START, "2026-10-31") if is_working_day(day)]
    close = per_day.reindex([day for day in working_days if is_close_day(day)], fill_value=0)
    other = per_day.reindex([day for day in working_days if not is_close_day(day)], fill_value=0)

    assert close.mean() > 1.4 * other.mean()


# --- No-AI groups and the AI effect -----------------------------------------------------------


@pytest.mark.parametrize("division_id", ["DIV-ENG", "DIV-FINOPS"])
def test_a_fifth_of_ai_period_work_has_no_ai(tasks, division_id: str) -> None:
    ai_period = _originals_in(tasks, AI_START, AI_DATA_END)
    division = ai_period[ai_period["division_id"] == division_id]

    assert (division["assignment_group"] == "holdout").mean() == pytest.approx(
        settings.NO_AI_SHARE, abs=0.03
    )


def test_ai_changes_hands_on_time_exactly_as_the_effect_model_says(tasks, drivers) -> None:
    from sunstone.company_simulation.company import (
        COMPLEXITY_HOURS_MULTIPLIER,
        typical_hands_on_hours,
    )

    with_ai = tasks[tasks["ai_was_used"] & (tasks["rework_of_task_id"] == "")]
    for task in with_ai.head(300).to_dict("records"):
        size = (
            typical_hands_on_hours(task["task_type"])
            * COMPLEXITY_HOURS_MULTIPLIER[task["complexity"]]
        )
        expected = hands_on_hours_with_ai(
            drivers[task["use_case_id"]], task["hours_without_ai"], size
        )
        assert task["hands_on_hours"] == pytest.approx(max(0.05, expected), abs=0.011)


def test_no_ai_before_the_ai_period(tasks) -> None:
    baseline = _originals_in(tasks, DATA_START, AI_START)

    assert not baseline["ai_was_used"].any()
    assert set(baseline["assignment_group"]) == {"not_applicable"}


def test_tokens_per_request_are_heavy_tailed(simulated) -> None:
    _, results, _ = simulated
    requests = _latest(results, "ai_usage_events", "usage_event_id")

    for tool, tokens in requests.groupby("ai_tool_name")["input_tokens"]:
        assert tokens.quantile(0.99) > 8 * tokens.median(), tool


# --- Sales and customers ---------------------------------------------------------------------


def test_deals_bunch_at_quarter_end(simulated) -> None:
    _, results, _ = simulated
    deals = _latest(results, "sales_deals", "deal_id")
    closed = pd.to_datetime(deals.loc[deals["close_date"].notna(), "close_date"])
    quarter_end = closed.dt.to_period("Q").dt.end_time.dt.normalize()
    in_last_two_weeks = ((quarter_end - closed).dt.days < 14).mean()

    # Spread evenly, about 15% of a quarter's days are in its last two weeks.
    assert in_last_two_weeks > 0.2


def test_customers_renew_at_about_the_base_rate_before_ai(simulated) -> None:
    _, results, _ = simulated
    customers = _latest(results, "customer_subscriptions", "customer_id")
    before_ai = customers[
        customers["renewal_outcome"].isin(["Renewed", "Cancelled"])
        & (customers["renewal_date"] < AI_START)
    ]

    renewed = (before_ai["renewal_outcome"] == "Renewed").mean()
    assert renewed == pytest.approx(settings.RENEWAL_RATE_WITHOUT_AI, abs=0.06)


def test_a_fifth_of_customers_go_without_support_ai(simulated) -> None:
    _, results, _ = simulated
    week_of_ai_start = next(
        result for result in results if result.week == Week.containing(pd.Timestamp(AI_START))
    )
    placed = week_of_ai_start.tables["customer_subscriptions"]

    assert (placed["assignment_group"] == "holdout").mean() == pytest.approx(
        settings.NO_AI_SHARE, abs=0.01
    )
    assert np.isin(placed["assignment_group"], ["holdout", "ai_supported"]).all()
