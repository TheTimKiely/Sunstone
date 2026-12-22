"""The dashboard's Contracts page, on a disposable database with one bill and no operations data.
No model is called: a stand-in answers with the fictional order form's facts.

Set SUNSTONE_TEST_DATABASE_URL to an admin connection whose role may create databases.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("anthropic")
pytest.importorskip("pypdf")
pytest.importorskip("streamlit")
import streamlit as st  # noqa: E402
from psycopg import sql  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402
from sample_contract_packet import (  # noqa: E402
    AMENDMENT,
    ORDER_FORM,
    amended_facts,
    order_form_facts,
)
from streamlit.testing.v1 import AppTest  # noqa: E402

from sunstone import extraction_models  # noqa: E402
from sunstone.config import REPO_ROOT, Settings  # noqa: E402
from sunstone.db import initialize_database  # noqa: E402
from sunstone.extraction_models import AvailableModels, DraftingModel, ModelHost  # noqa: E402
from sunstone.ollama_client import ModelServerError  # noqa: E402
from sunstone.structured_answers import ModelReply, StopReason, TokenCounts  # noqa: E402

DASHBOARD = REPO_ROOT / "src" / "workloads" / "metrics_dashboard"
sys.path.insert(0, str(DASHBOARD))

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

CLAUDE = DraftingModel("claude-opus-5-6", ModelHost.CLAUDE_API)
QWEN = DraftingModel("qwen3.5:9b", ModelHost.OLLAMA)
ORDER_FORM_UPLOAD = (ORDER_FORM.name, ORDER_FORM.read_bytes(), "text/markdown")
AMENDMENT_UPLOAD = (AMENDMENT.name, AMENDMENT.read_bytes(), "text/markdown")
VENDOR = "Example AI Vendor, Inc."


@pytest.fixture(scope="module")
def database_url():
    admin_dsn = os.environ["SUNSTONE_TEST_DATABASE_URL"]
    name = "sunstone_test_" + uuid4().hex
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            url = make_conninfo(admin_dsn, dbname=name)
            initialize_database(Settings(database_url=url, sql_dir=REPO_ROOT / "sql"))
            with psycopg.connect(url) as conn:
                conn.execute(
                    "INSERT INTO sunstone.dim_use_case (use_case_id, name) VALUES ('UC-T', 'Test')"
                )
                conn.execute(
                    "INSERT INTO sunstone.fact_cost (cost_id, use_case_id, charge_period_start, "
                    "charge_period_end, billing_period_start, billing_period_end, provider_name, "
                    "service_name, service_category, charge_category, billing_currency, "
                    "billed_cost, effective_cost, source_system, source_record_id) VALUES ('C-1', "
                    "'UC-T', '2026-11-01Z', '2026-11-02Z', '2026-11-01Z', '2026-12-01Z', "
                    "'Example AI Vendor', 'Model API', 'AI and Machine Learning', 'Usage', 'USD', "
                    "10, 10, 'test', '1')"
                )
            yield url
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The model every reading asks. Set .answer to facts, or to an error to raise."""
    stand_in = SimpleNamespace(answer=order_form_facts(), models=(CLAUDE, QWEN), asked=[])

    class StandInModel:
        api_name = "a stand-in"

        def __init__(self, name: str) -> None:
            self.model = name

        def ask(self, **_) -> ModelReply:
            stand_in.asked.append(self.model)
            if isinstance(stand_in.answer, Exception):
                raise stand_in.answer
            return ModelReply(
                json.dumps(stand_in.answer),
                self.model,
                StopReason.FINISHED,
                TokenCounts(1000, 0, 0, 200),
                {},
            )

    monkeypatch.setattr(
        extraction_models, "available_models", lambda server: AvailableModels(stand_in.models, ())
    )
    monkeypatch.setattr(
        extraction_models, "model_client", lambda chosen, server: StandInModel(chosen.name)
    )
    return stand_in


@pytest.fixture
def page(database_url, model, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Opens the Contracts page on a database with no contracts."""
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("SUNSTONE_RAW_DATA_DIR", str(tmp_path / "raw"))
    with psycopg.connect(database_url) as conn:
        conn.execute("TRUNCATE sunstone.vendor_contract CASCADE")
    st.cache_data.clear()
    st.cache_resource.clear()

    def open_page() -> AppTest:
        app = AppTest.from_file(str(DASHBOARD / "ai_value_dashboard.py"), default_timeout=60).run()
        app.switch_page("app_pages/contracts.py").run()
        return checked(app)

    yield open_page
    st.cache_data.clear()
    st.cache_resource.clear()


def checked(app: AppTest) -> AppTest:
    assert not app.exception, [exception.value for exception in app.exception]
    return app


def click(app: AppTest, label: str, index: int = 0) -> AppTest:
    buttons = [button for button in app.button if button.label == label]
    assert buttons, f"no button {label!r} among {[button.label for button in app.button]}"
    return checked(buttons[index].click().run())


def text_of(app: AppTest) -> str:
    kinds = (app.markdown, app.text, app.caption, app.warning, app.error, app.subheader)
    return "\n".join(str(element.value) for kind in kinds for element in kind)


def field(app: AppTest, label: str, kind: str = "text_input"):
    (found,) = [widget for widget in getattr(app, kind) if widget.label == label]
    return found


def add(app: AppTest, *files, button: str = "Add contract") -> AppTest:
    chooser = "The contract's files" if button == "Add contract" else "Files that change"
    (uploader,) = [each for each in app.file_uploader if each.label.startswith(chooser)]
    checked(uploader.set_value(list(files)).run())
    return click(app, button)


def approve(app: AppTest, name: str = "Test Reviewer") -> AppTest:
    field(app, "Your name").set_value(name).run()
    return click(app, "Approve")


@pytest.fixture
def approved(page) -> AppTest:
    """The order form added, read and approved."""
    app = add(page(), ORDER_FORM_UPLOAD)
    click(app, "Read the contract")
    return approve(app)


def test_the_page_works_for_a_company_with_only_bills(page):
    app = page()

    assert "There are no contracts here yet" in text_of(app)
    assert not app.info  # the pages that need operations data say so in an info box


def test_a_contract_is_added_read_corrected_and_approved(page, model):
    app = add(page(), ORDER_FORM_UPLOAD)
    assert "Not read yet: order_form.md" in text_of(app)
    chosen = field(app, "Model", "selectbox")
    assert chosen.options[0] == "claude-opus-5-6 (sends the contract to the Claude API)"
    chosen.select(QWEN.name).run()
    click(app, "Read the contract")
    assert model.asked == [QWEN.name]
    assert "Read by qwen3.5:9b" in text_of(app)

    field(app, "Vendor").set_value("Example AI Vendor").run()
    checked(app)
    approve(app)

    assert "Approved by Test Reviewer on" in text_of(app)
    assert field(app, "Vendor").value == "Example AI Vendor"
    click(app, "All contracts")
    assert (
        "You have 1 approved contract. The next to end is Example AI Vendor, on 30 April 2027."
        in text_of(app)
        or "None of them ends in the future" in text_of(app)  # after April 2027
    )
    assert "Approved" in text_of(app)


def test_an_approved_contract_can_only_be_read_until_it_is_changed(approved):
    assert all(widget.disabled for widget in approved.date_input)
    assert field(approved, "Amount, price 1").disabled
    assert "Approve" not in [button.label for button in approved.button]

    click(approved, "Change")

    assert not field(approved, "Amount, price 1").disabled
    assert "It stays in force until you approve the changes below" in text_of(approved)


def test_the_same_files_open_the_contract_there_is(approved):
    click(approved, "All contracts")

    add(approved, ORDER_FORM_UPLOAD)

    assert "You already have this contract" in text_of(approved)
    assert "Approved by Test Reviewer" in text_of(approved)


def test_a_file_without_text_is_refused_with_the_reason(page):
    app = add(page(), ("scan.md", b"  ", "text/markdown"))

    assert "has no text" in text_of(app)
    assert "There are no contracts here yet" in text_of(app)


def test_a_reading_that_fails_says_why_and_can_be_tried_again(page, model):
    model.answer = ModelServerError("the server is off")
    app = add(page(), ORDER_FORM_UPLOAD)
    click(app, "Read the contract")
    assert "did not read the contract. Nothing was saved." in text_of(app)
    assert "the server is off" in text_of(app)

    model.answer = order_form_facts()
    click(app, "Read the contract")

    assert field(app, "Vendor").value == VENDOR


def test_an_edit_that_breaks_a_rule_is_explained_and_not_saved(page):
    app = add(page(), ORDER_FORM_UPLOAD)
    click(app, "Read the contract")

    checked(field(app, "Amount, price 1").set_value("41.00").run())

    assert "The amount is 41.00" in text_of(app)
    assert field(app, "Amount, price 1").value == "40.00"


def test_an_amendment_is_added_and_its_overlapping_price_explained(approved, model):
    add(approved, AMENDMENT_UPLOAD, button="Add to this contract")
    assert "Not read yet: amendment_1.md" in text_of(approved)
    model.answer = amended_facts(old_price_last_day=None)
    click(approved, "Read the contract")

    approve(approved)
    assert "This can't be approved yet." in text_of(approved)
    assert "from 1 October 2026 to 30 April 2027" in text_of(approved)

    model.answer = amended_facts()
    click(approved, "Read it again")
    click(approved, "Read the contract")
    approve(approved)
    assert "This can't be approved yet." not in text_of(approved)
    assert "It stays in force" not in text_of(approved)
    assert len([w for w in approved.text_input if w.label.startswith("Amount, price")]) == 9


def test_a_new_service_name_is_asked_about(approved, model):
    add(approved, AMENDMENT_UPLOAD, button="Add to this contract")
    model.answer = amended_facts()
    model.answer["price_terms"][-1]["service_name"] = "Large model output"
    click(approved, "Read the contract")
    approve(approved)
    assert "has not used these names before" in text_of(approved)

    choice = field(approved, "Large model output", "selectbox")
    assert "Yes, it is Model API - Large model, output tokens" in choice.options
    choice.select_index(choice.options.index("Yes, it is Model API - Large model, output tokens"))
    checked(approved.run())
    click(approved, "Approve")

    assert "has not used these names before" not in text_of(approved)
    assert "It stays in force" not in text_of(approved)


def test_a_pop_up_is_closed_after_its_action(approved):
    def pop_ups() -> set[str]:
        return {pop_up.proto.popover.id for pop_up in approved.get("popover")}

    before = pop_ups()

    add(approved, AMENDMENT_UPLOAD, button="Add to this contract")

    assert before and pop_ups() and not before & pop_ups()  # none carries over, so none is open


def test_a_name_already_answered_is_not_asked_about_again(approved, model):
    add(approved, AMENDMENT_UPLOAD, button="Add to this contract")
    model.answer = amended_facts(old_price_last_day=None)
    model.answer["price_terms"][-1]["service_name"] = "Large model output"
    click(approved, "Read the contract")
    approve(approved)
    choice = field(approved, "Large model output", "selectbox")
    choice.select_index(choice.options.index("Yes, it is Model API - Large model, output tokens"))
    checked(approved.run())
    click(approved, "Approve")
    assert "would both apply" in text_of(approved)

    model.answer["price_terms"] = amended_facts()["price_terms"]
    model.answer["price_terms"][-1]["service_name"] = "Large model output"
    click(approved, "Read it again")
    click(approved, "Read the contract")
    click(approved, "Approve")

    assert "has not used these names before" not in text_of(approved)
    assert "It stays in force" not in text_of(approved)


def test_an_edit_made_elsewhere_is_not_overwritten(page, database_url):
    app = add(page(), ORDER_FORM_UPLOAD)
    click(app, "Read the contract")
    with psycopg.connect(database_url) as conn:
        conn.execute(
            "UPDATE sunstone.contract_facts SET revision = revision + 1, "
            "facts = jsonb_set(facts, '{service_provider_name}', '\"Changed elsewhere\"')"
        )

    checked(field(app, "Vendor").set_value("Mine").run())

    assert "Someone else changed this contract" in text_of(app)
    assert field(app, "Vendor").value == "Changed elsewhere"


def test_a_wrong_file_can_be_removed_before_it_is_approved(page):
    app = add(page(), ORDER_FORM_UPLOAD)

    click(app, "Remove")

    assert "There are no contracts here yet" in text_of(app)


def test_changes_can_be_discarded(approved):
    click(approved, "Change")

    click(approved, "Discard changes")

    assert field(approved, "Amount, price 1").disabled
    assert "Remove" not in [button.label for button in approved.button]


def test_with_no_model_the_page_says_what_to_set_up(page, model):
    model.models = ()

    app = add(page(), ORDER_FORM_UPLOAD)

    assert "ANTHROPIC_API_KEY" in text_of(app) and "[contract_reading]" in text_of(app)
