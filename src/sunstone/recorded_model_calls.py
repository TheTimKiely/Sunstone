"""Record every call to a model in the provenance log, whichever model it is."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from sunstone.provenance import ProvenanceRun
from sunstone.structured_answers import ChatMessage, ModelReply, StructuredAnswerClient


class RecordedModelClient:
    """A model client that records one api_request event per call, failed calls included, then
    passes the reply or the error on unchanged.

    what_it_is_asked goes in every event: the purpose, and what identifies the contract. The
    events hold token counts and sizes, never the contract or the answer.
    """

    def __init__(
        self,
        client: StructuredAnswerClient,
        provenance_run: ProvenanceRun,
        provider: str,
        source_system: str,
    ) -> None:
        self.client = client
        self.api_name = client.api_name
        self.model = client.model
        self.what_it_is_asked: dict[str, Any] = {}
        self._provenance_run = provenance_run
        self._provider = provider
        self._source_system = source_system
        self._event_ids: list[str] = []

    def take_event_ids(self) -> tuple[str, ...]:
        """The events of the calls made since this was last asked, for the next step's inputs."""
        taken = tuple(self._event_ids)
        self._event_ids.clear()
        return taken

    def ask(
        self,
        *,
        system_prompt: str,
        messages: Sequence[ChatMessage],
        schema: dict[str, Any],
        maximum_answer_tokens: int,
    ) -> ModelReply:
        started = time.monotonic()
        request_parameters = {
            "SourceSystem": self._source_system,
            "Model": self.model,
            "MaximumAnswerTokens": maximum_answer_tokens,
            **self.what_it_is_asked,
        }
        try:
            reply = self.client.ask(
                system_prompt=system_prompt,
                messages=messages,
                schema=schema,
                maximum_answer_tokens=maximum_answer_tokens,
            )
        except Exception as error:
            self._record(
                request_parameters,
                status="failure",
                duration_seconds=time.monotonic() - started,
                error_message=f"{type(error).__name__}: {error}",
            )
            raise
        self._record(
            request_parameters
            | {
                "InputTokens": reply.tokens.input,
                "CacheWriteTokens": reply.tokens.cache_write,
                "CacheReadTokens": reply.tokens.cache_read,
                "OutputTokens": reply.tokens.output,
            },
            status="success",
            duration_seconds=time.monotonic() - started,
            size_bytes=len(reply.text.encode("utf-8")),
        )
        return reply

    def _record(self, request_parameters: dict[str, Any], **outcome: Any) -> None:
        event = self._provenance_run.record_event(
            event_type="api_request",
            provider=self._provider,
            source=f"{self.api_name}: {self.model}",
            request_parameters=request_parameters,
            **outcome,
        )
        self._event_ids.append(event.event_id)
