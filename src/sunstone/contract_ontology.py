"""The contract ontology: the commercial facts Sunstone extracts from a vendor contract, and the
rules they must obey.

An ontology names the things in a domain, their properties, how they relate, and the rules they
follow. This one is written in Pydantic, and kept small on purpose: the contract period, how
the vendor bills, and the price of each service. Parts are added when they are needed.

- Classes are Pydantic models: ContractPeriod, BillingTerm, PriceTerm, and the EvidenceQuote
  behind each of them.
- Properties are fields. A field's description is part of what the Claude API reads, so each
  one says exactly what belongs in it. Its examples come from no contract in
  evals/contract_extraction: a model could copy a reviewed answer written here, and the case
  would then test nothing (tests/test_contract_prompts_hold_no_reviewed_answers.py).
- Allowed values are enums, such as PriceBasis.
- Rules are each class's broken_rules() method, run as a Pydantic validator.

contract_extraction.py sends the root class, ContractExtraction, to the Claude API as a JSON
Schema. Structured outputs make the reply that shape; the rules here then check what a JSON
Schema cannot express, and contract_extraction.py checks every quote against the contract.

Names follow FOCUS (the FinOps Open Cost and Usage Specification) version FOCUS_VERSION, in
snake case: service_provider_name is the FOCUS column ServiceProviderName.

Three rules come from how contracts are reviewed before a renewal:
1. Every fact carries the exact words it was read from (EvidenceQuote).
2. Missing is reported, never filled in (TermNotFound).
3. Values are taken as written, and Sunstone does the arithmetic. "$12,000 a year for 100
   users" is extracted as written; the price per user is calculated here
   (PriceTerm.unit_price), never by the model.

Later this becomes an RDF ontology: each class an OWL class, each field a property, each rule a
SHACL shape. docs/CONTRACT_EXTRACTION.md shows how.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    WithJsonSchema,
    computed_field,
    model_validator,
)

from sunstone.structured_answers import CaseInsensitiveEnum

FOCUS_VERSION = "1.4"  # the latest version in src/sunstone/schemas/focus_catalog.json
ONTOLOGY_VERSION = "4"  # raise when a class, field or rule changes, so saved extractions differ

# A decimal number written as text, such as "3475000.00", so no amount passes through binary
# floating point. Pydantic reads it as a Decimal.
DecimalText = Annotated[
    Decimal,
    WithJsonSchema(
        {
            "type": "string",
            "description": "A decimal number as text: digits, an optional decimal point, no "
            "currency symbol or thousands separators, such as 3475000.00",
        }
    ),
]
CURRENCY_CODE_PATTERN = re.compile(r"[A-Z]{3}")  # ISO 4217, such as USD
NUMBER_IN_TEXT = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")  # 1,920,000.00 or 40


# --------------------------------------------------------------------------------------------
# Allowed values
# --------------------------------------------------------------------------------------------


class BillingFrequency(CaseInsensitiveEnum):
    """How often the vendor invoices. This sets the billing period: the span one invoice
    covers (FOCUS BillingPeriodStart to BillingPeriodEnd). The values are FOCUS's
    ContractCommitmentPaymentInterval values, in snake case."""

    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    SEMI_ANNUAL = "semi_annual"
    ANNUAL = "annual"
    ONE_TIME = "one_time"
    CUSTOM = "custom"

    @property
    def focus_value(self) -> str:
        """The value as FOCUS spells it, such as Semi-Annual."""
        return "-".join(word.capitalize() for word in self.value.split("_"))


class PriceType(CaseInsensitiveEnum):
    """Which price an amount is. Never label a price just "price": these answer different
    questions."""

    CONTRACTED = "contracted"  # what this customer pays (FOCUS ContractedUnitPrice)
    LIST = "list"  # the public price before any discount (FOCUS ListUnitPrice)


class PriceBasis(CaseInsensitiveEnum):
    """What one amount pays for. Confusing the two is the most common way to misread a price."""

    UNIT_PRICE = "unit_price"  # the price of one pricing unit: $40 per user per month
    TOTAL_PRICE = "total_price"  # covers a whole quantity: $12,000 a year for 100 users


class KeyTerm(CaseInsensitiveEnum):
    """The terms every extraction must either find or report as not found."""

    CONTRACT_PERIOD = "contract_period"
    BILLING_TERMS = "billing_terms"
    PRICE_TERMS = "price_terms"


# --------------------------------------------------------------------------------------------
# Classes
# --------------------------------------------------------------------------------------------


class OntologyClass(BaseModel):
    """What every class shares: one validator that reports every rule an object breaks at
    once, so the model can fix them all in one round trip."""

    def broken_rules(self) -> list[str]:
        """The rules this object breaks, in plain sentences; empty when it obeys them all."""
        return []

    @model_validator(mode="after")
    def obeys_every_rule(self) -> Self:
        problems = self.broken_rules()
        if problems:
            raise ValueError("; ".join(problems))
        return self


class EvidenceQuote(OntologyClass):
    """Where a fact is written: the document, the page, and the exact words."""

    document_file: str = Field(
        description="The document's file name, exactly as in its <document file=...> tag."
    )
    page: int = Field(ge=1, description="The number in the <page number=...> tag the quote is on.")
    quote: str = Field(
        min_length=1,
        description="The exact words on that page that state the fact, copied character for "
        "character: a phrase, a sentence or a table row, no longer than needed. Do not "
        "paraphrase, shorten with an ellipsis, join separate passages, or correct typos.",
    )


class ContractFact(OntologyClass):
    """What every extracted fact has: the quotes it is read from.

    The evidence comes before the values, and structured outputs write fields in order, so the
    model quotes the passage first and reads the values from it.
    """

    # Fields whose numbers are taken as written, so each must appear in the fact's quotes.
    NUMBERS_AS_WRITTEN: ClassVar[tuple[str, ...]] = ()

    evidence: list[EvidenceQuote] = Field(
        min_length=1, description="Every passage this fact is read from."
    )

    def broken_rules(self) -> list[str]:
        problems = super().broken_rules()
        numbers_quoted = set()
        for evidence in self.evidence:
            numbers_quoted |= numbers_written_in(evidence.quote)
        for field_name in self.NUMBERS_AS_WRITTEN:
            value = getattr(self, field_name)
            if value is not None and Decimal(value) not in numbers_quoted:
                problems.append(
                    f"{field_name} is {value}, which is not written in this fact's quotes: take "
                    "the number as written, and quote the words that contain it"
                )
        return problems


class ContractPeriod(ContractFact):
    """The span the contract runs for: its subscription term."""

    first_day: date = Field(description="The first day of the contract period.")
    last_day: date = Field(
        description="The last day of the contract period. A contract that runs 'for twelve "
        "months from March 1, 2025' ends on February 28, 2026."
    )

    def broken_rules(self) -> list[str]:
        problems = super().broken_rules()
        if self.last_day < self.first_day:
            problems.append(f"last_day {self.last_day} is before first_day {self.first_day}")
        return problems

    @computed_field
    @property
    def contract_period_start(self) -> datetime:
        """FOCUS ContractPeriodStart: the first day's start, in UTC."""
        return start_of(self.first_day)

    @computed_field
    @property
    def contract_period_end(self) -> datetime:
        """FOCUS ContractPeriodEnd: the start of the day after the last day, in UTC. FOCUS
        periods include their start and exclude their end."""
        return start_of(self.last_day + timedelta(days=1))


class BillingTerm(ContractFact):
    """How often the vendor invoices a group of charges, and when payment is due."""

    NUMBERS_AS_WRITTEN: ClassVar[tuple[str, ...]] = ("payment_due_days",)

    applies_to: str = Field(
        description="Which charges these billing terms cover, as written, such as "
        "'Platform Fees', 'support fees' or 'all hosting charges'."
    )
    billing_frequency: BillingFrequency = Field(
        description="How often the vendor invoices these charges. This is the length of the "
        "billing period: the span one invoice covers."
    )
    payment_due_days: int | None = Field(
        description="Days after the invoice date that payment is due, as written ('net 45' is "
        "45); null if not stated."
    )


class PriceTerm(ContractFact):
    """A price for one service or product: one line of an order form or rate card. A price that
    changes partway through the contract is one price for each amount, each with its dates."""

    # Answers written before prices had dates lack the two fields, so they have a default. The
    # model is still asked for both: it must say that a price has no dates, not leave them out.
    model_config = ConfigDict(json_schema_extra=lambda schema: _require_every_property(schema))

    NUMBERS_AS_WRITTEN: ClassVar[tuple[str, ...]] = ("amount", "quantity")

    service_name: str = Field(
        description="The service or product priced, as written, such as 'Video Meetings - "
        "Business plan' or 'Cloud storage, archive tier, data stored'."
    )
    price_type: PriceType = Field(
        description="contracted: what this customer pays. list: a public price before "
        "discount, shown for comparison."
    )
    price_basis: PriceBasis = Field(
        description="unit_price: the amount is for one pricing unit ('$9 per device per "
        "month'). total_price: the amount covers the whole quantity ('$5,400 per year for 50 "
        "devices')."
    )
    amount: DecimalText = Field(
        description="The amount as written, as a decimal number: '$3,475,000.00' is "
        "3475000.00. Never divide, multiply or convert it."
    )
    billing_currency: str = Field(
        description="The ISO 4217 code of the amount's currency, such as USD. (FOCUS "
        "BillingCurrency.)"
    )
    pricing_unit: str = Field(
        description="What one unit is, with its time period if one is written: 'device per "
        "month', '1,000 text messages', 'GB per year'. (FOCUS PricingUnit.)"
    )
    quantity: DecimalText | None = Field(
        description="How many pricing units the line buys or covers, as written; null when "
        "nothing is bought up front, as with a price per token used."
    )
    first_day: date | None = Field(
        default=None,
        description="The first day this price applies, only when the documents give this price a "
        "start of its own, as an amendment does; null when it applies from the start of the "
        "contract period. Never repeat the contract period's first day here.",
    )
    last_day: date | None = Field(
        default=None,
        description="The last day this price applies, only when the documents end or replace this "
        "price during the contract; null when it applies to the end of the contract period. A "
        "price replaced 'from August 1, 2025' ends on July 31, 2025.",
    )

    def broken_rules(self) -> list[str]:
        problems = super().broken_rules()
        if not CURRENCY_CODE_PATTERN.fullmatch(self.billing_currency):
            problems.append(
                f"billing_currency {self.billing_currency!r} must be an ISO 4217 code such as USD"
            )
        if self.amount < 0:
            problems.append(f"amount {self.amount} is negative")
        if self.price_basis is PriceBasis.TOTAL_PRICE and not self.quantity:
            problems.append("a total_price covers a quantity, so quantity must be above zero")
        if self.first_day and self.last_day and self.last_day < self.first_day:
            problems.append(f"last_day {self.last_day} is before first_day {self.first_day}")
        return problems

    @computed_field
    @property
    def unit_price(self) -> Decimal:
        """The price of one pricing unit, of this term's price_type (the contracted unit price
        or the list unit price). For a total price it is calculated here: amount / quantity."""
        if self.price_basis is PriceBasis.UNIT_PRICE:
            return self.amount
        return self.amount / self.quantity

    @computed_field
    @property
    def unit_price_is_calculated(self) -> bool:
        """Whether unit_price was worked out by Sunstone rather than written in the contract."""
        return self.price_basis is PriceBasis.TOTAL_PRICE


class TermNotFound(OntologyClass):
    """A key term the documents do not state. Reporting it keeps "not found" apart from "no"."""

    term: KeyTerm
    detail: str = Field(
        description="What is missing, in plain words, such as 'No contract period is written' "
        "or 'The data migration has no price'."
    )


class ContractExtraction(OntologyClass):
    """The contract period, billing terms and prices in one contract packet: the root of the
    ontology, and the shape the Claude API must answer in."""

    service_provider_name: str = Field(
        description="The vendor providing the services, as written. (FOCUS ServiceProviderName.)"
    )
    contract_period: ContractPeriod | None = Field(
        description="The contract period; null if none is written, and then report "
        "contract_period in terms_not_found."
    )
    billing_terms: list[BillingTerm]
    price_terms: list[PriceTerm] = Field(
        description="One for each price written: every service, product, tier and fee."
    )
    terms_not_found: list[TermNotFound] = Field(
        description="Each key term with no facts above, and any gap within one, such as a "
        "product with no price."
    )

    def facts(self) -> Iterator[tuple[str, ContractFact]]:
        """Every fact, with a label that says where it is, such as price_terms[0]."""
        if self.contract_period is not None:
            yield "contract_period", self.contract_period
        for index, billing_term in enumerate(self.billing_terms):
            yield f"billing_terms[{index}]", billing_term
        for index, price_term in enumerate(self.price_terms):
            yield f"price_terms[{index}] ({price_term.service_name})", price_term

    def evidence_quotes(self) -> Iterator[tuple[str, EvidenceQuote]]:
        """Every quote, with the label of the fact it supports."""
        for label, fact in self.facts():
            for evidence in fact.evidence:
                yield label, evidence

    def broken_rules(self) -> list[str]:
        problems = super().broken_rules()
        found = {
            KeyTerm.CONTRACT_PERIOD: self.contract_period is not None,
            KeyTerm.BILLING_TERMS: bool(self.billing_terms),
            KeyTerm.PRICE_TERMS: bool(self.price_terms),
        }
        reported_missing = {missing.term for missing in self.terms_not_found}
        for term, was_found in found.items():
            if not was_found and term not in reported_missing:
                problems.append(
                    f"no {term.value} were extracted: extract them, or report {term.value} in "
                    "terms_not_found"
                )
        return problems


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------


def numbers_written_in(text: str) -> set[Decimal]:
    """The numbers written in a passage, with thousands separators removed: "$1,920,000.00 for
    40,000 users" gives {1920000.00, 40000}. Decimal(40) equals Decimal("40.00"), so a number
    matches however many decimal places it was written with."""
    return {Decimal(written.replace(",", "")) for written in NUMBER_IN_TEXT.findall(text)}


def _require_every_property(schema: dict[str, Any]) -> None:
    """Make a JSON Schema ask for every field, those with a default value included."""
    schema["required"] = list(schema["properties"])


def start_of(day: date) -> datetime:
    """Midnight at the start of a day, in UTC. Contracts name days, not times or time zones,
    so a day is read as the UTC day."""
    return datetime.combine(day, time.min, tzinfo=UTC)
