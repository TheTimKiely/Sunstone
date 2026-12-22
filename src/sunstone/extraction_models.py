"""The models that can draft a contract's facts now: the Claude API's, and those on an Ollama
server. A person corrects and approves what a model drafts."""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum

import anthropic

from sunstone.config import OllamaServer
from sunstone.ollama_client import ModelServerError, OllamaAnswerClient, PromptTooLongError
from sunstone.structured_answers import (
    AnswerCutOffError,
    AnswerDeclinedError,
    AnswerRefusedError,
    ClaudeAnswerClient,
    StructuredAnswerClient,
)

logger = logging.getLogger(__name__)

LIST_MODELS_TIMEOUT_SECONDS = 15
# The ways a model can fail to give a draft, for the page to explain.
DRAFTING_ERRORS = (
    AnswerRefusedError,
    AnswerCutOffError,
    AnswerDeclinedError,
    PromptTooLongError,
    ModelServerError,
    anthropic.AnthropicError,
)


class ModelHost(StrEnum):
    """Where a model runs. The values are the providers' names in the provenance log."""

    CLAUDE_API = "anthropic"
    OLLAMA = "ollama"


@dataclass(frozen=True)
class DraftingModel:
    """A model that can draft an answer."""

    name: str
    host: ModelHost
    is_measured: bool = False  # `sunstone contract evaluate` measures this model


@dataclass(frozen=True)
class AvailableModels:
    models: tuple[DraftingModel, ...]
    problems: tuple[str, ...]  # why a server's models are not among them


def available_models(
    ollama_server: OllamaServer | None, measured_models: Collection[str] = ()
) -> AvailableModels:
    """The models the Claude API and the Ollama server have now, the Claude API's first. Asking
    for the lists is free. A server that does not answer is a problem to show, and the other
    server's models can still be used. measured_models are the ones an evaluation measures."""
    names: list[tuple[str, ModelHost]] = []
    problems = []
    try:
        claude = anthropic.Anthropic(timeout=LIST_MODELS_TIMEOUT_SECONDS, max_retries=1)
        names += [
            (model.id, ModelHost.CLAUDE_API)
            for model in claude.models.list(limit=100)
            if model.capabilities and model.capabilities.structured_outputs.supported
        ]
    except (anthropic.AnthropicError, TypeError) as error:  # TypeError: there is no API key
        logger.warning("Could not list the Claude API's models.", exc_info=True)
        problems.append(f"The Claude API's models could not be listed: {error}")
    if ollama_server:
        server = OllamaAnswerClient(
            ollama_server.base_url, model="", context_tokens=0, thinking=False
        )
        try:
            names += [(name, ModelHost.OLLAMA) for name in server.installed_models()]
        except ModelServerError as error:
            logger.warning("Could not list the Ollama server's models.", exc_info=True)
            problems.append(f"The Ollama server's models could not be listed: {error}")
    models = tuple(DraftingModel(name, host, name in measured_models) for name, host in names)
    logger.info("Found %d model(s) that can draft an answer.", len(models))
    return AvailableModels(models, tuple(problems))


def model_client(
    model: DraftingModel, ollama_server: OllamaServer | None
) -> StructuredAnswerClient:
    """The client that asks this model: Claude as `sunstone contract extract` asks it, and a
    model on the Ollama server with the context and thinking set in config.toml."""
    if model.host is ModelHost.CLAUDE_API:
        return ClaudeAnswerClient(anthropic.Anthropic(), model.name)
    if ollama_server is None:
        raise ModelServerError(
            f"No Ollama server is set in config.toml, so {model.name} can't run"
        )
    return OllamaAnswerClient(
        ollama_server.base_url,
        model.name,
        context_tokens=ollama_server.context_tokens,
        thinking=ollama_server.thinking,
    )
