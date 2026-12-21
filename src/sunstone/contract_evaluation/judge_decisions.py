"""The judge model's decisions for a case, saved beside it in judge_decisions.json and reused.

A wording is decided once. Later runs read the saved decision, so the same answer is scored the
same way every time, and nothing changes when the judge model is downloaded again: each
decision keeps the build that made it. The judge is asked again only when the question itself
changes: another judge model, other instructions, a changed contract, or other reviewed
wordings.

The file is the judge's alone. Nothing here writes expected_extraction.json or case.toml, and a
person's decisions go in case.toml (accepted_wordings and rejected_wordings), where they win
over these.

Two checks need no extra work from the reviewer:

- reviewed_wordings_mistaken(): the reviewed answer's own names and units are known to differ
  from one another, so a judge that takes one for another is too lenient for this case.
- agreement_with_reviewer(): how often the judge decided as the reviewer did, for the wordings
  the reviewer has decided, by the model that wrote each wording. A judge that is also the model
  being measured can favour its own wording, and this is where that would show.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from sunstone.contract_evaluation.cases import (
    JUDGE_DECISIONS_FILE,
    ContractEvaluationCase,
    problems_in,
)
from sunstone.contract_evaluation.scoring import (
    DecidedBy,
    WordingField,
    WordingMeaning,
    WordingQuestion,
    normalized_wording,
    wordings_in,
    wordings_to_decide,
)
from sunstone.contract_evaluation.wording_judge import JudgeDecision, WordingJudge
from sunstone.contract_extraction import contract_packet_message, read_contract_packet
from sunstone.contract_ontology import ContractExtraction
from sunstone.logging_setup import human_size

logger = logging.getLogger(__name__)

ABOUT = (
    "Which reviewed name or unit the judge model says another wording means. Written by "
    "`sunstone contract evaluate` and reused on later runs. A person's decisions go in "
    "case.toml (accepted_wordings and rejected_wordings) and win over these."
)

# A wording is identified by its field and its normalized_wording().
WordingKey = tuple[str, str]


class InvalidJudgeDecisionsError(ValueError):
    """A case's judge_decisions.json cannot be read. It is left as it is."""


class SavedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewed_wordings_as_listed: list[str]
    same_as: str | None  # None: none of these
    reason: str


class SavedDecision(BaseModel):
    """What the judge decided about one wording."""

    model_config = ConfigDict(extra="forbid")

    field: WordingField
    wording: str  # the wording that was checked
    same_as: str | None  # the reviewed wording it means; None: none, or the answers differed
    judge_answers_differed: bool
    answers: list[SavedAnswer]
    judge_model: str
    judge_model_digest: str | None  # the model's exact build, when the server gives one
    question_sha256: str  # WordingJudge.question_sha256: what exactly was asked
    decided_at_utc: datetime
    written_by: list[str]  # the models whose extractions had this wording


class SavedDecisionsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format_version: Literal[1]
    about: str = ABOUT
    # The wordings models wrote in their extractions.
    decisions: list[SavedDecision] = []
    # Each reviewed wording, checked against the other reviewed wordings of its field.
    reviewed_wordings_check: list[SavedDecision] = []


@dataclass(frozen=True)
class MistakenWording:
    """A reviewed wording the judge took for another reviewed wording."""

    field: str
    wording: str
    taken_for: str


@dataclass(frozen=True)
class JudgeAgreement:
    """How often the judge decided as the reviewer did."""

    agreed: int
    decided: int  # wordings both the judge and the reviewer decided


class SavedJudgeDecisions:
    """One case's judge decisions: read from its folder, added to, and saved back."""

    def __init__(
        self, case: ContractEvaluationCase, judge: WordingJudge, saved: SavedDecisionsFile
    ) -> None:
        self.case = case
        self.judge = judge
        self.new_decisions = 0  # model wordings the judge was asked about since this was read
        self._packet_text = contract_packet_message(read_contract_packet(case.packet_paths))
        self._decisions = {_key(decision): decision for decision in saved.decisions}
        self._check = {_key(decision): decision for decision in saved.reviewed_wordings_check}

    @classmethod
    def for_case(cls, case: ContractEvaluationCase, judge: WordingJudge) -> SavedJudgeDecisions:
        """Read the case's saved decisions, or start with none.

        Raises InvalidJudgeDecisionsError when the file is there and cannot be read: it is not
        replaced, because its decisions would be lost.
        """
        path = case.folder / JUDGE_DECISIONS_FILE
        if not path.is_file():
            logger.info("%s has no saved judge decisions yet (%s).", case.case_id, path)
            return cls(case, judge, SavedDecisionsFile(format_version=1))
        content = path.read_bytes()
        try:
            saved = SavedDecisionsFile.model_validate_json(content)
        except ValidationError as error:
            raise InvalidJudgeDecisionsError(
                f"{path} cannot be read as the judge's saved decisions: {problems_in(error)}. "
                "Repair the file, or delete it to have the judge decide again."
            ) from error
        logger.info(
            "Read %d saved judge decision(s) and %d check answer(s) for %s from %s (%s).",
            len(saved.decisions),
            len(saved.reviewed_wordings_check),
            case.case_id,
            path,
            human_size(len(content)),
        )
        return cls(case, judge, saved)

    @property
    def path(self) -> Path:
        return self.case.folder / JUDGE_DECISIONS_FILE

    def sha256(self) -> str | None:
        """The SHA-256 of the saved file, or None when nothing has been saved."""
        if not self.path.is_file():
            return None
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def meaning_of(self, question: WordingQuestion, written_by: str) -> WordingMeaning:
        """Which reviewed wording the judge says a model's wording means: the saved decision,
        or a new one, which is saved. written_by is the model whose extraction has the wording.
        """
        key = (question.field, normalized_wording(question.model_wording))
        saved = self._decisions.get(key)
        writers = {written_by, *(saved.written_by if saved else ())}
        if saved is None or not self._answers(saved, question):
            saved = self._saved(self.judge.decide(self._packet_text, question), sorted(writers))
            self._decisions[key] = saved
            self.new_decisions += 1
            self._save()
        elif written_by not in saved.written_by:
            saved = saved.model_copy(update={"written_by": sorted(writers)})
            self._decisions[key] = saved
            self._save()
        return WordingMeaning(
            question.field,
            question.model_wording,
            saved.same_as,
            DecidedBy.JUDGE,
            judge_answers_differed=saved.judge_answers_differed,
        )

    def reviewed_wordings_mistaken(self) -> list[MistakenWording]:
        """Ask the judge about each reviewed wording as if a model had written it, against the
        other reviewed wordings of its field. The right answer is always none. Each answer is
        saved, so the judge is asked once."""
        current: dict[WordingKey, SavedDecision] = {}
        mistaken = []
        for field, wordings in wordings_in(self.case.reviewed_answer).items():
            if len(wordings) < 2:
                continue  # nothing to take it for
            for wording in wordings:
                others = tuple(other for other in wordings if other != wording)
                question = WordingQuestion(field, wording, others)
                key = (field, normalized_wording(wording))
                saved = self._check.get(key)
                if saved is None or not self._answers(saved, question):
                    saved = self._saved(self.judge.decide(self._packet_text, question), [])
                current[key] = saved
                if saved.same_as is not None:
                    mistaken.append(MistakenWording(field, wording, saved.same_as))
        if current != self._check:
            self._check = current
            self._save()
        if mistaken:
            logger.warning(
                "The judge %s took %d reviewed wording(s) of %s for another reviewed wording, so "
                "it may be too lenient for this case; they are listed in %s.",
                self.judge.model,
                len(mistaken),
                self.case.case_id,
                self.path,
            )
        return mistaken

    def agreement_with_reviewer(self) -> dict[str, JudgeAgreement]:
        """How often the judge decided as the reviewer did, by the model that wrote the wording.
        Only wordings the reviewer has decided, and decisions that answer today's question."""
        reviewer_says: dict[WordingKey, set[str]] = {}
        for meaning in self.case.reviewer_meanings:
            means = reviewer_says.setdefault(
                (meaning.field, normalized_wording(meaning.model_wording)), set()
            )
            if meaning.reviewed_wording is not None:
                means.add(normalized_wording(meaning.reviewed_wording))
        reviewed_wordings = wordings_in(self.case.reviewed_answer)
        agreed: dict[str, int] = {}
        decided: dict[str, int] = {}
        for key, saved in self._decisions.items():
            question = WordingQuestion(saved.field, saved.wording, reviewed_wordings[saved.field])
            if key not in reviewer_says or not self._answers(saved, question):
                continue
            if saved.same_as is None:
                agrees = not reviewer_says[key]  # both say it means none of them
            else:
                agrees = normalized_wording(saved.same_as) in reviewer_says[key]
            for writer in saved.written_by:
                decided[writer] = decided.get(writer, 0) + 1
                agreed[writer] = agreed.get(writer, 0) + agrees
        return {
            writer: JudgeAgreement(agreed[writer], decided[writer]) for writer in sorted(decided)
        }

    def _answers(self, saved: SavedDecision, question: WordingQuestion) -> bool:
        """Whether a saved decision answers this question as this judge model would be asked
        it today."""
        return saved.question_sha256 == self.judge.question_sha256(self._packet_text, question)

    def _saved(self, decision: JudgeDecision, written_by: list[str]) -> SavedDecision:
        return SavedDecision(
            field=decision.question.field,
            wording=decision.question.model_wording,
            same_as=decision.same_as,
            judge_answers_differed=decision.answers_differed,
            answers=[
                SavedAnswer(
                    reviewed_wordings_as_listed=list(answer.reviewed_wordings_as_listed),
                    same_as=answer.same_as,
                    reason=answer.reason,
                )
                for answer in decision.answers
            ],
            judge_model=self.judge.model,
            judge_model_digest=self.judge.model_digest,
            question_sha256=self.judge.question_sha256(self._packet_text, decision.question),
            decided_at_utc=datetime.now(UTC).replace(microsecond=0),
            written_by=written_by,
        )

    def _save(self) -> None:
        """Write the file in one step, so it is never left half written."""
        saved = SavedDecisionsFile(
            format_version=1,
            decisions=[self._decisions[key] for key in sorted(self._decisions)],
            reviewed_wordings_check=[self._check[key] for key in sorted(self._check)],
        )
        text = json.dumps(saved.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
        content = text.encode("utf-8")
        being_written = self.path.with_name(f".{self.path.name}.saving")
        try:
            being_written.write_bytes(content)
            os.replace(being_written, self.path)
        finally:
            being_written.unlink(missing_ok=True)
        logger.info(
            "Saved the judge's decisions for %s to %s (%d decision(s), %d check answer(s), %s).",
            self.case.case_id,
            self.path,
            len(saved.decisions),
            len(saved.reviewed_wordings_check),
            human_size(len(content)),
        )


def wording_meanings(
    case: ContractEvaluationCase,
    extraction: ContractExtraction,
    decisions: SavedJudgeDecisions | None,
    written_by: str,
) -> tuple[WordingMeaning, ...]:
    """What the reviewer and the judge decided about the names and units this extraction words
    unlike the reviewed answer. The judge is asked about every such wording, also one the
    reviewer has decided, so the two can be compared; the scorer takes the reviewer's.

    decisions is None when no judge is used. written_by is the model that wrote the extraction.
    """
    written = {
        (field, normalized_wording(wording))
        for field, wordings in wordings_in(extraction).items()
        for wording in wordings
    }
    meanings = [
        meaning
        for meaning in case.reviewer_meanings
        if (meaning.field, normalized_wording(meaning.model_wording)) in written
    ]
    if decisions is not None:
        meanings += [
            decisions.meaning_of(question, written_by=written_by)
            for question in wordings_to_decide(case.reviewed_answer, extraction)
        ]
    return tuple(meanings)


def _key(decision: SavedDecision) -> WordingKey:
    return decision.field, normalized_wording(decision.wording)
