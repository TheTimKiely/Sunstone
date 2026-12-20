"""The AI value explorer's spend on a cost basis: what credits hide, how months add up, and
which cloud services support AI; and the drill-down that a click on a bar of the AI spend chart
opens: with AI only, that division's or project's total cost of AI by cost category; with cloud
and AI, what the clicked bar is made of, by kind of spend."""

from __future__ import annotations

import sys

import pandas as pd
import pytest

from sunstone import metrics
from sunstone.config import REPO_ROOT
from sunstone.metric_core import total_cost_of_ai as tca

# The dashboard modules import each other by bare name, as Streamlit runs them from their folder.
sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))
import ai_value_charts  # noqa: E402
import ai_value_metrics  # noqa: E402
import dashboard_data  # noqa: E402
import page_sections  # noqa: E402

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


# --- The drill-down under the AI spend chart --------------------------------------------------
# Two divisions sharing one project, as Sales and Marketing share New Customer Acquisition; the
# AI training project has no use case of its own.
ORGANIZATION = {
    "divisions": pd.DataFrame(
        {"division_id": ["DIV-SALES", "DIV-MKT"], "division_name": ["Sales", "Marketing"]}
    ),
    "projects": pd.DataFrame(
        {
            "project_id": ["PRJ-NCA", "PRJ-AI-01"],
            "project_name": ["New Customer Acquisition", "AI training"],
        }
    ),
    "use_cases": pd.DataFrame(
        {
            "use_case_id": ["UC-SALES-01", "UC-MKT-01"],
            "division": ["DIV-SALES", "DIV-MKT"],
            "project": ["PRJ-NCA", "PRJ-NCA"],
        }
    ),
}
# Each use case's total cost of AI by cost category, as value_calculations returns it.
COST_OF_AI_BY_USE_CASE = pd.DataFrame(
    {
        tca.AI_SEATS: [100.0, 50.0],
        tca.AI_MODEL_USAGE: [400.0, 150.0],
        tca.CLOUD_SUPPORTING_AI: [10.0, 0.0],
        tca.STAFF_TIME_TRAINING: [0.0, 0.0],
        tca.STAFF_TIME_LOOKING_AFTER_TOOLS: [40.0, 20.0],
        tca.STAFF_TIME_USE_CASES: [200.0, 300.0],
    },
    index=pd.Index(["UC-SALES-01", "UC-MKT-01"], name="use_case_id"),
)
BY_DIVISION = ai_value_metrics.GROUP_BY_OPTIONS["Division"]
BY_PROJECT = ai_value_metrics.GROUP_BY_OPTIONS["Project"]


def drill_down(group_by: ai_value_metrics.GroupBy, group_name: str) -> pd.Series:
    return dashboard_data.total_cost_of_ai_of_group(
        COST_OF_AI_BY_USE_CASE, ORGANIZATION, group_by, group_name
    )


def test_a_divisions_drill_down_is_its_use_cases_total_cost_of_ai_by_cost_category() -> None:
    marketing = drill_down(BY_DIVISION, "Marketing")

    assert list(marketing.index) == list(tca.COST_CATEGORIES)
    assert marketing.to_dict() == {
        tca.AI_SEATS: 50.0,
        tca.AI_MODEL_USAGE: 150.0,
        tca.CLOUD_SUPPORTING_AI: 0.0,
        tca.STAFF_TIME_TRAINING: 0.0,
        tca.STAFF_TIME_LOOKING_AFTER_TOOLS: 20.0,
        tca.STAFF_TIME_USE_CASES: 300.0,
    }


def test_a_shared_projects_drill_down_holds_the_use_cases_of_both_divisions() -> None:
    new_customer_acquisition = drill_down(BY_PROJECT, "New Customer Acquisition")

    ai_spend = new_customer_acquisition[[tca.AI_SEATS, tca.AI_MODEL_USAGE]].sum()
    assert ai_spend == 700.0  # Sales $500 and Marketing $200
    assert new_customer_acquisition.sum() == 1_270.0


def test_a_project_with_no_use_case_has_nothing_to_drill_into() -> None:
    ai_training = drill_down(BY_PROJECT, "AI training")

    assert list(ai_training.index) == list(tca.COST_CATEGORIES)
    assert (ai_training == 0.0).all()


def test_an_unknown_division_cannot_be_drilled_into() -> None:
    with pytest.raises(ValueError, match="Expected one division named 'Finance'"):
        drill_down(BY_DIVISION, "Finance")


def test_a_click_names_the_clicked_bar_unless_that_bar_is_no_longer_shown() -> None:
    panel = ai_value_metrics.PanelData(
        panel_id="ai_spend",
        title="AI spend by division",
        amount_label="AI spend (USD)",
        amount_is_dollars=True,
        description="",
        amounts_by_group=pd.DataFrame(
            {"group": ["Sales", "Marketing"], "amount": [500.0, 200.0], "bar_label": ["", ""]}
        ),
    )

    assert page_sections.clicked_group([], panel) is None
    assert page_sections.clicked_group([{"customdata": ["Marketing", "$200"]}], panel) == (
        "Marketing"
    )
    # Still selected from before "Group by" changed: that bar is gone, so nothing opens.
    assert page_sections.clicked_group([{"customdata": ["Engineering", "$900"]}], panel) is None


def test_the_spend_charts_by_cost_category_draw_upright_columns() -> None:
    marketing = drill_down(BY_DIVISION, "Marketing")
    by_team = pd.DataFrame([marketing], index=pd.Index(["Marketing"], name="Team"))

    drill_down_chart = ai_value_charts.build_total_cost_of_ai_by_cost_category_chart(
        marketing, 460
    )
    by_team_chart = ai_value_charts.build_total_cost_of_ai_by_team_chart(by_team, 460)

    for trace in [*drill_down_chart.data, *by_team_chart.data]:
        assert trace.orientation in (None, "v")
    # Categories that round to $0 are left out of the drill-down.
    assert list(drill_down_chart.data[0].y) == [50.0, 150.0, 20.0, 300.0]
    assert list(drill_down_chart.data[0].text) == ["$50", "$150", "$20", "$300"]


# --- The drill-down in Cloud and AI mode -------------------------------------------------------
# Sales has one AI-period charge of each kind of spend, plus a cloud charge from May, before the
# AI period, which no bar counts. Marketing has only a seat. The Compute Engine charge has no
# division, project or use case, so it is Untagged.
SPEND_TABLES = {
    "divisions": ORGANIZATION["divisions"],
    "projects": ORGANIZATION["projects"],
    "measurement_periods": pd.DataFrame(
        {"period_type": ["baseline", "ai"], "period_start": ["2026-05-01", "2026-06-01"]}
    ),
    "tasks": pd.DataFrame({"created_at": ["2026-11-20"]}),
    "billing_charges": pd.DataFrame(
        {
            "ServiceCategory": [
                "AI and Machine Learning",
                "Other",
                "Compute",
                "Storage",
                "Storage",
                "AI and Machine Learning",
                "Compute",
            ],
            "ServiceName": [
                tca.AI_SEAT_SERVICE_NAME,
                "Amazon Bedrock Service",
                "AWS Lambda",
                "Amazon Simple Storage Service",
                "Amazon Simple Storage Service",
                tca.AI_SEAT_SERVICE_NAME,
                "Compute Engine",
            ],
            "BilledCost": [20.0, 40.0, 5.0, 100.0, 1_000.0, 20.0, 7.0],
            "charge_period_start": pd.to_datetime(
                [
                    "2026-06-01",
                    "2026-07-03",
                    "2026-07-03",
                    "2026-07-03",
                    "2026-05-03",
                    "2026-06-01",
                    "2026-08-01",
                ]
            ),
            "division_id": [*["DIV-SALES"] * 5, "DIV-MKT", None],
            "project_id": [*["PRJ-NCA"] * 6, None],
            "use_case_id": [None, "UC-SALES-01", "UC-SALES-01", None, None, None, None],
        }
    ),
}


def spend_panel(
    group_by: ai_value_metrics.GroupBy, spend_scope: str
) -> ai_value_metrics.PanelData:
    return ai_value_metrics.build_ai_spend_panel(SPEND_TABLES, group_by, spend_scope)


def bar_amounts(panel: ai_value_metrics.PanelData) -> dict[str, float]:
    return dict(
        zip(panel.amounts_by_group["group"], panel.amounts_by_group["amount"], strict=True)
    )


def test_a_cloud_and_ai_bar_breaks_down_into_kinds_of_spend_that_add_up_to_it() -> None:
    panel = spend_panel(BY_DIVISION, ai_value_metrics.SPEND_SCOPE_CLOUD_AND_AI)

    sales = ai_value_metrics.cloud_and_ai_spend_of_group(panel, "Sales")

    assert sales.to_dict() == {
        tca.AI_SEATS: 20.0,
        tca.AI_MODEL_USAGE: 40.0,
        tca.CLOUD_SUPPORTING_AI: 5.0,  # the Lambda function of a use case
        ai_value_metrics.OTHER_CLOUD_SPEND: 100.0,  # the S3 bucket with no use case
    }
    # May's $1,000 is before the AI period, so neither the bar nor its parts count it.
    assert bar_amounts(panel)["Sales"] == 165.0


def test_the_untagged_bar_breaks_down_too() -> None:
    panel = spend_panel(BY_DIVISION, ai_value_metrics.SPEND_SCOPE_CLOUD_AND_AI)

    untagged = ai_value_metrics.cloud_and_ai_spend_of_group(panel, ai_value_metrics.UNTAGGED_GROUP)

    assert untagged.to_dict() == {
        tca.AI_SEATS: 0.0,
        tca.AI_MODEL_USAGE: 0.0,
        tca.CLOUD_SUPPORTING_AI: 0.0,
        ai_value_metrics.OTHER_CLOUD_SPEND: 7.0,
    }


def test_a_shared_projects_cloud_and_ai_bar_holds_the_charges_of_both_divisions() -> None:
    panel = spend_panel(BY_PROJECT, ai_value_metrics.SPEND_SCOPE_CLOUD_AND_AI)

    new_customer_acquisition = ai_value_metrics.cloud_and_ai_spend_of_group(
        panel, "New Customer Acquisition"
    )

    assert new_customer_acquisition[tca.AI_SEATS] == 40.0  # Sales's seat and Marketing's
    assert new_customer_acquisition.sum() == bar_amounts(panel)["New Customer Acquisition"]
    assert new_customer_acquisition.sum() == 185.0


def test_ai_only_bars_count_ai_seats_and_model_usage_only() -> None:
    panel = spend_panel(BY_DIVISION, ai_value_metrics.SPEND_SCOPE_AI_ONLY)

    # No Untagged bar: the only untagged charge is cloud, which AI only leaves out.
    assert bar_amounts(panel) == {"Sales": 60.0, "Marketing": 20.0}


def test_only_a_bar_of_the_cloud_and_ai_chart_can_be_broken_down() -> None:
    cloud_and_ai = spend_panel(BY_DIVISION, ai_value_metrics.SPEND_SCOPE_CLOUD_AND_AI)
    ai_only = spend_panel(BY_DIVISION, ai_value_metrics.SPEND_SCOPE_AI_ONLY)

    with pytest.raises(ValueError, match="Expected one bar named 'Finance'"):
        ai_value_metrics.cloud_and_ai_spend_of_group(cloud_and_ai, "Finance")
    with pytest.raises(ValueError, match="AI spend by division chart is missing cloud_supporting"):
        ai_value_metrics.cloud_and_ai_spend_of_group(ai_only, "Sales")


def test_the_cloud_and_ai_drill_down_draws_one_upright_column_per_kind_of_spend() -> None:
    panel = spend_panel(BY_DIVISION, ai_value_metrics.SPEND_SCOPE_CLOUD_AND_AI)
    sales = ai_value_metrics.cloud_and_ai_spend_of_group(panel, "Sales")
    untagged = ai_value_metrics.cloud_and_ai_spend_of_group(panel, ai_value_metrics.UNTAGGED_GROUP)

    sales_chart = ai_value_charts.build_cloud_and_ai_spend_by_kind_chart(sales, 460)
    untagged_chart = ai_value_charts.build_cloud_and_ai_spend_by_kind_chart(untagged, 460)

    (sales_columns,) = sales_chart.data
    assert sales_columns.orientation in (None, "v")
    assert list(sales_columns.y) == [20.0, 40.0, 5.0, 100.0]
    assert list(sales_columns.text) == ["$20", "$40", "$5", "$100"]
    assert sales_columns.marker.color[-1] == ai_value_charts.OTHER_CLOUD_COLOUR
    assert sales_chart.layout.yaxis.title.text == "Cloud and AI spend (USD)"
    # Kinds of spend that round to $0 are left out.
    assert list(untagged_chart.data[0].y) == [7.0]


@pytest.mark.parametrize(
    ("first_month", "last_month", "months"),
    [
        ("2026-06-01", "2026-11-01", 6),
        ("2026-11-01", "2027-02-01", 4),
        ("2026-11-01", "2026-11-01", 1),
    ],
)
def test_month_count_counts_both_ends_of_the_range(
    first_month: str, last_month: str, months: int
) -> None:
    filters = dashboard_data.Filters(pd.Timestamp(first_month), pd.Timestamp(last_month), (), ())

    assert filters.month_count == months


# The Spend page's monthly chart drills down from a provider to its models or services. A
# charge's model is the FOCUS extension x_Model, kept from the provider's raw row; charges
# without one (every cloud charge, and AI charges such as web search) count under their service.
CHARGES_WITH_MODELS = pd.DataFrame(
    {
        "ServiceProviderName": ["Anthropic"] * 5 + ["AWS"] * 3,
        "ServiceCategory": ["AI and Machine Learning"] * 5 + ["Other", "Other", "Compute"],
        "ServiceName": ["Claude API"] * 5
        + ["Amazon Bedrock Service", "Amazon Bedrock Service", "AWS Lambda"],
        "x_Model": ["model-a", "model-a", "model-b", None, "model-a", None, None, None],
        "ChargeCategory": ["Usage"] * 6 + ["Credit", "Usage"],
        "BilledCost": [1.00, 0.50, 2.00, 0.25, 3.00, 0.10, -0.10, 0.20],
        "EffectiveCost": [1.00, 0.50, 2.00, 0.25, 3.00, 0.10, -0.10, 0.20],
        "charge_period_start": pd.to_datetime(
            ["2026-11-02", "2026-11-20", "2026-11-03", "2026-11-04", "2026-12-01"]
            + ["2026-11-02"] * 3
        ),
        "division_id": [None] * 8,
        "use_case_id": [None] * 8,
    }
)


def _amounts_by_month_and_item(spend: pd.DataFrame) -> dict[tuple[str, str], float]:
    return {
        (f"{row.Month:%Y-%m}", row.item): row.amount
        for row in spend.rename(
            columns={dashboard_data.MODEL_OR_SERVICE: "item", "Amount (USD)": "amount"}
        ).itertuples()
    }


def test_an_ai_provider_drills_down_to_its_models_and_unnamed_charges_to_their_service() -> None:
    spend = dashboard_data.provider_spend_by_month(
        CHARGES_WITH_MODELS, "Anthropic", metrics.COST_BASIS_BILLED
    )

    assert _amounts_by_month_and_item(spend) == {
        ("2026-11", "model-a"): pytest.approx(1.50),
        ("2026-11", "model-b"): pytest.approx(2.00),
        ("2026-11", "Claude API"): pytest.approx(0.25),
        ("2026-12", "model-a"): pytest.approx(3.00),
    }


def test_a_cloud_provider_drills_down_to_its_services_on_the_chosen_cost_basis() -> None:
    billed = dashboard_data.provider_spend_by_month(
        CHARGES_WITH_MODELS, "AWS", metrics.COST_BASIS_BILLED
    )
    before_credits = dashboard_data.provider_spend_by_month(
        CHARGES_WITH_MODELS, "AWS", metrics.COST_BASIS_USAGE_BEFORE_CREDITS
    )

    # The Bedrock credit cancels its usage in billed cost, but not in usage before credits.
    assert _amounts_by_month_and_item(billed) == {
        ("2026-11", "Amazon Bedrock Service"): pytest.approx(0.0),
        ("2026-11", "AWS Lambda"): pytest.approx(0.20),
    }
    assert _amounts_by_month_and_item(before_credits) == {
        ("2026-11", "Amazon Bedrock Service"): pytest.approx(0.10),
        ("2026-11", "AWS Lambda"): pytest.approx(0.20),
    }


@pytest.mark.parametrize(
    "cost_basis", [metrics.COST_BASIS_BILLED, metrics.COST_BASIS_USAGE_BEFORE_CREDITS]
)
def test_the_provider_drill_down_adds_up_to_the_providers_part_of_each_monthly_bar(
    cost_basis: str,
) -> None:
    monthly = dashboard_data.monthly_spend(CHARGES_WITH_MODELS, cost_basis)
    for provider in ["Anthropic", "AWS"]:
        drill_down = dashboard_data.provider_spend_by_month(
            CHARGES_WITH_MODELS, provider, cost_basis
        )
        bar = monthly[monthly["Provider"] == provider].groupby("Month")["Amount (USD)"].sum()
        pd.testing.assert_series_equal(
            drill_down.groupby("Month")["Amount (USD)"].sum(), bar, check_exact=False
        )


def test_a_provider_without_a_model_column_drills_down_to_its_services() -> None:
    # The generator's CSV bill has no x_Model column.
    spend = dashboard_data.provider_spend_by_month(
        CHARGES_WITH_MODELS.drop(columns="x_Model"), "Anthropic", metrics.COST_BASIS_BILLED
    )

    assert set(spend[dashboard_data.MODEL_OR_SERVICE]) == {"Claude API"}


def test_a_click_on_the_monthly_chart_names_the_provider_of_the_clicked_bar() -> None:
    providers = ["AWS", "Anthropic"]

    assert page_sections.clicked_provider([{"customdata": ["Anthropic"]}], providers) == (
        "Anthropic"
    )
    assert page_sections.clicked_provider([], providers) is None
    # A click left over from before the provider filter changed opens nothing.
    assert page_sections.clicked_provider([{"customdata": ["OpenAI"]}], providers) is None
