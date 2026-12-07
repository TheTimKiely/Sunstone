"""The AI value explorer's spend on a cost basis: what credits hide, how months add up, and
which cloud services support AI."""

from __future__ import annotations

import sys

import pandas as pd
import pytest

from sunstone import metrics
from sunstone.config import REPO_ROOT

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))
import ai_value_metrics  # noqa: E402
import dashboard_data  # noqa: E402
import total_cost_of_ai as tca  # noqa: E402

# Shaped like the real November 2026 bills: Bedrock filed under "Other" with a credit
# cancelling it, and a Google Cloud free-tier discount as a negative Usage row.
CHARGES = pd.DataFrame(
    {
        "ServiceProviderName": ["AWS", "AWS", "Google Cloud", "Google Cloud"],
        "ServiceCategory": ["Other", "Other", None, None],
        "ServiceName": [
            "Amazon Bedrock Service",
            "Amazon Bedrock Service",
            "Compute Engine",
            "Compute Engine",
        ],
        "ChargeCategory": ["Usage", "Credit", "Usage", "Usage"],
        "BilledCost": [0.036501, -0.036501, 0.60269, -0.603078],
        "EffectiveCost": [0.036501, -0.036501, 0.60269, -0.603078],
        "charge_period_start": pd.to_datetime(["2026-11-02"] * 4),
        "division_id": ["DIV-ENG", "DIV-ENG", None, None],
        "use_case_id": [None] * 4,
    }
)

# Shaped like the real customer email workload: a Lambda function allocated to ticket reply
# drafting supports AI; the Vertex AI charge of complaint triage is AI itself, use case or not;
# an S3 bucket with no use case is other cloud.
CHARGES_WITH_USE_CASES = pd.DataFrame(
    {
        "ServiceProviderName": ["AWS", "AWS", "Google Cloud", "AWS"],
        "ServiceCategory": ["Compute", "Compute", None, "Storage"],
        "ServiceName": [
            "AWS Lambda",
            "AWS Lambda",
            "Vertex AI",
            "Amazon Simple Storage Service",
        ],
        "ChargeCategory": ["Usage", "Usage", "Usage", "Usage"],
        "BilledCost": [0.25, 0.50, 2.00, 4.00],
        "EffectiveCost": [0.25, 0.50, 2.00, 4.00],
        "charge_period_start": pd.to_datetime(["2026-11-02"] * 4),
        "division_id": ["DIV-SUPPORT", "DIV-SUPPORT", "DIV-SUPPORT", None],
        "use_case_id": ["UC-SUPPORT-01", "UC-SUPPORT-01", "UC-SUPPORT-03", None],
    }
)
USE_CASES = pd.DataFrame({"use_case_id": ["UC-SUPPORT-01"], "name": ["Ticket reply drafting"]})


def test_usage_before_credits_shows_the_ai_spend_that_credits_hide() -> None:
    monthly = dashboard_data.monthly_spend(CHARGES, metrics.COST_BASIS_USAGE_BEFORE_CREDITS)
    billed = dashboard_data.monthly_spend(CHARGES, metrics.COST_BASIS_BILLED)

    def amount(spend: pd.DataFrame, provider: str, kind: str) -> float:
        row = spend[(spend["Provider"] == provider) & (spend["Kind"] == kind)]
        return float(row["Amount (USD)"].iloc[0])

    assert amount(monthly, "AWS", dashboard_data.AI_SPEND) == pytest.approx(0.036501)
    assert amount(billed, "AWS", dashboard_data.AI_SPEND) == pytest.approx(0.0)
    # The free-tier discount is a negative Usage row, so it stays in usage before credits.
    assert amount(monthly, "Google Cloud", dashboard_data.OTHER_CLOUD_SPEND) == pytest.approx(
        -0.000388
    )


def test_an_unknown_cost_basis_is_refused() -> None:
    with pytest.raises(ValueError, match="cost basis"):
        dashboard_data.charge_amounts(CHARGES, "Amortized")


def test_a_charge_with_a_use_case_supports_ai_unless_it_is_ai_itself() -> None:
    kinds = dashboard_data.spend_kind(CHARGES_WITH_USE_CASES)

    assert list(kinds) == [
        dashboard_data.CLOUD_SUPPORTING_AI_SPEND,
        dashboard_data.CLOUD_SUPPORTING_AI_SPEND,
        dashboard_data.AI_SPEND,
        dashboard_data.OTHER_CLOUD_SPEND,
    ]


def test_cloud_services_supporting_ai_add_up_per_use_case_and_service() -> None:
    supporting = dashboard_data.cloud_services_supporting_ai(
        CHARGES_WITH_USE_CASES, USE_CASES, metrics.COST_BASIS_BILLED
    )

    # Only the two Lambda charges: $0.25 + $0.50.
    assert supporting.to_dict("records") == [
        {
            "Use case": "Ticket reply drafting",
            "Provider": "AWS",
            "Service": "AWS Lambda",
            "Amount (USD)": pytest.approx(0.75),
            "Charges": 2,
        }
    ]


def test_ai_credits_are_the_credits_on_ai_charges_as_a_positive_amount() -> None:
    # The Bedrock credit counts; the Google Cloud discount is not a credit and not AI.
    assert dashboard_data.ai_credits_usd(CHARGES) == pytest.approx(0.036501)


# --- The total cost of AI by division or project, and one of them in detail ------------------
# Three use cases: two Sales and Marketing ones on one shared project, owned by Sales, and one
# Support one. Each has a round total cost of AI, so the sums can be checked by eye.
COST_OF_AI_BY_USE_CASE = pd.DataFrame(
    {category: [0.0, 0.0, 0.0] for category in tca.COST_CATEGORIES},
    index=pd.Index(["UC-SALES", "UC-MKT", "UC-SUPPORT"], name="use_case_id"),
)
COST_OF_AI_BY_USE_CASE[tca.AI_SEATS] = [100.0, 50.0, 30.0]
COST_OF_AI_BY_USE_CASE[tca.STAFF_TIME_USE_CASES] = [200.0, 0.0, 70.0]
ORGANIZATION = {
    "use_cases": pd.DataFrame(
        {
            "use_case_id": ["UC-SALES", "UC-MKT", "UC-SUPPORT"],
            "name": ["Lead scoring", "Campaign drafting", "Ticket reply drafting"],
            "division": ["DIV-SALES", "DIV-MKT", "DIV-SUPPORT"],
            "project": ["PRJ-GROWTH", "PRJ-GROWTH", "PRJ-DESK"],
        }
    ),
    "divisions": pd.DataFrame(
        {
            "division_id": ["DIV-SALES", "DIV-MKT", "DIV-SUPPORT"],
            "division_name": ["Sales", "Marketing", "Customer Support"],
        }
    ),
    "projects": pd.DataFrame(
        {
            "project_id": ["PRJ-GROWTH", "PRJ-DESK"],
            "project_name": ["Growth", "Support Desk"],
            "division_id": ["DIV-SALES", "DIV-SUPPORT"],
        }
    ),
}
BY_DIVISION = ai_value_metrics.GROUP_BY_OPTIONS["Division"]
BY_PROJECT = ai_value_metrics.GROUP_BY_OPTIONS["Project"]


def test_the_total_cost_of_ai_by_division_is_the_sum_of_each_divisions_use_cases() -> None:
    by_division = dashboard_data.total_cost_of_ai_by_group(
        COST_OF_AI_BY_USE_CASE, ORGANIZATION, BY_DIVISION
    )

    assert by_division.index.name == "Division"
    assert by_division.sum(axis=1).to_dict() == {
        "Sales": 300.0,
        "Marketing": 50.0,
        "Customer Support": 100.0,
    }


def test_a_project_shared_by_two_divisions_holds_both_divisions_use_cases() -> None:
    by_project = dashboard_data.total_cost_of_ai_by_group(
        COST_OF_AI_BY_USE_CASE, ORGANIZATION, BY_PROJECT
    )

    assert by_project.index.name == "Project"
    assert by_project.sum(axis=1).to_dict() == {"Growth": 350.0, "Support Desk": 100.0}
    assert by_project.loc["Growth", tca.AI_SEATS] == 150.0


def test_one_projects_use_cases_add_up_to_its_total() -> None:
    use_cases = dashboard_data.use_cases_of_group(
        COST_OF_AI_BY_USE_CASE, ORGANIZATION, BY_PROJECT, "Growth"
    )

    assert use_cases.index.tolist() == ["Lead scoring", "Campaign drafting"]
    assert use_cases[dashboard_data.TOTAL_COST_OF_AI].tolist() == [300.0, 50.0]


def test_a_division_or_project_that_is_not_there_is_refused() -> None:
    with pytest.raises(ValueError, match="'Legal'"):
        dashboard_data.use_cases_of_group(
            COST_OF_AI_BY_USE_CASE, ORGANIZATION, BY_DIVISION, "Legal"
        )


@pytest.mark.parametrize(
    ("first_month", "last_month", "months"),
    [
        ("2026-06-01", "2026-11-01", 6),
        ("2026-11-01", "2026-11-01", 1),
        ("2025-11-01", "2026-02-01", 4),
    ],
)
def test_the_month_count_includes_both_ends_of_the_range(
    first_month: str, last_month: str, months: int
) -> None:
    filters = dashboard_data.Filters(
        first_month=pd.Timestamp(first_month),
        last_month=pd.Timestamp(last_month),
        division_ids=(),
        providers=(),
    )

    assert filters.month_count == months


# --- The AI spend panel ------------------------------------------------------------------------
# Like the real November 2026 bill: Bedrock usage allocated to Engineering by a rule, and its
# credit, which has no resource ID, left Untagged. The AI training time code is a project too.
BEDROCK_EXPERIMENT = {
    "billing_charges": CHARGES.assign(
        project_id=["PRJ-ENG-01", None, None, None], division_id=["DIV-ENG", None, None, None]
    ),
    "measurement_periods": pd.DataFrame({"period_type": ["ai"], "period_start": ["2026-05-01"]}),
    "divisions": pd.DataFrame({"division_id": ["DIV-ENG"], "division_name": ["Engineering"]}),
    "projects": pd.DataFrame(
        {
            "project_id": ["PRJ-ENG-01", "PRJ-AI-01"],
            "project_name": ["Customer Portal Rebuild", "AI training"],
            "division_id": ["DIV-ENG", "DIV-ENG"],
        }
    ),
}


def test_an_amount_that_rounds_to_zero_has_no_minus_sign() -> None:
    assert ai_value_metrics.format_amount(-0.04, is_dollars=True) == "$0"
    assert ai_value_metrics.format_amount(-1_234.5, is_dollars=True) == "-$1,234"
    assert ai_value_metrics.format_amount(-0.3, is_dollars=False) == "0"


def test_untagged_ai_spend_that_rounds_to_zero_is_left_out_and_named() -> None:
    panel = ai_value_metrics.build_ai_spend_panel(
        BEDROCK_EXPERIMENT, BY_DIVISION, ai_value_metrics.SPEND_SCOPE_AI_ONLY
    )

    assert panel.amounts_by_group["group"].tolist() == ["Engineering"]
    assert "Untagged spend (-$0.04) rounds to $0" in panel.description


def test_the_ai_time_codes_are_not_shown_as_projects_when_no_spend_is_allocated_to_them() -> None:
    panel = ai_value_metrics.build_ai_spend_panel(
        BEDROCK_EXPERIMENT, BY_PROJECT, ai_value_metrics.SPEND_SCOPE_AI_ONLY
    )

    assert panel.amounts_by_group["group"].tolist() == ["Customer Portal Rebuild"]
