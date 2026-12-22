"""Ask a language model for an answer shaped by a Pydantic model, and accept it only when it
obeys the Pydantic model's rules and the caller's own checks.

Claude answers, unless the caller passes another StructuredAnswerClient, such as
ollama_client.OllamaAnswerClient. Every client goes through the same checks and attempts. Two
things do the constraining, here with the Claude API:

- Structured outputs: the model's JSON Schema goes in output_config, and the API makes the reply
  parse as that shape (the right fields, types and allowed values). The schema comes from
  anthropic.transform_schema(), which moves rules the API cannot enforce, such as a minimum
  value, into each field's description.
- Validation and correction: the reply is then validated by the Pydantic model, whose
  validators hold the rules a JSON Schema cannot express, and by the caller's check (for
  example, that every quote is really in the contract). Any problem goes back to the model to
  fix, up to MAXIMUM_ATTEMPTS times. An answer that still breaks a rule raises
  AnswerRefusedError; it is never returned.

Used by contract_extraction.py (contract facts, contract_ontology.py) and finding_client.py
(answers about Sunstone's data, finding_ontology.py).

Needs the optional dependency (pip install -e ".[ai]") and an Anthropic API key in the
ANTHROPIC_API_KEY environment variable, or in .env, which is not committed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from sunstone.logging_setup import human_size

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-sonnet-5-5"
MAXIMUM_ATTEMPTS = 3

AnswerShape = TypeVar("AnswerShape", bound=BaseModel)


class CaseInsensitiveEnum(StrEnum):
    """An enum that accepts its values in any capitalization.

    Structured outputs keep an enum value's letters but not always their case: the API can
    return "Automatic" for "automatic". Accepting either saves a correction round trip.
    """

    @classmethod
    def _missing_(cls, value: object) -> CaseInsensitiveEnum | None:
        if isinstance(value, str):
            for member in cls:
                if member.value == value.lower():
                    return member
        return None


class AnswerRefusedError(Exception):
    """The model's answer still broke the rules after every attempt."""


class AnswerCutOffError(RuntimeError):
    """The model's answer reached the token limit before it was finished."""


class AnswerDeclinedError(RuntimeError):
    """The model declined to answer."""


class StopReason(StrEnum):
    """Why a model stopped writing."""

    FINISHED = "finished"
    CUT_OFF = "cut_off"
    DECLINED = "declined"


@dataclass(frozen=True)
class ChatMessage:
    role: str  # "user" or "assistant"
    text: str


@dataclass(frozen=True)
class TokenCounts:
    """The tokens one or more calls used, as the API reported them. None means the API did not
    report that count, which is not the same as zero."""

    input: int | None  # new input, at the full price
    cache_write: int | None  # input written to the prompt cache
    cache_read: int | None  # input read back from the cache
    output: int | None


@dataclass(frozen=True)
class ModelReply:
    """One reply from a model."""

    text: str
    model: str  # the model that answered, as the API named it
    stop_reason: StopReason
    tokens: TokenCounts
    raw_reply: dict[str, Any]  # the whole reply, as the API returned it


@dataclass(frozen=True)
class AnswerAttempt:
    """One call to the model, and what was wrong with its answer. No problems: accepted."""

    number: int  # 1 to MAXIMUM_ATTEMPTS
    reply: ModelReply
    seconds: float
    problems: tuple[str, ...]


class StructuredAnswerClient(Protocol):
    """A model that can answer in the shape of a JSON Schema."""

    api_name: str  # such as "the Claude API", for the log
    model: str  # the model asked for

    def ask(
        self,
        *,
        system_prompt: str,
        messages: Sequence[ChatMessage],
        schema: dict[str, Any],
        maximum_answer_tokens: int,
    ) -> ModelReply: ...


class ClaudeAnswerClient:
    """Claude, through the Claude API's structured outputs.

    The first message, the material to answer from, is marked for the prompt cache, so a
    correction round trip does not pay full price to send it again.
    """

    api_name = "the Claude API"

    def __init__(self, claude_client: Any, model: str, effort: str | None = None) -> None:
        """claude_client is an anthropic.Anthropic client; tests pass a stand-in. effort is
        how much the model thinks; None leaves it at the model's default."""
        self.claude_client = claude_client
        self.model = model
        self.effort = effort

    def ask(
        self,
        *,
        system_prompt: str,
        messages: Sequence[ChatMessage],
        schema: dict[str, Any],
        maximum_answer_tokens: int,
    ) -> ModelReply:
        material, *later_messages = messages
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if self.effort is not None:
            output_config["effort"] = self.effort
        response = self.claude_client.messages.create(
            model=self.model,
            max_tokens=maximum_answer_tokens,
            system=system_prompt,
            messages=[
                {
                    "role": material.role,
                    "content": [
                        {
                            "type": "text",
                            "text": material.text,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                },
                *({"role": message.role, "content": message.text} for message in later_messages),
            ],
            output_config=output_config,
        )
        stop_reasons = {"max_tokens": StopReason.CUT_OFF, "refusal": StopReason.DECLINED}
        stop_reason = stop_reasons.get(response.stop_reason, StopReason.FINISHED)
        text_blocks = [block.text for block in response.content if block.type == "text"]
        if not text_blocks and stop_reason is StopReason.FINISHED:
            raise RuntimeError(f"{self.model} finished without writing an answer.")
        usage = response.usage
        return ModelReply(
            text=text_blocks[0] if text_blocks else "",
            model=response.model,
            stop_reason=stop_reason,
            tokens=TokenCounts(
                input=usage.input_tokens,
                cache_write=getattr(usage, "cache_creation_input_tokens", None),
                cache_read=getattr(usage, "cache_read_input_tokens", None),
                output=usage.output_tokens,
            ),
            raw_reply=response.model_dump(mode="json"),
        )


@dataclass(frozen=True)
class StructuredAnswer(Generic[AnswerShape]):
    """An accepted answer, and what it took to get it.

    Tokens are what the Claude API charges for. Input tokens read from the prompt cache cost
    about a tenth of new ones, and writing them to the cache costs a little more, so the
    three kinds of input are kept apart.
    """

    answer: AnswerShape
    model: str
    attempts: int
    input_tokens: int  # new input, at the full price
    cache_write_input_tokens: int  # input written to the prompt cache on the first attempt
    cache_read_input_tokens: int  # input read back from the cache on later attempts
    output_tokens: int


def schema_sent_to_the_model(answer_shape: type[BaseModel]) -> dict[str, Any]:
    """The JSON Schema of an answer. Rules the Claude API cannot enforce are moved into the
    fields' descriptions."""
    import anthropic  # the optional "ai" dependency, needed only from here

    return anthropic.transform_schema(answer_shape)


def ask_for_structured_answer(
    answer_shape: type[AnswerShape],
    *,
    system_prompt: str,
    request_text: str,
    request_name: str,
    answer_name: str,
    check_answer: Callable[[AnswerShape], list[str]],
    maximum_answer_tokens: int,
    claude_client: Any | None = None,
    model: str = DEFAULT_MODEL,
    answer_client: StructuredAnswerClient | None = None,
    on_attempt: Callable[[AnswerAttempt], None] | None = None,
    log_problems: bool = True,
) -> StructuredAnswer[AnswerShape]:
    """Ask for an answer_shape, check it, and send problems back until it obeys.

    request_text is the first message: the material to answer from. check_answer returns the
    problems with an answer that already obeys answer_shape's own rules, or an empty list.
    request_name and answer_name ("the contract packet", "contract extraction") make the log
    read as sentences.

    Claude answers by default: claude_client is an anthropic.Anthropic client (tests pass a
    stand-in) and model the Claude model. answer_client replaces both with another client.
    on_attempt is called after every reply, so a caller can keep the attempts, and their
    tokens, even when the answer is refused. log_problems=False logs only how many rules an
    answer broke, because the problems can quote the material.
    """
    if answer_client is None:
        import anthropic  # the optional "ai" dependency, needed only from here

        answer_client = ClaudeAnswerClient(claude_client or anthropic.Anthropic(), model)
    schema = schema_sent_to_the_model(answer_shape)
    messages = [ChatMessage("user", request_text)]
    request_bytes = len(request_text.encode("utf-8"))
    tokens = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}

    problems: list[str] = []
    last_validation_error: ValidationError | None = None
    for attempt in range(1, MAXIMUM_ATTEMPTS + 1):
        started = time.monotonic()
        reply = answer_client.ask(
            system_prompt=system_prompt,
            messages=messages,
            schema=schema,
            maximum_answer_tokens=maximum_answer_tokens,
        )
        seconds = time.monotonic() - started
        counts = [getattr(reply.tokens, kind) for kind in tokens]
        for kind, count in zip(tokens, counts, strict=True):
            tokens[kind] += count or 0
        logger.info(
            "Attempt %d: sent %s (%s) to %s (%s) and received a %s (%s; %s new input, %s "
            "cache-write input, %s cache-read input and %s output tokens) in %.1f seconds.",
            attempt,
            request_name,
            human_size(request_bytes),
            answer_client.api_name,
            answer_client.model,
            answer_name,
            human_size(len(reply.text.encode("utf-8"))),
            *("unreported" if count is None else count for count in counts),
            seconds,
        )

        answer: AnswerShape | None = None
        no_answer: RuntimeError | None = None
        last_validation_error = None
        if reply.stop_reason is StopReason.CUT_OFF:
            no_answer = AnswerCutOffError(
                f"The {answer_name} was cut off at {maximum_answer_tokens} tokens, or at the end "
                "of the model's context; send less material at once, or raise the limit."
            )
            problems = [str(no_answer)]
        elif reply.stop_reason is StopReason.DECLINED:
            no_answer = AnswerDeclinedError(f"The model declined to write the {answer_name}.")
            problems = [str(no_answer)]
        else:
            try:
                answer = answer_shape.model_validate_json(reply.text)
            except ValidationError as error:
                last_validation_error = error
                problems = [
                    f"{'.'.join(str(part) for part in detail['loc']) or answer_name}: "
                    f"{detail['msg']}"
                    for detail in error.errors()
                ]
            else:
                problems = check_answer(answer)
        if on_attempt is not None:
            on_attempt(AnswerAttempt(attempt, reply, seconds, tuple(problems)))
        if no_answer is not None:
            raise no_answer
        if answer is not None and not problems:
            logger.info(
                "Accepted the %s on attempt %d. Tokens in all: %d new input, %d written to and "
                "%d read from the prompt cache, %d output.",
                answer_name,
                attempt,
                *tokens.values(),
            )
            return StructuredAnswer(
                answer=answer,
                model=answer_client.model,
                attempts=attempt,
                input_tokens=tokens["input"],
                cache_write_input_tokens=tokens["cache_write"],
                cache_read_input_tokens=tokens["cache_read"],
                output_tokens=tokens["output"],
            )

        logger.warning(
            "Attempt %d: the %s broke %d rule(s)%s%s",
            attempt,
            answer_name,
            len(problems),
            "; sending them back to the model" if attempt < MAXIMUM_ATTEMPTS else "",
            ":\n" + "\n".join(f"- {problem}" for problem in problems) if log_problems else ".",
        )
        messages += [
            ChatMessage("assistant", reply.text),
            ChatMessage(
                "user",
                f"Your {answer_name} broke these rules. Fix every one and answer again:\n"
                + "\n".join(f"- {problem}" for problem in problems),
            ),
        ]

    raise AnswerRefusedError(
        f"The model's {answer_name} still broke {len(problems)} rule(s) after "
        f"{MAXIMUM_ATTEMPTS} attempts:\n" + "\n".join(f"- {problem}" for problem in problems)
    ) from last_validation_error
