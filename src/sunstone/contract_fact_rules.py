"""Edit a contract's facts by hand: change a value, and see which rules the change would break and
why, in words for the person editing.

The facts are a contract_ontology.ContractExtraction as JSON. The rules are the ontology's, and the
check that every quote is in the contract (contract_extraction.py). They are run there, not
repeated here. This module says, for each problem they report, which rule it is and how the facts
break it. It adds one rule of its own: names can't be blank.

Used for the reviewed answers of the contract evaluation (contract_evaluation/).
"""

from __future__ import annotations

import copy
import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from pydantic_core import ErrorDetails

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

# Where a value is in the facts, such as ("price_terms", 0, "amount").
FactPath = tuple[str | int, ...]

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
RULE_ONTOLOGY = "The answer must have the shape and values the contract ontology defines."


@dataclass(frozen=True)
class BrokenRule:
    where: str  # which part of the answer, such as Price "Standard seats" (contracted)
    rule: str
    explanation: str  # how the answer breaks it


class RulesBrokenError(Exception):
    """The edit breaks rules, so it was not saved."""

    def __init__(self, broken: list[BrokenRule]) -> None:
        super().__init__("; ".join(f"{each.where}: {each.explanation}" for each in broken))
        self.broken_rules = broken


def broken_rules(
    facts: dict[str, Any], documents: Sequence[ContractDocumentText]
) -> list[BrokenRule]:
    """Every rule a contract's facts break. Quotes are checked once the rest is valid."""
    return check_facts(facts, documents)[0]


def check_facts(
    facts: dict[str, Any], documents: Sequence[ContractDocumentText]
) -> tuple[list[BrokenRule], ContractExtraction | None]:
    """Every rule a contract's facts break, and the facts as the ontology reads them: None when
    a value in them is not valid."""
    problems = _blank_fields(facts)
    try:
        # Read as JSON, exactly as the facts are saved.
        extraction = ContractExtraction.model_validate_json(json.dumps(facts))
    except ValidationError as error:
        for detail in error.errors():
            problems += _explain(facts, detail)
        if any(detail["loc"] for detail in error.errors()):
            return problems, None
        # Every fact is valid, and they are only unfinished. Their quotes are checked now, or a
        # wrong one would be saved and then refused as part of a later, unrelated edit.
        extraction = _as_if_finished(facts)
    problems += _quotes_not_in_contract(facts, extraction, documents)
    return problems, extraction


def rules_an_edit_breaks(
    before: Sequence[BrokenRule], after: Sequence[BrokenRule]
) -> list[BrokenRule]:
    """The problems an edit adds. Facts that already break rules can be repaired step by step,
    so an edit is refused only for these."""
    already = Counter((each.rule, each.explanation) for each in before)
    added = []
    for each in after:
        problem = (each.rule, each.explanation)
        if already[problem]:
            already[problem] -= 1
        else:
            added.append(each)
    return added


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


def with_value(facts: dict[str, Any], path: FactPath, value: Any) -> dict[str, Any]:
    """A copy of the facts with one value changed."""
    changed, parent = _copy_and_parent(facts, path)
    parent[path[-1]] = value
    return changed


def with_item_added(facts: dict[str, Any], path: FactPath, item: Any) -> dict[str, Any]:
    """A copy of the facts with an item added to the end of the list at path."""
    changed, parent = _copy_and_parent(facts, path)
    parent[path[-1]].append(item)
    return changed


def with_item_removed(facts: dict[str, Any], path: FactPath) -> dict[str, Any]:
    """A copy of the facts without the list item at path."""
    changed, parent = _copy_and_parent(facts, path)
    del parent[path[-1]]
    return changed


def _copy_and_parent(facts: dict[str, Any], path: FactPath) -> tuple[dict[str, Any], Any]:
    changed = copy.deepcopy(facts)
    parent: Any = changed
    for part in path[:-1]:
        parent = parent[part]
    return changed, parent
