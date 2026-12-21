"""Load the contract evaluation cases: packets with an answer a person has reviewed.

A case is a folder, such as evals/contract_extraction/CASE-001-seat-pricing/, holding

- the packet files, sent to the model and never edited;
- expected_extraction.json, the reviewed answer. A person writes it. Nothing here writes or
  corrects it, and it is never filled in from a model's output;
- case.toml, which describes the case (CaseDescription).

A case that is invalid, or that nobody has reviewed, is reported and skipped, never scored. The
SHA-256 of every file in the folder identifies exactly what was evaluated.
"""

from __future__ import annotations

import hashlib
import logging
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sunstone.contract_evaluation.scoring import AcceptedWording, normalized_wording
from sunstone.contract_extraction import quotes_not_in_the_documents, read_contract_packet
from sunstone.contract_ontology import ContractExtraction
from sunstone.logging_setup import human_size

logger = logging.getLogger(__name__)

CASE_FOLDER_PATTERN = "CASE-*"
DESCRIPTION_FILE = "case.toml"
REVIEWED_ANSWER_FILE = "expected_extraction.json"


class InvalidCaseError(ValueError):
    """A case that cannot be scored, with the reason."""


class CaseDescription(BaseModel):
    """What case.toml holds. An unknown key is an error, so a typo is not ignored."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^CASE-\d{3}$")
    title: str = Field(min_length=1)
    what_it_tests: str = Field(min_length=1)
    source: str = Field(min_length=1)
    packet_files: list[str] = Field(min_length=1)
    reviewed_by: str = ""  # empty until a person has reviewed the answer
    reviewed_on: date | None = None
    accepted_wordings: list[AcceptedWording] = []


@dataclass(frozen=True)
class ContractEvaluationCase:
    case_id: str
    title: str
    what_it_tests: str
    source: str
    reviewed_by: str
    reviewed_on: date
    folder: Path
    packet_paths: tuple[Path, ...]  # in the order they are sent to the model
    reviewed_answer: ContractExtraction
    accepted_wordings: tuple[AcceptedWording, ...]
    file_sha256: dict[str, str]  # every file in the folder, by name


@dataclass(frozen=True)
class SkippedCase:
    folder_name: str
    reason: str


@dataclass(frozen=True)
class LoadedCases:
    cases: tuple[ContractEvaluationCase, ...]
    skipped: tuple[SkippedCase, ...]


def load_evaluation_cases(directory: Path) -> LoadedCases:
    """Load and check every CASE-* folder in a directory, in name order.

    Raises NotADirectoryError when the directory does not exist, and ValueError when two valid
    cases have the same ID, because their results could not be told apart.
    """
    if not directory.is_dir():
        raise NotADirectoryError(f"There is no folder of contract evaluation cases at {directory}")
    cases, skipped = [], []
    for folder in sorted(path for path in directory.glob(CASE_FOLDER_PATTERN) if path.is_dir()):
        try:
            cases.append(load_evaluation_case(folder))
        except InvalidCaseError as error:
            logger.warning("Skipped the contract evaluation case %s: %s", folder, error)
            logger.debug("Why %s was skipped, in full:", folder, exc_info=True)
            skipped.append(SkippedCase(folder.name, str(error)))
    _check_ids_differ(cases)
    logger.info(
        "Loaded %d contract evaluation case(s) from %s; skipped %d.",
        len(cases),
        directory,
        len(skipped),
    )
    return LoadedCases(tuple(cases), tuple(skipped))


def load_evaluation_case(folder: Path) -> ContractEvaluationCase:
    """Load one case and check it, or raise InvalidCaseError saying what is wrong."""
    description = read_case_description(folder)
    if not description.reviewed_by.strip() or description.reviewed_on is None:
        raise InvalidCaseError(
            f"its answer has not been reviewed: the reviewer fills in reviewed_by and "
            f"reviewed_on in {DESCRIPTION_FILE}"
        )
    packet_paths = packet_paths_of(folder, description.packet_files)
    reviewed_answer = _read_reviewed_answer(folder)
    try:
        documents = read_contract_packet(packet_paths)
    except ValueError as error:
        raise InvalidCaseError(str(error)) from error
    problems = quotes_not_in_the_documents(reviewed_answer, documents)
    if problems:
        raise InvalidCaseError(f"{REVIEWED_ANSWER_FILE}: {'; '.join(problems)}")
    unmatched = unmatched_wordings(description.accepted_wordings, reviewed_answer)
    if unmatched:
        raise InvalidCaseError(
            "accepted_wordings: "
            + "; ".join(
                f"no {wording.field} in {REVIEWED_ANSWER_FILE} is {wording.reviewed!r}"
                for wording in unmatched
            )
        )

    file_sha256, total_bytes = {}, 0
    for path in sorted(path for path in folder.iterdir() if path.is_file()):
        content = path.read_bytes()
        file_sha256[path.name] = hashlib.sha256(content).hexdigest()
        total_bytes += len(content)
    logger.info(
        "Read the contract evaluation case %s from %s (%d files, %s; reviewed answer SHA-256 %s).",
        description.id,
        folder,
        len(file_sha256),
        human_size(total_bytes),
        file_sha256[REVIEWED_ANSWER_FILE][:12],
    )
    return ContractEvaluationCase(
        case_id=description.id,
        title=description.title,
        what_it_tests=description.what_it_tests,
        source=description.source,
        reviewed_by=description.reviewed_by.strip(),
        reviewed_on=description.reviewed_on,
        folder=folder,
        packet_paths=packet_paths,
        reviewed_answer=reviewed_answer,
        accepted_wordings=tuple(description.accepted_wordings),
        file_sha256=file_sha256,
    )


def read_case_description(folder: Path) -> CaseDescription:
    """Read and check a case's case.toml, or raise InvalidCaseError."""
    path = file_in(folder, DESCRIPTION_FILE)
    try:
        description = CaseDescription.model_validate(
            tomllib.loads(path.read_text(encoding="utf-8"))
        )
    except ValidationError as error:
        raise InvalidCaseError(f"{DESCRIPTION_FILE}: {problems_in(error)}") from error
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise InvalidCaseError(f"{DESCRIPTION_FILE} is not valid TOML: {error}") from error
    if folder.name != description.id and not folder.name.startswith(f"{description.id}-"):
        raise InvalidCaseError(
            f"its id is {description.id}, which does not start its folder's name"
        )
    return description


def _read_reviewed_answer(folder: Path) -> ContractExtraction:
    path = file_in(folder, REVIEWED_ANSWER_FILE)
    try:
        return ContractExtraction.model_validate_json(path.read_bytes())
    except ValidationError as error:
        raise InvalidCaseError(f"{REVIEWED_ANSWER_FILE}: {problems_in(error)}") from error


def packet_paths_of(folder: Path, packet_files: list[str]) -> tuple[Path, ...]:
    """The packet's files, in the order they are sent, or raise InvalidCaseError."""
    for name in packet_files:
        if Path(name).name != name:
            raise InvalidCaseError(
                f"packet file {name!r} must be a file name in the case's folder"
            )
        if name in (DESCRIPTION_FILE, REVIEWED_ANSWER_FILE):
            raise InvalidCaseError(f"{name} is in packet_files, so it would be sent to the model")
    return tuple(file_in(folder, name) for name in packet_files)


def file_in(folder: Path, name: str) -> Path:
    path = folder / name
    if not path.is_file():
        raise InvalidCaseError(f"it has no {name}")
    return path


def unmatched_wordings(
    accepted_wordings: Sequence[AcceptedWording], reviewed_answer: ContractExtraction
) -> list[AcceptedWording]:
    """The accepted wordings for something the reviewed answer does not say. They would never be
    used, so each is a mistake."""
    wordings_in_answer: dict[str, Iterable[str]] = {
        "service_provider_name": [reviewed_answer.service_provider_name],
        "applies_to": [term.applies_to for term in reviewed_answer.billing_terms],
        "service_name": [term.service_name for term in reviewed_answer.price_terms],
        "pricing_unit": [term.pricing_unit for term in reviewed_answer.price_terms],
    }
    return [
        wording
        for wording in accepted_wordings
        if normalized_wording(wording.reviewed)
        not in {normalized_wording(text) for text in wordings_in_answer[wording.field]}
    ]


def _check_ids_differ(cases: list[ContractEvaluationCase]) -> None:
    folders_by_id = defaultdict(list)
    for case in cases:
        folders_by_id[case.case_id].append(case.folder.name)
    for case_id, folder_names in folders_by_id.items():
        if len(folder_names) > 1:
            raise ValueError(f"These cases all have the ID {case_id}: {', '.join(folder_names)}")


def problems_in(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in problem['loc']) or 'the file'}: {problem['msg']}"
        for problem in error.errors()
    )
