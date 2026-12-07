"""The total cost of AI: cost categories, where each comes from, and each use case's share.

One small company, hand-checkable. Its AI costs, $515 in all:

    AI seats                          $40   one seat charge
    AI model usage                    $60   the AI vendor's $59 and $1 of Amazon Bedrock
    Cloud services that support AI    $15   $10 tagged to UC-A, $5 to a use case not in the catalog
    Staff time: training             $100   2 hours at $50 (EMP-1)
    Staff time: looking after tools  $100   1 hour at $100 (EMP-2)
    Staff time: use cases            $200   2 hours at $100 on UC-B, in Jira (EMP-2)

Amazon S3 ($100), not allocated to a use case, is other cloud and not counted.
"""

from __future__ import annotations

import sys

import pandas as pd
import pytest

from sunstone.config import REPO_ROOT

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))

import total_cost_of_ai as tca  # noqa: E402

AI_CATEGORY = "AI and Machine Learning"  # FOCUS ServiceCategory
MAY, JUNE = pd.Timestamp("2026-05-01"), pd.Timestamp("2026-06-01")


def company() -> dict[str, pd.DataFrame]:
    return {
        "use_cases": pd.DataFrame(
            {"use_case_id": ["UC-A", "UC-B"], "division": ["DIV-X", "DIV-Y"]}
        ),
        "employees": pd.DataFrame(
            {
                "employee_id": ["EMP-1", "EMP-2"],
                "division_id": ["DIV-X", "DIV-Y"],
                "loaded_hourly_rate_usd": [50.0, 100.0],
            }
        ),
        "billing_charges": pd.DataFrame(
            {
                "ServiceCategory": [
                    AI_CATEGORY,
                    AI_CATEGORY,
                    "Other",
                    "Analytics",
                    "Compute",
                    "Storage",
                ],
                "ServiceName": [
                    "AI Assistant Seats",
                    "Model API",
                    "Amazon Bedrock",
                    "Amazon OpenSearch Service",
                    "AWS Lambda",
                    "Amazon S3",
                ],
                "charge_period_start": [MAY, MAY, JUNE, MAY, JUNE, MAY],
                "use_case_id": [None, None, None, "UC-A", "UC-REAL", None],
                "BilledCost": [40.0, 59.0, 1.0, 10.0, 5.0, 100.0],
            }
        ),
        "timesheet_entries": pd.DataFrame(
            {
                "employee_id": ["EMP-1", "EMP-1", "EMP-2"],
                "project_id": ["PRJ-ENG-01", "PRJ-AI-01", "PRJ-AI-02"],
                "week_start_date": ["2026-05-04", "2026-05-04", "2026-06-01"],
                "hours_worked": [30.0, 2.0, 1.0],
            }
        ),
        "ai_work_items": pd.DataFrame(
            {
                "employee_id": ["EMP-2"],
                "use_case_id": ["UC-B"],
                "week_start_date": ["2026-05-25"],
                "hours_worked": [2.0],
            }
        ),
    }


def test_every_cost_of_ai_is_in_one_cost_category() -> None:
    totals = tca.total_by_cost_category(tca.total_cost_of_ai(company()))

    assert totals.to_dict() == {
        tca.AI_SEATS: 40.0,
        tca.AI_MODEL_USAGE: 60.0,
        tca.CLOUD_SUPPORTING_AI: 15.0,
        tca.STAFF_TIME_TRAINING: 100.0,
        tca.STAFF_TIME_LOOKING_AFTER_TOOLS: 100.0,
        tca.STAFF_TIME_USE_CASES: 200.0,
    }


def test_a_weeks_staff_time_counts_in_the_month_the_week_starts() -> None:
    costs = tca.total_cost_of_ai(company())
    by_month = costs.groupby(["month", "cost_category"])["amount_usd"].sum()

    assert by_month[(MAY, tca.STAFF_TIME_TRAINING)] == 100.0
    assert by_month[(MAY, tca.STAFF_TIME_USE_CASES)] == 200.0  # the week of 25 May
    assert by_month[(JUNE, tca.STAFF_TIME_LOOKING_AFTER_TOOLS)] == 100.0


def test_staff_time_on_a_use_case_not_in_the_catalog_is_refused() -> None:
    tables = company()
    tables["ai_work_items"]["use_case_id"] = ["UC-UNKNOWN"]

    with pytest.raises(ValueError, match="UC-UNKNOWN"):
        tca.staff_cost_of_ai(tables)


def test_staff_time_by_someone_with_no_hourly_cost_is_refused() -> None:
    tables = company()
    tables["employees"] = tables["employees"].iloc[:1]

    with pytest.raises(ValueError, match="EMP-2"):
        tca.staff_cost_of_ai(tables)


def by_use_case(tables: dict[str, pd.DataFrame], seats: dict, usage: dict) -> pd.DataFrame:
    return tca.cost_by_use_case(
        tca.total_cost_of_ai(tables),
        ["UC-A", "UC-B"],
        seat_cost_by_use_case=pd.Series(seats, dtype=float),
        usage_cost_by_use_case=pd.Series(usage, dtype=float),
    )


def test_each_use_case_gets_its_own_costs_its_split_of_the_bill_and_a_share_of_shared_costs() -> (
    None
):
    # The seat goes $10 to UC-A and $30 to UC-B (by AI requests); usage is split evenly (by the
    # AI usage on each use case's tasks), $30 each. So AI spend is $40 and $60: UC-A takes 40%
    # of the shared costs (training, looking after the tools, and the $5 of cloud not tied to a
    # use case in the catalog), UC-B 60%.
    costs = by_use_case(
        company(), seats={"UC-A": 10.0, "UC-B": 30.0}, usage={"UC-A": 1, "UC-B": 1}
    )

    assert costs.loc["UC-A"].to_dict() == pytest.approx(
        {
            tca.AI_SEATS: 10.0,
            tca.AI_MODEL_USAGE: 30.0,
            tca.CLOUD_SUPPORTING_AI: 10.0 + 2.0,  # its own search index, and 40% of $5
            tca.STAFF_TIME_TRAINING: 40.0,
            tca.STAFF_TIME_LOOKING_AFTER_TOOLS: 40.0,
            tca.STAFF_TIME_USE_CASES: 0.0,
        }
    )
    assert costs.loc["UC-B"].to_dict() == pytest.approx(
        {
            tca.AI_SEATS: 30.0,
            tca.AI_MODEL_USAGE: 30.0,
            tca.CLOUD_SUPPORTING_AI: 3.0,
            tca.STAFF_TIME_TRAINING: 60.0,
            tca.STAFF_TIME_LOOKING_AFTER_TOOLS: 60.0,
            tca.STAFF_TIME_USE_CASES: 200.0,  # the Jira issue names it
        }
    )
    # Nothing is lost or counted twice: the use cases add up to the total cost of AI.
    assert costs.to_numpy().sum() == pytest.approx(515.0)


def test_with_no_ai_spend_to_spread_by_shared_costs_stay_not_tied_to_a_use_case() -> None:
    tables = company()
    is_ai_charge = tables["billing_charges"]["ServiceCategory"] == AI_CATEGORY
    tables["billing_charges"] = tables["billing_charges"][~is_ai_charge]  # no seats, no vendor

    costs = by_use_case(tables, seats={}, usage={})

    assert costs.loc[tca.NOT_TIED_TO_A_USE_CASE, tca.STAFF_TIME_TRAINING] == 100.0
    # $1 of Amazon Bedrock is still AI model usage; with no usage to split it by, it is shared.
    assert costs.loc[tca.NOT_TIED_TO_A_USE_CASE, tca.AI_MODEL_USAGE] == 1.0
    assert costs.to_numpy().sum() == pytest.approx(515.0 - 99.0)


def test_each_teams_cost_is_the_sum_of_its_use_cases() -> None:
    costs = by_use_case(
        company(), seats={"UC-A": 10.0, "UC-B": 30.0}, usage={"UC-A": 1, "UC-B": 1}
    )

    by_team = tca.cost_by_group(costs, company()["use_cases"], "division")

    assert by_team.sum(axis=1).to_dict() == pytest.approx({"DIV-X": 132.0, "DIV-Y": 383.0})


def test_a_shared_projects_cost_is_the_sum_of_its_use_cases_in_both_divisions() -> None:
    # Two divisions share one project, as Sales and Marketing share New Customer Acquisition.
    use_cases = pd.DataFrame(
        {
            "use_case_id": ["UC-A", "UC-B", "UC-C"],
            "division": ["DIV-X", "DIV-Y", "DIV-Y"],
            "project": ["PRJ-SHARED", "PRJ-SHARED", "PRJ-Y"],
        }
    )
    costs = pd.DataFrame(
        {tca.AI_SEATS: [10.0, 20.0, 40.0, 0.0], tca.STAFF_TIME_USE_CASES: [1.0, 2.0, 4.0, 8.0]},
        index=pd.Index(["UC-A", "UC-B", "UC-C", tca.NOT_TIED_TO_A_USE_CASE]),
    )

    by_project = tca.cost_by_group(costs, use_cases, "project")

    assert by_project.to_dict("index") == {
        "PRJ-SHARED": {tca.AI_SEATS: 30.0, tca.STAFF_TIME_USE_CASES: 3.0},
        "PRJ-Y": {tca.AI_SEATS: 40.0, tca.STAFF_TIME_USE_CASES: 4.0},
        tca.NOT_TIED_TO_A_USE_CASE: {tca.AI_SEATS: 0.0, tca.STAFF_TIME_USE_CASES: 8.0},
    }
