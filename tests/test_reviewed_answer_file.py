"""Editing a case's reviewed answer: only the change is written, an edit that breaks a rule is not
saved and says which rule and why, and an edit clears the review. Every test edits a copy."""

from __future__ import annotations

import json
import shutil
import tomllib
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("pydantic")

from sunstone.config import REPO_ROOT  # noqa: E402
from sunstone.contract_evaluation.answer_rules import broken_rules  # noqa: E402
from sunstone.contract_evaluation.cases import InvalidCaseError, load_evaluation_case  # noqa: E402
from sunstone.contract_evaluation.reviewed_answer_file import (  # noqa: E402
    CaseChangedError,
    has_answer,
    mark_reviewed,
    open_case,
    save_accepted_wordings,
    save_answer,
    start_answer,
)
from sunstone.contract_evaluation.scoring import AcceptedWording  # noqa: E402
from sunstone.contract_fact_rules import (  # noqa: E402
    RulesBrokenError,
    with_item_added,
    with_item_removed,
    with_value,
)

SAMPLE_CASE = REPO_ROOT / "evals" / "contract_extraction" / "CASE-001-seat-pricing"
SEATS_QUOTE = (
    "| AI Assistant Seats - Standard | 8 users | $40.00 per user per month | Monthly in advance |"
)
CASE_TOML = """\
# A comment to keep.
id = "CASE-001"
title = "Seat prices"
what_it_tests = "Unit prices."
source = "Fictional."
packet_files = ["order_form.md"]
reviewed_by = ""  # who
# reviewed_on = 2026-01-31
"""


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    copy = tmp_path / "CASE-001-seats"
    copy.mkdir()
    for name in ("order_form.md", "expected_extraction.json"):
        shutil.copyfile(SAMPLE_CASE / name, copy / name)
    (copy / "case.toml").write_bytes(CASE_TOML.encode())
    return copy


def answer_bytes(folder: Path) -> bytes:
    return (folder / "expected_extraction.json").read_bytes()


def test_an_edit_changes_only_its_own_line_of_the_file(folder: Path):
    before = answer_bytes(folder).decode().splitlines(keepends=True)
    case = open_case(folder)

    saved = save_answer(case, with_value(case.answer, ("price_terms", 0, "pricing_unit"), "seat"))

    after = answer_bytes(folder).decode().splitlines(keepends=True)
    changed = [(old, new) for old, new in zip(before, after, strict=True) if old != new]
    assert changed == [
        ('      "pricing_unit": "user per month",\n', '      "pricing_unit": "seat",\n')
    ]
    assert saved.answer["price_terms"][0]["pricing_unit"] == "seat"
    assert sorted(path.name for path in folder.iterdir()) == [
        "case.toml",
        "expected_extraction.json",
        "order_form.md",
    ]


def test_an_amount_keeps_the_decimal_places_it_was_typed_with(folder: Path):
    case = open_case(folder)
    save_answer(case, with_value(case.answer, ("price_terms", 0, "amount"), "40.000"))
    assert b'"amount": "40.000"' in answer_bytes(folder)


@pytest.mark.parametrize(
    ("path", "value", "rule", "explanation"),
    [
        (
            ("price_terms", 0, "amount"),
            "45",
            "written in the quotes",
            "The amount is 45, but the quotes for this price only contain 8 and 40.00.",
        ),
        (("price_terms", 0, "amount"), "$40.00", "plain number", "'$40.00' is not"),
        (("price_terms", 0, "amount"), "-40", "below zero", "-40"),
        (("price_terms", 0, "billing_currency"), "dollars", "three-letter", "'dollars'"),
        (("price_terms", 2, "price_basis"), "total_price", "whole quantity", "quantity is empty"),
        (("price_terms", 0, "service_name"), " ", "can't be empty", "service name"),
        (("price_terms", 0, "price_type"), "net", "allowed values", "'net'"),
        (("billing_terms", 0, "payment_due_days"), "thirty", "whole number", "'thirty'"),
        (("contract_period", "last_day"), "2026-04-30", "on or after", "2026-04-30"),
        (("contract_period", "last_day"), "April 30", "real date", "'April 30'"),
        (("price_terms", 0, "last_day"), "June", "real date", "'June'"),
        (("contract_period",), None, "found or reported", "contract period"),
        (("price_terms", 0, "evidence"), [], "at least one quote", "no quote"),
        (("price_terms", 0, "evidence", 0, "quote"), "8 seats at $40.00", "exactly", "page 1"),
        (("price_terms", 0, "evidence", 0, "document_file"), "x.md", "exactly", "not sent"),
        (("price_terms", 0, "evidence", 0, "page"), 7, "exactly", "page 7"),
    ],
)
def test_an_edit_that_breaks_a_rule_is_not_saved_and_says_which_and_why(
    folder: Path, path: tuple, value: object, rule: str, explanation: str
):
    before = answer_bytes(folder)
    case = open_case(folder)

    with pytest.raises(RulesBrokenError) as refused:
        save_answer(case, with_value(case.answer, path, value))

    assert answer_bytes(folder) == before
    assert any(
        rule in broken.rule and explanation in broken.explanation
        for broken in refused.value.broken_rules
    ), refused.value.broken_rules
    # A negative amount is also not a number written in the quotes.
    assert len(refused.value.broken_rules) == (2 if value == "-40" else 1)


def test_two_fields_that_depend_on_each_other_can_change_in_one_edit(folder: Path):
    case = open_case(folder)
    price = case.answer["price_terms"][0]
    developer_quote = case.answer["price_terms"][1]["evidence"]

    changed = {**price, "amount": "60.00", "quantity": "2", "evidence": developer_quote}
    save_answer(case, with_value(case.answer, ("price_terms", 0), changed))

    assert json.loads(answer_bytes(folder))["price_terms"][0] == changed


def test_facts_can_be_added_and_removed(folder: Path):
    case = open_case(folder)
    count = len(case.answer["price_terms"])

    case = save_answer(
        case, with_item_added(case.answer, ("price_terms",), case.answer["price_terms"][0])
    )
    assert len(case.answer["price_terms"]) == count + 1
    case = save_answer(case, with_item_removed(case.answer, ("price_terms", count)))
    assert answer_bytes(folder) == (SAMPLE_CASE / "expected_extraction.json").read_bytes()


def test_a_file_already_broken_can_be_repaired_one_edit_at_a_time(folder: Path):
    path = folder / "expected_extraction.json"
    text = path.read_text(encoding="utf-8")
    path.write_bytes(text.replace('"USD"', '"dollars"').encode())
    case = open_case(folder)
    assert len(broken_rules(case.answer, case.documents, [])) == 8

    case = save_answer(
        case, with_value(case.answer, ("price_terms", 0, "billing_currency"), "USD")
    )

    assert len(broken_rules(case.answer, case.documents, [])) == 7
    with pytest.raises(RulesBrokenError):
        save_answer(case, with_value(case.answer, ("price_terms", 0, "amount"), "45"))


@pytest.mark.parametrize("name", ["expected_extraction.json", "case.toml"])
def test_a_file_changed_elsewhere_is_never_overwritten(folder: Path, name: str):
    case = open_case(folder)
    (folder / name).write_bytes((folder / name).read_bytes() + b"\n")
    outside_change = {path.name: path.read_bytes() for path in folder.iterdir()}

    with pytest.raises(CaseChangedError, match=name):
        save_answer(case, with_value(case.answer, ("price_terms", 0, "pricing_unit"), "seat"))

    assert {path.name: path.read_bytes() for path in folder.iterdir()} == outside_change


def test_marking_reviewed_makes_the_case_loadable_and_an_edit_clears_it(folder: Path):
    case = mark_reviewed(open_case(folder), 'Pat "PJ" Reviewer', date(2026, 12, 20))
    assert load_evaluation_case(folder).reviewed_by == 'Pat "PJ" Reviewer'
    text = (folder / "case.toml").read_text(encoding="utf-8")
    assert "# A comment to keep.\n" in text
    assert "\nreviewed_on = 2026-12-20\n" in text

    unchanged = save_answer(case, case.answer)
    assert unchanged.description.reviewed_on == date(2026, 12, 20)

    case = save_answer(case, with_value(case.answer, ("price_terms", 0, "pricing_unit"), "seat"))
    assert (case.description.reviewed_by, case.description.reviewed_on) == ("", None)
    with pytest.raises(InvalidCaseError, match="not been reviewed"):
        load_evaluation_case(folder)


def test_a_review_needs_a_name_and_an_answer_that_breaks_no_rule(folder: Path):
    case = open_case(folder)
    with pytest.raises(ValueError, match="name"):
        mark_reviewed(case, "  ", date(2026, 12, 20))
    path = folder / "expected_extraction.json"
    path.write_bytes(path.read_bytes().replace(b'"USD"', b'"dollars"'))
    with pytest.raises(RulesBrokenError):
        mark_reviewed(open_case(folder), "Pat", date(2026, 12, 20))


def test_accepted_wordings_are_saved_beside_the_rest_of_the_description(folder: Path):
    wordings = [
        AcceptedWording(
            field="applies_to",
            reviewed="Usage Fees (Model API)",
            accepted=["Usage Fees", "Model API usage"],
        ),
        AcceptedWording(field="pricing_unit", reviewed="1M tokens", accepted=["million tokens"]),
    ]
    before = tomllib.loads(CASE_TOML)

    case = save_accepted_wordings(open_case(folder), wordings)

    assert case.description.accepted_wordings == wordings
    after = tomllib.loads((folder / "case.toml").read_text(encoding="utf-8"))
    assert after.pop("accepted_wordings")
    assert after == before

    case = save_accepted_wordings(case, wordings[:1])
    case = mark_reviewed(case, "Pat", date(2026, 12, 20))
    assert case.description.accepted_wordings == wordings[:1]
    assert save_accepted_wordings(case, []).description.accepted_wordings == []


def test_saving_accepted_wordings_keeps_the_wordings_the_reviewer_rejected(folder: Path):
    rejected = '\n[[rejected_wordings]]\nfield = "applies_to"\nrejected = ["all fees", "Fees"]\n'
    with (folder / "case.toml").open("a", encoding="utf-8") as case_toml:
        case_toml.write(rejected)
    accepted = AcceptedWording(
        field="applies_to", reviewed="Usage Fees (Model API)", accepted=["Usage Fees"]
    )

    case = save_accepted_wordings(open_case(folder), [accepted])

    assert case.description.accepted_wordings == [accepted]
    assert [each.rejected for each in case.description.rejected_wordings] == [["all fees", "Fees"]]
    case = mark_reviewed(case, "Pat", date(2026, 12, 20))
    cleared = save_accepted_wordings(case, [])
    assert [each.rejected for each in cleared.description.rejected_wordings] == [
        ["all fees", "Fees"]
    ]
    assert load_evaluation_case(folder).rejected_wordings[0].field == "applies_to"


def test_an_accepted_wording_and_the_answer_stay_in_step(folder: Path):
    case = open_case(folder)
    unmatched = AcceptedWording(field="applies_to", reviewed="Seat fees", accepted=["Seats"])
    with pytest.raises(RulesBrokenError):
        save_accepted_wordings(case, [unmatched])

    matched = AcceptedWording(
        field="applies_to", reviewed="Usage Fees (Model API)", accepted=["Usage"]
    )
    case = save_accepted_wordings(case, [matched])
    with pytest.raises(RulesBrokenError) as refused:
        save_answer(case, with_value(case.answer, ("billing_terms", 1, "applies_to"), "Tokens"))
    assert "accepted wording" in refused.value.broken_rules[0].rule


@pytest.mark.parametrize("content", [b"{", b"[]", b'{"service_provider_name": "A"}'])
def test_a_file_without_the_shape_of_an_answer_cannot_be_opened(folder: Path, content: bytes):
    (folder / "expected_extraction.json").write_bytes(content)
    with pytest.raises(InvalidCaseError, match="expected_extraction.json"):
        open_case(folder)


@pytest.fixture
def folder_without_answer(folder: Path) -> Path:
    (folder / "expected_extraction.json").unlink()
    return folder


def test_a_started_answer_is_empty_and_not_reviewed(folder_without_answer: Path):
    folder = folder_without_answer
    assert not has_answer(folder)

    case = start_answer(folder)

    assert has_answer(folder)
    assert json.loads(answer_bytes(folder)) == {
        "service_provider_name": "",
        "contract_period": None,
        "billing_terms": [],
        "price_terms": [],
        "terms_not_found": [],
    }
    assert not case.is_reviewed
    with pytest.raises(RulesBrokenError):
        mark_reviewed(case, "Pat", date(2026, 12, 21))


def test_starting_an_answer_never_replaces_one(folder: Path):
    before = answer_bytes(folder)
    with pytest.raises(CaseChangedError, match="already has an answer"):
        start_answer(folder)
    assert answer_bytes(folder) == before


def test_a_started_answer_can_be_filled_in_one_fact_at_a_time(folder: Path):
    whole = json.loads(answer_bytes(folder))
    (folder / "expected_extraction.json").unlink()
    case = start_answer(folder)

    vendor = whole["service_provider_name"]
    case = save_answer(case, with_value(case.answer, ("service_provider_name",), vendor))
    for list_name in ("price_terms", "billing_terms", "terms_not_found"):
        for item in whole[list_name]:
            case = save_answer(case, with_item_added(case.answer, (list_name,), item))
    period = whole["contract_period"]
    case = save_answer(case, with_value(case.answer, ("contract_period",), period))

    assert case.answer == whole
    assert mark_reviewed(case, "Pat", date(2026, 12, 21)).is_reviewed


def test_a_quote_is_checked_while_the_answer_is_unfinished(folder: Path):
    """Otherwise a wrong quote is saved, and refused later as part of an unrelated edit."""
    price = json.loads(answer_bytes(folder))["price_terms"][0]
    price["evidence"][0]["quote"] = "8 seats at $40.00"
    (folder / "expected_extraction.json").unlink()
    case = start_answer(folder)
    before = answer_bytes(folder)

    with pytest.raises(RulesBrokenError) as refused:
        save_answer(case, with_item_added(case.answer, ("price_terms",), price))

    (broken,) = refused.value.broken_rules
    assert "copied exactly" in broken.rule
    assert answer_bytes(folder) == before
