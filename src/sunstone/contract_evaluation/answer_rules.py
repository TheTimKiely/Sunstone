"""Which rules a reviewed answer breaks, and why, in words for the person editing it.

The rules are the contract ontology's (contract_ontology.py) and the check that every quote is
in the contract (contract_extraction.py). They are run there, not repeated here. This module
says, for each problem they report, which rule it is and how the answer breaks it. It adds two
rules of its own: names can't be blank, and an accepted wording must match the answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from sunstone.contract_evaluation.cases import unmatched_wordings
from sunstone.contract_evaluation.scoring import AcceptedWording
from sunstone.contract_extraction import ContractDocumentText, quotes_not_in_the_documents
from sunstone.contract_ontology import NUMBER_IN_TEXT, ContractExtraction, KeyTerm

# What the editor calls each field.
FIELD_LABELS = {
    "service_provider_name": "vendor",
    "contract_period": "contract period",
    "first_day": "first day",
    "last_day": "last day",
    "billing_terms": "billing terms",
    "applies_to": "applies to",
    "billing_frequency": "how often it is invoiced",
    "payment_due_days": "payment due days",
    "price_terms": "prices",
    "service_name": "service name",
    "price_type": "price type",
    "price_basis": "what the amount pays for",
    "amount": "amount",
    "billing_currency": "currency",
    "pricing_unit": "unit",
    "quantity": "quantity",
    "evidence": "quotes",
    "document_file": "document",
    "page": "page",
    "quote": "quote",
    "terms_not_found": "terms not found",
    "term": "term",
    "detail": "detail",
}
FIELDS_NEVER_BLANK = (
    "service_provider_name",
    "applies_to",
    "service_name",
    "pricing_unit",
    "detail",
)

RULE_NUMBER_IN_QUOTES = (
    "Every amount, quantity and number of days must be written in the quotes of its own fact."
)
RULE_QUOTE_IN_CONTRACT = (
    "Every quote must be copied exactly from the document and page it names. Spacing, kinds of "
    "quotation mark and dash, and table lines may differ."
)
RULE_FOUND_OR_NOT = (
    "The contract period, billing terms and prices must each be found or reported in terms not "
    "found."
)
RULE_CURRENCY = "A currency must be a three-letter code in capitals, such as USD."
RULE_NOT_NEGATIVE = "An amount can't be below zero."
RULE_WHOLE_QUANTITY = (
    "A price for a whole quantity needs that quantity, so the price of one unit can be worked out."
)
RULE_PERIOD_ORDER = "The last day of the contract must be on or after its first day."
RULE_PRICE_DATES_ORDER = "The last day of a price must be on or after its first day."
RULE_HAS_QUOTE = "Every fact needs at least one quote from the contract."
RULE_NOT_BLANK = "Names, units and details can't be empty."
RULE_PLAIN_NUMBER = (
    "Amounts and quantities must be a plain number: digits and a decimal point, with no currency "
    "symbol or commas, such as 1920.00."
)
RULE_WHOLE_NUMBER = "Days and pages must be a whole number."
RULE_REAL_DATE = "Dates must be a real date, written year-month-day, such as 2026-05-01."
RULE_ALLOWED_VALUE = "This field accepts only its allowed values."
RULE_WORDING_MATCHES = (
    "Each accepted wording must be for a name or unit that is in the reviewed answer."
)
RULE_ONTOLOGY = "The answer must have the shape and values the contract ontology defines."


@dataclass(frozen=True)
class BrokenRule:
    where: str  # which part of the answer, such as Price "Standard seats" (contracted)
    rule: str
    explanation: str  # how the answer breaks it


def broken_rules(
    answer: dict[str, Any],
    documents: Sequence[ContractDocumentText],
    accepted_wordings: Sequence[AcceptedWording],
) -> list[BrokenRule]:
    """Every rule an answer breaks. Quotes and wordings are checked once the rest is valid."""
    problems = _blank_fields(answer)
    try:
        # Read as JSON, exactly as the evaluation reads the file.
        extraction = ContractExtraction.model_validate_json(json.dumps(answer))
    except ValidationError as error:
        for detail in error.errors():
            problems += _explain(answer, detail)
        if any(detail["loc"] for detail in error.errors()):
            return problems
        # Every fact is valid, and the answer is only unfinished. Its quotes are checked now, or a
        # wrong one would be saved and then refused as part of a later, unrelated edit.
        extraction = _as_if_finished(answer)
    problems += _quotes_not_in_contract(answer, extraction, documents)
    problems += [
        BrokenRule(
            "Accepted wordings",
            RULE_WORDING_MATCHES,
            f"There are accepted wordings for the {FIELD_LABELS[wording.field]} "
            f"{wording.reviewed!r}, which is not in the answer. Change or remove those accepted "
            "wordings first, then add them for the new name.",
        )
        for wording in unmatched_wordings(accepted_wordings, extraction)
    ]
    return problems


def _as_if_finished(answer: dict[str, Any]) -> ContractExtraction:
    """An unfinished answer with every key term reported as not found, so it can be read."""
    not_entered = [{"term": term.value, "detail": "Not entered yet"} for term in KeyTerm]
    finished = answer | {"terms_not_found": [*answer["terms_not_found"], *not_entered]}
    return ContractExtraction.model_validate_json(json.dumps(finished))


def describe_place(answer: dict[str, Any], location: Sequence[int | str]) -> str:
    """Which part of the answer a path such as ("price_terms", 0, "amount") is in."""
    match tuple(location[:2]):
        case ("price_terms", int(index)):
            price = answer["price_terms"][index]
            return f'Price "{price["service_name"]}" ({price["price_type"]})'
        case ("billing_terms", int(index)):
            return f'Billing term "{answer["billing_terms"][index]["applies_to"]}"'
        case ("terms_not_found", int()):
            return "Terms not found"
        case (str(field), *_):
            return FIELD_LABELS.get(field, field).capitalize()
    return "The whole answer"


def _blank_fields(answer: dict[str, Any]) -> list[BrokenRule]:
    objects = [((), answer)]
    for list_name in ("billing_terms", "price_terms", "terms_not_found"):
        objects += [((list_name, index), item) for index, item in enumerate(answer[list_name])]
    return [
        BrokenRule(
            describe_place(answer, (*location, field)),
            RULE_NOT_BLANK,
            f"The {FIELD_LABELS[field]} is empty.",
        )
        for location, item in objects
        for field in FIELDS_NEVER_BLANK
        if field in item and not str(item[field]).strip()
    ]


def _quotes_not_in_contract(
    answer: dict[str, Any],
    extraction: ContractExtraction,
    documents: Sequence[ContractDocumentText],
) -> list[BrokenRule]:
    problems = []
    for message in quotes_not_in_the_documents(extraction, documents):
        list_name, index, explanation = _split_label(message, extraction)
        location = (list_name,) if index is None else (list_name, index)
        problems.append(
            BrokenRule(
                describe_place(answer, location),
                RULE_QUOTE_IN_CONTRACT,
                _sentence(explanation.replace("quotes ", "it quotes ", 1))
                if explanation.startswith("quotes ")
                else _sentence(explanation),
            )
        )
    return problems


def _split_label(message: str, extraction: ContractExtraction) -> tuple[str, int | None, str]:
    """The fact a quote problem is about, and the message without the fact's label."""
    labels = [label for label, _ in extraction.facts() if message.startswith(label)]
    label = max(labels, key=len)
    explanation = message.removeprefix(label).lstrip(": ")
    in_list = re.match(r"(\w+)\[(\d+)\]", label)
    if in_list:
        return in_list[1], int(in_list[2]), explanation
    return label, None, explanation


def _explain(answer: dict[str, Any], detail: ErrorDetails) -> list[BrokenRule]:
    """The rules behind one of Pydantic's errors: an ontology rule, or a value that is not of
    the field's type."""
    location, error_type = detail["loc"], detail["type"]
    where = describe_place(answer, location)
    field = next((part for part in reversed(location) if isinstance(part, str)), "")
    label = FIELD_LABELS.get(field, field)
    entered = repr(detail["input"])
    if error_type == "value_error":
        messages = str(detail["ctx"]["error"]).split("; ")
        fact = _value_at(answer, location)
        return [BrokenRule(where, *_explain_ontology_rule(message, fact)) for message in messages]
    if error_type.startswith("decimal"):
        return [
            BrokenRule(where, RULE_PLAIN_NUMBER, f"The {label} {entered} is not a plain number.")
        ]
    if error_type.startswith("int") or (field == "page" and error_type != "missing"):
        return [
            BrokenRule(where, RULE_WHOLE_NUMBER, f"The {label} {entered} is not a whole number.")
        ]
    if error_type.startswith("date"):
        return [BrokenRule(where, RULE_REAL_DATE, f"The {label} {entered} is not a date.")]
    if error_type == "enum":
        return [
            BrokenRule(
                where,
                RULE_ALLOWED_VALUE,
                f"The {label} {entered} is not one of {detail['ctx']['expected']}.",
            )
        ]
    if field == "evidence" and error_type == "too_short":
        return [BrokenRule(where, RULE_HAS_QUOTE, "It would have no quote left.")]
    if field == "quote" and error_type == "string_too_short":
        return [BrokenRule(where, RULE_HAS_QUOTE, "One of its quotes is empty.")]
    return [BrokenRule(where, RULE_ONTOLOGY, f"{label.capitalize()}: {detail['msg']}.")]


def _explain_ontology_rule(message: str, fact: Any) -> tuple[str, str]:
    """The rule and the explanation for one sentence from an ontology class's broken_rules()."""
    if not_quoted := re.match(r"(\w+) is (\S+), which is not written in", message):
        numbers = [
            number
            for evidence in fact["evidence"]
            for number in NUMBER_IN_TEXT.findall(evidence["quote"])
        ]
        listed = " and ".join(dict.fromkeys(numbers)) or "no number"
        kind = "price" if "service_name" in fact else "billing term"
        return RULE_NUMBER_IN_QUOTES, (
            f"The {FIELD_LABELS[not_quoted[1]]} is {not_quoted[2]}, but the quotes for this {kind} "
            f"only contain {listed}."
            if numbers
            else f"The {FIELD_LABELS[not_quoted[1]]} is {not_quoted[2]}, but the quotes for this "
            f"{kind} contain no number."
        )
    if message.startswith("billing_currency"):
        return RULE_CURRENCY, f"The currency is {fact['billing_currency']!r}."
    if message.startswith("amount") and message.endswith("is negative"):
        return RULE_NOT_NEGATIVE, f"The amount is {fact['amount']}."
    if message.startswith("a total_price"):
        quantity = fact["quantity"]
        state = "empty" if quantity is None else quantity
        return RULE_WHOLE_QUANTITY, (
            f"This price is for a whole quantity, but its quantity is {state}."
        )
    if message.startswith("last_day"):
        rule = RULE_PRICE_DATES_ORDER if "service_name" in fact else RULE_PERIOD_ORDER
        return rule, (
            f"The last day is {fact['last_day']} and the first day is {fact['first_day']}."
        )
    if not_reported := re.match(r"no (\w+) were extracted", message):
        label = FIELD_LABELS[not_reported[1]]
        return RULE_FOUND_OR_NOT, (
            f"The answer would have no {label}, and terms not found does not list {label}. If the "
            "contract really does not state it, add it to terms not found first."
        )
    return RULE_ONTOLOGY, _sentence(message)


def _value_at(answer: dict[str, Any], location: Sequence[int | str]) -> Any:
    value: Any = answer
    for part in location:
        value = value[part]
    return value


def _sentence(text: str) -> str:
    return f"{text[:1].upper()}{text[1:].rstrip('.')}."
