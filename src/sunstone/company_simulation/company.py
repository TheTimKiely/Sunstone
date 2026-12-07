"""The example company: its divisions, people, work, prices and plans.

Reference data and settings shared by the history generator and the weekly simulation, so
the company is described once. The ranges AI effects are drawn from are in
value_driver_settings.py; the weekly calendar and volume patterns in parameters.toml.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

# Labels used in the data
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

# The AI enablement projects: time codes in the timesheets for staff time on AI that is not for
# one use case (staff_time_on_ai.py), one per kind of work, so the timesheet says which it was.
# They are kept apart from PROJECTS because they have no cloud bill of their own and are no
# division's usual project: people from every division log time to them. Engineering runs AI
# for the company, so it owns them.
AI_TRAINING_PROJECT = {
    "project_id": "PRJ-AI-01",
    "project_name": "AI training",
    "division_id": "DIV-ENG",
}
AI_TOOL_CARE_PROJECT = {
    "project_id": "PRJ-AI-02",
    "project_name": "Looking after the AI tools",
    "division_id": "DIV-ENG",
}
AI_ENABLEMENT_PROJECTS = (AI_TRAINING_PROJECT, AI_TOOL_CARE_PROJECT)
AI_ENABLEMENT_PROJECT_IDS = tuple(project["project_id"] for project in AI_ENABLEMENT_PROJECTS)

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


def employees_in_division(division_id: str) -> list[dict]:
    return [employee for employee in EMPLOYEES if employee["division_id"] == division_id]


def average_loaded_hourly_rate(division_id: str) -> float:
    rates = [employee["loaded_hourly_rate_usd"] for employee in employees_in_division(division_id)]
    return sum(rates) / len(rates)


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
