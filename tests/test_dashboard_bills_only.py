"""The dashboard for an install with bills but no operations data (no tasks, people or
measurement periods), such as one holding a company's real cloud bills only.

The spend views work from the bills alone: the default months are the latest with charges,
and with no AI start date on record every charge in the chosen months counts. Views that need
the company's work (savings, the total cost of AI) say so instead of failing.
"""

from __future__ import annotations

import sys

import pandas as pd

from sunstone import company_tables
from sunstone.config import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))
import ai_value_metrics  # noqa: E402
import dashboard_data  # noqa: E402

DIVISIONS = pd.DataFrame(
    {"division_id": ["DIV-SALES", "DIV-MKT"], "division_name": ["Sales", "Marketing"]}
)
PROJECTS = pd.DataFrame(
    {"project_id": ["PRJ-NCA"], "project_name": ["New customers"], "division_id": ["DIV-SALES"]}
)
NO_TASKS = pd.DataFrame({"created_at": pd.to_datetime(pd.Series([], dtype="object"))})
NO_MEASUREMENT_PERIODS = pd.DataFrame({"period_type": [], "period_start": []})

# Eight months of bills, May to December 2026, and nothing else.
BILL_MONTHS = pd.date_range("2026-05-01", "2026-12-01", freq="MS")
BILLS_ONLY = {
    "divisions": DIVISIONS,
    "projects": PROJECTS,
    "measurement_periods": NO_MEASUREMENT_PERIODS,
    "tasks": NO_TASKS,
    "billing_charges": pd.DataFrame(
        {
            "ServiceCategory": ["Other", "Compute", "Storage", "Compute"] + ["Storage"] * 4,
            "ServiceName": [
                "Amazon Bedrock Service",
                "AWS Lambda",
                "Amazon Simple Storage Service",
                "Compute Engine",
            ]
            + ["Amazon Simple Storage Service"] * 4,
            "BilledCost": [40.0, 5.0, 100.0, 7.0, 1.0, 2.0, 3.0, 4.0],
            "charge_period_start": BILL_MONTHS + pd.Timedelta(days=2),
            "division_id": ["DIV-SALES", "DIV-SALES", "DIV-SALES", None, *["DIV-MKT"] * 4],
            "project_id": ["PRJ-NCA", "PRJ-NCA", "PRJ-NCA", None, *[None] * 4],
            "use_case_id": [None, "UC-SALES-01", None, None, *[None] * 4],
        }
    ),
}


def test_without_tasks_there_is_no_operations_data() -> None:
    assert not company_tables.has_operations_data(BILLS_ONLY)
    with_a_task = {
        **BILLS_ONLY,
        "tasks": pd.DataFrame({"created_at": pd.to_datetime(["2026-11-20"])}),
    }
    assert company_tables.has_operations_data(with_a_task)


def test_the_default_months_are_the_latest_six_with_bills() -> None:
    assert dashboard_data.default_range(BILLS_ONLY) == (
        pd.Timestamp("2026-07-01"),
        pd.Timestamp("2026-12-01"),
    )


def test_with_no_ai_start_on_record_every_charge_counts() -> None:
    panel = ai_value_metrics.build_ai_spend_panel(
        BILLS_ONLY,
        ai_value_metrics.GROUP_BY_OPTIONS["Division"],
        ai_value_metrics.SPEND_SCOPE_CLOUD_AND_AI,
    )

    amounts = dict(
        zip(panel.amounts_by_group["group"], panel.amounts_by_group["amount"], strict=True)
    )
    # Sales 40 + 5 + 100, Marketing 1 + 2 + 3 + 4, and the untagged Compute Engine charge.
    assert amounts == {"Sales": 145.0, "Marketing": 10.0, "Untagged": 7.0}
