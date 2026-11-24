"""Generate synthetic input tables for the AI value dashboard mock company.

The mock company has 5 divisions, 2 employees per division and 4 projects.
Twelve months of data are produced: a six-month baseline with no AI, then a
six-month AI period in which 20% of work is a holdout with no AI support.

Each project is given a different AI value tier (great, medium, low,
negative). The tier settings live in AI_EFFECT_BY_PROJECT and in
OVERTIME_AND_CONTRACTOR_LEVELS_BY_DIVISION, so they are easy to change.

Usage:
    python generate_synthetic_data.py [output_directory]
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from use_cases import USE_CASE_ID_BY_TASK_TYPE, use_cases_table

logger = logging.getLogger("synthetic_data_generator")

# --------------------------------------------------------------------------
# Timeline
# --------------------------------------------------------------------------
RANDOM_SEED = 20261117
BASELINE_START = pd.Timestamp("2025-11-01")
AI_PERIOD_START = pd.Timestamp("2026-05-01")
DATA_END_EXCLUSIVE = pd.Timestamp("2026-11-01")
MONTH_STARTS = pd.date_range(BASELINE_START, periods=12, freq="MS")

BASELINE = "baseline"
AI_PERIOD = "ai_period"
AI_SUPPORTED = "ai_supported"
HOLDOUT = "holdout"
NOT_APPLICABLE = "not_applicable"

HOLDOUT_SHARE = 0.20
AI_ADOPTION_SHARE_WHEN_ASSIGNED = 0.95  # 5% of AI-supported tasks did not use AI

# --------------------------------------------------------------------------
# Reference data: divisions, projects, employees
# --------------------------------------------------------------------------
DIVISIONS = [
    {
        "division_id": "DIV-SALES",
        "division_name": "Sales",
        "work_system": "Salesforce",
        "primary_value_type": "Sales volume and margin",
    },
    {
        "division_id": "DIV-MKT",
        "division_name": "Marketing",
        "work_system": "Salesforce",
        "primary_value_type": "Sales volume, lower agency spend",
    },
    {
        "division_id": "DIV-SUPPORT",
        "division_name": "Customer Support",
        "work_system": "Zendesk",
        "primary_value_type": "Customer retention, labor savings",
    },
    {
        "division_id": "DIV-ENG",
        "division_name": "Engineering",
        "work_system": "Jira",
        "primary_value_type": "Labor savings, lower contractor spend",
    },
    {
        "division_id": "DIV-FINOPS",
        "division_name": "Finance Operations",
        "work_system": "Jira",
        "primary_value_type": "Labor savings, less overtime",
    },
]

# Four projects. Sales and Marketing both work on New Customer Acquisition;
# the project is owned by Sales.
PROJECTS = [
    {
        "project_id": "PRJ-SALES-01",
        "project_name": "New Customer Acquisition",
        "division_id": "DIV-SALES",
    },
    {"project_id": "PRJ-SUPPORT-01", "project_name": "Support Desk", "division_id": "DIV-SUPPORT"},
    {
        "project_id": "PRJ-ENG-01",
        "project_name": "Customer Portal Rebuild",
        "division_id": "DIV-ENG",
    },
    {
        "project_id": "PRJ-FINOPS-01",
        "project_name": "Month-End Close",
        "division_id": "DIV-FINOPS",
    },
]

PROJECT_BY_DIVISION = {
    "DIV-SALES": "PRJ-SALES-01",
    "DIV-MKT": "PRJ-SALES-01",
    "DIV-SUPPORT": "PRJ-SUPPORT-01",
    "DIV-ENG": "PRJ-ENG-01",
    "DIV-FINOPS": "PRJ-FINOPS-01",
}

AI_SEAT_MONTHLY_PRICE_USD_BY_DIVISION = {
    "DIV-SALES": 40.0,
    "DIV-MKT": 40.0,
    "DIV-SUPPORT": 40.0,
    "DIV-ENG": 60.0,
    "DIV-FINOPS": 40.0,
}

EMPLOYEES = [
    {
        "employee_id": "EMP-001",
        "employee_name": "Dana Whitfield",
        "division_id": "DIV-SALES",
        "job_title": "Account Executive",
        "loaded_hourly_rate_usd": 72.00,
    },
    {
        "employee_id": "EMP-002",
        "employee_name": "Marcus Oyelaran",
        "division_id": "DIV-SALES",
        "job_title": "Account Executive",
        "loaded_hourly_rate_usd": 68.00,
    },
    {
        "employee_id": "EMP-003",
        "employee_name": "Priya Venkataraman",
        "division_id": "DIV-MKT",
        "job_title": "Campaign Manager",
        "loaded_hourly_rate_usd": 61.00,
    },
    {
        "employee_id": "EMP-004",
        "employee_name": "Tomas Lindqvist",
        "division_id": "DIV-MKT",
        "job_title": "Content Marketer",
        "loaded_hourly_rate_usd": 58.00,
    },
    {
        "employee_id": "EMP-005",
        "employee_name": "Renee Castellano",
        "division_id": "DIV-SUPPORT",
        "job_title": "Support Specialist",
        "loaded_hourly_rate_usd": 47.00,
    },
    {
        "employee_id": "EMP-006",
        "employee_name": "Jamal Okafor",
        "division_id": "DIV-SUPPORT",
        "job_title": "Support Specialist",
        "loaded_hourly_rate_usd": 44.00,
    },
    {
        "employee_id": "EMP-007",
        "employee_name": "Mei-Ling Zhao",
        "division_id": "DIV-ENG",
        "job_title": "Senior Software Engineer",
        "loaded_hourly_rate_usd": 95.00,
    },
    {
        "employee_id": "EMP-008",
        "employee_name": "Elliot Brandvold",
        "division_id": "DIV-ENG",
        "job_title": "Software Engineer",
        "loaded_hourly_rate_usd": 88.00,
    },
    {
        "employee_id": "EMP-009",
        "employee_name": "Sofia Hartmann",
        "division_id": "DIV-FINOPS",
        "job_title": "Senior Accountant",
        "loaded_hourly_rate_usd": 66.00,
    },
    {
        "employee_id": "EMP-010",
        "employee_name": "Kwame Adjei",
        "division_id": "DIV-FINOPS",
        "job_title": "Accounts Payable Analyst",
        "loaded_hourly_rate_usd": 62.00,
    },
]


# --------------------------------------------------------------------------
# AI effect settings: one profile per project sets its value tier
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class AiEffectProfile:
    """How AI changes task outcomes on one project."""

    value_tier: str
    hands_on_hours_multiplier: float  # applied to tasks where AI was used
    rework_rate_without_ai: float
    rework_rate_with_ai: float
    quality_score_mean_without_ai: float
    quality_score_mean_with_ai: float
    waiting_hours_multiplier: float  # applied to tasks where AI was used
    task_volume_multiplier: float  # tasks completed per month in the AI period


AI_EFFECT_BY_PROJECT = {
    "PRJ-SUPPORT-01": AiEffectProfile("great", 0.62, 0.08, 0.05, 3.9, 4.3, 0.60, 1.20),
    "PRJ-SALES-01": AiEffectProfile("medium", 0.82, 0.10, 0.09, 3.8, 3.9, 0.85, 1.08),
    "PRJ-FINOPS-01": AiEffectProfile("low", 0.90, 0.06, 0.06, 4.0, 4.0, 0.95, 1.02),
    "PRJ-ENG-01": AiEffectProfile("negative", 0.97, 0.12, 0.26, 3.8, 3.3, 1.25, 1.00),
}


@dataclass(frozen=True)
class AiUsageProfile:
    """How a division uses the AI vendor's models."""

    ai_tool_name: str
    requests_per_task_mean: float
    input_tokens_mean: float
    output_tokens_mean: float
    large_model_share: float


AI_USAGE_BY_DIVISION = {
    "DIV-SALES": AiUsageProfile("Sales writing assistant", 3.0, 8_000, 1_500, 0.6),
    "DIV-MKT": AiUsageProfile("Content writing assistant", 3.0, 9_000, 2_500, 0.6),
    "DIV-SUPPORT": AiUsageProfile("Support reply assistant", 3.0, 5_000, 500, 0.3),
    "DIV-ENG": AiUsageProfile("Coding assistant", 6.0, 1_500_000, 30_000, 0.9),
    "DIV-FINOPS": AiUsageProfile("Document review assistant", 2.5, 6_000, 600, 0.3),
}

LARGE_MODEL = "Large model"
SMALL_MODEL = "Small model"
# Prices in millionths of a dollar per token, so cost sums stay exact.
TOKEN_PRICE_MICRO_USD = {
    LARGE_MODEL: {"input": 3.0, "output": 15.0},
    SMALL_MODEL: {"input": 0.25, "output": 1.25},
}
MICRO_USD_PER_USD = 1_000_000

# --------------------------------------------------------------------------
# Task settings
# --------------------------------------------------------------------------
# (task type, typical hands-on hours, share of the division's tasks)
TASK_TYPES_BY_DIVISION = {
    "DIV-MKT": [
        ("Campaign brief", 4.0, 0.25),
        ("Content piece", 5.0, 0.35),
        ("Lead qualification", 0.5, 0.40),
    ],
    "DIV-SUPPORT": [
        ("Billing question", 0.5, 0.40),
        ("Technical issue", 1.2, 0.45),
        ("Onboarding call", 1.5, 0.15),
    ],
    "DIV-ENG": [("Bug fix", 4.0, 0.45), ("New feature", 12.0, 0.25), ("Code review", 1.5, 0.30)],
    "DIV-FINOPS": [
        ("Invoice processed", 0.4, 0.55),
        ("Account reconciliation", 3.0, 0.15),
        ("Expense report review", 0.6, 0.30),
    ],
}
SALES_TASK_HOURS = {"Proposal drafted": 3.0, "Price quote": 1.5, "Customer follow-up": 0.75}
MONTHLY_TASKS_PER_EMPLOYEE = {"DIV-MKT": 28, "DIV-SUPPORT": 60, "DIV-ENG": 22, "DIV-FINOPS": 90}
MEAN_WAITING_HOURS_BY_DIVISION = {
    "DIV-SALES": 10.0,
    "DIV-MKT": 30.0,
    "DIV-SUPPORT": 6.0,
    "DIV-ENG": 40.0,
    "DIV-FINOPS": 12.0,
}
QUALITY_RATED_SHARE_BY_DIVISION = {
    "DIV-SALES": 0.5,
    "DIV-MKT": 0.5,
    "DIV-SUPPORT": 0.6,
    "DIV-ENG": 0.7,
    "DIV-FINOPS": 0.5,
}
SOURCE_RECORD_PREFIX_BY_DIVISION = {
    "DIV-SALES": "SF-ACT",
    "DIV-MKT": "SF-MKT",
    "DIV-SUPPORT": "ZD",
    "DIV-ENG": "ENG",
    "DIV-FINOPS": "FIN",
}
COMPLEXITY_LEVELS = ["Small", "Medium", "Large"]
COMPLEXITY_SHARES = [0.4, 0.4, 0.2]
COMPLEXITY_HOURS_MULTIPLIER = {"Small": 0.7, "Medium": 1.0, "Large": 1.5}
REWORK_EXTRA_HOURS_SHARE = 0.35
REWORK_WAITING_MULTIPLIER = 1.5
MONTHLY_TASK_COUNT_VARIATION = 0.05  # month-to-month spread in tasks completed

# --------------------------------------------------------------------------
# Sales and customer settings
# --------------------------------------------------------------------------
DEALS_CREATED_PER_MONTH = 30
# Deals opened in the month before the data starts and still open on day one, so the
# first baseline month has a normal sales workload.
PIPELINE_CARRIED_IN_MONTH_START = pd.Timestamp("2025-10-01")
HOLDOUT_DEALS_PER_MONTH = round(DEALS_CREATED_PER_MONTH * HOLDOUT_SHARE)
WIN_RATE_WITHOUT_AI = 0.30
WIN_RATE_WITH_AI = 0.37
SALES_CYCLE_DAYS_WITHOUT_AI = 38
SALES_CYCLE_DAYS_WITH_AI = 31
DISCOUNT_PERCENT_MEAN_WITHOUT_AI = 12.0
DISCOUNT_PERCENT_MEAN_WITH_AI = 11.0

EXISTING_CUSTOMER_COUNT = 400
RETENTION_RATE_WITHOUT_AI = 0.84
RETENTION_RATE_WITH_AI = 0.92
CANCELLATION_REASONS = [
    "Switched to a competitor",
    "Budget cut",
    "Slow support response",
    "Missing feature",
    "Company closed or acquired",
]

# --------------------------------------------------------------------------
# Overtime, contractor and hiring settings (monthly levels by division)
# --------------------------------------------------------------------------
# hours per month: (baseline level, AI period level)
OVERTIME_AND_CONTRACTOR_LEVELS_BY_DIVISION = {
    "DIV-SALES": {
        "overtime_hours": (20, 15),
        "contractor_hours": (8, 8),
        "contractor_hourly_rate_usd": 85.0,
    },
    "DIV-MKT": {
        "overtime_hours": (10, 8),
        "contractor_hours": (60, 45),
        "contractor_hourly_rate_usd": 90.0,
    },
    "DIV-SUPPORT": {
        "overtime_hours": (40, 12),
        "contractor_hours": (120, 40),
        "contractor_hourly_rate_usd": 55.0,
    },
    "DIV-ENG": {
        "overtime_hours": (25, 34),
        "contractor_hours": (80, 130),
        "contractor_hourly_rate_usd": 120.0,
    },
    "DIV-FINOPS": {
        "overtime_hours": (35, 29),
        "contractor_hours": (20, 18),
        "contractor_hourly_rate_usd": 75.0,
    },
}
AI_PERIOD_RAMP_BY_MONTH = [
    0.4,
    0.7,
    1.0,
    1.0,
    1.0,
    1.0,
]  # how quickly the AI period level is reached
OVERTIME_PAY_MULTIPLIER = 1.5
QUARTER_END_MONTHS = {3, 6, 9, 12}
FINANCE_QUARTER_END_OVERTIME_MULTIPLIER = 1.4
ACTUAL_HEADCOUNT_PER_DIVISION = 2
# The budget planned a third Customer Support hire from July 2026.
PLANNED_EXTRA_HIRE_START_BY_DIVISION = {"DIV-SUPPORT": pd.Timestamp("2026-07-01")}
WORK_HOURS_PER_YEAR = 2080

# --------------------------------------------------------------------------
# Cloud billing settings
# --------------------------------------------------------------------------
AI_VENDOR_NAME = "Example AI Vendor"
# (provider, service category, service name, charge description, unit, unit price, daily cost at weight 1.0)
CLOUD_SERVICE_LINES = [
    ("AWS", "Compute", "Amazon EC2", "On-demand instance hours", "Hours", 0.096, 40.0),
    ("AWS", "Storage", "Amazon S3", "Standard storage", "GB", 0.023, 8.0),
    ("AWS", "Databases", "Amazon RDS", "Database instance hours", "Hours", 0.171, 25.0),
    ("Google Cloud", "Analytics", "BigQuery", "Analysis, data scanned", "GB", 0.00625, 15.0),
    ("Google Cloud", "Storage", "Cloud Storage", "Standard storage", "GB", 0.020, 5.0),
]
CLOUD_USAGE_WEIGHT_BY_PROJECT = {
    "PRJ-SALES-01": 0.6,
    "PRJ-SUPPORT-01": 0.8,
    "PRJ-ENG-01": 2.5,
    "PRJ-FINOPS-01": 0.4,
}
UNTAGGED_CLOUD_CHARGE_SHARE = 0.10
CLOUD_MONTHLY_GROWTH_RATE = 0.01

# --------------------------------------------------------------------------
# Ledger settings
# --------------------------------------------------------------------------
COST_OF_SALES_SHARE_OF_REVENUE = 0.36
BUDGET_REVENUE_MONTHLY_GROWTH_RATE = 0.005
OTHER_OPERATING_EXPENSE_USD_BY_DIVISION = {
    "DIV-SALES": 9_000,
    "DIV-MKT": 14_000,
    "DIV-SUPPORT": 5_000,
    "DIV-ENG": 7_000,
    "DIV-FINOPS": 4_000,
}
AI_BUDGET_USD_PER_MONTH_BY_DIVISION = {
    "DIV-SALES": 200,
    "DIV-MKT": 200,
    "DIV-SUPPORT": 200,
    "DIV-ENG": 600,
    "DIV-FINOPS": 200,
}
# Untagged cloud charges are booked to Engineering in the ledger.
UNTAGGED_CLOUD_LEDGER_DIVISION = "DIV-ENG"


# ==========================================================================
# Small helpers
# ==========================================================================
def measurement_period_for(moment: pd.Timestamp) -> str:
    return BASELINE if moment < AI_PERIOD_START else AI_PERIOD


def measurement_period_end_exclusive(measurement_period: str) -> pd.Timestamp:
    return AI_PERIOD_START if measurement_period == BASELINE else DATA_END_EXCLUSIVE


def month_end_exclusive(month_start: pd.Timestamp) -> pd.Timestamp:
    return month_start + pd.offsets.MonthBegin(1)


def random_business_moment_between(
    rng: np.random.Generator, first_day: pd.Timestamp, last_day: pd.Timestamp
) -> pd.Timestamp:
    """A random weekday between 08:00 and 17:00, from first_day to last_day inclusive."""
    business_days = pd.bdate_range(first_day, last_day)
    if len(business_days) == 0:  # the range is a single weekend, so use the next working day
        business_days = pd.bdate_range(last_day, periods=1)
    business_day = business_days[rng.integers(len(business_days))]
    minutes_after_midnight = int(rng.integers(8 * 60, 17 * 60))
    return business_day + pd.Timedelta(minutes=minutes_after_midnight)


def random_business_moment(rng: np.random.Generator, month_start: pd.Timestamp) -> pd.Timestamp:
    """A random weekday between 08:00 and 17:00 in the given month."""
    return random_business_moment_between(
        rng, month_start, month_end_exclusive(month_start) - pd.Timedelta(days=1)
    )


def stratified_outcomes(rng: np.random.Generator, count: int, positive_rate: float) -> np.ndarray:
    """Shuffled true/false outcomes whose share of true values matches the rate as closely as possible."""
    outcomes = np.zeros(count, dtype=bool)
    outcomes[: round(count * positive_rate)] = True
    rng.shuffle(outcomes)
    return outcomes


def draw_task_assignment(rng: np.random.Generator, measurement_period: str) -> str:
    if measurement_period == BASELINE:
        return NOT_APPLICABLE
    return HOLDOUT if rng.random() < HOLDOUT_SHARE else AI_SUPPORTED


def draw_holdout_within_block(rng: np.random.Generator, task_count: int) -> np.ndarray:
    """Pick the holdout tasks at random from a block of similar tasks, keeping the share at 20%."""
    expected_holdout_count = task_count * HOLDOUT_SHARE
    holdout_count = int(expected_holdout_count) + int(rng.random() < expected_holdout_count % 1)
    is_holdout = np.zeros(task_count, dtype=bool)
    is_holdout[:holdout_count] = True
    rng.shuffle(is_holdout)
    return is_holdout


def draw_ai_was_used(rng: np.random.Generator, assignment_group: str) -> bool:
    return assignment_group == AI_SUPPORTED and rng.random() < AI_ADOPTION_SHARE_WHEN_ASSIGNED


def employees_in_division(division_id: str) -> list[dict]:
    return [employee for employee in EMPLOYEES if employee["division_id"] == division_id]


def average_loaded_hourly_rate(division_id: str) -> float:
    rates = [employee["loaded_hourly_rate_usd"] for employee in employees_in_division(division_id)]
    return sum(rates) / len(rates)


# ==========================================================================
# Reference tables
# ==========================================================================
def build_divisions() -> pd.DataFrame:
    return pd.DataFrame(DIVISIONS)


def build_projects() -> pd.DataFrame:
    return pd.DataFrame(PROJECTS)


def build_employees() -> pd.DataFrame:
    employees = pd.DataFrame(EMPLOYEES)
    employees["ai_seat_start_date"] = AI_PERIOD_START.date()
    return employees


# ==========================================================================
# Timesheets
# ==========================================================================
def build_timesheet_entries(rng: np.random.Generator) -> pd.DataFrame:
    first_monday = BASELINE_START + pd.offsets.Week(weekday=0)
    week_starts = pd.date_range(
        first_monday, DATA_END_EXCLUSIVE - pd.Timedelta(days=1), freq="W-MON"
    )
    entries = []
    for employee in EMPLOYEES:
        for week_start in week_starts:
            hours_worked = float(np.clip(np.round(rng.normal(38.5, 2.0) * 2) / 2, 24.0, 40.0))
            entries.append(
                {
                    "employee_id": employee["employee_id"],
                    "project_id": PROJECT_BY_DIVISION[employee["division_id"]],
                    "week_start_date": week_start.date(),
                    "hours_worked": hours_worked,
                }
            )
    timesheet_entries = pd.DataFrame(entries)
    timesheet_entries.insert(
        0,
        "timesheet_entry_id",
        [f"TS-{number:06d}" for number in range(1, len(timesheet_entries) + 1)],
    )
    return timesheet_entries


# ==========================================================================
# Sales deals
# ==========================================================================
def build_sales_deals(rng: np.random.Generator) -> pd.DataFrame:
    sales_employees = employees_in_division("DIV-SALES")
    deals = []
    for month_start in [PIPELINE_CARRIED_IN_MONTH_START, *MONTH_STARTS]:
        measurement_period = measurement_period_for(month_start)
        if measurement_period == BASELINE:
            assignment_groups = [NOT_APPLICABLE] * DEALS_CREATED_PER_MONTH
        else:
            assignment_groups = [HOLDOUT] * HOLDOUT_DEALS_PER_MONTH + [AI_SUPPORTED] * (
                DEALS_CREATED_PER_MONTH - HOLDOUT_DEALS_PER_MONTH
            )
            rng.shuffle(assignment_groups)
        for assignment_group in assignment_groups:
            is_ai_supported = assignment_group == AI_SUPPORTED
            created_date = random_business_moment(rng, month_start).normalize()
            sales_cycle_mean = (
                SALES_CYCLE_DAYS_WITH_AI if is_ai_supported else SALES_CYCLE_DAYS_WITHOUT_AI
            )
            sales_cycle_days = max(10, int(round(rng.normal(sales_cycle_mean, 9))))
            close_date = created_date + pd.Timedelta(days=sales_cycle_days)
            if close_date < BASELINE_START:
                continue  # closed before the data starts, so it is not part of the carried-in pipeline
            list_price_usd = float(round(rng.lognormal(np.log(11_500), 0.35), -2))
            discount_mean = (
                DISCOUNT_PERCENT_MEAN_WITH_AI
                if is_ai_supported
                else DISCOUNT_PERCENT_MEAN_WITHOUT_AI
            )
            discount_percent = float(
                np.clip(np.round(rng.normal(discount_mean, 4.0) * 2) / 2, 0.0, 30.0)
            )
            deals.append(
                {
                    "employee_id": sales_employees[rng.integers(len(sales_employees))][
                        "employee_id"
                    ],
                    "project_id": PROJECT_BY_DIVISION["DIV-SALES"],
                    "created_date": created_date,
                    "close_date": close_date if close_date < DATA_END_EXCLUSIVE else pd.NaT,
                    "expected_close_date": close_date,  # working column, not written to the CSV
                    "deal_outcome": "Open" if close_date >= DATA_END_EXCLUSIVE else "Closed",
                    "list_price_usd": list_price_usd,
                    "discount_percent": discount_percent,
                    "deal_amount_usd": round(list_price_usd * (1 - discount_percent / 100), 2),
                    "cost_to_deliver_usd": round(
                        list_price_usd * float(np.clip(rng.normal(0.35, 0.04), 0.2, 0.5)), 2
                    ),
                    "measurement_period": measurement_period,
                    "assignment_group": assignment_group,
                }
            )
    sales_deals = (
        pd.DataFrame(deals).sort_values("created_date", kind="stable").reset_index(drop=True)
    )

    # Decide won or lost for closed deals, so each group lands on its win rate.
    win_rate_by_group = {
        NOT_APPLICABLE: WIN_RATE_WITHOUT_AI,
        HOLDOUT: WIN_RATE_WITHOUT_AI,
        AI_SUPPORTED: WIN_RATE_WITH_AI,
    }
    for assignment_group, win_rate in win_rate_by_group.items():
        closed_in_group = (sales_deals["deal_outcome"] == "Closed") & (
            sales_deals["assignment_group"] == assignment_group
        )
        is_won = stratified_outcomes(rng, int(closed_in_group.sum()), win_rate)
        sales_deals.loc[closed_in_group, "deal_outcome"] = np.where(is_won, "Won", "Lost")

    sales_deals.insert(
        0, "deal_id", [f"DEAL-{number:04d}" for number in range(1, len(sales_deals) + 1)]
    )
    prospect_numbers = range(
        EXISTING_CUSTOMER_COUNT + 1, EXISTING_CUSTOMER_COUNT + len(sales_deals) + 1
    )
    sales_deals.insert(1, "customer_id", [f"CUST-{number:04d}" for number in prospect_numbers])
    return sales_deals


# ==========================================================================
# Customer subscriptions
# ==========================================================================
def build_customer_subscriptions(
    rng: np.random.Generator, sales_deals: pd.DataFrame
) -> pd.DataFrame:
    # Customers who subscribed before the data starts. Each renews once a year,
    # so each has exactly one renewal date inside the twelve months.
    existing_customers = []
    for customer_number in range(1, EXISTING_CUSTOMER_COUNT + 1):
        start_year = int(rng.integers(2022, 2026))
        start_month = int(rng.integers(1, 13))
        if start_year == 2025 and start_month > 10:
            start_year = 2024
        subscription_start_date = pd.Timestamp(
            year=start_year, month=start_month, day=int(rng.integers(1, 29))
        )
        renewal_year = 2025 if subscription_start_date.month >= 11 else 2026
        existing_customers.append(
            {
                "customer_id": f"CUST-{customer_number:04d}",
                "subscription_start_date": subscription_start_date,
                "monthly_recurring_revenue_usd": float(
                    round(rng.lognormal(np.log(850), 0.45), -1)
                ),
                "renewal_date": subscription_start_date.replace(year=renewal_year),
            }
        )
    existing = pd.DataFrame(existing_customers)

    # Customers created by won deals. Their first renewal falls after the data ends.
    won_deals = sales_deals[sales_deals["deal_outcome"] == "Won"]
    new_customers = pd.DataFrame(
        {
            "customer_id": won_deals["customer_id"].to_numpy(),
            "subscription_start_date": won_deals["close_date"].to_numpy(),
            "monthly_recurring_revenue_usd": (won_deals["deal_amount_usd"] / 12)
            .round(2)
            .to_numpy(),
            "renewal_date": (won_deals["close_date"] + pd.DateOffset(years=1)).to_numpy(),
        }
    )
    subscriptions = pd.concat([existing, new_customers], ignore_index=True)
    subscriptions["renewal_outcome"] = "Pending"
    subscriptions["cancellation_date"] = pd.NaT
    subscriptions["cancellation_reason"] = ""
    subscriptions["assignment_group"] = NOT_APPLICABLE

    def record_renewal_outcomes(renewing_customers: pd.Series, retention_rate: float) -> None:
        is_renewed = stratified_outcomes(rng, int(renewing_customers.sum()), retention_rate)
        subscriptions.loc[renewing_customers, "renewal_outcome"] = np.where(
            is_renewed, "Renewed", "Cancelled"
        )

    renews_in_baseline = subscriptions["renewal_date"] < AI_PERIOD_START
    record_renewal_outcomes(renews_in_baseline, RETENTION_RATE_WITHOUT_AI)

    # Every customer still subscribed when the AI period starts, or who joins
    # during it, sits wholly in one group: AI-supported or holdout.
    cancelled_in_baseline = renews_in_baseline & (subscriptions["renewal_outcome"] == "Cancelled")
    in_ai_period_population = ~cancelled_in_baseline
    is_holdout = stratified_outcomes(rng, int(in_ai_period_population.sum()), HOLDOUT_SHARE)
    subscriptions.loc[in_ai_period_population, "assignment_group"] = np.where(
        is_holdout, HOLDOUT, AI_SUPPORTED
    )

    renews_in_ai_period = (subscriptions["renewal_date"] >= AI_PERIOD_START) & (
        subscriptions["renewal_date"] < DATA_END_EXCLUSIVE
    )
    record_renewal_outcomes(
        renews_in_ai_period & (subscriptions["assignment_group"] == AI_SUPPORTED),
        RETENTION_RATE_WITH_AI,
    )
    record_renewal_outcomes(
        renews_in_ai_period & (subscriptions["assignment_group"] == HOLDOUT),
        RETENTION_RATE_WITHOUT_AI,
    )

    is_cancelled = subscriptions["renewal_outcome"] == "Cancelled"
    subscriptions.loc[is_cancelled, "cancellation_date"] = subscriptions.loc[
        is_cancelled, "renewal_date"
    ]
    subscriptions.loc[is_cancelled, "cancellation_reason"] = rng.choice(
        CANCELLATION_REASONS, size=int(is_cancelled.sum())
    )
    return subscriptions


# ==========================================================================
# Tasks
# ==========================================================================
def simulate_task_outcome(
    rng: np.random.Generator,
    division_id: str,
    project_id: str,
    typical_hands_on_hours: float,
    ai_was_used: bool,
) -> dict:
    """Effort, quality and elapsed time for one task, with the project's AI effect applied."""
    ai_effect = AI_EFFECT_BY_PROJECT[project_id]
    complexity = str(rng.choice(COMPLEXITY_LEVELS, p=COMPLEXITY_SHARES))
    rework_rate = (
        ai_effect.rework_rate_with_ai if ai_was_used else ai_effect.rework_rate_without_ai
    )
    needed_rework = bool(rng.random() < rework_rate)

    hands_on_hours = (
        typical_hands_on_hours * COMPLEXITY_HOURS_MULTIPLIER[complexity] * rng.lognormal(0.0, 0.25)
    )
    waiting_hours = rng.exponential(MEAN_WAITING_HOURS_BY_DIVISION[division_id])
    if ai_was_used:
        hands_on_hours *= ai_effect.hands_on_hours_multiplier
        waiting_hours *= ai_effect.waiting_hours_multiplier
    if needed_rework:
        hands_on_hours *= 1 + REWORK_EXTRA_HOURS_SHARE
        waiting_hours *= REWORK_WAITING_MULTIPLIER
    hands_on_hours = max(0.1, round(hands_on_hours, 2))

    quality_score = pd.NA
    if rng.random() < QUALITY_RATED_SHARE_BY_DIVISION[division_id]:
        quality_mean = (
            ai_effect.quality_score_mean_with_ai
            if ai_was_used
            else ai_effect.quality_score_mean_without_ai
        )
        if needed_rework:
            quality_mean -= 0.6
        quality_score = int(np.clip(round(rng.normal(quality_mean, 0.8)), 1, 5))

    return {
        "complexity": complexity,
        "hands_on_hours": hands_on_hours,
        "needed_rework": needed_rework,
        "quality_score": quality_score,
        "elapsed_hours": hands_on_hours + waiting_hours,
    }


def build_task_record(
    rng: np.random.Generator,
    employee: dict,
    task_type: str,
    typical_hands_on_hours: float,
    created_at: pd.Timestamp,
    assignment_group: str,
    customer_id: str = "",
    deal_id: str = "",
) -> dict:
    division_id = employee["division_id"]
    project_id = PROJECT_BY_DIVISION[division_id]
    measurement_period = measurement_period_for(created_at)
    ai_was_used = draw_ai_was_used(rng, assignment_group)
    outcome = simulate_task_outcome(
        rng, division_id, project_id, typical_hands_on_hours, ai_was_used
    )

    # Keep the whole task inside one measurement period.
    elapsed = pd.Timedelta(minutes=round(outcome.pop("elapsed_hours") * 60))
    latest_completion = measurement_period_end_exclusive(measurement_period) - pd.Timedelta(
        minutes=1
    )
    if created_at + elapsed > latest_completion:
        created_at = latest_completion - elapsed

    return {
        "source_system": next(
            d["work_system"] for d in DIVISIONS if d["division_id"] == division_id
        ),
        "division_id": division_id,
        "project_id": project_id,
        "employee_id": employee["employee_id"],
        "task_type": task_type,
        "complexity": outcome["complexity"],
        "created_at": created_at,
        "completed_at": created_at + elapsed,
        "hands_on_hours": outcome["hands_on_hours"],
        "needed_rework": outcome["needed_rework"],
        "quality_score": outcome["quality_score"],
        "measurement_period": measurement_period,
        "assignment_group": assignment_group,
        "ai_was_used": ai_was_used,
        "customer_id": customer_id,
        "deal_id": deal_id,
    }


def build_division_task_records(
    rng: np.random.Generator, division_id: str, customer_subscriptions: pd.DataFrame
) -> list[dict]:
    """Tasks for Marketing, Customer Support, Engineering and Finance Operations."""
    ai_effect = AI_EFFECT_BY_PROJECT[PROJECT_BY_DIVISION[division_id]]
    task_types = TASK_TYPES_BY_DIVISION[division_id]
    task_type_shares = [share for _, _, share in task_types]
    serves_customers = division_id == "DIV-SUPPORT"
    records = []
    for month_start in MONTH_STARTS:
        measurement_period = measurement_period_for(month_start)
        volume_multiplier = (
            ai_effect.task_volume_multiplier if measurement_period == AI_PERIOD else 1.0
        )
        if serves_customers:
            subscribed_all_month = customer_subscriptions[
                (customer_subscriptions["subscription_start_date"] <= month_start)
                & (
                    customer_subscriptions["cancellation_date"].isna()
                    | (
                        customer_subscriptions["cancellation_date"]
                        >= month_end_exclusive(month_start)
                    )
                )
            ]
        # Plan the month's tasks first: who does each one and what type it is.
        planned_tasks = []
        for employee in employees_in_division(division_id):
            expected_task_count = MONTHLY_TASKS_PER_EMPLOYEE[division_id] * volume_multiplier
            task_count = round(expected_task_count * rng.normal(1.0, MONTHLY_TASK_COUNT_VARIATION))
            for task_type_number in rng.choice(
                len(task_types), size=task_count, p=task_type_shares
            ):
                planned_tasks.append(
                    {
                        "employee": employee,
                        "task_type_number": int(task_type_number),
                        "assignment_group": NOT_APPLICABLE,
                        "customer_id": "",
                    }
                )

        if serves_customers:
            # A customer's support is wholly AI-supported or wholly holdout, so tasks follow the customer.
            for planned_task in planned_tasks:
                customer = subscribed_all_month.iloc[int(rng.integers(len(subscribed_all_month)))]
                planned_task["customer_id"] = customer["customer_id"]
                if measurement_period == AI_PERIOD:
                    planned_task["assignment_group"] = customer["assignment_group"]
        elif measurement_period == AI_PERIOD:
            for task_type_number in range(len(task_types)):
                tasks_of_type = [
                    task for task in planned_tasks if task["task_type_number"] == task_type_number
                ]
                for planned_task, is_holdout in zip(
                    tasks_of_type, draw_holdout_within_block(rng, len(tasks_of_type)), strict=True
                ):
                    planned_task["assignment_group"] = HOLDOUT if is_holdout else AI_SUPPORTED

        for planned_task in planned_tasks:
            task_type, typical_hands_on_hours, _ = task_types[planned_task["task_type_number"]]
            records.append(
                build_task_record(
                    rng,
                    planned_task["employee"],
                    task_type,
                    typical_hands_on_hours,
                    created_at=random_business_moment(rng, month_start),
                    assignment_group=planned_task["assignment_group"],
                    customer_id=planned_task["customer_id"],
                )
            )
    return records


def build_sales_task_records(rng: np.random.Generator, sales_deals: pd.DataFrame) -> list[dict]:
    """Sales tasks come from deals: one proposal, one or two quotes and a few follow-ups per deal."""
    employee_by_id = {employee["employee_id"]: employee for employee in EMPLOYEES}
    records = []
    for deal in sales_deals.itertuples(index=False):
        task_types_for_deal = (
            ["Proposal drafted"]
            + ["Price quote"] * int(rng.integers(1, 3))
            + ["Customer follow-up"] * int(rng.integers(2, 5))
        )
        for task_type in task_types_for_deal:
            created_at = random_business_moment_between(
                rng, deal.created_date, deal.expected_close_date
            )
            if not BASELINE_START <= created_at < DATA_END_EXCLUSIVE:
                continue  # work on this deal that falls outside the twelve months of data
            measurement_period = measurement_period_for(created_at)
            if measurement_period == BASELINE:
                assignment_group = NOT_APPLICABLE
            elif deal.assignment_group != NOT_APPLICABLE:
                assignment_group = deal.assignment_group  # tasks follow their deal's group
            else:
                # A baseline deal still being worked after AI arrives.
                assignment_group = draw_task_assignment(rng, measurement_period)
            records.append(
                build_task_record(
                    rng,
                    employee_by_id[deal.employee_id],
                    task_type,
                    SALES_TASK_HOURS[task_type],
                    created_at=created_at,
                    assignment_group=assignment_group,
                    customer_id=deal.customer_id,
                    deal_id=deal.deal_id,
                )
            )
    return records


def build_tasks(
    rng: np.random.Generator, sales_deals: pd.DataFrame, customer_subscriptions: pd.DataFrame
) -> pd.DataFrame:
    records = build_sales_task_records(rng, sales_deals)
    for division_id in TASK_TYPES_BY_DIVISION:
        records.extend(build_division_task_records(rng, division_id, customer_subscriptions))
    tasks = pd.DataFrame(records).sort_values("created_at", kind="stable").reset_index(drop=True)
    tasks["quality_score"] = tasks["quality_score"].astype("Int64")

    tasks.insert(0, "task_id", [f"TASK-{number:06d}" for number in range(1, len(tasks) + 1)])
    tasks.insert(
        tasks.columns.get_loc("task_type") + 1,
        "use_case_id",
        tasks["task_type"].map(USE_CASE_ID_BY_TASK_TYPE),
    )
    # A unit counts once it meets the quality bar, even after rework (decision 2).
    tasks["quality_status"] = np.where(tasks["needed_rework"], "after_rework", "first_time")
    tasks["rework_of_task_id"] = (
        ""  # rework records that point to an original task come in phase 2
    )
    record_number_within_division = tasks.groupby("division_id").cumcount() + 1
    record_prefix = tasks["division_id"].map(SOURCE_RECORD_PREFIX_BY_DIVISION)
    tasks.insert(
        2, "source_record_id", record_prefix + "-" + record_number_within_division.astype(str)
    )
    return tasks


# ==========================================================================
# AI usage events
# ==========================================================================
def build_ai_usage_events(rng: np.random.Generator, tasks: pd.DataFrame) -> pd.DataFrame:
    events = []
    for task in tasks[tasks["ai_was_used"]].itertuples(index=False):
        usage = AI_USAGE_BY_DIVISION[task.division_id]
        request_count = 1 + int(rng.poisson(usage.requests_per_task_mean - 1))
        task_minutes = max(1, int((task.completed_at - task.created_at).total_seconds() // 60))
        for _ in range(request_count):
            model_name = LARGE_MODEL if rng.random() < usage.large_model_share else SMALL_MODEL
            input_tokens = max(
                50, int(rng.lognormal(np.log(usage.input_tokens_mean) - 0.125, 0.5))
            )
            output_tokens = max(
                20, int(rng.lognormal(np.log(usage.output_tokens_mean) - 0.125, 0.5))
            )
            price = TOKEN_PRICE_MICRO_USD[model_name]
            events.append(
                {
                    "task_id": task.task_id,
                    "employee_id": task.employee_id,
                    "event_timestamp": task.created_at
                    + pd.Timedelta(minutes=int(rng.integers(0, task_minutes))),
                    "ai_tool_name": usage.ai_tool_name,
                    "model_name": model_name,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "input_cost_micro_usd": round(input_tokens * price["input"]),
                    "output_cost_micro_usd": round(output_tokens * price["output"]),
                }
            )
    ai_usage_events = (
        pd.DataFrame(events).sort_values("event_timestamp", kind="stable").reset_index(drop=True)
    )
    ai_usage_events.insert(
        0, "usage_event_id", [f"USE-{number:07d}" for number in range(1, len(ai_usage_events) + 1)]
    )
    ai_usage_events["usage_cost_usd"] = (
        ai_usage_events["input_cost_micro_usd"] + ai_usage_events["output_cost_micro_usd"]
    ) / MICRO_USD_PER_USD
    return ai_usage_events


# ==========================================================================
# Billing charges (FOCUS layout)
# ==========================================================================
def focus_timestamp(moments: pd.Series) -> pd.Series:
    return pd.to_datetime(moments).dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def focus_tags(**labels: str) -> str:
    return json.dumps(labels, separators=(",", ":"))


def build_cloud_usage_charges(rng: np.random.Generator) -> pd.DataFrame:
    charges = []
    charge_days = pd.date_range(
        BASELINE_START, DATA_END_EXCLUSIVE - pd.Timedelta(days=1), freq="D"
    )
    for charge_day in charge_days:
        months_since_start = (
            (charge_day.year - BASELINE_START.year) * 12 + charge_day.month - BASELINE_START.month
        )
        growth = (1 + CLOUD_MONTHLY_GROWTH_RATE) ** months_since_start
        for project in PROJECTS:
            usage_weight = CLOUD_USAGE_WEIGHT_BY_PROJECT[project["project_id"]]
            for (
                provider,
                category,
                service,
                description,
                unit,
                unit_price,
                daily_cost,
            ) in CLOUD_SERVICE_LINES:
                billed_cost = round(
                    daily_cost * usage_weight * growth * rng.lognormal(0.0, 0.15), 4
                )
                is_untagged = rng.random() < UNTAGGED_CLOUD_CHARGE_SHARE
                charges.append(
                    {
                        "ChargePeriodStart": charge_day,
                        "ChargePeriodEnd": charge_day + pd.Timedelta(days=1),
                        "BillingPeriodStart": charge_day.replace(day=1),
                        "ServiceProviderName": provider,
                        "ServiceCategory": category,
                        "ServiceName": service,
                        "ChargeCategory": "Usage",
                        "ChargeDescription": description,
                        "ConsumedQuantity": round(billed_cost / unit_price, 2),
                        "ConsumedUnit": unit,
                        "BilledCost": billed_cost,
                        "Tags": "{}"
                        if is_untagged
                        else focus_tags(
                            division=project["division_id"], project=project["project_id"]
                        ),
                    }
                )
    return pd.DataFrame(charges)


def build_ai_usage_charges(ai_usage_events: pd.DataFrame, tasks: pd.DataFrame) -> pd.DataFrame:
    """Daily AI usage charges, summed from the usage log so the two always reconcile."""
    events = ai_usage_events.merge(
        tasks[["task_id", "division_id", "project_id"]], on="task_id", validate="m:1"
    )
    events["charge_day"] = events["event_timestamp"].dt.normalize()
    token_directions = {
        "Input": ("input_tokens", "input_cost_micro_usd"),
        "Output": ("output_tokens", "output_cost_micro_usd"),
    }
    charges_by_direction = []
    for direction, (tokens_column, cost_column) in token_directions.items():
        daily = events.groupby(
            ["charge_day", "division_id", "project_id", "model_name"], as_index=False
        ).agg(ConsumedQuantity=(tokens_column, "sum"), cost_micro_usd=(cost_column, "sum"))
        daily["ChargeDescription"] = direction + " tokens, " + daily["model_name"].str.lower()
        charges_by_direction.append(daily)
    daily_charges = pd.concat(charges_by_direction, ignore_index=True)
    return pd.DataFrame(
        {
            "ChargePeriodStart": daily_charges["charge_day"],
            "ChargePeriodEnd": daily_charges["charge_day"] + pd.Timedelta(days=1),
            "BillingPeriodStart": daily_charges["charge_day"].dt.to_period("M").dt.start_time,
            "ServiceProviderName": AI_VENDOR_NAME,
            "ServiceCategory": "AI and Machine Learning",
            "ServiceName": "Model API",
            "ChargeCategory": "Usage",
            "ChargeDescription": daily_charges["ChargeDescription"],
            "ConsumedQuantity": daily_charges["ConsumedQuantity"],
            "ConsumedUnit": "Tokens",
            "BilledCost": daily_charges["cost_micro_usd"] / MICRO_USD_PER_USD,
            "Tags": [
                focus_tags(division=division_id, project=project_id)
                for division_id, project_id in zip(
                    daily_charges["division_id"], daily_charges["project_id"], strict=True
                )
            ],
        }
    )


def build_ai_seat_charges() -> pd.DataFrame:
    charges = []
    for month_start in MONTH_STARTS[MONTH_STARTS >= AI_PERIOD_START]:
        for employee in EMPLOYEES:
            division_id = employee["division_id"]
            charges.append(
                {
                    "ChargePeriodStart": month_start,
                    "ChargePeriodEnd": month_end_exclusive(month_start),
                    "BillingPeriodStart": month_start,
                    "ServiceProviderName": AI_VENDOR_NAME,
                    "ServiceCategory": "AI and Machine Learning",
                    "ServiceName": "AI Assistant Seats",
                    "ChargeCategory": "Purchase",
                    "ChargeDescription": "AI assistant seat, monthly",
                    "ConsumedQuantity": 1,
                    "ConsumedUnit": "Seats",
                    "BilledCost": AI_SEAT_MONTHLY_PRICE_USD_BY_DIVISION[division_id],
                    "Tags": focus_tags(
                        division=division_id,
                        project=PROJECT_BY_DIVISION[division_id],
                        employee=employee["employee_id"],
                    ),
                }
            )
    return pd.DataFrame(charges)


def build_billing_charges(
    rng: np.random.Generator, ai_usage_events: pd.DataFrame, tasks: pd.DataFrame
) -> pd.DataFrame:
    billing_charges = (
        pd.concat(
            [
                build_cloud_usage_charges(rng),
                build_ai_usage_charges(ai_usage_events, tasks),
                build_ai_seat_charges(),
            ],
            ignore_index=True,
        )
        .sort_values(["ChargePeriodStart", "ServiceProviderName", "ServiceName"], kind="stable")
        .reset_index(drop=True)
    )
    billing_charges["EffectiveCost"] = billing_charges["BilledCost"]
    billing_charges["BillingCurrency"] = "USD"
    return billing_charges[
        [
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
        ]
    ]


# ==========================================================================
# Overtime, contractors and hiring plan
# ==========================================================================
def monthly_hours(rng: np.random.Generator, levels: dict, measure: str, ai_ramp: float) -> float:
    """One month's overtime or contractor hours: the baseline level moved toward the AI period level."""
    baseline_level, ai_period_level = levels[measure]
    expected_hours = baseline_level + (ai_period_level - baseline_level) * ai_ramp
    return expected_hours * rng.normal(1.0, 0.08)


def build_overtime_and_contractor_spend(rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    for division in DIVISIONS:
        division_id = division["division_id"]
        levels = OVERTIME_AND_CONTRACTOR_LEVELS_BY_DIVISION[division_id]
        for month_number, month_start in enumerate(MONTH_STARTS):
            ai_ramp = (
                0.0 if month_start < AI_PERIOD_START else AI_PERIOD_RAMP_BY_MONTH[month_number - 6]
            )

            overtime_hours = monthly_hours(rng, levels, "overtime_hours", ai_ramp)
            if division_id == "DIV-FINOPS" and month_start.month in QUARTER_END_MONTHS:
                overtime_hours *= FINANCE_QUARTER_END_OVERTIME_MULTIPLIER
            overtime_hours = round(max(0.0, overtime_hours), 1)
            contractor_hours = round(
                max(0.0, monthly_hours(rng, levels, "contractor_hours", ai_ramp)), 1
            )
            rows.append(
                {
                    "month_start_date": month_start.date(),
                    "division_id": division_id,
                    "overtime_hours": overtime_hours,
                    "overtime_cost_usd": round(
                        overtime_hours
                        * average_loaded_hourly_rate(division_id)
                        * OVERTIME_PAY_MULTIPLIER,
                        2,
                    ),
                    "contractor_hours": contractor_hours,
                    "contractor_cost_usd": round(
                        contractor_hours * levels["contractor_hourly_rate_usd"], 2
                    ),
                }
            )
    return pd.DataFrame(rows)


def build_headcount_plan() -> pd.DataFrame:
    rows = []
    for division in DIVISIONS:
        division_id = division["division_id"]
        extra_hire_start = PLANNED_EXTRA_HIRE_START_BY_DIVISION.get(division_id)
        for month_start in MONTH_STARTS:
            has_planned_extra_hire = (
                extra_hire_start is not None and month_start >= extra_hire_start
            )
            rows.append(
                {
                    "month_start_date": month_start.date(),
                    "division_id": division_id,
                    "planned_headcount": ACTUAL_HEADCOUNT_PER_DIVISION
                    + int(has_planned_extra_hire),
                    "actual_headcount": ACTUAL_HEADCOUNT_PER_DIVISION,
                    "planned_hire_annual_cost_usd": round(
                        average_loaded_hourly_rate(division_id) * WORK_HOURS_PER_YEAR, -3
                    ),
                }
            )
    return pd.DataFrame(rows)


# ==========================================================================
# Monthly ledger (built from the other tables so the numbers agree)
# ==========================================================================
def monthly_regular_labor_cost(timesheet_entries: pd.DataFrame) -> pd.Series:
    """Regular labor cost by division and month, spreading each week's hours over Monday to Friday."""
    employees = pd.DataFrame(EMPLOYEES)[["employee_id", "division_id", "loaded_hourly_rate_usd"]]
    entries = timesheet_entries.merge(employees, on="employee_id", validate="m:1")
    workdays = entries.loc[entries.index.repeat(5)].copy()
    workdays["workday"] = pd.to_datetime(workdays["week_start_date"]) + pd.to_timedelta(
        np.tile(np.arange(5), len(entries)), unit="D"
    )
    workdays["labor_cost_usd"] = workdays["hours_worked"] / 5 * workdays["loaded_hourly_rate_usd"]
    workdays["month_start_date"] = workdays["workday"].dt.to_period("M").dt.start_time
    return workdays.groupby(["division_id", "month_start_date"])["labor_cost_usd"].sum()


def monthly_cloud_and_ai_cost(billing_charges: pd.DataFrame) -> pd.Series:
    charged_division = billing_charges["Tags"].map(
        lambda tags: json.loads(tags).get("division", UNTAGGED_CLOUD_LEDGER_DIVISION)
    )
    monthly_cost = billing_charges.groupby(
        [
            charged_division.rename("division_id"),
            billing_charges["BillingPeriodStart"].rename("month_start_date"),
        ]
    )["BilledCost"].sum()
    # A division with no charges in a month (Marketing before AI seats start) gets zero, not a gap.
    every_division_and_month = pd.MultiIndex.from_product(
        [[division["division_id"] for division in DIVISIONS], MONTH_STARTS],
        names=["division_id", "month_start_date"],
    )
    return monthly_cost.reindex(every_division_and_month, fill_value=0.0)


def monthly_subscription_revenue(customer_subscriptions: pd.DataFrame) -> pd.Series:
    revenue_by_month = {}
    for month_start in MONTH_STARTS:
        mid_month = month_start + pd.Timedelta(days=14)
        is_subscribed = (customer_subscriptions["subscription_start_date"] <= mid_month) & (
            customer_subscriptions["cancellation_date"].isna()
            | (customer_subscriptions["cancellation_date"] > mid_month)
        )
        revenue_by_month[month_start] = customer_subscriptions.loc[
            is_subscribed, "monthly_recurring_revenue_usd"
        ].sum()
    return pd.Series(revenue_by_month)


def build_ledger_monthly(
    rng: np.random.Generator,
    timesheet_entries: pd.DataFrame,
    billing_charges: pd.DataFrame,
    customer_subscriptions: pd.DataFrame,
    overtime_and_contractor_spend: pd.DataFrame,
    headcount_plan: pd.DataFrame,
) -> pd.DataFrame:
    regular_labor = monthly_regular_labor_cost(timesheet_entries)
    cloud_and_ai = monthly_cloud_and_ai_cost(billing_charges)
    revenue = monthly_subscription_revenue(customer_subscriptions)
    overtime_and_contractors = overtime_and_contractor_spend.assign(
        month_start_date=pd.to_datetime(overtime_and_contractor_spend["month_start_date"])
    ).set_index(["division_id", "month_start_date"])
    plan = headcount_plan.assign(
        month_start_date=pd.to_datetime(headcount_plan["month_start_date"])
    ).set_index(["division_id", "month_start_date"])
    baseline_months = MONTH_STARTS[MONTH_STARTS < AI_PERIOD_START]

    rows = []

    def add_ledger_row(
        month_start, division_id, account_category, actual_amount, budget_amount
    ) -> None:
        rows.append(
            {
                "month_start_date": month_start.date(),
                "division_id": division_id,
                "account_category": account_category,
                "actual_amount_usd": round(float(actual_amount), 2),
                "budget_amount_usd": round(float(budget_amount), 2),
            }
        )

    for month_number, month_start in enumerate(MONTH_STARTS):
        is_ai_period = month_start >= AI_PERIOD_START
        budget_revenue = (
            revenue[MONTH_STARTS[0]] * (1 + BUDGET_REVENUE_MONTHLY_GROWTH_RATE) ** month_number
        )
        add_ledger_row(month_start, "DIV-SALES", "Revenue", revenue[month_start], budget_revenue)
        add_ledger_row(
            month_start,
            "DIV-SALES",
            "Cost of sales",
            revenue[month_start] * COST_OF_SALES_SHARE_OF_REVENUE * rng.normal(1.0, 0.02),
            budget_revenue * COST_OF_SALES_SHARE_OF_REVENUE,
        )

        for division in DIVISIONS:
            division_id = division["division_id"]
            key = (division_id, month_start)

            # Labor: regular hours plus overtime. The budget also carries any planned extra hire.
            actual_labor = (
                regular_labor[key] + overtime_and_contractors.loc[key, "overtime_cost_usd"]
            )
            baseline_labor = np.mean(
                [
                    regular_labor[(division_id, month)]
                    + overtime_and_contractors.loc[(division_id, month), "overtime_cost_usd"]
                    for month in baseline_months
                ]
            )
            planned_extra_hires = (
                plan.loc[key, "planned_headcount"] - ACTUAL_HEADCOUNT_PER_DIVISION
            )
            budget_labor = (
                baseline_labor
                + planned_extra_hires * plan.loc[key, "planned_hire_annual_cost_usd"] / 12
            )
            add_ledger_row(month_start, division_id, "Labor expense", actual_labor, budget_labor)

            baseline_contractor = np.mean(
                [
                    overtime_and_contractors.loc[(division_id, month), "contractor_cost_usd"]
                    for month in baseline_months
                ]
            )
            add_ledger_row(
                month_start,
                division_id,
                "Contractor expense",
                overtime_and_contractors.loc[key, "contractor_cost_usd"],
                baseline_contractor,
            )

            baseline_cloud = np.mean(
                [cloud_and_ai[(division_id, month)] for month in baseline_months]
            )
            budget_cloud_and_ai = baseline_cloud + (
                AI_BUDGET_USD_PER_MONTH_BY_DIVISION[division_id] if is_ai_period else 0
            )
            add_ledger_row(
                month_start,
                division_id,
                "Cloud and AI expense",
                cloud_and_ai[key],
                budget_cloud_and_ai,
            )

            other_expense_budget = OTHER_OPERATING_EXPENSE_USD_BY_DIVISION[division_id]
            add_ledger_row(
                month_start,
                division_id,
                "Other operating expense",
                other_expense_budget * rng.normal(1.0, 0.05),
                other_expense_budget,
            )
    return pd.DataFrame(rows)


# ==========================================================================
# Writing CSV files
# ==========================================================================
def write_table_to_csv(table: pd.DataFrame, table_name: str, output_directory: Path) -> None:
    destination = output_directory / f"{table_name}.csv"
    # Unix line endings, so the same seed writes byte-identical files on every operating system.
    table.to_csv(destination, index=False, lineterminator="\n")
    logger.info(
        "Wrote table %-30s -> %s (%d rows, %d columns, %d bytes)",
        table_name,
        destination,
        len(table),
        len(table.columns),
        destination.stat().st_size,
    )


def format_for_csv(
    tasks: pd.DataFrame,
    ai_usage_events: pd.DataFrame,
    billing_charges: pd.DataFrame,
    sales_deals: pd.DataFrame,
    customer_subscriptions: pd.DataFrame,
) -> dict[str, pd.DataFrame]:
    """Drop working columns and turn dates into the text formats the data dictionary describes."""
    tasks_for_csv = tasks.copy()
    for column in ["created_at", "completed_at"]:
        tasks_for_csv[column] = tasks_for_csv[column].dt.strftime("%Y-%m-%d %H:%M:%S")

    events_for_csv = ai_usage_events.drop(
        columns=["input_cost_micro_usd", "output_cost_micro_usd"]
    )
    events_for_csv["event_timestamp"] = events_for_csv["event_timestamp"].dt.strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    charges_for_csv = billing_charges.copy()
    for column in ["ChargePeriodStart", "ChargePeriodEnd", "BillingPeriodStart"]:
        charges_for_csv[column] = focus_timestamp(charges_for_csv[column])

    deals_for_csv = sales_deals.drop(columns=["expected_close_date"])
    subscriptions_for_csv = customer_subscriptions.copy()
    for table, date_columns in [
        (deals_for_csv, ["created_date", "close_date"]),
        (subscriptions_for_csv, ["subscription_start_date", "renewal_date", "cancellation_date"]),
    ]:
        for column in date_columns:
            table[column] = table[column].dt.strftime("%Y-%m-%d")

    return {
        "tasks": tasks_for_csv,
        "ai_usage_events": events_for_csv,
        "billing_charges": charges_for_csv,
        "sales_deals": deals_for_csv,
        "customer_subscriptions": subscriptions_for_csv,
    }


def generate_synthetic_data(output_directory: Path) -> None:
    rng = np.random.default_rng(RANDOM_SEED)
    output_directory.mkdir(parents=True, exist_ok=True)
    logger.info(
        "Generating synthetic data: baseline %s to %s, AI period %s to %s, random seed %d",
        BASELINE_START.date(),
        (AI_PERIOD_START - pd.Timedelta(days=1)).date(),
        AI_PERIOD_START.date(),
        (DATA_END_EXCLUSIVE - pd.Timedelta(days=1)).date(),
        RANDOM_SEED,
    )
    for project in PROJECTS:
        logger.info(
            "Project %s (%s) is set to the '%s' AI value tier",
            project["project_id"],
            project["project_name"],
            AI_EFFECT_BY_PROJECT[project["project_id"]].value_tier,
        )

    timesheet_entries = build_timesheet_entries(rng)
    sales_deals = build_sales_deals(rng)
    logger.info("Built %d sales deals", len(sales_deals))
    customer_subscriptions = build_customer_subscriptions(rng, sales_deals)
    logger.info(
        "Built %d customer subscriptions from %d existing customers and %d won deals",
        len(customer_subscriptions),
        EXISTING_CUSTOMER_COUNT,
        len(customer_subscriptions) - EXISTING_CUSTOMER_COUNT,
    )
    tasks = build_tasks(rng, sales_deals, customer_subscriptions)
    logger.info(
        "Built %d tasks from %d sales deals and %d customer subscriptions",
        len(tasks),
        len(sales_deals),
        len(customer_subscriptions),
    )
    ai_usage_events = build_ai_usage_events(rng, tasks)
    # The number of AI requests each task made: 0 where AI was not used.
    tasks["ai_request_count"] = (
        tasks["task_id"].map(ai_usage_events["task_id"].value_counts()).fillna(0).astype(int)
    )
    logger.info(
        "Built %d AI usage events from %d tasks where AI was used",
        len(ai_usage_events),
        int(tasks["ai_was_used"].sum()),
    )
    billing_charges = build_billing_charges(rng, ai_usage_events, tasks)
    logger.info(
        "Built %d billing charges, including AI usage charges summed from %d AI usage events",
        len(billing_charges),
        len(ai_usage_events),
    )
    overtime_and_contractor_spend = build_overtime_and_contractor_spend(rng)
    headcount_plan = build_headcount_plan()
    ledger_monthly = build_ledger_monthly(
        rng,
        timesheet_entries,
        billing_charges,
        customer_subscriptions,
        overtime_and_contractor_spend,
        headcount_plan,
    )
    logger.info(
        "Built %d ledger rows from timesheets, billing charges, subscriptions and overtime",
        len(ledger_monthly),
    )

    tables = {
        "use_cases": use_cases_table(),
        "divisions": build_divisions(),
        "projects": build_projects(),
        "employees": build_employees(),
        "timesheet_entries": timesheet_entries,
        "overtime_and_contractor_spend": overtime_and_contractor_spend,
        "headcount_plan": headcount_plan,
        "ledger_monthly": ledger_monthly,
        **format_for_csv(
            tasks, ai_usage_events, billing_charges, sales_deals, customer_subscriptions
        ),
    }
    for table_name, table in tables.items():
        write_table_to_csv(table, table_name, output_directory)
    logger.info(
        "Finished: %d tables, %d rows in total, written to %s",
        len(tables),
        sum(len(table) for table in tables.values()),
        output_directory,
    )


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    default_output_directory = Path(__file__).resolve().parent / "data"
    generate_synthetic_data(Path(sys.argv[1]) if len(sys.argv) > 1 else default_output_directory)
