"""The reviewed answer editor's page, run on copies of a case with Streamlit's AppTest; no
browser. What is saved and which rules are checked is tested in test_reviewed_answer_file.py."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("anthropic")

import streamlit as st  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

from sunstone import config, extraction_models  # noqa: E402
from sunstone.config import REPO_ROOT  # noqa: E402
from sunstone.contract_evaluation import answer_draft  # noqa: E402
from sunstone.contract_evaluation.reviewed_answer_file import start_answer  # noqa: E402
from sunstone.extraction_models import (  # noqa: E402
    AvailableModels,
    DraftingModel,
    ModelHost,
)
from sunstone.ollama_client import ModelServerError  # noqa: E402
from sunstone.structured_answers import ModelReply, StopReason, TokenCounts  # noqa: E402

EDITOR_FOLDER = REPO_ROOT / "src" / "workloads" / "reviewed_answer_editor"
SAMPLE_CASE = REPO_ROOT / "evals" / "contract_extraction" / "CASE-001-seat-pricing"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the sample case, in a cases folder that the editor is started on."""
    copy = tmp_path / "cases" / "CASE-001-seats"
    shutil.copytree(SAMPLE_CASE, copy)
    (copy / "case.toml").write_text(
        'id = "CASE-001"\ntitle = "Seats"\nwhat_it_tests = "Prices."\nsource = "Fictional."\n'
        'packet_files = ["order_form.md"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["editor", "--cases", str(copy.parent)])
    monkeypatch.setenv("SUNSTONE_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("SUNSTONE_PROVENANCE_EVENTS_PATH", str(tmp_path / "events.jsonl"))
    st.cache_data.clear()  # the models found for another test
    monkeypatch.syspath_prepend(str(EDITOR_FOLDER))
    return copy


def run_editor() -> AppTest:
    app = AppTest.from_file(str(EDITOR_FOLDER / "reviewed_answer_editor.py"), default_timeout=30)
    app.run()
    assert not app.exception
    return app


def saved_answer(folder: Path) -> dict:
    return json.loads((folder / "expected_extraction.json").read_bytes())


def field(app: AppTest, label: str, kind: str = "text_input"):
    (found,) = [widget for widget in app.get(kind) if widget.label == label]
    return found


def click(app: AppTest, label: str) -> None:
    """Click the button with this label. An open window's buttons come after the page's."""
    [*_, button] = [button for button in app.button if button.label.endswith(label)]
    button.click().run()
    assert not app.exception


def page_text(app: AppTest) -> str:
    return "\n".join(element.value for element in [*app.markdown, *app.text, *app.error])


def captions(app: AppTest) -> str:
    return "\n".join(caption.value for caption in app.caption)


def statuses(app: AppTest) -> str:
    return "\n".join(element.proto.body for element in app.get("html"))


def test_every_field_shows_what_the_file_says(folder: Path):
    app = run_editor()
    answer = saved_answer(folder)
    assert field(app, "Vendor").value == answer["service_provider_name"]
    for index, price in enumerate(answer["price_terms"], start=1):
        assert field(app, f"Service, price {index}").value == price["service_name"]
        assert field(app, f"Amount, price {index}").value == price["amount"]
        assert field(app, f"Quantity, price {index}").value == (price["quantity"] or "")
    assert field(app, "Due (days), billing term 1").value == "30"


def test_leaving_a_field_saves_it_to_the_file(folder: Path):
    app = run_editor()
    field(app, "Unit, price 1").input("seat  per month ").run()
    assert not app.exception
    assert saved_answer(folder)["price_terms"][0]["pricing_unit"] == "seat per month"
    assert field(app, "Unit, price 1").value == "seat per month"


def test_an_edit_that_breaks_a_rule_opens_the_window_and_restores_the_field(folder: Path):
    before = (folder / "expected_extraction.json").read_bytes()
    app = run_editor()
    field(app, "Amount, price 1").input("45.00").run()
    assert not app.exception
    assert "must be written in the quotes" in page_text(app)
    assert "The amount is 45.00, but the quotes for this price only contain" in page_text(app)
    assert field(app, "Amount, price 1").value == "40.00"
    assert (folder / "expected_extraction.json").read_bytes() == before


def test_an_amount_and_its_quote_can_be_changed_together(folder: Path):
    app = run_editor()
    field(app, "Amount, price 1").input("60.00").run()
    click(app, "Change fields together")
    developer = saved_answer(folder)["price_terms"][1]
    assert field(app, "Amount").value == "60.00"  # it starts from the refused edit
    field(app, "Quantity").input("2")
    quotes = [area for area in app.text_area if "-together-" in area.key]
    quotes[0].input(developer["evidence"][0]["quote"])
    click(app, "Save")
    price = saved_answer(folder)["price_terms"][0]
    assert (price["amount"], price["quantity"]) == ("60.00", "2")
    assert price["evidence"] == developer["evidence"]


def test_a_price_can_be_given_its_own_dates_and_they_can_be_cleared(folder: Path):
    app = run_editor()  # the first price is the chosen one
    assert field(app, "Price ends", "date_input").value is None  # the file has no such field

    field(app, "Price ends", "date_input").set_value(date(2026, 9, 30)).run()
    assert not app.exception
    price = saved_answer(folder)["price_terms"][0]
    assert (price.get("first_day"), price["last_day"]) == (None, "2026-09-30")

    field(app, "Price starts", "date_input").set_value(date(2026, 10, 1)).run()
    assert "The last day of a price must be on or after its first day" in page_text(app)
    assert field(app, "Price starts", "date_input").value is None

    field(app, "Price ends", "date_input").set_value(None).run()
    assert saved_answer(folder)["price_terms"][0]["last_day"] is None


def test_a_price_can_be_added_and_removed(folder: Path):
    before = (folder / "expected_extraction.json").read_bytes()
    app = run_editor()
    next(button for button in app.button if button.help == "Add a price").click().run()
    field(app, "Service").input("Extra seats")
    field(app, "Amount").input("40.00")
    [*_, currency] = [widget for widget in app.text_input if widget.label == "Currency"]
    currency.input("USD")
    field(app, "Unit").input("user per month")
    quote = saved_answer(folder)["price_terms"][0]["evidence"][0]["quote"]
    next(area for area in app.text_area if "-together-" in area.key).input(quote)
    click(app, "Save")
    added = saved_answer(folder)["price_terms"][-1]
    assert (added["service_name"], added["quantity"]) == ("Extra seats", None)

    click(app, "Remove price")  # the new price is the chosen one
    assert (folder / "expected_extraction.json").read_bytes() == before


def test_a_file_changed_by_another_program_is_read_again(folder: Path):
    app = run_editor()
    path = folder / "expected_extraction.json"
    path.write_bytes(path.read_bytes().replace(b"Example AI Vendor", b"Another Vendor"))
    field(app, "Unit, price 1").input("seat").run()
    assert "changed by another program" in app.warning[0].value
    assert field(app, "Vendor").value.startswith("Another Vendor")
    assert field(app, "Unit, price 1").value == "user per month"
    assert saved_answer(folder)["price_terms"][0]["pricing_unit"] == "user per month"


def test_a_case_can_be_marked_reviewed_with_accepted_wordings(folder: Path):
    app = run_editor()
    wordings = field(app, "Accepted wordings for 1M tokens", "multiselect")
    wordings.set_value(["million tokens"]).run()
    assert not app.exception
    field(app, "Reviewer's name").input("Pat").run()
    click(app, "Mark as reviewed")
    text = (folder / "case.toml").read_text(encoding="utf-8")
    assert 'reviewed_by = "Pat"' in text
    assert 'reviewed = "1M tokens"\naccepted = ["million tokens"]' in text


def test_a_case_that_cannot_be_opened_says_why_and_others_still_open(folder: Path):
    broken = folder.with_name("CASE-000-broken")
    shutil.copytree(folder, broken)
    app = run_editor()
    assert "its id is CASE-001" in page_text(app)
    app.selectbox(key="folder_name").select("CASE-001-seats").run()
    assert not app.exception
    assert field(app, "Vendor").value


OPUS = DraftingModel("claude-opus-5-6", ModelHost.CLAUDE_API)
QWEN = DraftingModel("qwen3.5:9b", ModelHost.OLLAMA, is_measured=True)


@pytest.fixture
def drafted_by(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Offers two models, and stands in for the model chosen: it answers with the sample case's
    facts. Returns the names of the models asked."""
    asked = []
    facts = (SAMPLE_CASE / "expected_extraction.json").read_text(encoding="utf-8")

    class StandInModel:
        api_name = "a stand-in"

        def __init__(self, model: str) -> None:
            self.model = model

        def ask(self, **question) -> ModelReply:
            asked.append(self.model)
            return ModelReply(facts, self.model, StopReason.FINISHED, TokenCounts(1, 0, 0, 1), {})

    settings = SimpleNamespace(
        claude_model="claude-haiku-5-5",
        qwen_model=QWEN.name,
        qwen_base_url="http://ollama.test",
        qwen_context_tokens=1000,
        qwen_thinking=False,
    )
    monkeypatch.setattr(config, "load_contract_evaluation_settings", lambda: settings)
    monkeypatch.setattr(
        extraction_models, "available_models", lambda *_: AvailableModels((OPUS, QWEN), ())
    )
    monkeypatch.setattr(
        extraction_models, "model_client", lambda model, settings: StandInModel(model.name)
    )
    return asked


def test_the_chosen_model_drafts_the_answer(folder: Path, drafted_by: list[str]):
    (folder / "expected_extraction.json").unlink()
    app = run_editor()
    assert "has no reviewed answer yet" in page_text(app)
    assert not (folder / "expected_extraction.json").exists()  # only a button makes one

    field(app, "Model", "selectbox").select(QWEN.name).run()
    assert "one of the two models you evaluate" in captions(app)
    click(app, "Draft the answer")

    assert drafted_by == ["qwen3.5:9b"]
    answer = saved_answer(folder)
    assert field(app, "Vendor").value == answer["service_provider_name"]
    assert field(app, "Amount, price 1").value == "40.00"
    assert "Drafted by qwen3.5:9b" in statuses(app)
    assert "Not reviewed" in statuses(app)


def test_the_chosen_fact_says_which_line_it_was_read_from(folder: Path):
    app = run_editor()
    lines = (folder / "order_form.md").read_text(encoding="utf-8").splitlines()
    quote = saved_answer(folder)["price_terms"][0]["evidence"][0]["quote"]
    assert f"Line {lines.index(quote) + 1}" in captions(app)


def test_a_blank_answer_can_still_be_drafted(folder: Path, drafted_by: list[str]):
    (folder / "expected_extraction.json").unlink()
    start_answer(folder)
    app = run_editor()

    click(app, "Draft the answer")

    assert drafted_by == ["claude-opus-5-6"]
    assert field(app, "Amount, price 1").value == "40.00"
    assert "Line " in captions(app)  # the first price is open, with where it was read from
    assert not [button for button in app.button if button.label == "Draft the answer"]


def test_a_draft_that_fails_says_why_and_can_be_tried_again(
    folder: Path, drafted_by: list[str], monkeypatch: pytest.MonkeyPatch
):
    (folder / "expected_extraction.json").unlink()

    def fails(*arguments):
        raise ModelServerError("the server did not answer")

    monkeypatch.setattr(answer_draft, "draft_answer", fails)
    app = run_editor()
    click(app, "Draft the answer")

    assert "the server did not answer" in page_text(app)
    assert not (folder / "expected_extraction.json").exists()
    (button,) = [button for button in app.button if button.label == "Draft the answer"]
    assert not button.disabled


def test_an_answer_can_be_filled_in_by_hand(folder: Path, drafted_by: list[str]):
    (folder / "expected_extraction.json").unlink()
    app = run_editor()

    click(app, "Fill it in by hand")
    assert saved_answer(folder)["price_terms"] == []
    field(app, "Vendor").input("Example AI Vendor").run()
    assert not app.exception
    assert saved_answer(folder)["service_provider_name"] == "Example AI Vendor"
    assert drafted_by == []


def test_a_case_with_no_answer_and_no_contract_says_what_is_missing(folder: Path):
    (folder / "expected_extraction.json").unlink()
    (folder / "order_form.md").unlink()
    assert "it has no order_form.md" in page_text(run_editor())


def test_the_contract_highlights_a_quote_across_a_table_row(folder: Path):
    from workloads.contract_review.contract_pane import page_html

    page = "# Fees\n\n| Seats | Price |\n|---|---|\n| Standard | $40 <each> |\n\nThe end."
    shown = page_html(page, ["| Standard | $40 <each> |"])
    assert shown == (
        "<h2>Fees</h2><table><tr><td>Seats</td><td>Price</td></tr>"
        "<tr><td><mark>Standard</mark></td><td><mark>$40 &lt;each&gt;</mark></td></tr></table>"
        "<p>The end.</p>"
    )
