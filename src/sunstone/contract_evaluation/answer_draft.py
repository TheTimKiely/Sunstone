"""A model's first draft of a case's reviewed answer, for a person to correct and approve.

The reviewed answer editor (src/workloads/reviewed_answer_editor/) offers the models that the
Claude API and the Ollama server have now (available_models), and runs the chosen one through the
production extraction, contract_extraction.extract_contract (draft_answer). So a draft obeys the
ontology's rules, and every quote in it is in the contract.

Two files are saved in the case's folder:

- expected_extraction.json, the answer. It counts for nothing until a person marks it as
  reviewed: until then the case is skipped by every evaluation.
- answer_draft.json (AnswerDraft): the model, the line of the contract each quote was found on,
  and the draft as the model wrote it. It is not changed when the answer is corrected, so
  comparing the two shows what the person changed.

An answer with anything in it is never replaced.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import anthropic
from pydantic import BaseModel, ValidationError

from sunstone.config import ContractEvaluationSettings
from sunstone.contract_evaluation.cases import (
    DRAFT_FILE,
    REVIEWED_ANSWER_FILE,
    InvalidCaseError,
    packet_paths_of,
    problems_in,
)
from sunstone.contract_evaluation.recorded_model_calls import RecordedModelClient
from sunstone.contract_evaluation.reviewed_answer_file import (
    as_answer_file,
    check_can_be_filled_in,
    fill_in_answer,
    read_case_contract,
    replace_file,
)
from sunstone.contract_extraction import (
    ContractDocumentText,
    ContractExtractionRecord,
    extract_contract,
    lines_of_quote,
)
from sunstone.contract_ontology import ContractExtraction
from sunstone.ollama_client import ModelServerError, OllamaAnswerClient, PromptTooLongError
from sunstone.provenance import EVALUATION_SOURCE_SYSTEM, ProvenanceRun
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


class QuoteLocation(BaseModel):
    """Where in the contract a quote of the draft was found."""

    fact: str  # the fact it supports, such as price_terms[0] (Standard seats)
    document_file: str
    page: int
    # Lines of the page's text, counted from 1. A Markdown or text file is one page, so they are
    # the file's own lines. None: the quote has no words to look for.
    first_line: int | None
    last_line: int | None


class AnswerDraft(BaseModel):
    """What answer_draft.json holds."""

    model: str
    drafted_at_utc: datetime
    attempts: int
    ontology_version: str
    contract_sha256: dict[str, str]  # by file name
    provenance_run_id: str  # its events have the model calls and their tokens
    quote_locations: list[QuoteLocation]
    extraction: ContractExtraction  # as the model wrote it, before any correction


def available_models(settings: ContractEvaluationSettings) -> AvailableModels:
    """The models the Claude API and the Ollama server have now, the Claude API's first. Asking
    for the lists is free. A server that does not answer is a problem to show, and the other
    server's models can still be used."""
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
    server = OllamaAnswerClient(
        settings.qwen_base_url, settings.qwen_model, context_tokens=0, thinking=False
    )
    try:
        names += [(name, ModelHost.OLLAMA) for name in server.installed_models()]
    except ModelServerError as error:
        logger.warning("Could not list the Ollama server's models.", exc_info=True)
        problems.append(f"The Ollama server's models could not be listed: {error}")
    measured = (settings.claude_model, settings.qwen_model)
    models = tuple(DraftingModel(name, host, name in measured) for name, host in names)
    logger.info("Found %d model(s) that can draft an answer.", len(models))
    return AvailableModels(models, tuple(problems))


def model_client(
    model: DraftingModel, settings: ContractEvaluationSettings
) -> StructuredAnswerClient:
    """The client that asks this model: Claude as `sunstone contract extract` asks it, and a
    model on the Ollama server with the context and thinking set in config.toml."""
    if model.host is ModelHost.CLAUDE_API:
        return ClaudeAnswerClient(anthropic.Anthropic(), model.name)
    return OllamaAnswerClient(
        settings.qwen_base_url,
        model.name,
        context_tokens=settings.qwen_context_tokens,
        thinking=settings.qwen_thinking,
    )


def draft_answer(
    folder: Path,
    model: DraftingModel,
    client: StructuredAnswerClient,
    provenance_run: ProvenanceRun,
) -> AnswerDraft:
    """Extract the case's contract with the model, and save the result as an answer that is not
    reviewed.

    Raises CaseChangedError when the case has an answer with something in it: before the model is
    asked, or after, when it was written while the model was reading. Raises one of
    DRAFTING_ERRORS when the model gives no accepted extraction. Nothing is saved in either case.
    """
    check_can_be_filled_in(folder)
    description, documents = read_case_contract(folder)
    about_the_draft = {
        "SourceSystem": EVALUATION_SOURCE_SYSTEM,
        "Purpose": "draft reviewed answer",
        "CaseId": description.id,
        "ContractSha256": {each.document_file: each.sha256 for each in documents},
    }
    recorded = RecordedModelClient(client, provenance_run, provider=model.host.value)
    recorded.what_it_is_asked = about_the_draft
    logger.info("Drafting the answer of %s with %s.", folder, model.name)
    started = time.monotonic()
    error: Exception | None = None
    try:
        record = extract_contract(
            packet_paths_of(folder, description.packet_files), answer_client=recorded
        )
        draft = _draft_from(record, documents, provenance_run.run_id)
        check_can_be_filled_in(folder)  # again: the model may have taken minutes
        # The draft goes first, so there is never an answer without a record of its model.
        replace_file(folder / DRAFT_FILE, as_answer_file(_as_saved(draft)))
        fill_in_answer(folder, as_answer(draft.extraction))
    except Exception as err:
        error = err
        raise
    finally:
        provenance_run.record_event(
            event_type="transformation",
            provider="sunstone",
            source="; ".join(str(document.path) for document in documents),
            destination=str(folder / REVIEWED_ANSWER_FILE),
            status="success" if error is None else "failure",
            error_message=None if error is None else f"{type(error).__name__}: {error}",
            request_parameters=about_the_draft | {"Model": model.name},
            duration_seconds=time.monotonic() - started,
            inputs=recorded.take_event_ids(),
        )
    logger.info(
        "Saved the draft by %s in %s: %d fact(s) with %d quote(s), not reviewed.",
        draft.model,
        folder,
        len(list(draft.extraction.facts())),
        len(draft.quote_locations),
    )
    return draft


def read_draft(folder: Path) -> AnswerDraft | None:
    """The model's draft of the case's answer, or None when no model drafted it."""
    path = folder / DRAFT_FILE
    if not path.is_file():
        return None
    try:
        return AnswerDraft.model_validate_json(path.read_bytes())
    except ValidationError as error:
        raise InvalidCaseError(f"{DRAFT_FILE}: {problems_in(error)}") from error


def as_answer(extraction: ContractExtraction) -> dict[str, Any]:
    """An extraction as expected_extraction.json holds it. What Sunstone calculates from it, such
    as a unit price, is left out, because it is not in the contract."""
    return extraction.model_dump(mode="json", exclude_computed_fields=True)


def _as_saved(draft: AnswerDraft) -> dict[str, Any]:
    return draft.model_dump(mode="json", exclude_computed_fields=True)


def _draft_from(
    record: ContractExtractionRecord,
    documents: Sequence[ContractDocumentText],
    provenance_run_id: str,
) -> AnswerDraft:
    pages = {document.document_file: document.pages for document in documents}
    locations = []
    for fact, quote in record.extraction.evidence_quotes():
        lines = lines_of_quote(pages[quote.document_file][quote.page - 1], quote.quote)
        first_line, last_line = lines or (None, None)
        locations.append(
            QuoteLocation(
                fact=fact,
                document_file=quote.document_file,
                page=quote.page,
                first_line=first_line,
                last_line=last_line,
            )
        )
    return AnswerDraft(
        model=record.model,
        drafted_at_utc=record.extracted_at_utc,
        attempts=record.attempts,
        ontology_version=record.ontology_version,
        contract_sha256={each.document_file: each.sha256 for each in record.source_files},
        provenance_run_id=provenance_run_id,
        quote_locations=locations,
        extraction=record.extraction,
    )
