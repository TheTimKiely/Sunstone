"""Which rules a reviewed answer breaks: those of any contract's facts (contract_fact_rules.py),
and one more, that an accepted wording must match the answer."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sunstone.contract_evaluation.cases import unmatched_wordings
from sunstone.contract_evaluation.scoring import AcceptedWording
from sunstone.contract_extraction import ContractDocumentText
from sunstone.contract_fact_rules import FIELD_LABELS, BrokenRule, check_facts

RULE_WORDING_MATCHES = (
    "Each accepted wording must be for a name or unit that is in the reviewed answer."
)


def broken_rules(
    answer: dict[str, Any],
    documents: Sequence[ContractDocumentText],
    accepted_wordings: Sequence[AcceptedWording],
) -> list[BrokenRule]:
    """Every rule an answer breaks. Quotes and wordings are checked once the rest is valid."""
    problems, extraction = check_facts(answer, documents)
    if extraction is None:
        return problems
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
