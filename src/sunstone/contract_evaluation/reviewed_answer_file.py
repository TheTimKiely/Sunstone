"""Edit a case's reviewed answer (expected_extraction.json) and its review (case.toml).

For the reviewed answer editor (src/workloads/reviewed_answer_editor/). A new answer starts as a
model's draft (answer_draft.py), or empty (start_answer), and a person corrects it. Only a person
marks it as reviewed.

- An answer with anything in it is never replaced by a draft (fill_in_answer).
- An edit that breaks a rule is not saved (RulesBrokenError). A file that already breaks rules
  can still be repaired step by step: an edit is refused only for a problem it adds.
- A file changed by another program since it was opened is never overwritten (CaseChangedError).
- Any change to a reviewed answer clears its review, which was of the earlier answer.
- The file is written as JSON indented by two spaces, as the files are, so only the edited lines
  change. It is replaced in one step, so it is never left half written.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from sunstone.contract_evaluation.answer_rules import BrokenRule, broken_rules
from sunstone.contract_evaluation.case_description_file import (
    with_accepted_wordings,
    with_review,
)
from sunstone.contract_evaluation.cases import (
    DESCRIPTION_FILE,
    REVIEWED_ANSWER_FILE,
    CaseDescription,
    InvalidCaseError,
    file_in,
    packet_paths_of,
    problems_in,
    read_case_description,
)
from sunstone.contract_evaluation.scoring import AcceptedWording
from sunstone.contract_extraction import ContractDocumentText, read_contract_packet
from sunstone.contract_ontology import ContractExtraction
from sunstone.logging_setup import human_size

logger = logging.getLogger(__name__)

# Pydantic's errors for an answer without the fields and lists an editor needs to show it. Other
# errors are wrong values, which can be shown and repaired.
SHAPE_ERRORS = {"missing", "list_type", "model_type", "string_type"}

# Where a value is in the answer, such as ("price_terms", 0, "amount").
AnswerPath = tuple[str | int, ...]


# A new answer: every part of it, with nothing filled in.
EMPTY_ANSWER: dict[str, Any] = {
    "service_provider_name": "",
    "contract_period": None,
    "billing_terms": [],
    "price_terms": [],
    "terms_not_found": [],
}


class CaseChangedError(Exception):
    """A file of the case was changed by another program after it was opened."""


class RulesBrokenError(Exception):
    """The edit breaks rules, so it was not saved."""

    def __init__(self, broken: list[BrokenRule]) -> None:
        super().__init__("; ".join(f"{each.where}: {each.explanation}" for each in broken))
        self.broken_rules = broken


@dataclass(frozen=True)
class OpenedCase:
    """A case as it was when it was opened."""

    folder: Path
    description: CaseDescription
    documents: tuple[ContractDocumentText, ...]
    answer: dict[str, Any]  # expected_extraction.json as written; edit a copy (with_value)
    file_sha256: dict[str, str]  # the two files that can be edited, by name

    @property
    def is_reviewed(self) -> bool:
        return bool(self.description.reviewed_by.strip()) and (
            self.description.reviewed_on is not None
        )


def has_answer(folder: Path) -> bool:
    """Whether the case has an answer file, finished or not."""
    return (folder / REVIEWED_ANSWER_FILE).exists()


def is_blank_answer(folder: Path) -> bool:
    """Whether the case's answer file is as start_answer writes it, with nothing filled in."""
    try:
        return json.loads((folder / REVIEWED_ANSWER_FILE).read_bytes()) == EMPTY_ANSWER
    except ValueError:
        return False  # not JSON, so something was written in it


def check_can_be_filled_in(folder: Path) -> None:
    """Raise CaseChangedError when the case's answer has something in it."""
    if has_answer(folder) and not is_blank_answer(folder):
        raise CaseChangedError(f"{folder.name} already has an answer, so it was kept.")


def fill_in_answer(folder: Path, answer: dict[str, Any]) -> None:
    """Save a draft as the answer of a case that has none, or a blank one, not reviewed."""
    check_can_be_filled_in(folder)
    description = read_case_description(folder)
    if description.reviewed_by or description.reviewed_on:
        # The review was of an answer that is gone. It is cleared before the draft is saved, so a
        # draft never counts as reviewed.
        path = folder / DESCRIPTION_FILE
        replace_file(path, with_review(path.read_bytes().decode("utf-8"), "", None))
        logger.info("Cleared the review in %s, because its answer is a new draft.", folder)
    replace_file(folder / REVIEWED_ANSWER_FILE, as_answer_file(answer))


def read_case_contract(
    folder: Path,
) -> tuple[CaseDescription, tuple[ContractDocumentText, ...]]:
    """A case's description and contract, which need no answer, or raise InvalidCaseError."""
    description = read_case_description(folder)
    try:
        documents = read_contract_packet(packet_paths_of(folder, description.packet_files))
    except InvalidCaseError:
        raise
    except ValueError as error:
        raise InvalidCaseError(str(error)) from error
    return description, tuple(documents)


def start_answer(folder: Path) -> OpenedCase:
    """Write an empty answer for a person to fill in, and open the case. Raises
    CaseChangedError when the case already has an answer, which is never replaced."""
    path = folder / REVIEWED_ANSWER_FILE
    content = as_answer_file(EMPTY_ANSWER).encode("utf-8")
    try:
        with path.open("xb") as file:  # "x" fails if the file exists
            file.write(content)
    except FileExistsError as error:
        raise CaseChangedError(f"{folder.name} already has an answer, so it was kept.") from error
    logger.info("Started an empty reviewed answer at %s (%s).", path, human_size(len(content)))
    return open_case(folder)


def open_case(folder: Path) -> OpenedCase:
    """Open a case to show and edit, reviewed or not, or raise InvalidCaseError."""
    file_sha256 = {
        name: _sha256(file_in(folder, name)) for name in (DESCRIPTION_FILE, REVIEWED_ANSWER_FILE)
    }
    description, documents = read_case_contract(folder)
    content = (folder / REVIEWED_ANSWER_FILE).read_bytes()
    try:
        answer = json.loads(content)
    except ValueError as error:
        raise InvalidCaseError(f"{REVIEWED_ANSWER_FILE} is not valid JSON: {error}") from error
    try:
        ContractExtraction.model_validate_json(content)
    except ValidationError as error:
        if any(detail["type"] in SHAPE_ERRORS for detail in error.errors()):
            raise InvalidCaseError(f"{REVIEWED_ANSWER_FILE}: {problems_in(error)}") from error
    return OpenedCase(folder, description, documents, answer, file_sha256)


def save_answer(case: OpenedCase, new_answer: dict[str, Any]) -> OpenedCase:
    """Save an edited answer and return the case as saved.

    Raises RulesBrokenError when the edit adds a problem, and CaseChangedError when either file
    changed since the case was opened. Nothing is written in either case.
    """
    if new_answer == case.answer:
        return case
    wordings = case.description.accepted_wordings
    before = Counter(
        (each.rule, each.explanation)
        for each in broken_rules(case.answer, case.documents, wordings)
    )
    added = []
    for each in broken_rules(new_answer, case.documents, wordings):
        problem = (each.rule, each.explanation)
        if before[problem]:
            before[problem] -= 1
        else:
            added.append(each)
    if added:
        logger.info(
            "Did not save an edit to %s: it breaks %d rule(s).",
            case.folder / REVIEWED_ANSWER_FILE,
            len(added),
        )
        raise RulesBrokenError(added)
    _check_unchanged(case)
    # The review is cleared first: if the second write fails, an unreviewed case is safe, and
    # an edited answer still marked as reviewed would not be.
    if case.description.reviewed_by or case.description.reviewed_on:
        _write_description(case, with_review(_description_text(case), "", None))
        logger.info("Cleared the review in %s, because its answer changed.", case.folder)
    replace_file(case.folder / REVIEWED_ANSWER_FILE, as_answer_file(new_answer))
    return open_case(case.folder)


def mark_reviewed(case: OpenedCase, reviewed_by: str, reviewed_on: date) -> OpenedCase:
    """Record who reviewed the answer and when. The answer must break no rule."""
    if not reviewed_by.strip():
        raise ValueError("Enter the name of the person who reviewed the answer.")
    broken = broken_rules(case.answer, case.documents, case.description.accepted_wordings)
    if broken:
        raise RulesBrokenError(broken)
    _check_unchanged(case)
    _write_description(
        case, with_review(_description_text(case), reviewed_by.strip(), reviewed_on)
    )
    return open_case(case.folder)


def save_accepted_wordings(case: OpenedCase, wordings: Sequence[AcceptedWording]) -> OpenedCase:
    """Replace the accepted wordings. Each must be for a name or unit in the answer."""
    already_broken = broken_rules(case.answer, case.documents, [])
    broken = [
        each
        for each in broken_rules(case.answer, case.documents, wordings)
        if each not in already_broken
    ]
    if broken:
        raise RulesBrokenError(broken)
    _check_unchanged(case)
    _write_description(case, with_accepted_wordings(_description_text(case), wordings))
    return open_case(case.folder)


def with_value(answer: dict[str, Any], path: AnswerPath, value: Any) -> dict[str, Any]:
    """A copy of the answer with one value changed."""
    changed, parent = _copy_and_parent(answer, path)
    parent[path[-1]] = value
    return changed


def with_item_added(answer: dict[str, Any], path: AnswerPath, item: Any) -> dict[str, Any]:
    """A copy of the answer with an item added to the end of the list at path."""
    changed, parent = _copy_and_parent(answer, path)
    parent[path[-1]].append(item)
    return changed


def with_item_removed(answer: dict[str, Any], path: AnswerPath) -> dict[str, Any]:
    """A copy of the answer without the list item at path."""
    changed, parent = _copy_and_parent(answer, path)
    del parent[path[-1]]
    return changed


def _copy_and_parent(answer: dict[str, Any], path: AnswerPath) -> tuple[dict[str, Any], Any]:
    changed = copy.deepcopy(answer)
    parent: Any = changed
    for part in path[:-1]:
        parent = parent[part]
    return changed, parent


def _check_unchanged(case: OpenedCase) -> None:
    for name, opened_sha256 in case.file_sha256.items():
        path = case.folder / name
        if not path.is_file() or _sha256(path) != opened_sha256:
            raise CaseChangedError(
                f"{name} was changed by another program after this page read it. Your edit was not "
                "saved; make it again on the current version."
            )


def as_answer_file(answer: dict[str, Any]) -> str:
    """JSON as the case's files are written: indented by two spaces."""
    return json.dumps(answer, indent=2, ensure_ascii=False) + "\n"


def _description_text(case: OpenedCase) -> str:
    return (case.folder / DESCRIPTION_FILE).read_bytes().decode("utf-8")


def _write_description(case: OpenedCase, text: str) -> None:
    replace_file(case.folder / DESCRIPTION_FILE, text)


def replace_file(path: Path, text: str) -> None:
    """Write a whole file in one step, so it is never left half written."""
    content = text.encode("utf-8")
    being_written = path.with_name(f".{path.name}.saving")
    try:
        being_written.write_bytes(content)
        os.replace(being_written, path)
    finally:
        being_written.unlink(missing_ok=True)
    logger.info(
        "Saved %s from the reviewed answer editor (%s; SHA-256 %s).",
        path,
        human_size(len(content)),
        hashlib.sha256(content).hexdigest()[:12],
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
