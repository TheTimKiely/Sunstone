"""Ask a model on an Ollama server, such as Qwen on the local network, for an answer in the shape
of a JSON Schema (structured_answers.StructuredAnswerClient).

Two differences from the Claude API are handled here:

- Ollama uses the schema only to restrict what the model can write; the model never reads it.
  The Claude API also shows it to the model. The field descriptions say what belongs in each
  field, so the schema is written in the prompt too.
- Ollama silently drops the start of a prompt that is too long, and the model then answers from
  what is left. Every request forbids that (truncate and shift), so the server refuses the
  prompt instead: PromptTooLongError.
"""

from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

from sunstone.structured_answers import ChatMessage, ModelReply, StopReason, TokenCounts

logger = logging.getLogger(__name__)

# A long answer on a home computer can take minutes, and the first call also loads the model.
REPLY_TIMEOUT_SECONDS = 900
LIST_TIMEOUT_SECONDS = 10  # a list of models needs no model, so it comes at once
PROMPT_TOO_LONG = "exceed_context_size_error"  # the error type in the server's refusal
SCHEMA_INSTRUCTIONS = (
    "Answer with one JSON object that follows this JSON Schema. Each field's description says "
    "what belongs in it."
)


class ModelServerError(Exception):
    """The model server could not be reached, or did not answer the request."""


class PromptTooLongError(Exception):
    """The prompt does not fit in the model's context, so the model was not asked."""


class OllamaAnswerClient:
    api_name = "the Ollama server"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        context_tokens: int,
        thinking: bool,
        temperature: float | None = None,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> None:
        """temperature is the model's own unless one is given; at 0 the model always takes its
        likeliest next word. opener is urllib.request.urlopen; tests pass a stand-in."""
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.context_tokens = context_tokens
        self.thinking = thinking
        self.temperature = temperature
        self._opener = opener

    def prepare(self) -> dict[str, Any]:
        """Load the model, so that the first answer's time does not include it, and return
        what identifies the model and the server."""
        server_version = self._send("version")["version"]
        models = {model["name"]: model for model in self._send("tags")["models"]}
        if self.model not in models:
            raise ValueError(
                f"The Ollama server at {self.base_url} has no model {self.model}. It has: "
                f"{', '.join(sorted(models)) or 'none'}."
            )
        started = time.monotonic()
        self._send(
            "generate",
            {"model": self.model, "options": {"num_ctx": self.context_tokens}, "stream": False},
        )
        logger.info(
            "Loaded %s on the Ollama server at %s in %.1f seconds.",
            self.model,
            self.base_url,
            time.monotonic() - started,
        )
        details = models[self.model].get("details", {})
        return {
            "model": self.model,
            "digest": models[self.model]["digest"],
            "quantization": details.get("quantization_level"),
            "parameter_size": details.get("parameter_size"),
            "context_tokens": self.context_tokens,
            "thinking": self.thinking,
            "temperature": self.temperature,  # None: the model's own
            "server": "Ollama",
            "server_version": server_version,
        }

    def installed_models(self) -> list[str]:
        """The names of the models on the server that can write an answer, in name order."""
        models = self._send("tags", timeout=LIST_TIMEOUT_SECONDS)["models"]
        return sorted(
            model["name"]
            for model in models
            # An older server does not say what a model can do, so its models are all listed.
            if "completion" in model.get("capabilities", ["completion"])
        )

    def ask(
        self,
        *,
        system_prompt: str,
        messages: Sequence[ChatMessage],
        schema: dict[str, Any],
        maximum_answer_tokens: int,
    ) -> ModelReply:
        prompt_with_schema = f"{system_prompt}\n\n{SCHEMA_INSTRUCTIONS}\n{json.dumps(schema)}"
        options = {"num_ctx": self.context_tokens, "num_predict": maximum_answer_tokens}
        if self.temperature is not None:
            options["temperature"] = self.temperature
        reply = self._send(
            "chat",
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": prompt_with_schema},
                    *({"role": message.role, "content": message.text} for message in messages),
                ],
                "format": schema,
                "think": self.thinking,
                "stream": False,
                "truncate": False,
                "shift": False,
                "options": options,
            },
        )
        cut_off = reply["done_reason"] == "length"
        return ModelReply(
            text=reply["message"]["content"],
            model=reply["model"],
            stop_reason=StopReason.CUT_OFF if cut_off else StopReason.FINISHED,
            tokens=TokenCounts(
                input=reply.get("prompt_eval_count"),
                cache_write=None,  # Ollama does not report its cache
                cache_read=None,
                output=reply.get("eval_count"),
            ),
            raw_reply=reply,
        )

    def _send(
        self,
        operation: str,
        body: dict[str, Any] | None = None,
        timeout: float = REPLY_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        """Call one operation of the server's API: a POST when there is a body, else a GET."""
        url = f"{self.base_url}/api/{operation}"
        request = urllib.request.Request(
            url,
            data=None if body is None else json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with self._opener(request, timeout=timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", errors="replace")
            if PROMPT_TOO_LONG in detail:
                raise PromptTooLongError(
                    f"The prompt does not fit in {self.model}'s context of "
                    f"{self.context_tokens} tokens: {detail}"
                ) from err
            raise ModelServerError(f"{url} answered with HTTP {err.code}: {detail}") from err
        except (OSError, http.client.HTTPException, json.JSONDecodeError) as err:
            raise ModelServerError(f"{url} did not answer: {err!r}") from err
