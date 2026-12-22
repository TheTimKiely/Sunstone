"""The Contracts page's sentences, and the date of the data behind the dashboard's figures."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from uuid import uuid4

import pandas as pd
import pytest

pytest.importorskip("pydantic")

from sunstone.config import REPO_ROOT  # noqa: E402
from sunstone.stored_contracts import ContractStatus, ContractSummary  # noqa: E402

sys.path.insert(0, str(REPO_ROOT / "src" / "workloads" / "metrics_dashboard"))
import contracts_in_words as words  # noqa: E402
import dashboard_data  # noqa: E402

TODAY = date(2026, 12, 22)


def contract(vendor: str | None, last_day: date | None, status: ContractStatus) -> ContractSummary:
    is_approved = status in (ContractStatus.APPROVED, ContractStatus.CHANGES_WAITING)
    return ContractSummary(
        contract_id=uuid4(),
        document_files=("order_form.pdf", "amendment.pdf"),
        status=status,
        vendor=vendor,
        last_day=last_day,
        approved_by="Tim" if is_approved else None,
        approved_at=datetime(2026, 12, 22, 12, tzinfo=UTC) if is_approved else None,
    )


def approved(vendor: str, last_day: date | None) -> ContractSummary:
    return contract(vendor, last_day, ContractStatus.APPROVED)


@pytest.mark.parametrize(
    ("contracts", "sentence"),
    [
        ([], "There are no contracts here yet. Add the first one below."),
        (
            [contract("Draft Co", date(2027, 1, 1), ContractStatus.NEEDS_CHECK)],
            "You have no approved contracts yet.",
        ),
        (
            [
                approved("Later Co", date(2028, 1, 31)),
                approved("Example AI Vendor", date(2027, 4, 30)),
                approved("Ended Co", date(2026, 12, 21)),
                contract("Draft Co", date(2027, 1, 1), ContractStatus.NEEDS_CHECK),
            ],
            "You have 3 approved contracts. The next to end is Example AI Vendor, on "
            "30 April 2027.",
        ),
        (
            [approved("Last Day Co", TODAY)],
            "You have 1 approved contract. The next to end is Last Day Co, on 22 December 2026.",
        ),
        (
            [approved("Open Co", None)],
            "You have 1 approved contract. None of them states when it ends.",
        ),
    ],
)
def test_the_answer_counts_only_approved_contracts(contracts, sentence):
    assert words.approved_sentence(contracts, TODAY) == sentence


def test_contracts_that_have_all_ended_are_pointed_out():
    sentence = words.approved_sentence([approved("Ended Co", date(2026, 1, 1))], TODAY)

    assert "None of them ends in the future" in sentence


def test_what_waits_for_a_person_is_counted():
    assert words.waiting_sentence([approved("A", None)]) is None
    assert (
        words.waiting_sentence(
            [
                contract("A", None, ContractStatus.NEEDS_CHECK),
                contract("B", None, ContractStatus.CHANGES_WAITING),
                contract(None, None, ContractStatus.NOT_READ),
            ]
        )
        == "2 contracts are waiting for your check. 1 contract is not read yet."
    )


def test_a_contract_nobody_has_read_is_named_by_its_files_and_claims_nothing():
    unread = contract(None, None, ContractStatus.NOT_READ)

    assert words.contract_name(unread) == "order_form.pdf, amendment.pdf"
    assert (words.ends_in_words(unread), words.checked_in_words(unread)) == ("", "")


def test_a_contract_with_no_end_says_so():
    assert words.ends_in_words(approved("A", None)) == "Not stated in the contract"
    assert words.checked_in_words(approved("A", None)) == "By Tim on 22 December 2026"


def test_loading_a_contract_does_not_make_the_figures_look_newer():
    loads = pd.DataFrame(
        {
            "domain": ["cost", "contract", "evaluation"],
            "last_loaded_at": pd.to_datetime(["2026-12-01", "2026-12-22", "2026-12-21"], utc=True),
        }
    )

    assert dashboard_data.figures_last_loaded(loads) == pd.Timestamp("2026-12-01", tz="UTC")
    assert dashboard_data.figures_last_loaded(loads[1:]) is None
