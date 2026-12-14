"""A stand-in for the Claude API, so the clients that call it can be tested without an API key
or network access."""

from __future__ import annotations

import json
from types import SimpleNamespace


class StandInClaudeClient:
    """Answers with the given answers in turn (repeating the last), and keeps every request it
    was sent, so a test can check what the model would have read."""

    def __init__(self, answers: list[dict]) -> None:
        self.answers = [json.dumps(answer) for answer in answers]
        self.requests: list[dict] = []
        self.messages = self  # so client.messages.create(...) works

    def create(self, **request) -> SimpleNamespace:
        self.requests.append(request)
        answer = self.answers[min(len(self.requests), len(self.answers)) - 1]
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=answer)],
            usage=SimpleNamespace(
                input_tokens=1000,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=0,
                output_tokens=200,
            ),
        )
