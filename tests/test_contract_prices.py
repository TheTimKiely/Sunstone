"""The dates each contract price covers, and the check that a line has one contracted price a day.
Expected dates are worked out by hand from the sample order form (1 May 2026 to 30 April 2027) and
its Amendment 1 (a new large-model output price from 1 October 2026)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

pytest.importorskip("pydantic")

from sample_contract_packet import (  # noqa: E402
    LARGE_MODEL_OUTPUT,
    amended_facts,
    order_form_facts,
)

from sunstone.contract_ontology import ContractExtraction  # noqa: E402
from sunstone.contract_prices import dated_prices, price_date_problems  # noqa: E402


def prices_of(facts: dict):
    return dated_prices(ContractExtraction.model_validate(facts))


def contracted(prices, service_name: str):
    return [
        each
        for each in prices
        if each.service_name == service_name and each.price_type == "contracted"
    ]


def explanations(facts: dict, **options) -> list[str]:
    return [each.explanation for each in price_date_problems(prices_of(facts), **options)]


def test_a_price_without_dates_covers_the_whole_contract_period():
    prices = prices_of(order_form_facts())

    assert len(prices) == 8
    assert {(each.effective_from, each.effective_to) for each in prices} == {
        (date(2026, 5, 1), date(2027, 5, 1))  # the end is the day after the last day
    }


def test_an_amended_price_ends_the_day_before_the_new_one_starts():
    old, new = contracted(prices_of(amended_facts()), LARGE_MODEL_OUTPUT)

    assert (old.amount, old.effective_from, old.effective_to) == (
        Decimal("15.00"),
        date(2026, 5, 1),
        date(2026, 10, 1),
    )
    assert (new.amount, new.effective_from, new.effective_to) == (
        Decimal("12.00"),
        date(2026, 10, 1),
        date(2027, 5, 1),
    )
    assert explanations(amended_facts()) == []


def test_a_contract_with_no_period_leaves_the_days_unknown():
    facts = order_form_facts() | {
        "contract_period": None,
        "terms_not_found": [{"term": "contract_period", "detail": "None is written"}],
    }

    assert {(each.effective_from, each.effective_to) for each in prices_of(facts)} == {
        (None, None)
    }


def test_two_contracted_prices_on_one_day_are_a_problem():
    facts = amended_facts(old_price_last_day=None)

    (problem,) = price_date_problems(prices_of(facts))

    assert problem.where == f'Price "{LARGE_MODEL_OUTPUT}" (contracted)'
    assert "15.00 USD and 12.00 USD" in problem.explanation
    assert "from 1 October 2026 to 30 April 2027" in problem.explanation


def test_two_prices_with_no_dates_at_all_overlap():
    facts = amended_facts(old_price_last_day=None, new_price_first_day=None)
    facts |= {
        "contract_period": None,
        "terms_not_found": [{"term": "contract_period", "detail": "None is written"}],
    }

    (explanation,) = explanations(facts)

    assert "on every day" in explanation


def test_a_list_price_may_stand_beside_a_contracted_price():
    names = [each.service_name for each in prices_of(order_form_facts())]

    assert names.count(LARGE_MODEL_OUTPUT) == 2  # the contracted price and the list price
    assert explanations(order_form_facts()) == []


def test_names_that_differ_only_in_capitals_and_spaces_are_one_line():
    facts = amended_facts(old_price_last_day=None)
    facts["price_terms"][-1]["service_name"] = "model api -  LARGE model, output tokens"

    assert len(explanations(facts)) == 1


def test_differently_named_prices_of_one_line_are_compared_when_the_line_is_given():
    facts = amended_facts(old_price_last_day=None)
    facts["price_terms"][-1]["service_name"] = "Large model output"
    prices = prices_of(facts)
    line_names = {each.position: each.service_name for each in prices}

    assert explanations(facts) == []
    line_names[prices[-1].position] = LARGE_MODEL_OUTPUT
    assert len(explanations(facts, lines=line_names)) == 1


def test_a_price_that_starts_after_the_contract_ends_is_a_problem():
    facts = amended_facts(new_price_first_day="2027-06-01")

    (explanation,) = explanations(facts)

    assert "1 June 2027" in explanation and "30 April 2027" in explanation
