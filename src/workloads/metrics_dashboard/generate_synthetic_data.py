"""Generate synthetic input tables for the AI value dashboard mock company.

The mock company has 5 divisions, 2 employees per division, 4 projects and ten AI use cases.
Twelve months of data are produced: a six-month baseline with no AI, then a six-month AI period in
which part of the work is a no-AI group, for comparison.

No use case is assigned a value level. Each use case's value drivers (adoption, usable output,
review time, rework, AI cost, realization) are drawn at random from the ranges in
value_driver_settings.py, and value follows from them. The generator then measures each use case's
headline return per dollar of AI cost with value_calculations.py, and tries the next seed until
each of the four levels (great, medium, low, negative) appears at least twice, in different
divisions. The seed used is written to generation_summary.json beside the tables.

Usage:
    python generate_synthetic_data.py [output_directory]
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import value_driver_settings as settings
from use_cases import USE_CASE_BY_ID, USE_CASE_ID_BY_TASK_TYPE, USE_CASES, use_cases_table
from value_calculations import SEAT_SPLIT_BY_REQUESTS, headline_values, levels_meet_the_rule

logger = logging.getLogger("synthetic_data_generator")

# --------------------------------------------------------------------------
# Timeline
# --------------------------------------------------------------------------
BASELINE_START = pd.Timestamp("2025-11-01")
AI_PERIOD_START = pd.Timestamp("2026-05-01")
DATA_END_EXCLUSIVE = pd.Timestamp("2026-11-01")
MONTH_STARTS = pd.date_range(BASELINE_START, periods=12, freq="MS")

BASELINE = "baseline"
AI_PERIOD = "ai_period"
AI_SUPPORTED = "ai_supported"
HOLDOUT = "holdout"
NOT_APPLICABLE = "not_applicable"

SYNTHETIC_DATA_LABEL = "Synthetic: effects assigned at random."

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
# Value drivers: drawn at random per use case (decision 7), never assigned by kind
# --------------------------------------------------------------------------
IMPROVING = "improving"
DECLINING = "declining"


@dataclass(frozen=True)
class UseCaseDrivers:
    """The randomly drawn value drivers of one use case. Ranges are in value_driver_settings.py."""

    use_case_id: str
    adoption_rate: float
    usable_output_share: float
    review_share_of_task_time: float
    rework_rate_ratio: float
    token_cost_share_of_labor_saved: float
    realization_rate: float
    replaceable_time_share: float
    outcome_lift: float  # change in renewal or win probability with AI; 0 without an outcome
    catch_rate_lift: float  # change in defects or payment errors caught with AI; 0 otherwise
    trend: str  # IMPROVING, DECLINING or ""

    def adoption_rate_in(self, ai_month_number: int) -> float:
        if self.trend == IMPROVING:
            return self.adoption_rate * settings.IMPROVING_ADOPTION_MULTIPLIERS[ai_month_number]
        return self.adoption_rate

    def rework_rate_ratio_in(self, ai_month_number: int) -> float:
        if self.trend == DECLINING:
            return self.rework_rate_ratio * settings.DECLINING_REWORK_MULTIPLIERS[ai_month_number]
        return self.rework_rate_ratio


def draw_value_drivers(rng: np.random.Generator) -> dict[str, UseCaseDrivers]:
    """Draw every use case's drivers, and pick one use case that improves and one that declines."""
    use_case_ids = [use_case.use_case_id for use_case in USE_CASES]
    improving, declining = rng.choice(use_case_ids, size=2, replace=False)
    drivers = {}
    for use_case in USE_CASES:
        drawn = {}
        for name, (low, high) in settings.DRIVER_RANGES.items():
            if name in settings.LOG_SCALE_DRIVERS:
                drawn[name] = float(np.exp(rng.uniform(np.log(low), np.log(high))))
            else:
                drawn[name] = float(rng.uniform(low, high))
        outcome_lift = (
            float(rng.uniform(*settings.OUTCOME_LIFT_RANGE)) if use_case.outcome_metric else 0.0
        )
        catch_rate_lift = 0.0
        if use_case.use_case_id == "UC-ENG-02":
            catch_rate_lift = float(rng.uniform(*settings.DEFECT_CATCH_RATE_LIFT_RANGE))
        elif use_case.use_case_id == "UC-FIN-01":
            catch_rate_lift = float(rng.uniform(*settings.PAYMENT_ERROR_CATCH_RATE_LIFT_RANGE))
        trend = {improving: IMPROVING, declining: DECLINING}.get(use_case.use_case_id, "")
        drivers[use_case.use_case_id] = UseCaseDrivers(
            use_case.use_case_id,
            **drawn,
            outcome_lift=outcome_lift,
            catch_rate_lift=catch_rate_lift,
            trend=trend,
        )
    return drivers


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
    # Lead qualification is not drawn here: there is one task per lead (see build_leads_and_sales_deals).
    "DIV-MKT": [
        ("Campaign brief", 4.0, 0.42),
        ("Content piece", 5.0, 0.58),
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
LEAD_QUALIFICATION_HOURS = 0.5
# Marketing: briefs and content only; its lead qualification tasks come one per lead.
MONTHLY_TASKS_PER_EMPLOYEE = {"DIV-MKT": 17, "DIV-SUPPORT": 60, "DIV-ENG": 22, "DIV-FINOPS": 90}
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
# Leads and deals opened in the month before the data starts and still open on day one, so the
# first baseline month has a normal sales workload.
PIPELINE_CARRIED_IN_MONTH_START = pd.Timestamp("2025-10-01")
DAYS_FROM_QUALIFIED_LEAD_TO_DEAL = (1, 5)  # inclusive range
SALES_CYCLE_DAYS_MEAN = 38
SALES_CYCLE_DAYS_SHORTER_WITH_FOLLOW_UP_AI = 5
DISCOUNT_PERCENT_MEAN = 12.0
DISCOUNT_PERCENT_LOWER_WITH_PROPOSAL_AI = 1.0

EXISTING_CUSTOMER_COUNT = 400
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
# Baseline hours per month. In the AI period, realized saved hours (saved hours times the
# realization rate) reduce overtime first, then contractor hours; extra hours add overtime.
OVERTIME_AND_CONTRACTOR_BASELINE_BY_DIVISION = {
    "DIV-SALES": {"overtime_hours": 20, "contractor_hours": 8, "contractor_hourly_rate_usd": 85.0},
    "DIV-MKT": {"overtime_hours": 10, "contractor_hours": 60, "contractor_hourly_rate_usd": 90.0},
    "DIV-SUPPORT": {
        "overtime_hours": 40,
        "contractor_hours": 120,
        "contractor_hourly_rate_usd": 55.0,
    },
    "DIV-ENG": {"overtime_hours": 25, "contractor_hours": 80, "contractor_hourly_rate_usd": 120.0},
    "DIV-FINOPS": {
        "overtime_hours": 35,
        "contractor_hours": 20,
        "contractor_hourly_rate_usd": 75.0,
    },
}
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
    return draw_no_ai_group(rng, measurement_period, settings.NO_AI_SHARE)


def draw_no_ai_group(rng: np.random.Generator, measurement_period: str, no_ai_share: float) -> str:
    """not_applicable in the baseline; in the AI period, holdout (no AI) with the given probability."""
    if measurement_period == BASELINE:
        return NOT_APPLICABLE
    return HOLDOUT if rng.random() < no_ai_share else AI_SUPPORTED


def ai_month_number(moment: pd.Timestamp) -> int:
    """0 for May 2026, the first AI month, up to 5 for October 2026."""
    return (moment.year - AI_PERIOD_START.year) * 12 + moment.month - AI_PERIOD_START.month


def draw_holdout_within_block(rng: np.random.Generator, task_count: int) -> np.ndarray:
    """Pick the holdout tasks at random from a block of similar tasks, keeping the share at 20%."""
    expected_holdout_count = task_count * settings.NO_AI_SHARE
    holdout_count = int(expected_holdout_count) + int(rng.random() < expected_holdout_count % 1)
    is_holdout = np.zeros(task_count, dtype=bool)
    is_holdout[:holdout_count] = True
    rng.shuffle(is_holdout)
    return is_holdout


def draw_ai_was_used(
    rng: np.random.Generator, assignment_group: str, drivers: UseCaseDrivers, moment: pd.Timestamp
) -> bool:
    """Assignment is the plan; adoption is whether the employee actually used AI."""
    if assignment_group != AI_SUPPORTED:
        return False
    return bool(rng.random() < drivers.adoption_rate_in(ai_month_number(moment)))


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
def won_probability(
    lead_group: str, proposal_group: str, follow_up_group: str, drivers: dict
) -> float:
    """The base win rate plus the lift of each "deal won" use case whose AI was on for the deal."""
    probability = settings.WIN_RATE_WITHOUT_AI
    for group, use_case_id in [
        (lead_group, "UC-MKT-02"),
        (proposal_group, "UC-SALES-01"),
        (follow_up_group, "UC-SALES-02"),
    ]:
        if group == AI_SUPPORTED:
            probability += drivers[use_case_id].outcome_lift
    return float(np.clip(probability, 0.02, 0.95))


def deal_assignment_group(lead_group: str, proposal_group: str, follow_up_group: str) -> str:
    """ai_supported when all three AI tools were on, holdout when all three were off, else mixed."""
    groups = {lead_group, proposal_group, follow_up_group}
    if groups == {AI_SUPPORTED}:
        return AI_SUPPORTED
    if groups == {HOLDOUT}:
        return HOLDOUT
    return NOT_APPLICABLE if groups == {NOT_APPLICABLE} else "mixed"


def build_leads_and_sales_deals(
    rng: np.random.Generator, drivers: dict[str, UseCaseDrivers]
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Leads, of which qualified ones become deals carrying the lead ID.

    Each of the three "deal won" use cases has its own independently drawn no-AI group on every
    opportunity: lead qualification (UC-MKT-02), proposals and quotes (UC-SALES-01) and follow-ups
    (UC-SALES-02). Each group is 50% (resolution 1), giving eight combinations of about equal size.
    """
    sales_employees = employees_in_division("DIV-SALES")
    leads, deals = [], []
    for month_start in [PIPELINE_CARRIED_IN_MONTH_START, *MONTH_STARTS]:
        lead_count = round(
            settings.LEADS_PER_MONTH * rng.normal(1.0, MONTHLY_TASK_COUNT_VARIATION)
        )
        for _ in range(lead_count):
            lead_created_at = random_business_moment(rng, month_start)
            lead_group = draw_no_ai_group(
                rng, measurement_period_for(lead_created_at), settings.DEAL_WON_NO_AI_SHARE
            )
            lead = {
                "lead_created_at": lead_created_at,
                "was_qualified": bool(rng.random() < settings.LEAD_QUALIFICATION_RATE),
                "lead_qualification_assignment_group": lead_group,
                "measurement_period": measurement_period_for(lead_created_at),
                "deal_number": pd.NA,
            }
            if lead["was_qualified"]:
                created_date = (
                    lead_created_at
                    + pd.Timedelta(
                        days=int(
                            rng.integers(
                                DAYS_FROM_QUALIFIED_LEAD_TO_DEAL[0],
                                DAYS_FROM_QUALIFIED_LEAD_TO_DEAL[1] + 1,
                            )
                        )
                    )
                ).normalize()
                deal_period = measurement_period_for(created_date)
                proposal_group = draw_no_ai_group(rng, deal_period, settings.DEAL_WON_NO_AI_SHARE)
                follow_up_group = draw_no_ai_group(rng, deal_period, settings.DEAL_WON_NO_AI_SHARE)
                cycle_days_mean = SALES_CYCLE_DAYS_MEAN - (
                    SALES_CYCLE_DAYS_SHORTER_WITH_FOLLOW_UP_AI
                    if follow_up_group == AI_SUPPORTED
                    else 0
                )
                close_date = created_date + pd.Timedelta(
                    days=max(10, int(round(rng.normal(cycle_days_mean, 9))))
                )
                if close_date < BASELINE_START or created_date >= DATA_END_EXCLUSIVE:
                    continue  # closed before the data starts, or opened after it ends
                list_price_usd = float(round(rng.lognormal(np.log(11_500), 0.35), -2))
                discount_mean = DISCOUNT_PERCENT_MEAN - (
                    DISCOUNT_PERCENT_LOWER_WITH_PROPOSAL_AI
                    if proposal_group == AI_SUPPORTED
                    else 0
                )
                discount_percent = float(
                    np.clip(np.round(rng.normal(discount_mean, 4.0) * 2) / 2, 0, 30)
                )
                is_open = close_date >= DATA_END_EXCLUSIVE
                is_won = rng.random() < won_probability(
                    lead_group, proposal_group, follow_up_group, drivers
                )
                deal_amount_usd = round(list_price_usd * (1 - discount_percent / 100), 2)
                cost_to_deliver_usd = round(
                    list_price_usd * float(np.clip(rng.normal(0.35, 0.04), 0.2, 0.5)), 2
                )
                lead["deal_number"] = len(deals)
                deals.append(
                    {
                        "employee_id": sales_employees[rng.integers(len(sales_employees))][
                            "employee_id"
                        ],
                        "project_id": PROJECT_BY_DIVISION["DIV-SALES"],
                        "created_date": created_date,
                        "close_date": pd.NaT if is_open else close_date,
                        "expected_close_date": close_date,  # working column, not written to the CSV
                        "deal_outcome": "Open" if is_open else ("Won" if is_won else "Lost"),
                        "list_price_usd": list_price_usd,
                        "discount_percent": discount_percent,
                        "deal_amount_usd": deal_amount_usd,
                        "cost_to_deliver_usd": cost_to_deliver_usd,
                        "deal_margin_usd": round(deal_amount_usd - cost_to_deliver_usd, 2),
                        "measurement_period": deal_period,
                        "assignment_group": deal_assignment_group(
                            lead_group, proposal_group, follow_up_group
                        ),
                        "lead_qualification_assignment_group": lead_group,
                        "proposal_and_quote_assignment_group": proposal_group,
                        "follow_up_assignment_group": follow_up_group,
                    }
                )
            if lead["was_qualified"] and pd.isna(lead["deal_number"]):
                continue  # its deal fell outside the data, so the lead is left out too
            leads.append(lead)

    sales_deals = pd.DataFrame(deals)
    sales_deals["deal_number"] = range(len(sales_deals))
    sales_deals = sales_deals.sort_values("created_date", kind="stable").reset_index(drop=True)
    sales_deals.insert(
        0, "deal_id", [f"DEAL-{number:04d}" for number in range(1, len(sales_deals) + 1)]
    )
    prospect_numbers = range(
        EXISTING_CUSTOMER_COUNT + 1, EXISTING_CUSTOMER_COUNT + len(sales_deals) + 1
    )
    sales_deals.insert(1, "customer_id", [f"CUST-{number:04d}" for number in prospect_numbers])

    leads = (
        pd.DataFrame(leads).sort_values("lead_created_at", kind="stable").reset_index(drop=True)
    )
    leads.insert(0, "lead_id", [f"LEAD-{number:05d}" for number in range(1, len(leads) + 1)])
    deal_id_by_number = sales_deals.set_index("deal_number")["deal_id"]
    leads["deal_id"] = leads["deal_number"].map(deal_id_by_number).fillna("")
    lead_id_by_deal = leads.loc[leads["deal_id"] != ""].set_index("deal_id")["lead_id"]
    sales_deals.insert(2, "lead_id", sales_deals["deal_id"].map(lead_id_by_deal))
    return leads.drop(columns=["deal_number"]), sales_deals.drop(columns=["deal_number"])


# ==========================================================================
# Customer subscriptions
# ==========================================================================
def renewal_rate_with_support_ai(drivers: dict[str, UseCaseDrivers]) -> float:
    """Both Support use cases act on the same customers, so their renewal lifts add up."""
    lift = drivers["UC-SUPPORT-01"].outcome_lift + drivers["UC-SUPPORT-02"].outcome_lift
    return float(np.clip(settings.RENEWAL_RATE_WITHOUT_AI + lift, 0.05, 0.99))


def build_customer_subscriptions(
    rng: np.random.Generator, sales_deals: pd.DataFrame, drivers: dict[str, UseCaseDrivers]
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
        is_renewed = rng.random(int(renewing_customers.sum())) < retention_rate
        subscriptions.loc[renewing_customers, "renewal_outcome"] = np.where(
            is_renewed, "Renewed", "Cancelled"
        )

    renews_in_baseline = subscriptions["renewal_date"] < AI_PERIOD_START
    record_renewal_outcomes(renews_in_baseline, settings.RENEWAL_RATE_WITHOUT_AI)

    # Every customer still subscribed when the AI period starts, or who joins
    # during it, sits wholly in one group: AI-supported or holdout.
    cancelled_in_baseline = renews_in_baseline & (subscriptions["renewal_outcome"] == "Cancelled")
    in_ai_period_population = ~cancelled_in_baseline
    is_holdout = stratified_outcomes(rng, int(in_ai_period_population.sum()), settings.NO_AI_SHARE)
    subscriptions.loc[in_ai_period_population, "assignment_group"] = np.where(
        is_holdout, HOLDOUT, AI_SUPPORTED
    )

    renews_in_ai_period = (subscriptions["renewal_date"] >= AI_PERIOD_START) & (
        subscriptions["renewal_date"] < DATA_END_EXCLUSIVE
    )
    record_renewal_outcomes(
        renews_in_ai_period & (subscriptions["assignment_group"] == AI_SUPPORTED),
        renewal_rate_with_support_ai(drivers),
    )
    record_renewal_outcomes(
        renews_in_ai_period & (subscriptions["assignment_group"] == HOLDOUT),
        settings.RENEWAL_RATE_WITHOUT_AI,
    )

    is_cancelled = subscriptions["renewal_outcome"] == "Cancelled"
    subscriptions.loc[is_cancelled, "cancellation_date"] = subscriptions.loc[
        is_cancelled, "renewal_date"
    ]
    subscriptions.loc[is_cancelled, "cancellation_reason"] = rng.choice(
        CANCELLATION_REASONS, size=int(is_cancelled.sum())
    )
    # Margin, not revenue, is the value of keeping a customer: revenue less the cost of sales.
    subscriptions["annual_margin_usd"] = (
        subscriptions["monthly_recurring_revenue_usd"] * 12 * (1 - COST_OF_SALES_SHARE_OF_REVENUE)
    ).round(2)
    return subscriptions


# ==========================================================================
# Tasks
# ==========================================================================
def simulate_task_outcome(
    rng: np.random.Generator,
    division_id: str,
    drivers: UseCaseDrivers,
    typical_hands_on_hours: float,
    ai_was_used: bool,
    moment: pd.Timestamp,
) -> dict:
    """Effort, quality and elapsed time for one task, with the use case's drawn AI drivers applied.

    With AI, usable output replaces part of the hands-on time, and checking the output adds review
    time. Rework is decided here but recorded as a separate task (see build_rework_records).
    """
    complexity = str(rng.choice(COMPLEXITY_LEVELS, p=COMPLEXITY_SHARES))
    rework_rate = settings.REWORK_RATE_WITHOUT_AI[drivers.use_case_id]
    if ai_was_used:
        rework_rate *= drivers.rework_rate_ratio_in(ai_month_number(moment))
    needed_rework = bool(rng.random() < min(rework_rate, 0.9))

    task_size_hours = typical_hands_on_hours * COMPLEXITY_HOURS_MULTIPLIER[complexity]
    hours_without_ai = task_size_hours * rng.lognormal(0.0, 0.25)
    hands_on_hours = hours_without_ai
    waiting_hours = rng.exponential(MEAN_WAITING_HOURS_BY_DIVISION[division_id])
    if ai_was_used:
        replaced_share = drivers.usable_output_share * drivers.replaceable_time_share
        review_hours = drivers.review_share_of_task_time * task_size_hours
        hands_on_hours = hours_without_ai * (1 - replaced_share) + review_hours
        waiting_hours *= 1 - 0.3 * drivers.usable_output_share
    hands_on_hours = max(0.05, round(hands_on_hours, 2))

    quality_score = pd.NA
    if rng.random() < QUALITY_RATED_SHARE_BY_DIVISION[division_id]:
        quality_mean = 3.9 + (drivers.usable_output_share - 0.65 if ai_was_used else 0.0)
        if needed_rework:
            quality_mean -= 0.6
        quality_score = int(np.clip(round(rng.normal(quality_mean, 0.8)), 1, 5))

    return {
        "complexity": complexity,
        "hands_on_hours": hands_on_hours,
        "hours_without_ai": round(hours_without_ai, 2),  # working column, not written to the CSV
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
    drivers_by_use_case: dict[str, UseCaseDrivers],
    customer_id: str = "",
    deal_id: str = "",
    lead_id: str = "",
) -> dict:
    division_id = employee["division_id"]
    use_case_id = USE_CASE_ID_BY_TASK_TYPE[task_type]
    drivers = drivers_by_use_case[use_case_id]
    measurement_period = measurement_period_for(created_at)
    ai_was_used = draw_ai_was_used(rng, assignment_group, drivers, created_at)
    outcome = simulate_task_outcome(
        rng, division_id, drivers, typical_hands_on_hours, ai_was_used, created_at
    )
    is_abandoned = bool(rng.random() < settings.ABANDONED_SHARE)

    # Keep the whole task inside one measurement period.
    elapsed = pd.Timedelta(minutes=round(outcome.pop("elapsed_hours") * 60))
    latest_completion = measurement_period_end_exclusive(measurement_period) - pd.Timedelta(
        minutes=1
    )
    if created_at + elapsed > latest_completion:
        created_at = latest_completion - elapsed

    if is_abandoned:
        quality_status = "abandoned"
        outcome["needed_rework"] = False  # abandoned work is not reworked
    else:
        quality_status = "after_rework" if outcome["needed_rework"] else "first_time"
    return {
        "source_system": next(
            d["work_system"] for d in DIVISIONS if d["division_id"] == division_id
        ),
        "division_id": division_id,
        "project_id": PROJECT_BY_DIVISION[division_id],
        "employee_id": employee["employee_id"],
        "task_type": task_type,
        "use_case_id": use_case_id,
        "complexity": outcome["complexity"],
        "created_at": created_at,
        "completed_at": created_at + elapsed,
        "hands_on_hours": outcome["hands_on_hours"],
        "hours_without_ai": outcome["hours_without_ai"],
        "needed_rework": outcome["needed_rework"],
        "quality_score": outcome["quality_score"],
        "measurement_period": measurement_period,
        "assignment_group": assignment_group,
        "ai_was_used": ai_was_used,
        "customer_id": customer_id,
        "deal_id": deal_id,
        "lead_id": lead_id,
        "quality_status": quality_status,
    }


def build_division_task_records(
    rng: np.random.Generator,
    division_id: str,
    customer_subscriptions: pd.DataFrame,
    drivers: dict[str, UseCaseDrivers],
) -> list[dict]:
    """Tasks for Marketing (briefs and content), Customer Support, Engineering and Finance Operations."""
    task_types = TASK_TYPES_BY_DIVISION[division_id]
    task_type_shares = [share for _, _, share in task_types]
    serves_customers = division_id == "DIV-SUPPORT"
    records = []
    for month_start in MONTH_STARTS:
        measurement_period = measurement_period_for(month_start)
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
            expected_task_count = MONTHLY_TASKS_PER_EMPLOYEE[division_id]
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
                    drivers_by_use_case=drivers,
                    customer_id=planned_task["customer_id"],
                )
            )
    return records


def build_sales_task_records(
    rng: np.random.Generator, sales_deals: pd.DataFrame, drivers: dict[str, UseCaseDrivers]
) -> list[dict]:
    """Sales tasks come from deals: one proposal, one or two quotes and a few follow-ups per deal.

    Proposals and quotes follow the deal's proposal_and_quote_assignment_group, and follow-ups its
    follow_up_assignment_group, so each of the two Sales use cases has its own no-AI group.
    """
    employee_by_id = {employee["employee_id"]: employee for employee in EMPLOYEES}
    group_column_by_task_type = {
        "Proposal drafted": "proposal_and_quote_assignment_group",
        "Price quote": "proposal_and_quote_assignment_group",
        "Customer follow-up": "follow_up_assignment_group",
    }
    records = []
    for deal in sales_deals.to_dict("records"):
        task_types_for_deal = (
            ["Proposal drafted"]
            + ["Price quote"] * int(rng.integers(1, 3))
            + ["Customer follow-up"] * int(rng.integers(2, 5))
        )
        for task_type in task_types_for_deal:
            created_at = random_business_moment_between(
                rng, deal["created_date"], deal["expected_close_date"]
            )
            if not BASELINE_START <= created_at < DATA_END_EXCLUSIVE:
                continue  # work on this deal that falls outside the twelve months of data
            measurement_period = measurement_period_for(created_at)
            deal_group = deal[group_column_by_task_type[task_type]]
            if measurement_period == BASELINE:
                assignment_group = NOT_APPLICABLE
            elif deal_group != NOT_APPLICABLE:
                assignment_group = deal_group  # tasks follow their deal's group for this use case
            else:
                assignment_group = draw_task_assignment(rng, measurement_period)  # a baseline deal
            records.append(
                build_task_record(
                    rng,
                    employee_by_id[deal["employee_id"]],
                    task_type,
                    SALES_TASK_HOURS[task_type],
                    created_at=created_at,
                    assignment_group=assignment_group,
                    drivers_by_use_case=drivers,
                    customer_id=deal["customer_id"],
                    deal_id=deal["deal_id"],
                )
            )
    return records


def build_lead_qualification_task_records(
    rng: np.random.Generator, leads: pd.DataFrame, drivers: dict[str, UseCaseDrivers]
) -> list[dict]:
    """One Marketing lead qualification task per lead, following the lead's no-AI group."""
    marketing_employees = employees_in_division("DIV-MKT")
    records = []
    for lead in leads.to_dict("records"):
        if lead["lead_created_at"] < BASELINE_START:
            continue  # qualified before the data starts
        records.append(
            build_task_record(
                rng,
                marketing_employees[rng.integers(len(marketing_employees))],
                "Lead qualification",
                LEAD_QUALIFICATION_HOURS,
                created_at=lead["lead_created_at"],
                assignment_group=lead["lead_qualification_assignment_group"],
                drivers_by_use_case=drivers,
                lead_id=lead["lead_id"],
            )
        )
    return records


def build_rework_records(rng: np.random.Generator, originals: pd.DataFrame) -> pd.DataFrame:
    """One rework record per reworked task, pointing to the original through original_number.

    The rework is done 1 to 20 days later (inside the data), takes a share of the original's
    hands-on time, uses AI if the original did, and belongs to the original's use case, group and
    measurement period, so its cost counts against the original task's month (decision 2).
    """
    rows = []
    for original in originals[originals["needed_rework"]].to_dict("records"):
        delay = pd.Timedelta(
            days=int(
                rng.integers(settings.REWORK_DELAY_DAYS[0], settings.REWORK_DELAY_DAYS[1] + 1)
            )
        )
        hands_on_hours = max(
            0.05, round(original["hands_on_hours"] * settings.REWORK_HOURS_SHARE, 2)
        )
        elapsed = pd.Timedelta(minutes=round((hands_on_hours + rng.exponential(4.0)) * 60))
        created_at = min(
            original["completed_at"] + delay,
            DATA_END_EXCLUSIVE - elapsed - pd.Timedelta(minutes=1),
        )
        rows.append(
            {
                **original,
                "created_at": created_at,
                "completed_at": created_at + elapsed,
                "hands_on_hours": hands_on_hours,
                "hours_without_ai": hands_on_hours,
                "needed_rework": False,
                "quality_score": pd.NA,
                "quality_status": "",  # a rework record is a cost row, not a unit
                "rework_of_number": original["original_number"],
            }
        )
    return pd.DataFrame(rows)


def build_tasks(
    rng: np.random.Generator,
    sales_deals: pd.DataFrame,
    leads: pd.DataFrame,
    customer_subscriptions: pd.DataFrame,
    drivers: dict[str, UseCaseDrivers],
) -> pd.DataFrame:
    records = build_sales_task_records(rng, sales_deals, drivers)
    records.extend(build_lead_qualification_task_records(rng, leads, drivers))
    for division_id in TASK_TYPES_BY_DIVISION:
        records.extend(
            build_division_task_records(rng, division_id, customer_subscriptions, drivers)
        )
    originals = pd.DataFrame(records)
    originals["original_number"] = range(len(originals))
    originals["rework_of_number"] = pd.NA
    rework = build_rework_records(rng, originals)
    tasks = pd.concat([originals, rework], ignore_index=True)
    tasks = tasks.sort_values("created_at", kind="stable").reset_index(drop=True)
    tasks["quality_score"] = tasks["quality_score"].astype("Int64")

    tasks.insert(0, "task_id", [f"TASK-{number:06d}" for number in range(1, len(tasks) + 1)])
    is_original = tasks["rework_of_number"].isna()
    task_id_by_number = tasks.loc[is_original].set_index("original_number")["task_id"]
    tasks["rework_of_task_id"] = tasks["rework_of_number"].map(task_id_by_number).fillna("")
    record_number_within_division = tasks.groupby("division_id").cumcount() + 1
    record_prefix = tasks["division_id"].map(SOURCE_RECORD_PREFIX_BY_DIVISION)
    tasks.insert(
        2, "source_record_id", record_prefix + "-" + record_number_within_division.astype(str)
    )
    return tasks.drop(columns=["original_number", "rework_of_number"])


def record_lost_value(
    tasks: pd.DataFrame,
    leads: pd.DataFrame,
    sales_deals: pd.DataFrame,
    subscriptions: pd.DataFrame,
) -> pd.DataFrame:
    """Mark units whose value was lost, and leads that did not qualify, as not counting (decision 2).

    - an unqualified lead produces no unit, so its qualification task is abandoned;
    - proposals, quotes, follow-ups and qualified leads on a lost deal lost their value;
    - Support tasks for a customer who cancelled at a later renewal lost their value.
    Their costs stay in. Rework records keep an empty status.
    """
    tasks = tasks.copy()
    counts_as_unit = tasks["quality_status"].isin(["first_time", "after_rework"])
    unqualified_leads = set(leads.loc[~leads["was_qualified"], "lead_id"])
    tasks.loc[counts_as_unit & tasks["lead_id"].isin(unqualified_leads), "quality_status"] = (
        "abandoned"
    )

    lost_deals = set(sales_deals.loc[sales_deals["deal_outcome"] == "Lost", "deal_id"])
    deal_of_lead = leads.set_index("lead_id")["deal_id"]
    task_deal = tasks["deal_id"].where(tasks["deal_id"] != "", tasks["lead_id"].map(deal_of_lead))
    counts_as_unit = tasks["quality_status"].isin(["first_time", "after_rework"])
    tasks.loc[counts_as_unit & task_deal.isin(lost_deals), "quality_status"] = "value_lost"

    cancellation = subscriptions.set_index("customer_id")["cancellation_date"]
    customer_cancelled_later = tasks["customer_id"].map(cancellation) >= tasks["completed_at"]
    is_support = tasks["division_id"] == "DIV-SUPPORT"
    counts_as_unit = tasks["quality_status"].isin(["first_time", "after_rework"])
    tasks.loc[counts_as_unit & is_support & customer_cancelled_later, "quality_status"] = (
        "value_lost"
    )
    return tasks


def record_shipped_dates(rng: np.random.Generator, tasks: pd.DataFrame) -> pd.DataFrame:
    """Bug fixes and new features that were not abandoned ship 0 to 10 days later, inside the data."""
    tasks = tasks.copy()
    ships = (
        tasks["task_type"].isin(["Bug fix", "New feature"])
        & (tasks["rework_of_task_id"] == "")
        & (tasks["quality_status"] != "abandoned")
    )
    delays = pd.to_timedelta(
        rng.integers(
            settings.SHIP_DELAY_DAYS[0], settings.SHIP_DELAY_DAYS[1] + 1, size=int(ships.sum())
        ),
        unit="D",
    )
    shipped = (tasks.loc[ships, "completed_at"] + delays).clip(
        upper=DATA_END_EXCLUSIVE - pd.Timedelta(minutes=1)
    )
    tasks["shipped_at"] = pd.NaT
    tasks.loc[ships, "shipped_at"] = shipped
    return tasks


# ==========================================================================
# AI usage events
# ==========================================================================
def typical_hands_on_hours(task_type: str) -> float:
    if task_type in SALES_TASK_HOURS:
        return SALES_TASK_HOURS[task_type]
    if task_type == "Lead qualification":
        return LEAD_QUALIFICATION_HOURS
    for task_types in TASK_TYPES_BY_DIVISION.values():
        for name, hours, _ in task_types:
            if name == task_type:
                return hours
    raise KeyError(f"No typical hands-on hours for task type {task_type!r}")


def expected_cost_per_request_micro_usd(usage: AiUsageProfile) -> float:
    """Expected cost of one request at the division's typical token counts and model mix."""
    large, small = TOKEN_PRICE_MICRO_USD[LARGE_MODEL], TOKEN_PRICE_MICRO_USD[SMALL_MODEL]
    large_cost = (
        usage.input_tokens_mean * large["input"] + usage.output_tokens_mean * large["output"]
    )
    small_cost = (
        usage.input_tokens_mean * small["input"] + usage.output_tokens_mean * small["output"]
    )
    return usage.large_model_share * large_cost + (1 - usage.large_model_share) * small_cost


def token_scale(task_type: str, division_id: str, drivers: UseCaseDrivers) -> float:
    """Scales token counts so AI usage cost per unit is the drawn share of the labor AI saves.

    Expected labor saved per unit is the task's size times the hourly rate times the replaced
    share less the review share. It is floored at 5% of the task's labor, so a use case whose AI
    saves nothing still has a token bill.
    """
    task_labor_usd = typical_hands_on_hours(task_type) * average_loaded_hourly_rate(division_id)
    saved_share = (
        drivers.usable_output_share * drivers.replaceable_time_share
        - drivers.review_share_of_task_time
    )
    labor_saved_usd = task_labor_usd * max(saved_share, 0.05)
    target_usage_cost_usd = drivers.token_cost_share_of_labor_saved * labor_saved_usd
    requests_per_unit = settings.USABLE_REQUESTS_PER_TASK / drivers.usable_output_share
    target_per_request_micro_usd = target_usage_cost_usd * MICRO_USD_PER_USD / requests_per_unit
    return target_per_request_micro_usd / expected_cost_per_request_micro_usd(
        AI_USAGE_BY_DIVISION[division_id]
    )


def build_ai_usage_events(
    rng: np.random.Generator, tasks: pd.DataFrame, drivers_by_use_case: dict[str, UseCaseDrivers]
) -> pd.DataFrame:
    """One row per AI request. Unusable output is regenerated, so it adds requests (decision 2)."""
    events = []
    for task in tasks[tasks["ai_was_used"]].to_dict("records"):
        drivers = drivers_by_use_case[task["use_case_id"]]
        usage = AI_USAGE_BY_DIVISION[task["division_id"]]
        scale = token_scale(task["task_type"], task["division_id"], drivers)
        requests_with_regeneration = (
            settings.USABLE_REQUESTS_PER_TASK / drivers.usable_output_share
        )
        request_count = 1 + int(rng.poisson(max(requests_with_regeneration - 1, 0.0)))
        task_minutes = max(
            1, int((task["completed_at"] - task["created_at"]).total_seconds() // 60)
        )
        for _ in range(request_count):
            model_name = LARGE_MODEL if rng.random() < usage.large_model_share else SMALL_MODEL
            input_tokens = max(
                10, int(rng.lognormal(np.log(usage.input_tokens_mean * scale) - 0.125, 0.5))
            )
            output_tokens = max(
                5, int(rng.lognormal(np.log(usage.output_tokens_mean * scale) - 0.125, 0.5))
            )
            price = TOKEN_PRICE_MICRO_USD[model_name]
            events.append(
                {
                    "task_id": task["task_id"],
                    "employee_id": task["employee_id"],
                    "event_timestamp": task["created_at"]
                    + pd.Timedelta(minutes=int(rng.integers(0, task_minutes))),
                    "ai_tool_name": USE_CASE_BY_ID[task["use_case_id"]].ai_tool,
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


def build_defects(
    rng: np.random.Generator, tasks: pd.DataFrame, drivers: dict[str, UseCaseDrivers]
) -> pd.DataFrame:
    """Defects linked to the code review that caught or missed each one (UC-ENG-02).

    A review with AI catches a different share of defects: the drawn catch rate lift. A missed
    defect is found 5 to 30 days later and would cost rework_hours_if_not_caught to fix.
    """
    reviews = tasks[
        (tasks["task_type"] == "Code review")
        & (tasks["rework_of_task_id"] == "")
        & (tasks["quality_status"] != "abandoned")
    ]
    rows = []
    for review in reviews.to_dict("records"):
        catch_rate = settings.DEFECT_CATCH_RATE_WITHOUT_AI + (
            drivers["UC-ENG-02"].catch_rate_lift if review["ai_was_used"] else 0.0
        )
        for _ in range(int(rng.poisson(settings.DEFECTS_PER_REVIEW_MEAN))):
            was_caught = bool(rng.random() < float(np.clip(catch_rate, 0.02, 0.98)))
            found_at = (
                review["completed_at"]
                if was_caught
                else min(
                    review["completed_at"] + pd.Timedelta(days=int(rng.integers(5, 31))),
                    DATA_END_EXCLUSIVE - pd.Timedelta(minutes=1),
                )
            )
            rows.append(
                {
                    "code_review_task_id": review["task_id"],
                    "was_caught_in_review": was_caught,
                    "rework_hours_if_not_caught": round(
                        float(
                            rng.lognormal(
                                np.log(settings.REWORK_HOURS_PER_MISSED_DEFECT_MEDIAN), 0.5
                            )
                        ),
                        1,
                    ),
                    "found_at": found_at,
                }
            )
    defects = pd.DataFrame(rows).sort_values("found_at", kind="stable").reset_index(drop=True)
    defects.insert(0, "defect_id", [f"DEF-{number:05d}" for number in range(1, len(defects) + 1)])
    return defects


def build_payment_errors(
    rng: np.random.Generator, tasks: pd.DataFrame, drivers: dict[str, UseCaseDrivers]
) -> pd.DataFrame:
    """Payment errors in invoices and expense reports, with the dollar amount, caught or not (UC-FIN-01)."""
    checks = tasks[
        tasks["use_case_id"].eq("UC-FIN-01")
        & (tasks["rework_of_task_id"] == "")
        & (tasks["quality_status"] != "abandoned")
    ]
    rows = []
    for check in checks.to_dict("records"):
        catch_rate = settings.PAYMENT_ERROR_CATCH_RATE_WITHOUT_AI + (
            drivers["UC-FIN-01"].catch_rate_lift if check["ai_was_used"] else 0.0
        )
        for _ in range(int(rng.poisson(settings.PAYMENT_ERRORS_PER_CHECK_MEAN))):
            was_caught = bool(rng.random() < float(np.clip(catch_rate, 0.02, 0.98)))
            rows.append(
                {
                    "task_id": check["task_id"],
                    "error_amount_usd": round(
                        float(
                            rng.lognormal(np.log(settings.PAYMENT_ERROR_AMOUNT_MEDIAN_USD), 0.8)
                        ),
                        2,
                    ),
                    "was_caught": was_caught,
                    "found_at": check["completed_at"]
                    if was_caught
                    else min(
                        check["completed_at"] + pd.Timedelta(days=int(rng.integers(10, 46))),
                        DATA_END_EXCLUSIVE - pd.Timedelta(minutes=1),
                    ),
                }
            )
    errors = pd.DataFrame(rows).sort_values("found_at", kind="stable").reset_index(drop=True)
    errors.insert(
        0, "payment_error_id", [f"PAY-{number:05d}" for number in range(1, len(errors) + 1)]
    )
    return errors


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
def realized_saved_hours(tasks: pd.DataFrame, drivers: dict[str, UseCaseDrivers]) -> pd.Series:
    """Hours AI saved on original tasks that became money, by division and AI month.

    Saved hours are hours without AI minus actual hours, on tasks where AI was used. Only the
    realization-rate share of positive savings was realized; extra hours count in full.
    """
    with_ai = tasks[tasks["ai_was_used"] & (tasks["rework_of_task_id"] == "")]
    saved = with_ai["hours_without_ai"] - with_ai["hands_on_hours"]
    realization = with_ai["use_case_id"].map(
        lambda use_case_id: drivers[use_case_id].realization_rate
    )
    realized = saved.where(saved < 0, saved * realization)
    month = with_ai["completed_at"].dt.to_period("M").dt.start_time
    return realized.groupby([with_ai["division_id"], month]).sum()


def build_overtime_and_contractor_spend(
    rng: np.random.Generator, realized_hours: pd.Series
) -> pd.DataFrame:
    """Baseline overtime and contractor hours, reduced in the AI period by realized saved hours.

    Realized saved hours cut overtime first and then contractor hours; extra hours add overtime.
    """
    rows = []
    for division in DIVISIONS:
        division_id = division["division_id"]
        baseline = OVERTIME_AND_CONTRACTOR_BASELINE_BY_DIVISION[division_id]
        for month_start in MONTH_STARTS:
            overtime_hours = baseline["overtime_hours"] * rng.normal(1.0, 0.08)
            contractor_hours = baseline["contractor_hours"] * rng.normal(1.0, 0.08)
            if division_id == "DIV-FINOPS" and month_start.month in QUARTER_END_MONTHS:
                overtime_hours *= FINANCE_QUARTER_END_OVERTIME_MULTIPLIER
            saved_hours = float(realized_hours.get((division_id, month_start), 0.0))
            overtime_cut = min(saved_hours, overtime_hours)
            overtime_hours -= overtime_cut
            contractor_hours = max(0.0, contractor_hours - max(saved_hours - overtime_cut, 0.0))
            overtime_hours = round(max(0.0, overtime_hours), 1)
            contractor_hours = round(contractor_hours, 1)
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
                        contractor_hours * baseline["contractor_hourly_rate_usd"], 2
                    ),
                }
            )
    return pd.DataFrame(rows)


def build_headcount_plan(realized_hours: pd.Series) -> pd.DataFrame:
    """The budget plans a third Customer Support hire from July 2026.

    The hire is not needed (actual stays below plan) only if Support's realized saved hours average
    at least AVOIDED_HIRE_HOURS_PER_MONTH over the AI period.
    """
    rows = []
    for division in DIVISIONS:
        division_id = division["division_id"]
        extra_hire_start = PLANNED_EXTRA_HIRE_START_BY_DIVISION.get(division_id)
        ai_months = [month for month in MONTH_STARTS if month >= AI_PERIOD_START]
        mean_realized_hours = float(
            np.mean([realized_hours.get((division_id, month), 0.0) for month in ai_months])
        )
        hire_avoided = mean_realized_hours >= settings.AVOIDED_HIRE_HOURS_PER_MONTH
        for month_start in MONTH_STARTS:
            has_planned_extra_hire = (
                extra_hire_start is not None and month_start >= extra_hire_start
            )
            planned = ACTUAL_HEADCOUNT_PER_DIVISION + int(has_planned_extra_hire)
            rows.append(
                {
                    "month_start_date": month_start.date(),
                    "division_id": division_id,
                    "planned_headcount": planned,
                    "actual_headcount": ACTUAL_HEADCOUNT_PER_DIVISION if hire_avoided else planned,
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


def format_dates(table: pd.DataFrame, columns: list[str], date_format: str) -> pd.DataFrame:
    table = table.copy()
    for column in columns:
        table[column] = pd.to_datetime(table[column]).dt.strftime(date_format)
    return table


def format_for_csv(tables: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Drop working columns and turn dates into the text formats the data dictionary describes."""
    moment, day = "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"
    formatted = dict(tables)
    formatted["tasks"] = format_dates(
        tables["tasks"].drop(columns=["hours_without_ai"]),
        ["created_at", "completed_at", "shipped_at"],
        moment,
    )
    formatted["ai_usage_events"] = format_dates(
        tables["ai_usage_events"].drop(columns=["input_cost_micro_usd", "output_cost_micro_usd"]),
        ["event_timestamp"],
        moment,
    )
    charges = tables["billing_charges"].copy()
    for column in ["ChargePeriodStart", "ChargePeriodEnd", "BillingPeriodStart"]:
        charges[column] = focus_timestamp(charges[column])
    formatted["billing_charges"] = charges
    formatted["sales_deals"] = format_dates(
        tables["sales_deals"].drop(columns=["expected_close_date"]),
        ["created_date", "close_date"],
        day,
    )
    formatted["customer_subscriptions"] = format_dates(
        tables["customer_subscriptions"],
        ["subscription_start_date", "renewal_date", "cancellation_date"],
        day,
    )
    formatted["leads"] = format_dates(
        tables["leads"].rename(columns={"lead_created_at": "created_at"}), ["created_at"], moment
    )
    formatted["defects"] = format_dates(tables["defects"], ["found_at"], moment)
    formatted["payment_errors"] = format_dates(tables["payment_errors"], ["found_at"], moment)
    return formatted


def build_tables(seed: int) -> tuple[dict[str, pd.DataFrame], dict[str, UseCaseDrivers]]:
    """Every table for one seed, in memory, with dates still as timestamps."""
    rng = np.random.default_rng(seed)
    drivers = draw_value_drivers(rng)
    timesheet_entries = build_timesheet_entries(rng)
    leads, sales_deals = build_leads_and_sales_deals(rng, drivers)
    customer_subscriptions = build_customer_subscriptions(rng, sales_deals, drivers)
    tasks = build_tasks(rng, sales_deals, leads, customer_subscriptions, drivers)
    tasks = record_lost_value(tasks, leads, sales_deals, customer_subscriptions)
    tasks = record_shipped_dates(rng, tasks)
    leads["qualification_task_id"] = (
        leads["lead_id"]
        .map(
            tasks.loc[tasks["rework_of_task_id"] == ""]
            .dropna(subset=["lead_id"])
            .query("lead_id != ''")
            .set_index("lead_id")["task_id"]
        )
        .fillna("")
    )
    ai_usage_events = build_ai_usage_events(rng, tasks, drivers)
    # The number of AI requests each task made: 0 where AI was not used.
    tasks["ai_request_count"] = (
        tasks["task_id"].map(ai_usage_events["task_id"].value_counts()).fillna(0).astype(int)
    )
    defects = build_defects(rng, tasks, drivers)
    payment_errors = build_payment_errors(rng, tasks, drivers)
    billing_charges = build_billing_charges(rng, ai_usage_events, tasks)
    realized_hours = realized_saved_hours(tasks, drivers)
    overtime_and_contractor_spend = build_overtime_and_contractor_spend(rng, realized_hours)
    headcount_plan = build_headcount_plan(realized_hours)
    ledger_monthly = build_ledger_monthly(
        rng,
        timesheet_entries,
        billing_charges,
        customer_subscriptions,
        overtime_and_contractor_spend,
        headcount_plan,
    )
    tables = {
        "use_cases": use_cases_table().assign(
            realization_rate=lambda table: table["use_case_id"].map(
                lambda use_case_id: round(drivers[use_case_id].realization_rate, 3)
            )
        ),
        "divisions": build_divisions(),
        "projects": build_projects(),
        "employees": build_employees(),
        "timesheet_entries": timesheet_entries,
        "tasks": tasks,
        "ai_usage_events": ai_usage_events,
        "billing_charges": billing_charges,
        "leads": leads[
            [
                "lead_id",
                "lead_created_at",
                "qualification_task_id",
                "was_qualified",
                "deal_id",
                "lead_qualification_assignment_group",
                "measurement_period",
            ]
        ],
        "sales_deals": sales_deals,
        "customer_subscriptions": customer_subscriptions,
        "content_agency_prices": pd.DataFrame(
            [
                {
                    "asset_type": asset_type,
                    "agency_price_usd": price,
                    "price_basis": "Typical outside agency price for one asset",
                }
                for asset_type, price in settings.AGENCY_PRICE_USD.items()
            ]
        ),
        "defects": defects,
        "payment_errors": payment_errors,
        "overtime_and_contractor_spend": overtime_and_contractor_spend,
        "headcount_plan": headcount_plan,
        "ledger_monthly": ledger_monthly,
    }
    return tables, drivers


def generation_summary(
    seed: int, seeds_tried: list[int], drivers: dict[str, UseCaseDrivers], headline: pd.DataFrame
) -> dict:
    """What the seed search found, written to generation_summary.json."""
    headline = headline.set_index("use_case_id")
    use_cases = {}
    for use_case in USE_CASES:
        drawn = asdict(drivers[use_case.use_case_id])
        mean_task_hours = float(
            np.mean([typical_hands_on_hours(task_type) for task_type in use_case.task_types])
        )
        drawn["review_minutes_per_unit"] = (
            drawn["review_share_of_task_time"] * mean_task_hours * 60
        )
        use_cases[use_case.use_case_id] = {
            "drivers": {
                name: round(value, 4) if isinstance(value, float) else value
                for name, value in drawn.items()
                if name != "use_case_id"
            },
            "headline_return_per_ai_dollar": round(
                float(headline.loc[use_case.use_case_id, "return_per_ai_dollar"]), 3
            ),
            "level": headline.loc[use_case.use_case_id, "level"],
        }
    return {
        "label": SYNTHETIC_DATA_LABEL,
        "seed": seed,
        "seeds_tried": seeds_tried,
        "level_rule": "Each level (great 3+, medium 1-3, low 0-1, negative below 0) appears at least "
        "twice, in different divisions. Return is the value-view headline per dollar of AI cost, "
        "with seats split by AI requests.",
        "improving_use_case": next(
            d.use_case_id for d in drivers.values() if d.trend == IMPROVING
        ),
        "declining_use_case": next(
            d.use_case_id for d in drivers.values() if d.trend == DECLINING
        ),
        "use_cases": use_cases,
    }


def generate_synthetic_data(output_directory: Path) -> None:
    """Try seeds from FIRST_RANDOM_SEED until the four levels each appear twice, then write the files."""
    output_directory.mkdir(parents=True, exist_ok=True)
    logger.info(
        "Generating synthetic data: baseline %s to %s, AI period %s to %s",
        BASELINE_START.date(),
        (AI_PERIOD_START - pd.Timedelta(days=1)).date(),
        AI_PERIOD_START.date(),
        (DATA_END_EXCLUSIVE - pd.Timedelta(days=1)).date(),
    )
    seeds_tried = []
    for seed in range(
        settings.FIRST_RANDOM_SEED, settings.FIRST_RANDOM_SEED + settings.MAXIMUM_SEEDS_TRIED
    ):
        seeds_tried.append(seed)
        tables, drivers = build_tables(seed)
        headline = headline_values(tables, SEAT_SPLIT_BY_REQUESTS)
        levels = headline.groupby("level")["division_id"].nunique().to_dict()
        if levels_meet_the_rule(headline):
            logger.info("Seed %d meets the level rule (divisions per level: %s)", seed, levels)
            break
        logger.info(
            "Seed %d does not meet the level rule (divisions per level: %s); trying the next seed",
            seed,
            levels,
        )
    else:
        raise RuntimeError(
            f"No seed from {settings.FIRST_RANDOM_SEED} to {seeds_tried[-1]} gave each value level twice "
            "in different divisions. Widen the ranges in value_driver_settings.py or raise MAXIMUM_SEEDS_TRIED."
        )

    for table_name, table in format_for_csv(tables).items():
        write_table_to_csv(table, table_name, output_directory)
    summary_path = output_directory / "generation_summary.json"
    summary_path.write_text(
        json.dumps(generation_summary(seed, seeds_tried, drivers, headline), indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    logger.info(
        "Wrote the generation summary to %s (seed %d, %d seeds tried)",
        summary_path,
        seed,
        len(seeds_tried),
    )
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
    if len(sys.argv) != 2:
        # Normally run through `sunstone example generate`, which writes to
        # data/raw/synthetic/<generation time>/ and records the files' provenance.
        sys.exit(
            "Give the output folder, for example: python generate_synthetic_data.py out/. "
            "To generate and record provenance, run `sunstone example generate` instead."
        )
    generate_synthetic_data(Path(sys.argv[1]))
