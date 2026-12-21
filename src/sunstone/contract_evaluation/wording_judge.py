"""Ask a judge model which reviewed name or unit, if any, a differently worded one means.

A model can name the right thing in many ways: "Model API, large model, input tokens" for the
reviewed answer's "Model API - Large model, input tokens". Comparing the two as text calls that
wrong. The judge reads the contract, the reviewed wordings of the same kind, and the wording to
check, and says which reviewed wording it means, or none.

How the judge is kept honest:

- It is asked twice, with the reviewed wordings listed in opposite orders, because a model
  favours an answer by its place in a list. Two answers that differ count as "none", and the
  decision says so (JudgeDecision.answers_differed).
- It is not told which model wrote the wording, or what amounts and other values the model
  gave with it. It reads those only in the contract.
- It gives its reason before its answer, and both are kept.
- A person's decision about the same wording wins over the judge's (scoring.score_extraction).

A judge is still a model, and can be wrong. judge_decisions.py saves what it decided, and
measures it against the reviewer's own decisions.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sunstone.contract_evaluation.scoring import (
    WordingField,
    WordingQuestion,
    normalized_wording,
)
from sunstone.logging_setup import human_size
from sunstone.structured_answers import ChatMessage, StopReason, StructuredAnswerClient

logger = logging.getLogger(__name__)

NONE_OF_THESE = "none of these"
MAXIMUM_ANSWER_TOKENS = 400

# The examples are from no contract in evals/contract_extraction: a reviewed answer written in a
# prompt would no longer test anything (tests/test_contract_prompts_hold_no_reviewed_answers.py).
JUDGE_INSTRUCTIONS = """\
You check one wording from a contract data extraction against the wordings in a reviewed answer \
for the same contract.

You are given the contract, a list of reviewed wordings, and one wording to check. All of them \
are the same kind of thing, which the question names. Decide which reviewed wording, if any, \
refers to exactly the same thing in this contract as the wording to check.

Rules:
- Word order, punctuation, capital letters and abbreviations do not matter. What the wording \
refers to in this contract does.
- Two wordings refer to the same thing only if they identify the same product or service, the \
same variant of it (such as a tier, plan, size or model), and the same thing being charged for \
or measured. If they differ in any of these, they are different things, even when most of the \
words are the same.
- A wording that leaves out words the contract makes obvious is still the same thing, if in \
this contract it can only refer to one reviewed wording.
- A wording that could refer to more than one reviewed wording is not the same thing as any of \
them.
- Units are the same only when they count the same thing over the same period. "GB" is not \
"GB per month", and "1,000 messages" is not "1,000 outbound messages", whichever of the two is \
the wording to check.
- A wording that covers more than a reviewed wording covers, such as everything or several \
reviewed wordings together, is not the same thing. A wording for something the reviewed \
wordings do not list is not the same thing.
- If no reviewed wording refers to exactly the same thing, answer "none of these".

Examples from another contract, whose reviewed wordings are "Premium Support - 24x7" and \
"Standard Support - business hours":
- "24x7 premium support" is the same thing as "Premium Support - 24x7".
- "Support" is none of these: it could be either.
- "Premium Support onboarding fee" is none of these: it is another charge.

Give your reason first, in one sentence that says what the wording to check refers to in this \
contract. Then give your answer: the reviewed wording, copied exactly, or "none of these"."""

# What each kind of wording is, for the question.
FIELD_MEANINGS: dict[WordingField, str] = {
    "service_provider_name": "the name of the vendor that provides the services",
    "applies_to": "the charges that a billing term covers",
    "service_name": "the service or product that a price is for",
    "pricing_unit": "the unit that a price is for: what is counted, and over what period",
}


class JudgeAnswerError(Exception):
    """The judge model's reply was not an answer to the question."""


@dataclass(frozen=True)
class JudgeAnswer:
    """One answer from the judge model."""

    reviewed_wordings_as_listed: tuple[str, ...]  # in the order this question listed them
    same_as: str | None  # None: none of these
    reason: str


@dataclass(frozen=True)
class JudgeDecision:
    """What the judge decided about one wording, from all its answers."""

    question: WordingQuestion
    same_as: str | None  # None: none of the reviewed wordings, or its answers differed
    answers_differed: bool
    answers: tuple[JudgeAnswer, ...]


class WordingJudge:
    """A model that says which reviewed wording another wording means."""

    def __init__(self, client: StructuredAnswerClient, model_digest: str | None = None) -> None:
        """model_digest identifies the exact build of the model, when the server gives one."""
        self.client = client
        self.model = client.model
        self.model_digest = model_digest

    @property
    def instructions_sha256(self) -> str:
        return hashlib.sha256(JUDGE_INSTRUCTIONS.encode("utf-8")).hexdigest()

    def question_sha256(self, packet_text: str, question: WordingQuestion) -> str:
        """Identifies a question to this judge model: the instructions, the contract, the kind
        of wording, the wording to check and the reviewed wordings, whatever their order and
        letter case. A saved decision answers a question only when this is the same."""
        in_one_order = WordingQuestion(
            question.field,
            normalized_wording(question.model_wording),
            tuple(sorted(normalized_wording(wording) for wording in question.reviewed_wordings)),
        )
        asked = _question_text(packet_text, in_one_order, in_one_order.reviewed_wordings)
        identity = json.dumps([JUDGE_INSTRUCTIONS, self.model, asked], ensure_ascii=False)
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def decide(self, packet_text: str, question: WordingQuestion) -> JudgeDecision:
        """Ask which reviewed wording the question's wording means, once for each order of the
        reviewed wordings. packet_text is the contract as a model reads it
        (contract_extraction.contract_packet_message)."""
        if NONE_OF_THESE in map(normalized_wording, question.reviewed_wordings):
            raise ValueError(
                f"A reviewed {question.field} is {NONE_OF_THESE!r}, which is the judge's answer "
                "for no match, so the judge cannot be asked about this field."
            )
        orders = [question.reviewed_wordings]
        if len(question.reviewed_wordings) > 1:
            orders.append(question.reviewed_wordings[::-1])
        started = time.monotonic()
        answers = tuple(self._ask(packet_text, question, listed) for listed in orders)
        answers_differed = len({answer.same_as for answer in answers}) > 1
        same_as = None if answers_differed else answers[0].same_as
        if answers_differed:
            outcome = "its answers differed, so the wording counts as none of them"
        elif same_as is None:
            outcome = "none of them"
        else:
            outcome = "one of them"
        logger.info(
            "Asked the judge %s on %s which of %d reviewed %s wording(s) another wording means, "
            "%d time(s) in %.1f seconds: %s.",
            self.model,
            self.client.api_name,
            len(question.reviewed_wordings),
            question.field,
            len(answers),
            time.monotonic() - started,
            outcome,
        )
        return JudgeDecision(question, same_as, answers_differed, answers)

    def _ask(
        self, packet_text: str, question: WordingQuestion, listed: Sequence[str]
    ) -> JudgeAnswer:
        choices = [*listed, NONE_OF_THESE]
        request_text = _question_text(packet_text, question, listed)
        reply = self.client.ask(
            system_prompt=JUDGE_INSTRUCTIONS,
            messages=[ChatMessage("user", request_text)],
            schema=_answer_schema(choices),
            maximum_answer_tokens=MAXIMUM_ANSWER_TOKENS,
        )
        logger.debug(
            "Sent the judge %s a question of %s and received an answer of %s.",
            self.model,
            human_size(len(request_text.encode("utf-8"))),
            human_size(len(reply.text.encode("utf-8"))),
        )
        if reply.stop_reason is not StopReason.FINISHED:
            raise JudgeAnswerError(
                f"The judge {self.model} did not finish its answer: it was "
                f"{reply.stop_reason.value.replace('_', ' ')} at {MAXIMUM_ANSWER_TOKENS} tokens "
                "or at the end of its context."
            )
        try:
            answer = json.loads(reply.text)
        except json.JSONDecodeError as err:
            raise JudgeAnswerError(
                f"The judge {self.model} did not answer with JSON: {reply.text!r}"
            ) from err
        if not isinstance(answer, dict) or not isinstance(answer.get("reason"), str):
            raise JudgeAnswerError(
                f"The judge {self.model} gave no reason with its answer: {reply.text!r}"
            )
        if answer.get("same_as") not in choices:
            raise JudgeAnswerError(
                f"The judge {self.model} answered {answer.get('same_as')!r}, which is not one of "
                f"the choices it was given: {', '.join(repr(choice) for choice in choices)}."
            )
        chosen = answer["same_as"]
        return JudgeAnswer(
            tuple(listed), None if chosen == NONE_OF_THESE else chosen, answer["reason"]
        )


def _question_text(packet_text: str, question: WordingQuestion, listed: Sequence[str]) -> str:
    reviewed_wordings = "\n".join(f'- "{wording}"' for wording in listed)
    return (
        f"{packet_text}\n\n"
        f"Each wording below is {FIELD_MEANINGS[question.field]}.\n\n"
        f"Reviewed wordings:\n{reviewed_wordings}\n\n"
        f'Wording to check: "{question.model_wording}"\n\n'
        "Which reviewed wording, if any, refers to exactly the same thing in this contract as the "
        "wording to check?"
    )


def _answer_schema(choices: Sequence[str]) -> dict[str, Any]:
    """The shape of an answer. The reason comes first, so the model writes it before it
    chooses; the choices are the only answers the model's API lets it give."""
    return {
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "One sentence: what the wording to check refers to in this "
                "contract.",
            },
            "same_as": {
                "type": "string",
                "enum": list(choices),
                "description": "The reviewed wording that refers to exactly the same thing, "
                f"copied exactly, or {NONE_OF_THESE!r}.",
            },
        },
        "required": ["reason", "same_as"],
        "additionalProperties": False,
    }
