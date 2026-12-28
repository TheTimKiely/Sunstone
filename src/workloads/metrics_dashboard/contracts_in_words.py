"""The Contracts page's answers in words: which contracts count, and which ends next.

Only approved contracts are counted. There is no total of contract values: contracts differ in
length, currency and what they cover.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from viewer_time import viewer_date

from sunstone.contract_prices import day_in_words
from sunstone.stored_contracts import ContractStatus, ContractSummary

NO_CONTRACTS = "There are no contracts here yet. Add the first one below."
NO_END_STATED = "Not stated in the contract"


def approved_sentence(contracts: Sequence[ContractSummary], today: date) -> str:
    """How many contracts are approved, and which of them ends next."""
    if not contracts:
        return NO_CONTRACTS
    approved = [contract for contract in contracts if contract.approved_at]
    if not approved:
        return "You have no approved contracts yet."
    count = f"You have {_counted(len(approved), 'approved contract')}."
    ending = [each for each in approved if each.last_day and each.last_day >= today]
    if ending:
        following = min(ending, key=lambda each: each.last_day)
        return f"{count} The next to end is {following.vendor}, on {day_in_words(following.last_day)}."
    if any(each.last_day for each in approved):
        return f"{count} None of them ends in the future: check whether they were renewed."
    return f"{count} None of them states when it ends."


def waiting_sentence(contracts: Sequence[ContractSummary]) -> str | None:
    """How many contracts wait for a person, or None."""
    waiting = {
        "waiting for your check": (ContractStatus.NEEDS_CHECK, ContractStatus.CHANGES_WAITING),
        "not read yet": (ContractStatus.NOT_READ,),
    }
    parts = []
    for what, statuses in waiting.items():
        if count := sum(contract.status in statuses for contract in contracts):
            verb = "is" if count == 1 else "are"
            parts.append(f"{_counted(count, 'contract')} {verb} {what}.")
    return " ".join(parts) or None


def contract_name(contract: ContractSummary) -> str:
    """The vendor. Until a model has read the contract, its file names."""
    return contract.vendor or ", ".join(contract.document_files)


def ends_in_words(contract: ContractSummary) -> str:
    if contract.vendor is None:
        return ""  # nobody has read it yet, so nothing is known
    return day_in_words(contract.last_day) if contract.last_day else NO_END_STATED


def checked_in_words(contract: ContractSummary) -> str:
    if contract.approved_at is None:
        return ""
    return f"By {contract.approved_by} on {day_in_words(viewer_date(contract.approved_at))}"


def _counted(count: int, what: str) -> str:
    return f"{count} {what}{'' if count == 1 else 's'}"
