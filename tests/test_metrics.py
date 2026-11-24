from decimal import Decimal

import pytest

from sunstone.metrics import (
    billed_cost_total,
    capacity_hours_released,
    capacity_value,
    cost_by_charge_category,
    cost_by_provider,
    cost_by_provider_and_service,
    cost_per_successful_outcome,
    daily_billed_and_effective_cost,
    daily_usage_metric,
    effective_cost_by_service,
    effective_cost_total,
    exact_decimal_sum,
    expected_loss,
    list_cost_total,
    risk_adjusted_net_value,
    roi,
    usage_cost_by_service,
    usage_metric_totals_by_model,
)


def test_cost_per_successful_outcome():
    assert cost_per_successful_outcome("9", 3) == Decimal("3")
    assert cost_per_successful_outcome("9", 0) is None


def test_capacity_is_not_forced_positive():
    assert capacity_hours_released(10, 4, 100) == Decimal("10")
    assert capacity_hours_released(4, 10, 100) == Decimal("-10")


def test_capacity_value():
    assert capacity_value("10", "45") == Decimal("450")


def test_roi_uses_realized_value():
    assert roi(150, 100) == Decimal("0.5")
    assert roi(100, 0) is None


def test_expected_loss_probability_validation():
    assert expected_loss("0.02", "10000") == Decimal("200.00")
    with pytest.raises(ValueError):
        expected_loss("1.1", "100")


def test_risk_adjusted_net_value():
    assert risk_adjusted_net_value(1000, 300, 100, 50) == Decimal("750")


# Provider billing metrics -------------------------------------------------------------------


def charge(provider: str, billed: str, effective: str, **fields: str) -> dict:
    return {
        "provider": provider,
        "billing_currency": "USD",
        "billed_cost": billed,
        "effective_cost": effective,
        "list_cost": billed,
        "service_name": "Vertex AI",
        "charge_period_start": "2026-11-13T00:00:00Z",
        **fields,
    }


def test_billing_totals_are_exact_and_keep_credits_negative():
    rows = [
        charge("Google Cloud", "0.123456789012345678901234567890", "0.1"),
        charge("Google Cloud", "-0.02", "-0.02"),  # a credit
    ]

    assert billed_cost_total(rows) == Decimal("0.103456789012345678901234567890")
    # The test that once covered total_cost: credits reduce the effective cost total.
    assert effective_cost_total(
        [charge("AWS", "1.25", "1.25"), charge("AWS", "2.75", "2.75"), charge("AWS", "0", "-0.50")]
    ) == Decimal("3.50")
    assert effective_cost_total(rows) == Decimal("0.08")
    assert list_cost_total(rows) == Decimal("0.103456789012345678901234567890")


def test_billing_totals_are_not_available_rather_than_zero_when_nothing_is_reported():
    assert billed_cost_total([]) is None
    assert effective_cost_total([charge("AWS", "1", "")]) is None
    assert exact_decimal_sum([None, ""]) is None
    assert exact_decimal_sum(["0"]) == Decimal(0)


@pytest.mark.parametrize(
    "metric",
    [
        billed_cost_total,
        effective_cost_total,
        list_cost_total,
        cost_by_provider,
        cost_by_provider_and_service,
        daily_billed_and_effective_cost,
        effective_cost_by_service,
        cost_by_charge_category,
        usage_cost_by_service,
    ],
)
def test_every_billing_metric_refuses_to_add_different_currencies(metric):
    rows = [charge("AWS", "1", "1"), charge("AWS", "1", "1", billing_currency="EUR")]

    with pytest.raises(ValueError, match="mix billing currencies"):
        metric(rows)


def test_cost_by_provider_totals_each_provider_separately():
    rows = [
        charge("AWS", "10.00", "8.00"),
        charge("AWS", "-1.50", "-1.50"),
        charge("Google Cloud", "2.25", "2.25"),
    ]

    assert cost_by_provider(rows) == [
        {
            "Provider": "AWS",
            "Billed cost": Decimal("8.50"),
            "Effective cost": Decimal("6.50"),
            "Records": 2,
        },
        {
            "Provider": "Google Cloud",
            "Billed cost": Decimal("2.25"),
            "Effective cost": Decimal("2.25"),
            "Records": 1,
        },
    ]


def test_cost_by_provider_and_service_groups_missing_service_names_as_not_reported():
    rows = [
        charge("AWS", "3", "3", service_name="Amazon Bedrock"),
        charge("AWS", "1", "1", service_name=""),
        charge("Google Cloud", "2", "2"),
    ]

    assert [
        (row["Provider"], row["Service"], row["Billed cost"])
        for row in cost_by_provider_and_service(rows)
    ] == [
        ("AWS", "Amazon Bedrock", Decimal("3")),
        ("AWS", "Not reported", Decimal("1")),
        ("Google Cloud", "Vertex AI", Decimal("2")),
    ]


def test_daily_cost_and_cost_by_service_add_charges_on_the_same_day_and_service():
    rows = [
        charge("AWS", "5", "4", charge_period_start="2026-11-14T00:00:00Z"),
        charge("Google Cloud", "0.1", "0.1"),
        charge("Google Cloud", "-0.02", "-0.02"),
    ]

    assert daily_billed_and_effective_cost(rows) == [
        {"Date": "2026-11-13", "Billed cost": Decimal("0.08"), "Effective cost": Decimal("0.08")},
        {"Date": "2026-11-14", "Billed cost": Decimal("5"), "Effective cost": Decimal("4")},
    ]
    assert effective_cost_by_service(rows) == [
        {"Service": "Vertex AI", "Effective cost": Decimal("4.08")}
    ]


def test_cost_by_charge_category_shows_credits_offsetting_usage():
    rows = [
        charge("AWS", "0.036501", "0.036501", charge_category="Usage"),
        charge("AWS", "-0.036501", "-0.036501", charge_category="Credit"),
        charge("Google Cloud", "0.00004", "0.00004", charge_category="Usage"),
    ]

    assert [
        (row["Provider"], row["Charge category"], row["Billed cost"])
        for row in cost_by_charge_category(rows)
    ] == [
        ("AWS", "Credit", Decimal("-0.036501")),
        ("AWS", "Usage", Decimal("0.036501")),
        ("Google Cloud", "Usage", Decimal("0.00004")),
    ]


def test_usage_cost_by_service_leaves_out_credits():
    rows = [
        charge("AWS", "0.036501", "0.036501", charge_category="Usage", service_name="Bedrock"),
        charge("AWS", "-0.036501", "-0.036501", charge_category="Credit", service_name="Bedrock"),
        charge("AWS", "0.000688", "0.000688", charge_category="Usage", service_name="S3"),
    ]

    assert usage_cost_by_service(rows) == [
        {
            "Provider": "AWS",
            "Service": "Bedrock",
            "Effective cost": Decimal("0.036501"),
            "List cost": Decimal("0.036501"),
            "Records": 1,
        },
        {
            "Provider": "AWS",
            "Service": "S3",
            "Effective cost": Decimal("0.000688"),
            "List cost": Decimal("0.000688"),
            "Records": 1,
        },
    ]


# Provider-reported usage metrics ----------------------------------------------------------


def usage_row(model_id: str, metric_name: str, value: str, hour: int, day: int = 24) -> dict:
    from datetime import UTC, datetime

    return {
        "region_id": "us-east-2",
        "model_id": model_id,
        "metric_name": metric_name,
        "metric_unit": "Count" if metric_name == "Invocations" else "Tokens",
        "period_start": datetime(2026, 11, day, hour, tzinfo=UTC),
        "metric_value": Decimal(value),
    }


def test_usage_metric_totals_sum_each_metric_per_model_and_keep_units_apart():
    rows = [
        usage_row("haiku", "Invocations", "4", hour=17),
        usage_row("haiku", "Invocations", "7", hour=18),
        usage_row("haiku", "InputTokenCount", "2420", hour=18),
        usage_row("kimi", "OutputTokenCount", "1581", hour=9),
    ]

    haiku, kimi = usage_metric_totals_by_model(rows)

    assert (haiku["Model"], haiku["Calls"], haiku["Input tokens"]) == (
        "haiku",
        Decimal("11"),
        Decimal("2420"),
    )
    assert haiku["Output tokens"] is None  # not reported, which is not zero
    assert (kimi["Model"], kimi["Output tokens"], kimi["Calls"]) == ("kimi", Decimal("1581"), None)


def test_daily_usage_metric_adds_the_hours_of_each_day_for_one_model():
    rows = [
        usage_row("haiku", "InputTokenCount", "100", hour=1, day=23),
        usage_row("haiku", "InputTokenCount", "250", hour=17),
        usage_row("haiku", "InputTokenCount", "50", hour=18),
        usage_row("kimi", "InputTokenCount", "999", hour=18),
    ]

    assert daily_usage_metric(rows, "haiku", "InputTokenCount") == [
        {"Date": "2026-11-23", "Value": Decimal("100")},
        {"Date": "2026-11-24", "Value": Decimal("300")},
    ]
