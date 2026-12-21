"""A reviewed answer that is written into a prompt no longer tests anything, because the model can
copy it from there. So nothing a model reads may contain a name, unit, date, price or payment
term from the reviewed answer of any case in evals/contract_extraction.

This covers every case in the folder, so a new case needs no change here.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest

pytest.importorskip("anthropic")

from sunstone.config import REPO_ROOT  # noqa: E402
from sunstone.contract_evaluation.cases import load_evaluation_cases  # noqa: E402
from sunstone.contract_evaluation.scoring import normalized_wording, wordings_in  # noqa: E402
from sunstone.contract_evaluation.wording_judge import JUDGE_INSTRUCTIONS  # noqa: E402
from sunstone.contract_extraction import SYSTEM_PROMPT  # noqa: E402
from sunstone.contract_ontology import ContractExtraction  # noqa: E402
from sunstone.structured_answers import schema_sent_to_the_model  # noqa: E402

CASES = REPO_ROOT / "evals" / "contract_extraction"


def what_the_models_read() -> dict[str, str]:
    schema = json.dumps(schema_sent_to_the_model(ContractExtraction), ensure_ascii=False)
    return {
        "the extraction instructions (contract_extraction.SYSTEM_PROMPT)": SYSTEM_PROMPT,
        "the field descriptions (contract_ontology.py)": schema,
        "the judge's instructions (wording_judge.JUDGE_INSTRUCTIONS)": JUDGE_INSTRUCTIONS,
    }


def as_written(day: date) -> list[str]:
    """A date the ways a contract or a prompt would write it: May 1, 2026 and 2026-05-01."""
    return [f"{day:%B} {day.day}, {day.year}", day.isoformat()]


def without_trailing_zeros(amount: Decimal) -> str:
    return f"{amount:f}".rstrip("0").rstrip(".") if "." in f"{amount:f}" else f"{amount:f}"


def reviewed_values(answer: ContractExtraction) -> dict[str, list[str]]:
    """What a prompt must not contain, by kind."""
    values = {f"the {field}": list(wordings) for field, wordings in wordings_in(answer).items()}
    if answer.contract_period is not None:
        period = answer.contract_period
        values["the contract period's date"] = as_written(period.first_day) + as_written(
            period.last_day
        )
    values["the price"] = [
        f"${amount} per {term.pricing_unit}"
        for term in answer.price_terms
        for amount in {f"{term.amount:f}", without_trailing_zeros(term.amount)}
    ]
    values["the payment term"] = [
        f"net {term.payment_due_days}"
        for term in answer.billing_terms
        if term.payment_due_days is not None
    ]
    return values


def test_no_reviewed_answer_is_written_into_what_a_model_reads():
    cases = load_evaluation_cases(CASES).cases
    assert cases, "there is no reviewed case to check the prompts against"
    read_by_models = {
        where: normalized_wording(text) for where, text in what_the_models_read().items()
    }

    found = sorted(
        {
            f"{case.case_id}: {kind} {value!r} is in {where}"
            for case in cases
            for kind, values in reviewed_values(case.reviewed_answer).items()
            for value in values
            for where, text in read_by_models.items()
            if normalized_wording(value) in text
        }
    )

    assert found == []
