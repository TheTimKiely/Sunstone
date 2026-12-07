"""The weekly simulation: reproducible, continuous, and showing the patterns it is built on.

Simulates the example company from its warm-up to November 2026 once, then checks the result
against the model: volumes, calendars, no-AI groups, the AI effect, the token tail, quarter ends
and renewals.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sunstone.company_simulation import value_driver_settings as settings
from sunstone.company_simulation.ai_effects import UseCaseDrivers, hands_on_hours_with_ai
from sunstone.company_simulation.calendar import Week, is_close_day, is_working_day
from sunstone.company_simulation.checks import check_week
from sunstone.company_simulation.company import (
    AI_ENABLEMENT_PROJECT_IDS,
    AI_TOOL_CARE_PROJECT,
    AI_TRAINING_PROJECT,
    EXISTING_CUSTOMER_COUNT,
    MONTHLY_TASKS_PER_EMPLOYEE,
)
from sunstone.company_simulation.state import load_state, save_state
from sunstone.company_simulation.use_cases import USE_CASE_BY_ID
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

    # Spread evenly, about 15% of a quarter's days are in its last two weeks. A deal is never
    # pulled to before the day it opened, which limits how many can be pulled.
    assert in_last_two_weeks > 0.17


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


# --- The bill --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def bill(simulated) -> pd.DataFrame:
    _, results, _ = simulated
    bill = _latest(results, "billing_charges", "record_key")
    bill["day"] = pd.to_datetime(bill["ChargePeriodStart"])
    return bill


def test_the_ai_bill_equals_the_usage_log_every_day(simulated, bill) -> None:
    _, results, _ = simulated
    requests = _latest(results, "ai_usage_events", "usage_event_id")
    requests["day"] = pd.to_datetime(requests["event_timestamp"]).dt.normalize()
    logged = requests.groupby("day")["usage_cost_usd"].sum()
    billed = bill[bill["ServiceName"] == "Model API"].groupby("day")["BilledCost"].sum()

    pd.testing.assert_series_equal(
        billed.round(6), logged.round(6), check_names=False, check_index_type=False
    )


def test_compute_costs_less_at_weekends_and_storage_does_not(bill) -> None:
    by_weekday = bill.groupby([bill["ServiceCategory"], bill["day"].dt.day_of_week >= 5])[
        "BilledCost"
    ].mean()

    assert by_weekday[("Compute", True)] / by_weekday[("Compute", False)] == pytest.approx(
        0.7, abs=0.05
    )
    assert by_weekday[("Storage", True)] / by_weekday[("Storage", False)] == pytest.approx(
        1.0, abs=0.05
    )


def test_weekend_shapes_leave_the_cloud_total_as_the_company_rates_give(bill) -> None:
    """The year's cloud cost is what the company's daily rates, project weights and monthly
    growth give: the weekend shape moves cost between days, not in total."""
    from sunstone.company_simulation.bill import DAILY_COST_SPREAD
    from sunstone.company_simulation.company import (
        CLOUD_MONTHLY_GROWTH_RATE,
        CLOUD_SERVICE_LINES,
        CLOUD_USAGE_WEIGHT_BY_PROJECT,
    )

    days = pd.date_range(DATA_START, AI_DATA_END, inclusive="left")
    months_since_start = (days.year - 2025) * 12 + days.month - 11
    growth = float(np.sum((1 + CLOUD_MONTHLY_GROWTH_RATE) ** np.asarray(months_since_start)))
    daily_cost = sum(line[-1] for line in CLOUD_SERVICE_LINES)
    noise_mean = np.exp(DAILY_COST_SPREAD**2 / 2)  # the mean of the lognormal day-to-day noise
    expected = daily_cost * sum(CLOUD_USAGE_WEIGHT_BY_PROJECT.values()) * growth * noise_mean

    year = bill[(bill["day"] >= DATA_START) & (bill["day"] < AI_DATA_END)]
    simulated = year.loc[
        year["ServiceProviderName"].isin(["AWS", "Google Cloud"]), "BilledCost"
    ].sum()

    assert simulated == pytest.approx(expected, rel=0.01)


def test_every_employee_has_a_seat_billed_on_the_first_of_each_ai_month(bill) -> None:
    seats = bill[bill["ServiceName"] == "AI Assistant Seats"]

    assert (seats["day"].dt.day == 1).all()
    assert (seats["day"] >= AI_START).all()
    assert seats.groupby("day").size().eq(10).all()


# --- The month close -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ledger(simulated) -> pd.DataFrame:
    _, results, _ = simulated
    return _latest(results, "ledger_monthly", "record_key")


def test_every_month_is_closed_once_with_all_its_rows(simulated, ledger) -> None:
    _, results, _ = simulated
    overtime = _latest(results, "overtime_and_contractor_spend", "record_key")
    months = pd.date_range(DATA_START, "2026-10-01", freq="MS").strftime("%Y-%m-%d")

    for month in months:
        assert (overtime["month_start_date"] == month).sum() == 5, month
        assert (ledger["month_start_date"] == month).sum() == 2 + 5 * 4, month


def test_the_ledger_books_the_bill_to_each_division(bill, ledger) -> None:
    october = bill[bill["BillingPeriodStart"].str.startswith("2026-10")]
    division = october["Tags"].map(lambda tags: json.loads(tags).get("division", "DIV-ENG"))
    billed = october.groupby(division)["BilledCost"].sum()
    booked = ledger[
        (ledger["month_start_date"] == "2026-10-01")
        & (ledger["account_category"] == "Cloud and AI expense")
    ].set_index("division_id")["actual_amount_usd"]

    pd.testing.assert_series_equal(
        booked.sort_index(), billed.sort_index().round(2), check_names=False, atol=0.01
    )


def test_the_planned_hire_is_decided_once(simulated) -> None:
    _, results, _ = simulated
    headcount = _latest(results, "headcount_plan", "record_key")
    support = headcount[
        (headcount["division_id"] == "DIV-SUPPORT")
        & (headcount["month_start_date"] >= "2026-07-01")
    ]

    assert (support["planned_headcount"] == 3).all()
    assert support["actual_headcount"].nunique() == 1


# --- Staff time on AI and the cloud services that support it -----------------------------------


@pytest.fixture(scope="module")
def timesheets(simulated) -> pd.DataFrame:
    _, results, _ = simulated
    return _latest(results, "timesheet_entries", "timesheet_entry_id")


def _entries_for(timesheets: pd.DataFrame, project: dict[str, str]) -> pd.DataFrame:
    return timesheets[timesheets["project_id"] == project["project_id"]]


def test_staff_time_on_ai_comes_out_of_the_normal_week(timesheets) -> None:
    ai_enablement = timesheets["project_id"].isin(AI_ENABLEMENT_PROJECT_IDS)
    usual = timesheets[~ai_enablement]
    weekly_hours = timesheets.groupby(["employee_id", "week_start_date"])["hours_worked"].sum()

    # Everyone still has one usual entry a week, and no week adds up to more than 40 hours.
    assert not usual.duplicated(["employee_id", "week_start_date"]).any()
    assert len(usual) == len(weekly_hours)
    assert weekly_hours.max() <= 40
    # AI enablement lines start with the first full week of the AI period (4 May 2026).
    assert timesheets.loc[ai_enablement, "week_start_date"].min() == "2026-05-04"


def test_everyone_is_trained_once_in_the_first_four_weeks_of_ai(timesheets) -> None:
    training = _entries_for(timesheets, AI_TRAINING_PROJECT)

    assert training.groupby("employee_id")["hours_worked"].sum().eq(5.0).all()
    assert training["employee_id"].nunique() == 10
    assert training["week_start_date"].between("2026-05-04", "2026-05-25").all()


def test_one_person_in_finance_operations_looks_after_the_ai_tools(timesheets) -> None:
    tool_care = _entries_for(timesheets, AI_TOOL_CARE_PROJECT)

    assert set(tool_care["employee_id"]) == {"EMP-009"}  # the first person in Finance Operations
    assert (tool_care["hours_worked"] > 0).all()
    assert tool_care["week_start_date"].min() == "2026-05-04"


def test_engineers_log_their_ai_work_in_jira_for_one_use_case_at_a_time(simulated) -> None:
    _, results, _ = simulated
    work = _latest(results, "ai_work_items", "work_item_id")

    assert set(work["employee_id"]) == {"EMP-007", "EMP-008"}
    assert (work["source_system"] == "Jira").all()
    assert work["source_record_id"].str.match(r"^AI-\d+$").all()
    assert (work["hours_worked"] > 0).all()
    # Each issue belongs to its use case's project.
    assert (
        work["project_id"]
        == work["use_case_id"].map(lambda use_case: USE_CASE_BY_ID[use_case].project)
    ).all()
    # Eight weeks of building from 4 May 2026, then looking after.
    building = work["week_start_date"] < "2026-06-29"
    assert (work.loc[building, "work_type"] == "Build use case").all()
    assert (work.loc[~building, "work_type"] == "Look after use case").all()


def test_cloud_services_supporting_ai_are_tagged_with_their_use_case(bill) -> None:
    tags = bill["Tags"].map(json.loads)
    supporting = bill[tags.map(lambda tag: "use_case" in tag)]
    search_index = supporting[supporting["ServiceName"] == "Amazon OpenSearch Service"]

    assert supporting["ChargePeriodStart"].min() == "2026-05-01 00:00:00"
    assert set(supporting["ServiceName"]) == {"Amazon OpenSearch Service", "Amazon CloudWatch"}
    # One search instance, running all day, every day.
    assert (search_index["ConsumedQuantity"] == 24).all()
    assert (search_index["BilledCost"] == 2.5).all()
