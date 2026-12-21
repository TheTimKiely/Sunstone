"""Scoring one contract extraction against its reviewed answer. The expected counts are worked out
by hand from this small contract, which has 13 fields: the vendor, 2 dates, 3 for its billing
term and 7 for its price term. A second price term adds 7, a second billing term 3.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

pytest.importorskip("pydantic")

from sunstone.contract_evaluation.scoring import (  # noqa: E402
    AcceptedWording,
    CaseScore,
    FieldResult,
    normalized_wording,
    score_extraction,
    score_refusal,
)
from sunstone.contract_ontology import ContractExtraction  # noqa: E402

QUOTE = "Seats, 8 users, $40.00 or $60.00 or $50.00, net 30, 2 users, 45 days, 9 users"
EVIDENCE = [{"document_file": "order_form.md", "page": 1, "quote": QUOTE}]


def price(service_name: str, amount: str, **changes: Any) -> dict[str, Any]:
    return {
        "evidence": EVIDENCE,
        "service_name": service_name,
        "price_type": "contracted",
        "price_basis": "unit_price",
        "amount": amount,
        "billing_currency": "USD",
        "pricing_unit": "user per month",
        "quantity": "8",
    } | changes


def billing(applies_to: str, **changes: Any) -> dict[str, Any]:
    return {
        "evidence": EVIDENCE,
        "applies_to": applies_to,
        "billing_frequency": "monthly",
        "payment_due_days": 30,
    } | changes


def extraction(**changes: Any) -> ContractExtraction:
    fields: dict[str, Any] = {
        "service_provider_name": "Example AI Vendor, Inc.",
        "contract_period": {
            "evidence": EVIDENCE,
            "first_day": "2026-05-01",
            "last_day": "2027-04-30",
        },
        "billing_terms": [billing("Subscription Fees")],
        "price_terms": [price("Standard seats", "40.00")],
        "terms_not_found": [],
    }
    return ContractExtraction.model_validate(fields | changes)


def not_correct(score: CaseScore) -> dict[str, str]:
    return {
        field_score.field: field_score.result.value
        for field_score in score.field_scores
        if field_score.result is not FieldResult.CORRECT
    }


def counts(score: CaseScore) -> tuple[int, int, int, int]:
    return score.correct, score.wrong, score.missing, score.extra


def test_the_same_facts_with_other_quotes_and_number_spelling_are_fully_correct():
    other_quote = [{"document_file": "order_form.md", "page": 1, "quote": "$40 net 30, 8 users"}]
    model = extraction(
        price_terms=[price("Standard seats", "40", evidence=other_quote, quantity="8.0")]
    )

    score = score_extraction(extraction(), model)

    assert counts(score) == (13, 0, 0, 0)
    assert score.share_correct == 1
    assert score.fully_correct


def test_each_wrong_value_is_one_wrong_field():
    model = extraction(
        service_provider_name="Another Vendor",
        contract_period={
            "evidence": EVIDENCE,
            "first_day": "2026-05-01",
            "last_day": "2027-05-01",
        },
        billing_terms=[billing("Subscription Fees", billing_frequency="annual")],
        price_terms=[price("Standard seats", "60.00", billing_currency="EUR")],
    )

    score = score_extraction(extraction(), model)

    assert not_correct(score) == {
        "service_provider_name": "wrong",
        "contract_period.last_day": "wrong",
        "billing_terms[Subscription Fees].billing_frequency": "wrong",
        "price_terms[Standard seats, contracted].amount": "wrong",
        "price_terms[Standard seats, contracted].billing_currency": "wrong",
    }
    assert counts(score) == (8, 5, 0, 0)
    assert score.share_correct == Decimal(8) / Decimal(13)
    assert not score.fully_correct


def test_a_value_only_one_side_has_is_missing_or_extra_and_empty_in_both_is_correct():
    reviewed = extraction(
        billing_terms=[billing("Subscription Fees", payment_due_days=None)],
        price_terms=[price("Standard seats", "40.00"), price("Tokens", "50.00", quantity=None)],
    )
    model = extraction(
        price_terms=[
            price("Standard seats", "40.00", quantity=None),
            price("Tokens", "50.00", quantity=None),
        ],
    )

    score = score_extraction(reviewed, model)

    assert not_correct(score) == {
        "billing_terms[Subscription Fees].payment_due_days": "extra",
        "price_terms[Standard seats, contracted].quantity": "missing",
    }
    assert counts(score) == (18, 0, 1, 1)


def test_names_match_whatever_their_case_spacing_and_dashes_but_not_their_words():
    assert normalized_wording("  AI Seats \u2013\u00a0 STANDARD ") == "ai seats - standard"
    assert normalized_wording("Seats, standard") != normalized_wording("Seats standard")


def test_an_unmatched_price_term_counts_all_seven_of_its_fields():
    two_prices = [price("Standard seats", "40.00"), price("Developer seats", "60.00")]

    missing = score_extraction(extraction(price_terms=two_prices), extraction())
    extra = score_extraction(extraction(), extraction(price_terms=two_prices))

    assert counts(missing) == (13, 0, 7, 0)
    assert counts(extra) == (13, 0, 0, 7)
    assert missing.share_correct == extra.share_correct == Decimal("0.65")  # 13 of 20


def test_price_terms_match_in_any_order_and_a_list_price_is_not_a_contracted_price():
    contracted = price("Standard seats", "40.00")
    listed = price("Standard seats", "50.00", price_type="list")
    reviewed = extraction(price_terms=[contracted, listed])

    assert score_extraction(reviewed, extraction(price_terms=[listed, contracted])).fully_correct

    mislabeled = extraction(price_terms=[contracted, price("Standard seats", "50.00")])
    assert counts(score_extraction(reviewed, mislabeled)) == (13, 0, 7, 7)


def test_a_price_named_differently_pairs_by_its_only_equal_amount_and_its_name_is_wrong():
    reviewed = extraction(
        price_terms=[price("Standard seats", "40.00"), price("Developer seats", "60.00")]
    )
    model = extraction(
        price_terms=[price("Dev plan", "60.00"), price("Standard seats", "40.00")],
    )

    score = score_extraction(reviewed, model)

    assert not_correct(score) == {"price_terms[Developer seats, contracted].service_name": "wrong"}
    assert counts(score) == (19, 1, 0, 0)


def test_prices_named_differently_are_not_paired_when_two_have_the_same_amount():
    reviewed = extraction(price_terms=[price("A", "40.00"), price("B", "40.00")])
    model = extraction(price_terms=[price("C", "40.00"), price("D", "40.00")])

    # Vendor, dates and billing are right (6); neither price can be told from the other.
    assert counts(score_extraction(reviewed, model)) == (6, 0, 14, 14)


def test_two_prices_with_one_name_pair_by_their_amounts_before_their_order():
    before, after = price("Standard seats", "40.00"), price("Standard seats", "60.00")

    score = score_extraction(
        extraction(price_terms=[before, after]), extraction(price_terms=[after, before])
    )

    assert score.fully_correct


def test_a_wording_the_reviewer_accepts_matches_and_is_correct_for_that_field_only():
    reviewed = extraction(price_terms=[price("A", "40.00"), price("B", "40.00")])
    model = extraction(price_terms=[price("Plan B", "40.00"), price("a", "40.00")])
    accepted = AcceptedWording(field="service_name", reviewed="B", accepted=["plan b"])
    for_another_field = AcceptedWording(field="pricing_unit", reviewed="B", accepted=["plan b"])

    assert score_extraction(reviewed, model, [accepted]).fully_correct
    assert not_correct(score_extraction(reviewed, model, [for_another_field])) == {
        # The only price left on each side has the same amount, so it still pairs.
        "price_terms[B, contracted].service_name": "wrong"
    }


def test_billing_terms_pair_by_what_they_apply_to_then_by_frequency_and_due_days():
    reviewed = extraction(
        billing_terms=[billing("Subscription Fees"), billing("Usage", payment_due_days=45)]
    )
    renamed = extraction(
        billing_terms=[billing("Token fees", payment_due_days=45), billing("subscription fees")]
    )
    assert not_correct(score_extraction(reviewed, renamed)) == {
        "billing_terms[Usage].applies_to": "wrong"
    }

    both_net_30 = extraction(billing_terms=[billing("A"), billing("B")])
    renamed = extraction(billing_terms=[billing("C"), billing("D")])
    # Vendor, dates and the price are right (10); 2 terms of 3 fields on each side are not paired.
    assert counts(score_extraction(both_net_30, renamed)) == (10, 0, 6, 6)


def test_terms_not_found_are_compared_as_a_set_of_terms_without_their_detail():
    def not_found(*terms: str) -> list[dict[str, str]]:
        return [{"term": term, "detail": f"about {term}"} for term in terms]

    reviewed = extraction(terms_not_found=not_found("price_terms", "price_terms"))

    same = extraction(terms_not_found=[{"term": "price_terms", "detail": "another reason"}])
    assert counts(score_extraction(reviewed, same)) == (14, 0, 0, 0)

    unreported = score_extraction(reviewed, extraction())
    assert not_correct(unreported) == {"terms_not_found[price_terms]": "missing"}

    invented = extraction(terms_not_found=not_found("price_terms", "billing_terms"))
    assert not_correct(score_extraction(reviewed, invented)) == {
        "terms_not_found[billing_terms]": "extra"
    }


def test_a_contract_period_the_model_does_not_find_is_two_missing_dates_and_an_extra_term():
    model = extraction(
        contract_period=None,
        terms_not_found=[{"term": "contract_period", "detail": "none written"}],
    )

    assert not_correct(score_extraction(extraction(), model)) == {
        "contract_period.first_day": "missing",
        "contract_period.last_day": "missing",
        "terms_not_found[contract_period]": "extra",
    }


def test_a_refused_case_has_every_reviewed_field_missing():
    score = score_refusal(extraction())

    assert counts(score) == (0, 0, 13, 0)
    assert score.share_correct == 0
    assert not score.fully_correct
