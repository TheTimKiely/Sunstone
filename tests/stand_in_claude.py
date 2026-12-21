"""A stand-in for the Claude API, so the clients that call it can be tested without an API key
or network access."""

from __future__ import annotations

import json
from types import SimpleNamespace


class StandInReply(SimpleNamespace):
    """The parts of an anthropic Message that Sunstone reads."""

    def model_dump(self, mode: str = "python") -> dict:
        return json.loads(json.dumps(self, default=vars))


class StandInClaudeClient:
    """Answers with the given answers in turn (repeating the last), and keeps every request it
    was sent, so a test can check what the model would have read. An answer that is an
    exception is raised."""

    def __init__(self, answers: list[dict | Exception], stop_reason: str = "end_turn") -> None:
        self.answers = answers
        self.stop_reason = stop_reason
        self.requests: list[dict] = []
        self.messages = self  # so client.messages.create(...) works

    def create(self, **request) -> StandInReply:
        self.requests.append(request)
        answer = self.answers[min(len(self.requests), len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return StandInReply(
            model=request["model"],
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="text", text=json.dumps(answer))],
            usage=SimpleNamespace(
                input_tokens=1000,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=0,
                output_tokens=200,
            ),
        )
