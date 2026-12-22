"""The contract ontology's rules, its FOCUS values, and the size of the schema sent to the Claude
API. These need no API key: the reviewed answer for the sample order form stands in for the
model's reply."""

from __future__ import annotations

import copy
import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from sunstone import focus_dataset
from sunstone.config import REPO_ROOT
from sunstone.contract_ontology import (
    FOCUS_VERSION,
    BillingFrequency,
    ContractExtraction,
    PriceBasis,
    PriceTerm,
    numbers_written_in,
)

SAMPLE_PACKET = REPO_ROOT / "evals" / "contract_extraction" / "CASE-001-seat-pricing"
# The reviewed answer for the sample order form: what a correct extraction contains.
EXPECTED = json.loads((SAMPLE_PACKET / "expected_extraction.json").read_text(encoding="utf-8"))

# Claude's documented limits for a structured-output schema
# (platform.claude.com/docs/en/build-with-claude/structured-outputs, "Schema complexity").
# The API also limits the size of the grammar it compiles from the schema, with no published
# number: only a real request shows whether a schema fits.
MAXIMUM_OPTIONAL_PROPERTIES = 24
MAXIMUM_UNION_PROPERTIES = 16


def expected_with(**changes) -> dict:
    """The reviewed answer with top-level fields replaced."""
    answer = copy.deepcopy(EXPECTED)
    answer.update(changes)
    return answer


def price_term(**fields) -> dict:
    """A valid price term, "$12,000 per year for 100 users", with any field replaced."""
    term = {
        "evidence": [
            {
                "document_file": "order_form.md",
                "page": 1,
                "quote": "Annual subscription fee: $12,000.00, covering 100 users",
            }
        ],
        "service_name": "Annual subscription",
        "price_type": "contracted",
        "price_basis": "total_price",
        "amount": "12000.00",
        "billing_currency": "USD",
        "pricing_unit": "user per year",
        "quantity": "100",
    }
    term.update(fields)
    return term


def broken_rules(answer: dict) -> str:
    with pytest.raises(ValidationError) as error:
        ContractExtraction.model_validate(answer)
    return str(error.value)


def test_the_reviewed_answer_for_the_sample_order_form_obeys_every_rule():
    extraction = ContractExtraction.model_validate(EXPECTED)

    assert extraction.service_provider_name == "Example AI Vendor, Inc."
    assert len(extraction.price_terms) == 8
    assert [missing.term.value for missing in extraction.terms_not_found] == ["price_terms"]


def test_a_total_price_is_divided_by_sunstone_not_by_the_model():
    term = PriceTerm.model_validate(price_term())

    assert term.unit_price == Decimal("120")  # $12,000.00 / 100 users
    assert term.unit_price_is_calculated
    as_unit_price = PriceTerm.model_validate(price_term(price_basis="unit_price"))
    assert as_unit_price.unit_price == Decimal("12000.00")
    assert not as_unit_price.unit_price_is_calculated


def test_the_contract_period_is_also_given_as_focus_start_and_exclusive_end():
    extraction = ContractExtraction.model_validate(EXPECTED)
    period = extraction.contract_period

    assert period.contract_period_start == datetime(2026, 5, 1, tzinfo=UTC)
    assert period.contract_period_end == datetime(2027, 5, 1, tzinfo=UTC)  # after April 30
    serialized = json.loads(extraction.model_dump_json())
    assert serialized["contract_period"]["contract_period_end"] == "2027-05-01T00:00:00Z"


def test_a_number_must_be_written_in_the_quotes_it_comes_from():
    with pytest.raises(ValidationError, match="amount is 120, which is not written"):
        PriceTerm.model_validate(price_term(amount="120"))  # the model's own division

    with pytest.raises(ValidationError, match="quantity is 10, which is not written"):
        PriceTerm.model_validate(price_term(quantity="10"))


def test_numbers_are_read_from_text_with_their_separators_removed():
    assert numbers_written_in("$1,920,000.00 for 40,000 users, net 30, up to 20%") == {
        Decimal("1920000.00"),
        Decimal("40000"),
        Decimal("30"),
        Decimal("20"),
    }


def test_a_total_price_needs_a_quantity_and_a_currency_code():
    with pytest.raises(ValidationError) as error:
        PriceTerm.model_validate(price_term(quantity=None, billing_currency="$"))

    assert "quantity must be above zero" in str(error.value)
    assert "billing_currency '$' must be an ISO 4217 code" in str(error.value)


def test_a_price_can_have_its_own_first_and_last_day_and_an_older_answer_without_them_is_valid():
    replaced_on_june_1 = price_term(first_day=None, last_day="2027-05-31")

    price = PriceTerm.model_validate(replaced_on_june_1)

    assert (price.first_day, price.last_day) == (None, date(2027, 5, 31))
    # Answers reviewed before prices had dates do not have the two fields.
    older = PriceTerm.model_validate(price_term())
    assert (older.first_day, older.last_day) == (None, None)


def test_a_price_cannot_end_before_it_starts():
    with pytest.raises(ValidationError, match="last_day 2027-05-31 is before first_day"):
        PriceTerm.model_validate(price_term(first_day="2027-06-01", last_day="2027-05-31"))


def test_a_key_term_that_is_not_found_must_be_reported_not_left_out():
    without_period = expected_with(contract_period=None)

    assert "report contract_period in terms_not_found" in broken_rules(without_period)

    without_period["terms_not_found"].append(
        {"term": "contract_period", "detail": "No contract period is written."}
    )
    assert ContractExtraction.model_validate(without_period).contract_period is None


def test_enum_values_are_accepted_in_any_capitalization():
    # Structured outputs can capitalize an enum value's first letter.
    prices = copy.deepcopy(EXPECTED["price_terms"])
    prices[0]["price_basis"] = "Unit_price"

    extraction = ContractExtraction.model_validate(expected_with(price_terms=prices))

    assert extraction.price_terms[0].price_basis is PriceBasis.UNIT_PRICE


def test_billing_frequencies_are_the_focus_payment_intervals():
    columns = focus_dataset.columns(FOCUS_VERSION, "contract_commitment")
    allowed = columns["ContractCommitmentPaymentInterval"]["allowed_values"]

    assert sorted(frequency.focus_value for frequency in BillingFrequency) == sorted(allowed)


def test_the_schema_sent_to_claude_stays_within_its_documented_limits():
    anthropic = pytest.importorskip("anthropic")
    schema = anthropic.transform_schema(ContractExtraction)
    optional = unions = 0
    for definition in [schema, *schema["$defs"].values()]:
        for name, field in definition.get("properties", {}).items():
            optional += name not in definition.get("required", [])
            unions += "anyOf" in field or isinstance(field.get("type"), list)

    assert optional <= MAXIMUM_OPTIONAL_PROPERTIES
    assert unions <= MAXIMUM_UNION_PROPERTIES
    # A model must say that a price has no dates, not leave them out.
    assert {"first_day", "last_day"} <= set(schema["$defs"]["PriceTerm"]["required"])
    # Calculated here, so never asked of the model.
    assert "unit_price" not in schema["$defs"]["PriceTerm"]["properties"]
