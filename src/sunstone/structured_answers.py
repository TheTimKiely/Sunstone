"""Ask the Claude API for an answer shaped by a Pydantic model, and accept it only when it obeys
the model's rules and the caller's own checks.

Two features of the Claude API do the constraining here:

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
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Generic, TypeVar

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
) -> StructuredAnswer[AnswerShape]:
    """Ask Claude for an answer_shape, check it, and send problems back until it obeys.

    request_text is the first message: the material to answer from. It is marked for the
    prompt cache, so a correction round trip does not pay full price to send it again.
    check_answer returns the problems with an answer that already obeys answer_shape's own
    rules, or an empty list. request_name and answer_name ("the contract packet", "contract
    extraction") make the log read as sentences. claude_client is an anthropic.Anthropic
    client; tests pass a stand-in.
    """
    import anthropic  # the optional "ai" dependency, needed only from here

    claude_client = claude_client or anthropic.Anthropic()
    schema = anthropic.transform_schema(answer_shape)
    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": request_text, "cache_control": {"type": "ephemeral"}}
            ],
        }
    ]
    request_bytes = len(request_text.encode("utf-8"))
    tokens = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}

    problems: list[str] = []
    last_validation_error: ValidationError | None = None
    for attempt in range(1, MAXIMUM_ATTEMPTS + 1):
        started = time.monotonic()
        response = claude_client.messages.create(
            model=model,
            max_tokens=maximum_answer_tokens,
            system=system_prompt,
            messages=messages,
            output_config={"format": {"type": "json_schema", "schema": schema}},
        )
        usage = response.usage
        cache_write = getattr(usage, "cache_creation_input_tokens", None) or 0
        cache_read = getattr(usage, "cache_read_input_tokens", None) or 0
        tokens["input"] += usage.input_tokens
        tokens["cache_write"] += cache_write
        tokens["cache_read"] += cache_read
        tokens["output"] += usage.output_tokens
        if response.stop_reason == "max_tokens":
            raise RuntimeError(
                f"The {answer_name} was cut off at {maximum_answer_tokens} tokens; send less "
                "material at once, or raise the limit."
            )
        if response.stop_reason == "refusal":
            raise RuntimeError(f"The model declined to write the {answer_name}.")
        answer_text = next(block.text for block in response.content if block.type == "text")
        logger.info(
            "Attempt %d: sent %s (%s) to the Claude API (%s) and received a %s (%s; %d new "
            "input, %d cache-write input, %d cache-read input and %d output tokens) in %.1f "
            "seconds.",
            attempt,
            request_name,
            human_size(request_bytes),
            model,
            answer_name,
            human_size(len(answer_text.encode("utf-8"))),
            usage.input_tokens,
            cache_write,
            cache_read,
            usage.output_tokens,
            time.monotonic() - started,
        )

        try:
            answer = answer_shape.model_validate_json(answer_text)
        except ValidationError as error:
            last_validation_error = error
            problems = [
                f"{'.'.join(str(part) for part in detail['loc']) or answer_name}: {detail['msg']}"
                for detail in error.errors()
            ]
        else:
            last_validation_error = None
            problems = check_answer(answer)
            if not problems:
                logger.info(
                    "Accepted the %s on attempt %d. Tokens in all: %d new input, %d written to "
                    "and %d read from the prompt cache, %d output.",
                    answer_name,
                    attempt,
                    tokens["input"],
                    tokens["cache_write"],
                    tokens["cache_read"],
                    tokens["output"],
                )
                return StructuredAnswer(
                    answer=answer,
                    model=model,
                    attempts=attempt,
                    input_tokens=tokens["input"],
                    cache_write_input_tokens=tokens["cache_write"],
                    cache_read_input_tokens=tokens["cache_read"],
                    output_tokens=tokens["output"],
                )

        logger.warning(
            "Attempt %d: the %s broke %d rule(s); sending them back to the model:\n%s",
            attempt,
            answer_name,
            len(problems),
            "\n".join(f"- {problem}" for problem in problems),
        )
        messages += [
            {"role": "assistant", "content": answer_text},
            {
                "role": "user",
                "content": f"Your {answer_name} broke these rules. Fix every one and answer "
                "again:\n" + "\n".join(f"- {problem}" for problem in problems),
            },
        ]

    raise AnswerRefusedError(
        f"The model's {answer_name} still broke {len(problems)} rule(s) after "
        f"{MAXIMUM_ATTEMPTS} attempts:\n" + "\n".join(f"- {problem}" for problem in problems)
    ) from last_validation_error
