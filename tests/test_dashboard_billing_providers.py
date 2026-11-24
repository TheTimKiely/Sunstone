"""The Billing page's provider choice: the SQL filter and the cost-by-provider totals."""

from decimal import Decimal

import pytest

from workloads.dashboard import economics_data as data


def test_google_cloud_is_limited_to_its_project() -> None:
    condition, parameters = data.provider_cost_filter((data.GOOGLE_CLOUD,), "project-test", None)

    assert condition == "((c.source_system LIKE %s AND c.sub_account_id = %s))"
    assert parameters == ["gcp-focus:%", "project-test"]


def test_aws_without_an_account_includes_every_loaded_account() -> None:
    condition, parameters = data.provider_cost_filter((data.AWS,), "project-test", None)

    assert condition == "((c.source_system LIKE %s))"
    assert parameters == ["aws-focus:%"]


def test_both_providers_are_combined_with_or() -> None:
    condition, parameters = data.provider_cost_filter(
        (data.GOOGLE_CLOUD, data.AWS), "project-test", "123456789012"
    )

    assert condition == (
        "((c.source_system LIKE %s AND c.sub_account_id = %s)"
        " OR (c.source_system LIKE %s AND c.sub_account_id = %s))"
    )
    assert parameters == ["gcp-focus:%", "project-test", "aws-focus:%", "123456789012"]


def test_no_provider_or_an_unknown_provider_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one"):
        data.provider_cost_filter((), "project-test", None)
    with pytest.raises(ValueError, match="Azure"):
        data.provider_cost_filter(("Azure",), "project-test", None)


def test_provider_comes_from_the_source_system_prefix() -> None:
    assert data.provider_of("aws-focus:bucket/export") == data.AWS
    assert data.provider_of("gcp-focus:table:project=p") == data.GOOGLE_CLOUD
    with pytest.raises(ValueError, match="legacy"):
        data.provider_of("legacy-csv")


def charge(provider: str, billed: str, effective: str) -> dict:
    return {
        "provider": provider,
        "billing_currency": "USD",
        "billed_cost": billed,
        "effective_cost": effective,
    }


def test_cost_by_provider_totals_each_provider_separately() -> None:
    rows = [
        charge(data.AWS, "10.00", "8.00"),
        charge(data.AWS, "-1.50", "-1.50"),  # a credit stays negative
        charge(data.GOOGLE_CLOUD, "2.25", "2.25"),
    ]

    assert data.cost_by_provider(rows) == [
        {
            "Provider": data.AWS,
            "Billed cost": Decimal("8.50"),
            "Effective cost": Decimal("6.50"),
            "Records": 2,
        },
        {
            "Provider": data.GOOGLE_CLOUD,
            "Billed cost": Decimal("2.25"),
            "Effective cost": Decimal("2.25"),
            "Records": 1,
        },
    ]


def test_cost_by_provider_never_adds_different_currencies() -> None:
    rows = [charge(data.AWS, "1", "1"), {**charge(data.AWS, "1", "1"), "billing_currency": "EUR"}]

    with pytest.raises(ValueError, match="mix billing currencies"):
        data.cost_by_provider(rows)
