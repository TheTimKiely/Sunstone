"""Score a model's contract extraction against the reviewed answer, field by field.

Pure functions: no files, no model calls. Each field is correct, wrong, missing (only the
reviewed answer has it) or extra (only the model has it). A field empty in both is correct:
the model rightly reported nothing.

How values compare:
- Amounts and quantities as Decimal, so 40 equals 40.00. Dates, currencies, days and the
  ontology's allowed values exactly.
- Names and pricing units by their wording, after normalized_wording(). A model's wording that
  differs can still mean the reviewed one: the caller passes what the reviewer and the judge
  model decided (WordingMeaning), and the reviewer's decision wins. Without those decisions the
  score is by exact wording.
- Quotes and the detail of a term not found are not compared.

Price terms and billing terms are lists, so each reviewed term is first paired with the
model's (pair_terms). An unpaired term counts every one of its fields, empty ones included, as
missing or extra. A price's own dates are the exception: a date neither answer has is not a field.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum
from typing import Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from sunstone.contract_ontology import (
    BillingTerm,
    ContractExtraction,
    ContractFact,
    KeyTerm,
    PriceTerm,
)

DASHES = re.compile("[\u2010-\u2015\u2212]")  # hyphens, en and em dashes, minus sign
WHITESPACE = re.compile(r"\s+")

PRICE_TERM_FIELDS = (
    "service_name",
    "price_type",
    "price_basis",
    "amount",
    "billing_currency",
    "pricing_unit",
    "quantity",
)
# Counted only for a price that either answer gives dates. Most prices have none, and counting
# two empty fields as correct for each would raise every score.
PRICE_DATE_FIELDS = ("first_day", "last_day")
BILLING_TERM_FIELDS = ("applies_to", "billing_frequency", "payment_due_days")
CONTRACT_PERIOD_FIELDS = ("first_day", "last_day")

WordingField = Literal["service_provider_name", "applies_to", "service_name", "pricing_unit"]
WORDING_FIELDS: tuple[WordingField, ...] = (
    "service_provider_name",
    "applies_to",
    "service_name",
    "pricing_unit",
)

Term = TypeVar("Term", bound=ContractFact)


class FieldResult(StrEnum):
    CORRECT = "correct"
    WRONG = "wrong"
    MISSING = "missing"  # in the reviewed answer, not in the model's
    EXTRA = "extra"  # in the model's answer, not in the reviewed one


class FieldType(StrEnum):
    """What a field is about, for reporting accuracy by field type."""

    VENDOR = "vendor"
    DATES = "dates"
    BILLING_TERMS = "billing_terms"
    PRICES = "prices"
    TERMS_NOT_FOUND = "terms_not_found"


class DecidedBy(StrEnum):
    """What settled whether a model's name or unit is the reviewed one."""

    WORDING = "wording"  # the two wordings were compared
    REVIEWER = "reviewer"  # the reviewer accepted or rejected the model's wording
    JUDGE = "judge"  # the judge model said which reviewed wording it means


class AcceptedWording(BaseModel):
    """Other wordings the reviewer accepts for one name or unit in the reviewed answer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: WordingField
    reviewed: str = Field(min_length=1)  # as written in the reviewed answer
    accepted: list[str] = Field(min_length=1)


class RejectedWordings(BaseModel):
    """Wordings the reviewer says mean none of a field's names or units in the reviewed answer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: WordingField
    rejected: list[str] = Field(min_length=1)


@dataclass(frozen=True)
class WordingMeaning:
    """Which reviewed name or unit a model's different wording means, and who decided."""

    field: WordingField
    model_wording: str
    reviewed_wording: str | None  # None: it means none of the reviewed wordings
    decided_by: DecidedBy  # the reviewer or the judge
    # The judge's two answers differed, so the wording counts as meaning none of them.
    judge_answers_differed: bool = False


@dataclass(frozen=True)
class WordingQuestion:
    """A model's wording that differs from every reviewed wording of its field: which of them,
    if any, does it mean?"""

    field: WordingField
    model_wording: str
    reviewed_wordings: tuple[str, ...]  # the field's distinct wordings in the reviewed answer


@dataclass(frozen=True)
class FieldScore:
    field: str  # such as price_terms[Standard seats, contracted].amount
    field_type: FieldType
    result: FieldResult
    reviewed_value: str | None
    model_value: str | None
    decided_by: DecidedBy | None = None  # for a name or unit that both answers have


@dataclass(frozen=True)
class CaseScore:
    """Every field's result for one answer to one case."""

    field_scores: tuple[FieldScore, ...]

    def count(self, result: FieldResult) -> int:
        return sum(field_score.result is result for field_score in self.field_scores)

    @property
    def correct(self) -> int:
        return self.count(FieldResult.CORRECT)

    @property
    def wrong(self) -> int:
        return self.count(FieldResult.WRONG)

    @property
    def missing(self) -> int:
        return self.count(FieldResult.MISSING)

    @property
    def extra(self) -> int:
        return self.count(FieldResult.EXTRA)

    @property
    def share_correct(self) -> Decimal:
        """Correct fields divided by all fields: correct, wrong, missing and extra. Never a
        division by zero, because every contract has a vendor and two dates to score."""
        return Decimal(self.correct) / Decimal(len(self.field_scores))

    @property
    def fully_correct(self) -> bool:
        return self.correct == len(self.field_scores)


def normalized_wording(text: str) -> str:
    """A name or unit with its letter case, spacing and kind of dash made uniform. The words
    and the other punctuation stay, so different names stay different."""
    uniform = DASHES.sub("-", unicodedata.normalize("NFKC", text))
    return WHITESPACE.sub(" ", uniform).strip().casefold()


def wordings_in(extraction: ContractExtraction) -> dict[WordingField, tuple[str, ...]]:
    """The distinct names and units an extraction has, by field, in the order written."""
    written: dict[WordingField, list[str]] = {
        "service_provider_name": [extraction.service_provider_name],
        "applies_to": [term.applies_to for term in extraction.billing_terms],
        "service_name": [term.service_name for term in extraction.price_terms],
        "pricing_unit": [term.pricing_unit for term in extraction.price_terms],
    }
    distinct: dict[WordingField, tuple[str, ...]] = {}
    for field, texts in written.items():
        first_written: dict[str, str] = {}
        for text in texts:
            first_written.setdefault(normalized_wording(text), text)
        distinct[field] = tuple(first_written.values())
    return distinct


def wordings_to_decide(
    reviewed: ContractExtraction, model: ContractExtraction
) -> list[WordingQuestion]:
    """The model's names and units that are worded unlike every reviewed one of their field.
    A wording exactly like a reviewed one means that one, so it is no question."""
    reviewed_wordings = wordings_in(reviewed)
    return [
        WordingQuestion(field, wording, reviewed_wordings[field])
        for field, wordings in wordings_in(model).items()
        for wording in wordings
        if reviewed_wordings[field]
        and normalized_wording(wording) not in map(normalized_wording, reviewed_wordings[field])
    ]


def reviewer_meanings(
    accepted: Sequence[AcceptedWording], rejected: Sequence[RejectedWordings]
) -> list[WordingMeaning]:
    """The reviewer's accepted and rejected wordings, as the scorer takes them."""
    meanings = [
        WordingMeaning(wording.field, text, wording.reviewed, DecidedBy.REVIEWER)
        for wording in accepted
        for text in wording.accepted
    ]
    meanings += [
        WordingMeaning(wording.field, text, None, DecidedBy.REVIEWER)
        for wording in rejected
        for text in wording.rejected
    ]
    return meanings


def score_extraction(
    reviewed: ContractExtraction,
    model: ContractExtraction,
    meanings: Sequence[WordingMeaning] = (),
) -> CaseScore:
    """Compare a model's extraction with the reviewed answer.

    meanings says which reviewed name or unit a differently worded one means, as the reviewer
    and the judge decided. Without it, names and units are compared by exact wording.
    """
    meanings_of: dict[tuple[str, str], list[WordingMeaning]] = {}
    for meaning in meanings:
        key = (meaning.field, normalized_wording(meaning.model_wording))
        meanings_of.setdefault(key, []).append(meaning)

    def same_wording(field: str, reviewed_value: str, model_value: str) -> tuple[bool, DecidedBy]:
        """Whether the model's name or unit is the reviewed one, and what settled it."""
        reviewed_wording = normalized_wording(reviewed_value)
        model_wording = normalized_wording(model_value)
        if model_wording == reviewed_wording:
            return True, DecidedBy.WORDING
        decided = meanings_of.get((field, model_wording), [])
        # The reviewer's decision about a wording wins over the judge's.
        decided = [each for each in decided if each.decided_by is DecidedBy.REVIEWER] or decided
        if not decided:
            return False, DecidedBy.WORDING
        means_the_reviewed_one = any(
            each.reviewed_wording is not None
            and normalized_wording(each.reviewed_wording) == reviewed_wording
            for each in decided
        )
        return means_the_reviewed_one, decided[0].decided_by

    def same(field: str, reviewed_value: object, model_value: object) -> bool:
        if field not in WORDING_FIELDS:
            return reviewed_value == model_value
        return same_wording(field, str(reviewed_value), str(model_value))[0]

    def compare(
        label: str,
        field_type: FieldType,
        fields: Sequence[str],
        reviewed_object: BaseModel | None,
        model_object: BaseModel | None,
        counted_only_when_given: Sequence[str] = (),
    ) -> list[FieldScore]:
        """The fields' results for two objects that may each be absent. A field in
        counted_only_when_given is left out when neither object has it."""
        scores = []
        for field in fields:
            reviewed_value = getattr(reviewed_object, field, None)
            model_value = getattr(model_object, field, None)
            if field in counted_only_when_given and reviewed_value is model_value is None:
                continue
            decided_by = None
            if reviewed_value is None and model_value is None:
                result = FieldResult.CORRECT
            elif model_value is None:
                result = FieldResult.MISSING
            elif reviewed_value is None:
                result = FieldResult.EXTRA
            elif field in WORDING_FIELDS:
                is_same, decided_by = same_wording(field, str(reviewed_value), str(model_value))
                result = FieldResult.CORRECT if is_same else FieldResult.WRONG
            elif reviewed_value == model_value:
                result = FieldResult.CORRECT
            else:
                result = FieldResult.WRONG
            scores.append(
                FieldScore(
                    f"{label}{field}",
                    field_type,
                    result,
                    _text(reviewed_value),
                    _text(model_value),
                    decided_by,
                )
            )
        return scores

    def compare_terms(
        label_of: Callable[[Term], str],
        field_type: FieldType,
        fields: Sequence[str],
        pairs: list[tuple[Term | None, Term | None]],
        counted_only_when_given: Sequence[str] = (),
    ) -> list[FieldScore]:
        scores = []
        for reviewed_term, model_term in pairs:
            label = f"{label_of(reviewed_term or model_term)}."
            compared = compare(
                label, field_type, fields, reviewed_term, model_term, counted_only_when_given
            )
            if model_term is None:
                compared = _all_as(FieldResult.MISSING, compared, decided_by=None)
            elif reviewed_term is None:
                compared = _all_as(FieldResult.EXTRA, compared, decided_by=None)
            scores += compared
        return scores

    billing_pairs = pair_terms(
        reviewed.billing_terms,
        model.billing_terms,
        same_name=lambda r, m: same("applies_to", r.applies_to, m.applies_to),
        values=lambda term: (term.billing_frequency, term.payment_due_days),
    )
    price_pairs = pair_terms(
        reviewed.price_terms,
        model.price_terms,
        same_name=lambda r, m: (
            r.price_type is m.price_type and same("service_name", r.service_name, m.service_name)
        ),
        values=lambda term: (term.price_type, term.amount, term.billing_currency),
    )
    return CaseScore(
        (
            *compare("", FieldType.VENDOR, ("service_provider_name",), reviewed, model),
            *compare(
                "contract_period.",
                FieldType.DATES,
                CONTRACT_PERIOD_FIELDS,
                reviewed.contract_period,
                model.contract_period,
            ),
            *compare_terms(
                _billing_label, FieldType.BILLING_TERMS, BILLING_TERM_FIELDS, billing_pairs
            ),
            *compare_terms(
                _price_label,
                FieldType.PRICES,
                (*PRICE_TERM_FIELDS, *PRICE_DATE_FIELDS),
                price_pairs,
                counted_only_when_given=PRICE_DATE_FIELDS,
            ),
            *_compare_terms_not_found(reviewed, model),
        )
    )


def score_refusal(reviewed: ContractExtraction) -> CaseScore:
    """The score of a case the model gave no accepted answer to: every reviewed field missing.
    It has as many fields as a fully correct answer."""
    fields = score_extraction(reviewed, reviewed).field_scores
    return CaseScore(
        tuple(_all_as(FieldResult.MISSING, fields, model_value=None, decided_by=None))
    )


def pair_terms(
    reviewed_terms: Sequence[Term],
    model_terms: Sequence[Term],
    *,
    same_name: Callable[[Term, Term], bool],
    values: Callable[[Term], Hashable],
) -> list[tuple[Term | None, Term | None]]:
    """Pair each reviewed term with at most one of the model's, in three passes over the terms
    still unpaired:

    1. The same name and the same values, so two prices with one name pair by amount.
    2. The same name, in the order written.
    3. The same values, only when exactly one term on each side has them. The name is then
       wrong, but the price behind it is not counted as both missing and extra.

    Terms left over are returned with None on the other side.
    """
    unpaired_reviewed = list(range(len(reviewed_terms)))
    unpaired_model = list(range(len(model_terms)))
    model_index_for: dict[int, int] = {}

    def pair(reviewed_index: int, model_index: int) -> None:
        model_index_for[reviewed_index] = model_index
        unpaired_reviewed.remove(reviewed_index)
        unpaired_model.remove(model_index)

    def same_name_and_values(reviewed_term: Term, model_term: Term) -> bool:
        return same_name(reviewed_term, model_term) and values(reviewed_term) == values(model_term)

    for matches in (same_name_and_values, same_name):
        for reviewed_index in list(unpaired_reviewed):
            for model_index in unpaired_model:
                if matches(reviewed_terms[reviewed_index], model_terms[model_index]):
                    pair(reviewed_index, model_index)
                    break

    reviewed_values = [values(reviewed_terms[index]) for index in unpaired_reviewed]
    model_values = [values(model_terms[index]) for index in unpaired_model]
    pairs_by_values = [
        (reviewed_index, unpaired_model[model_values.index(value)])
        for reviewed_index, value in zip(unpaired_reviewed, reviewed_values, strict=True)
        if reviewed_values.count(value) == 1 and model_values.count(value) == 1
    ]
    for reviewed_index, model_index in pairs_by_values:
        pair(reviewed_index, model_index)

    pairs: list[tuple[Term | None, Term | None]] = [
        (term, model_terms[model_index_for[index]] if index in model_index_for else None)
        for index, term in enumerate(reviewed_terms)
    ]
    pairs += [(None, model_terms[index]) for index in unpaired_model]
    return pairs


def _compare_terms_not_found(
    reviewed: ContractExtraction, model: ContractExtraction
) -> list[FieldScore]:
    """The key terms reported as not found, as a set. A term neither reports is not a field."""
    in_reviewed = {missing.term for missing in reviewed.terms_not_found}
    in_model = {missing.term for missing in model.terms_not_found}
    scores = []
    for term in KeyTerm:
        if term not in in_reviewed | in_model:
            continue
        if term not in in_model:
            result = FieldResult.MISSING
        elif term not in in_reviewed:
            result = FieldResult.EXTRA
        else:
            result = FieldResult.CORRECT
        scores.append(
            FieldScore(
                f"terms_not_found[{term.value}]",
                FieldType.TERMS_NOT_FOUND,
                result,
                "not found" if term in in_reviewed else None,
                "not found" if term in in_model else None,
            )
        )
    return scores


def _all_as(
    result: FieldResult, field_scores: Sequence[FieldScore], **changes: None
) -> list[FieldScore]:
    return [replace(field_score, result=result, **changes) for field_score in field_scores]


def _billing_label(term: BillingTerm) -> str:
    return f"billing_terms[{term.applies_to}]"


def _price_label(term: PriceTerm) -> str:
    return f"price_terms[{term.service_name}, {term.price_type.value}]"


def _text(value: object) -> str | None:
    return None if value is None else str(value)
