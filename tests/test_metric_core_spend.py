"""Spend calculations against the hand-built fixture: exact decimals, one currency, periods
that include their start and exclude their end. Expected figures are worked out by hand in
tests/sunstone_fixture_data.py."""

from datetime import date
from decimal import Decimal

import pytest
from sunstone_fixture_data import CHARGES

from sunstone.metric_core import spend
from sunstone.metric_core.results import CostBasis
from sunstone.metric_core.spend import Granularity, SpendGrouping, SpendScope

NOVEMBER = (date(2026, 11, 1), date(2026, 12, 1))


def november(scope):
    return spend.charges_in_range(spend.charges_in_scope(CHARGES, scope), *NOVEMBER)


@pytest.mark.parametrize(
    ("scope", "total"),
    [
        (SpendScope.AI, Decimal("220.35")),
        (SpendScope.AI_AND_SUPPORTING_CLOUD, Decimal("620.35")),
        (SpendScope.ALL_CLOUD, Decimal("645.35")),
    ],
)
def test_the_total_for_each_scope_is_exact(scope, total):
    amount = spend.total_of(november(scope), CostBasis.EFFECTIVE_COST)

    assert amount.amount == total


def test_a_credit_stays_negative_and_reduces_the_total():
    charges = november(SpendScope.AI)
    credits = charges[charges["ChargeCategory"] == "Credit"]

    assert spend.total_of(credits, CostBasis.EFFECTIVE_COST).amount == Decimal("-10.00")


def test_each_cost_column_is_summed_on_its_own():
    charges = november(SpendScope.AI)

    assert spend.total_of(charges, CostBasis.LIST_COST).amount == Decimal("266.00")
    assert spend.total_of(charges, CostBasis.CONTRACTED_COST).amount == Decimal("232.00")


def test_a_missing_amount_makes_the_total_missing_not_smaller():
    charges = november(SpendScope.AI).copy()
    charges.loc[charges.index[0], "ListCost"] = None

    total = spend.total_of(charges, CostBasis.LIST_COST)

    assert total.amount is None
    assert total.charges_missing_amount == 1


def test_spend_by_team_keeps_untagged_spend_as_its_own_group():
    names = {"DIV-SUPPORT": "Customer Support", "DIV-ENG": "Engineering"}

    groups = spend.spend_by_group(
        november(SpendScope.AI), CostBasis.EFFECTIVE_COST, SpendGrouping.DIVISION, names
    )

    assert [(group.group_name, group.group_id, group.spend.amount) for group in groups] == [
        ("Customer Support", "DIV-SUPPORT", Decimal("140.25")),
        ("Engineering", "DIV-ENG", Decimal("50.00")),
        ("Untagged", None, Decimal("30.10")),
    ]
    assert round(groups[0].share_of_total, 4) == round(140.25 / 220.35, 4)


def test_spend_by_service_names_who_bills_it():
    groups = spend.spend_by_group(
        november(SpendScope.AI), CostBasis.EFFECTIVE_COST, SpendGrouping.SERVICE, {}
    )

    assert [(group.provider, group.group_name, group.spend.amount) for group in groups] == [
        ("AWS", "Amazon Bedrock", Decimal("170.35")),
        ("Example AI Vendor", "AI assistant seats", Decimal("50.00")),
    ]


def test_two_currencies_are_never_added():
    charges = november(SpendScope.AI).copy()
    charges.loc[charges.index[0], "BillingCurrency"] = "EUR"

    with pytest.raises(ValueError, match="more than one billing currency"):
        spend.spend_by_group(charges, CostBasis.EFFECTIVE_COST, SpendGrouping.PROVIDER, {})


def test_weeks_start_on_monday_and_are_cut_to_the_period():
    buckets = spend.spend_by_time(
        november(SpendScope.AI), CostBasis.EFFECTIVE_COST, Granularity.WEEK, *NOVEMBER
    )

    assert [(b.start, b.end, b.is_partial, b.spend.amount) for b in buckets] == [
        (date(2026, 11, 1), date(2026, 11, 2), True, Decimal("50.00")),
        (date(2026, 11, 2), date(2026, 11, 9), False, Decimal("150.25")),
        (date(2026, 11, 9), date(2026, 11, 16), False, None),  # no AI charge: missing, not zero
        (date(2026, 11, 16), date(2026, 11, 23), False, Decimal("30.10")),
        (date(2026, 11, 23), date(2026, 11, 30), False, Decimal("-10.00")),
        (date(2026, 11, 30), date(2026, 12, 1), True, None),
    ]


def test_the_previous_period_has_the_same_length():
    assert spend.previous_period(*NOVEMBER) == (date(2026, 10, 1), date(2026, 11, 1))
    assert spend.previous_period(date(2026, 6, 1), date(2026, 12, 1)) == (
        date(2025, 12, 1),
        date(2026, 6, 1),
    )
    assert spend.previous_period(date(2026, 9, 3), date(2026, 9, 10)) == (
        date(2026, 8, 27),
        date(2026, 9, 3),
    )


def test_the_change_against_the_previous_month():
    change = spend.change_against_previous_period(
        spend.charges_in_scope(CHARGES, SpendScope.AI), CostBasis.EFFECTIVE_COST, *NOVEMBER
    )

    assert change.previous.amount == Decimal("150.00")
    assert change.change_amount == Decimal("70.35")
    assert change.change_ratio == pytest.approx(70.35 / 150.00)


def test_no_previous_spend_gives_no_change_ratio():
    change = spend.change_against_previous_period(
        spend.charges_in_scope(CHARGES, SpendScope.AI),
        CostBasis.EFFECTIVE_COST,
        date(2026, 10, 1),
        date(2026, 11, 1),
    )

    assert change.previous.amount is None
    assert change.change_ratio is None
