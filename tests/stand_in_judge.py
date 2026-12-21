"""A stand-in for the judge model, which answers each question from a table, so the tests of
scoring by meaning call no model."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sunstone.contract_evaluation.wording_judge import NONE_OF_THESE
from sunstone.structured_answers import ChatMessage, ModelReply, StopReason, TokenCounts

WORDING_TO_CHECK = re.compile(r'^Wording to check: "(.*)"$', re.MULTILINE)


@dataclass(frozen=True)
class JudgeRequest:
    """One question as the judge model received it."""

    system_prompt: str
    question: str
    schema: dict[str, Any]

    @property
    def wording(self) -> str:
        return WORDING_TO_CHECK.search(self.question).group(1)

    @property
    def choices(self) -> list[str]:
        """The answers the judge may give, in the order they were listed."""
        return self.schema["properties"]["same_as"]["enum"]


class StandInJudgeModel:
    """Plays a model client (structured_answers.StructuredAnswerClient).

    same_as says which reviewed wording each wording means; a wording it does not have means
    none of them. answer, when given, is used instead: it gets the wording and the choices as
    listed, and returns the choice.
    """

    api_name = "a stand-in judge"

    def __init__(
        self,
        same_as: Mapping[str, str] | None = None,
        *,
        answer: Callable[[str, list[str]], str] | None = None,
        model: str = "judge-model:1b",
        stop_reason: StopReason = StopReason.FINISHED,
    ) -> None:
        self.model = model
        self.requests: list[JudgeRequest] = []
        self._same_as = dict(same_as or {})
        self._answer = answer
        self._stop_reason = stop_reason

    def ask(
        self,
        *,
        system_prompt: str,
        messages: Sequence[ChatMessage],
        schema: dict[str, Any],
        maximum_answer_tokens: int,
    ) -> ModelReply:
        request = JudgeRequest(system_prompt, messages[-1].text, schema)
        self.requests.append(request)
        if self._answer is not None:
            chosen = self._answer(request.wording, request.choices)
        else:
            chosen = self._same_as.get(request.wording, NONE_OF_THESE)
        text = json.dumps({"reason": f"About {request.wording}.", "same_as": chosen})
        return ModelReply(
            text=text,
            model=self.model,
            stop_reason=self._stop_reason,
            tokens=TokenCounts(input=900, cache_write=None, cache_read=None, output=40),
            raw_reply={"text": text},
        )
