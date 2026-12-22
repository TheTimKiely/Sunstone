"""A model's first draft of a case's answer: made by the production extraction, saved with the
model and the lines it quoted, and never counted as reviewed. No model is called."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic")
anthropic = pytest.importorskip("anthropic")

from sample_contract_case import SAMPLE_CASE, copy_sample_case  # noqa: E402

from sunstone import extraction_models  # noqa: E402
from sunstone.config import OllamaServer  # noqa: E402
from sunstone.contract_evaluation.answer_draft import draft_answer, read_draft  # noqa: E402
from sunstone.contract_evaluation.cases import (  # noqa: E402
    InvalidCaseError,
    load_evaluation_case,
)
from sunstone.contract_evaluation.reviewed_answer_file import (  # noqa: E402
    CaseChangedError,
    is_blank_answer,
    mark_reviewed,
    open_case,
    save_answer,
    start_answer,
)
from sunstone.contract_extraction import lines_of_quote  # noqa: E402
from sunstone.contract_fact_rules import with_value  # noqa: E402
from sunstone.extraction_models import (  # noqa: E402
    DraftingModel,
    ModelHost,
    available_models,
)
from sunstone.ollama_client import ModelServerError  # noqa: E402
from sunstone.provenance import ProvenanceRun, read_provenance_events  # noqa: E402
from sunstone.structured_answers import (  # noqa: E402
    AnswerRefusedError,
    ModelReply,
    StopReason,
    TokenCounts,
)

CLAUDE = DraftingModel("claude-opus-5-6", ModelHost.CLAUDE_API)


class StandInModel:
    """Answers every question with the same text, and counts the questions."""

    api_name = "a stand-in"
    model = CLAUDE.name

    def __init__(self, answer: dict) -> None:
        self.answer = answer
        self.calls = 0

    def ask(self, **question) -> ModelReply:
        self.calls += 1
        tokens = TokenCounts(input=100, cache_write=0, cache_read=0, output=50)
        return ModelReply(json.dumps(self.answer), self.model, StopReason.FINISHED, tokens, {})


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A case marked as reviewed whose answer was then deleted."""
    folder = copy_sample_case(tmp_path / "cases")
    (folder / "expected_extraction.json").unlink()
    return folder


@pytest.fixture
def facts() -> dict:
    """What the stand-in model extracts: the sample contract's facts."""
    facts = json.loads((SAMPLE_CASE / "expected_extraction.json").read_bytes())
    # A model is asked for every price's dates. The sample's answer was reviewed before that.
    for price in facts["price_terms"]:
        price |= {"first_day": None, "last_day": None}
    return facts


@pytest.fixture
def provenance_run(tmp_path: Path) -> ProvenanceRun:
    return ProvenanceRun.start(tmp_path / "events.jsonl")


def test_the_draft_fills_in_the_answer_and_leaves_it_unreviewed(folder, facts, provenance_run):
    draft_answer(folder, CLAUDE, StandInModel(facts), provenance_run)

    case = open_case(folder)
    assert case.answer == facts
    assert not case.is_reviewed
    with pytest.raises(InvalidCaseError, match="not been reviewed"):
        load_evaluation_case(folder)
    mark_reviewed(case, "Pat", date(2026, 12, 21))
    assert load_evaluation_case(folder).reviewed_by == "Pat"


def test_the_draft_keeps_the_model_and_the_line_of_every_quote(folder, facts, provenance_run):
    draft_answer(folder, CLAUDE, StandInModel(facts), provenance_run)

    draft = read_draft(folder)
    assert draft.model == "claude-opus-5-6"
    assert draft.provenance_run_id == provenance_run.run_id
    lines = (folder / "order_form.md").read_text(encoding="utf-8").splitlines()
    quotes = [quote.quote for _, quote in draft.extraction.evidence_quotes()]
    assert len(draft.quote_locations) == len(quotes) > 5
    seats = next(at for at in draft.quote_locations if at.fact.startswith("price_terms[0]"))
    assert seats.document_file == "order_form.md"
    # The first price is on the row of the table that has the standard seats.
    assert "Standard" in lines[seats.first_line - 1] and "$40.00" in lines[seats.first_line - 1]


def test_the_original_draft_is_kept_when_the_answer_is_corrected(folder, facts, provenance_run):
    draft_answer(folder, CLAUDE, StandInModel(facts), provenance_run)
    case = open_case(folder)
    save_answer(case, with_value(case.answer, ("service_provider_name",), "Corrected"))

    original = facts["service_provider_name"]
    assert read_draft(folder).extraction.service_provider_name == original


def test_a_blank_answer_is_filled_in(folder, facts, provenance_run):
    start_answer(folder)
    assert is_blank_answer(folder)

    draft_answer(folder, CLAUDE, StandInModel(facts), provenance_run)

    assert open_case(folder).answer == facts


def test_an_answer_with_anything_in_it_is_kept_and_no_model_is_called(
    folder, facts, provenance_run
):
    start_answer(folder)
    path = folder / "expected_extraction.json"
    path.write_text(path.read_text().replace('_name": ""', '_name": "Typed by hand"'))
    before = path.read_bytes()
    model = StandInModel(facts)

    with pytest.raises(CaseChangedError, match="already has an answer"):
        draft_answer(folder, CLAUDE, model, provenance_run)

    assert path.read_bytes() == before
    assert model.calls == 0
    assert read_draft(folder) is None


def test_an_answer_written_while_the_model_was_reading_is_kept(folder, facts, provenance_run):
    path = folder / "expected_extraction.json"

    class SlowModel(StandInModel):
        def ask(self, **question) -> ModelReply:
            path.write_text(json.dumps(facts | {"service_provider_name": "Typed by hand"}))
            return super().ask(**question)

    with pytest.raises(CaseChangedError):
        draft_answer(folder, CLAUDE, SlowModel(facts), provenance_run)

    assert json.loads(path.read_bytes())["service_provider_name"] == "Typed by hand"
    assert read_draft(folder) is None


def test_a_refused_draft_saves_nothing_and_is_recorded(folder, facts, provenance_run):
    facts["price_terms"][0]["evidence"][0]["quote"] = "words that are not in the contract $40.00"
    model = StandInModel(facts)

    with pytest.raises(AnswerRefusedError):
        draft_answer(folder, CLAUDE, model, provenance_run)

    assert model.calls == 3
    assert sorted(path.name for path in folder.iterdir()) == ["case.toml", "order_form.md"]
    *_, last = read_provenance_events(provenance_run.events_path)
    assert (last.event_type, last.status) == ("transformation", "failure")


def test_the_provenance_leads_from_the_answer_to_the_model_call(folder, facts, provenance_run):
    draft_answer(folder, CLAUDE, StandInModel(facts), provenance_run)

    call, draft = read_provenance_events(provenance_run.events_path)
    assert (call.event_type, call.provider) == ("api_request", "anthropic")
    assert draft.inputs == (call.event_id,)
    assert draft.destination.endswith("expected_extraction.json")
    assert draft.request_parameters["ContractSha256"].keys() == {"order_form.md"}
    assert facts["service_provider_name"] not in json.dumps([call.request_parameters])


def test_a_draft_file_is_never_sent_to_a_model(folder):
    toml = folder / "case.toml"
    toml.write_text(toml.read_text().replace('"order_form.md"', '"answer_draft.json"'))
    (folder / "answer_draft.json").write_text("{}")
    shutil.copyfile(folder / "order_form.md", folder / "expected_extraction.json")
    with pytest.raises(InvalidCaseError, match="would be sent to the model"):
        load_evaluation_case(folder)


@pytest.mark.parametrize(
    ("quote", "lines"),
    [
        ("Term: 12 months", (3, 3)),
        ("starts on signature and ends", (4, 5)),  # the quote runs over a line break
        ("| Seats | $40 |", (7, 7)),
        ("not there", None),
        ("|", None),
    ],
)
def test_a_quote_is_found_on_its_lines(quote, lines):
    page = "# Order\n\nTerm: 12 months\nIt starts on signature\nand ends a year later.\n\n| Seats | $40 |"
    assert lines_of_quote(page, quote) == lines


# --- the models to choose from ----------------------------------------------------------------


SERVER = OllamaServer("http://ollama.test", context_tokens=1000, thinking=False)
MEASURED = ("claude-haiku-5-5", "qwen3.5:9b")


def claude_model(name: str, can_follow_a_schema: bool = True) -> SimpleNamespace:
    supported = SimpleNamespace(supported=can_follow_a_schema)
    return SimpleNamespace(id=name, capabilities=SimpleNamespace(structured_outputs=supported))


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """What the Claude API and the Ollama server answer when asked for their models."""
    answers = SimpleNamespace(
        claude=[claude_model("claude-opus-5-6"), claude_model("claude-haiku-5-5")],
        ollama=["qwen3.5:9b"],
    )

    def answer(what):
        if isinstance(what, Exception):
            raise what
        return what

    monkeypatch.setattr(
        extraction_models.anthropic,
        "Anthropic",
        lambda **options: SimpleNamespace(
            models=SimpleNamespace(list=lambda **page: answer(answers.claude))
        ),
    )
    monkeypatch.setattr(
        extraction_models.OllamaAnswerClient,
        "installed_models",
        lambda self: answer(answers.ollama),
    )
    return answers


def test_the_models_are_the_ones_the_servers_have(servers):
    servers.claude.append(claude_model("claude-too-old", can_follow_a_schema=False))

    found = available_models(SERVER, MEASURED)

    assert [(model.name, model.host, model.is_measured) for model in found.models] == [
        ("claude-opus-5-6", ModelHost.CLAUDE_API, False),
        ("claude-haiku-5-5", ModelHost.CLAUDE_API, True),
        ("qwen3.5:9b", ModelHost.OLLAMA, True),
    ]
    assert found.problems == ()


def test_a_server_that_does_not_answer_is_named_and_the_other_is_still_offered(servers):
    servers.ollama = ModelServerError("http://ollama.test did not answer")

    found = available_models(SERVER, MEASURED)

    assert [model.name for model in found.models] == ["claude-opus-5-6", "claude-haiku-5-5"]
    (problem,) = found.problems
    assert "http://ollama.test did not answer" in problem


def test_without_an_ollama_server_only_claude_is_offered(servers):
    servers.ollama = AssertionError("there is no server to ask")

    found = available_models(None)

    assert [model.name for model in found.models] == ["claude-opus-5-6", "claude-haiku-5-5"]
    assert found.problems == ()
