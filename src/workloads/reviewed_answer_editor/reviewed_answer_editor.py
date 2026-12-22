"""Reviewed answer editor: read and edit a contract evaluation case's expected_extraction.json
beside the contract it was read from. A model you choose can write the first draft of an answer.

Run it with scripts/run_reviewed_answer_editor.bat, or:
    streamlit run src/workloads/reviewed_answer_editor/reviewed_answer_editor.py \
        --server.address=127.0.0.1 --server.port=8508 [-- --cases <folder of CASE-* folders>]

Each edit is saved to the file as soon as the field is left. An edit that breaks a rule is not
saved: a window says which rule and why. The facts and their editing are in
workloads.contract_review (facts_editor.py), shared with other pages. The rules and the saving are in
sunstone.contract_evaluation (answer_rules.py and reviewed_answer_file.py), and the drafting in
answer_draft.py. This file is the rest of the page, and style.css is how it looks.
"""

from __future__ import annotations

import argparse
import html
import logging
import sys
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

import streamlit as st
from streamlit.delta_generator import DeltaGenerator

from sunstone.config import REPO_ROOT, Settings, load_contract_evaluation_settings
from sunstone.contract_evaluation import answer_draft
from sunstone.contract_evaluation.answer_rules import broken_rules
from sunstone.contract_evaluation.cases import (
    CASE_FOLDER_PATTERN,
    CaseDescription,
    InvalidCaseError,
    read_case_description,
)
from sunstone.contract_evaluation.reviewed_answer_file import (
    CaseChangedError,
    OpenedCase,
    has_answer,
    is_blank_answer,
    mark_reviewed,
    open_case,
    read_case_contract,
    save_accepted_wordings,
    save_answer,
    start_answer,
)
from sunstone.contract_evaluation.scoring import AcceptedWording, normalized_wording
from sunstone.contract_extraction import ContractDocumentText
from sunstone.contract_fact_rules import RulesBrokenError
from sunstone.extraction_models import (
    DRAFTING_ERRORS,
    AvailableModels,
    DraftingModel,
    ModelHost,
    available_models,
    model_client,
)
from sunstone.logging_setup import configure_logging
from sunstone.provenance import ProvenanceRun
from sunstone.structured_answers import DEFAULT_MODEL
from workloads.contract_review.contract_pane import contract_html
from workloads.contract_review.facts_editor import (
    STYLE_SHEET,
    FactsEditor,
    RefusedEdit,
    show_broken_rules,
    show_section,
)

logger = logging.getLogger("reviewed_answer_editor")

APP_TITLE = "Reviewed answer editor"
DEFAULT_CASES_DIRECTORY = REPO_ROOT / "evals" / "contract_extraction"


state = st.session_state


# --------------------------------------------------------------------------------------------
# Saving
# --------------------------------------------------------------------------------------------


def save(change: Callable[[OpenedCase], OpenedCase]) -> bool:
    """Make a change to the open case, and remember when it was saved. False: another program
    changed its files, so nothing was saved. Raises RulesBrokenError when the change breaks a
    rule."""
    try:
        saved = change(state.case)
    except CaseChangedError as changed:
        state.notice = str(changed)
        state.case = None  # read it again
        facts_editor.show_saved_values()
        return False
    if saved is not state.case:
        state.case = saved
        state.saved_at = datetime.now()
        facts_editor.facts = saved.answer
    return True


def save_facts(new_answer: dict[str, Any]) -> bool:
    """Save an edit made in the facts editor."""
    return save(lambda case: save_answer(case, new_answer))


def review_marked(name_key: str) -> None:
    name = state[name_key]
    if not name.strip():
        state.notice = "Enter the reviewer's name to mark this case as reviewed."
        return
    state.reviewer = name
    try:
        save(lambda case: mark_reviewed(case, name, date.today()))
    except RulesBrokenError as refused:
        facts_editor.refused = RefusedEdit(refused.broken_rules, None, None)


def draft_requested(folder: Path, model: DraftingModel) -> None:
    state.draft_request = (folder, model)


def answer_started(folder: Path) -> None:
    try:
        start_answer(folder)
    except CaseChangedError as error:
        state.notice = str(error)


def wordings_edited(key: str, field: str, reviewed: str) -> None:
    wordings = [
        wording
        for wording in state.case.description.accepted_wordings
        if not is_wording_for(wording, field, reviewed)
    ]
    accepted = list(dict.fromkeys(text.strip() for text in state[key] if text.strip()))
    if accepted:
        wordings.append(
            AcceptedWording.model_validate(
                {"field": field, "reviewed": reviewed, "accepted": accepted}
            )
        )
    try:
        save(lambda case: save_accepted_wordings(case, wordings))
    except RulesBrokenError as refused:
        facts_editor.refused = RefusedEdit(refused.broken_rules, None, None)
        facts_editor.show_saved_values()


def is_wording_for(wording: AcceptedWording, field: str, reviewed: str) -> bool:
    return wording.field == field and normalized_wording(wording.reviewed) == normalized_wording(
        reviewed
    )


# --------------------------------------------------------------------------------------------
# The page
# --------------------------------------------------------------------------------------------


def show_heading(folders: dict[str, Path]) -> None:
    """The case, whether the last edit was saved, and its review."""
    with st.container(key="heading", horizontal=True, vertical_alignment="center", gap="small"):
        st.html("<h1>Reviewed answers</h1>", width="content")
        st.selectbox(
            "Test case",
            list(folders),
            format_func=lambda name: case_title(folders[name]),
            key="folder_name",
            label_visibility="collapsed",
            width=430,
        )
        case = state.case
        if case is None:
            return
        with st.container(
            horizontal=True,
            horizontal_alignment="right",
            vertical_alignment="center",
            gap="small",
        ):
            show_status(
                f"Saved {state.saved_at:%I:%M:%S %p}" if state.saved_at else "No changes yet"
            )
            if state.draft:
                show_status(f"Drafted by {state.draft.model}")
            if case.is_reviewed:
                reviewed = case.description
                show_status(
                    f"Reviewed by {reviewed.reviewed_by}, {reviewed.reviewed_on}", "reviewed"
                )
            else:
                show_status("Not reviewed", "not-reviewed")
                show_mark_as_reviewed()


def show_status(text: str, kind: str = "") -> None:
    st.html(f'<span class="status {kind}">{html.escape(text)}</span>', width="content")


def show_mark_as_reviewed() -> None:
    with st.popover("Mark as reviewed"):
        name_key = facts_editor.key_for("reviewer")
        if name_key not in state:
            state[name_key] = state.get("reviewer", "")
        st.text_input("Reviewer's name", key=name_key)
        st.caption(
            "Records your name and today's date in case.toml, so the evaluation uses this "
            "case. Editing the answer later clears it."
        )
        st.button(
            "Mark as reviewed",
            key=facts_editor.key_for("mark reviewed"),
            type="primary",
            on_click=review_marked,
            args=(name_key,),
        )


def case_title(folder: Path) -> str:
    try:
        description = read_case_description(folder)
    except InvalidCaseError:
        return folder.name  # the page says what is wrong when the case is chosen
    return f"{description.id}: {description.title}"


def show_accepted_wordings(case: OpenedCase) -> None:
    """Every name and unit in the answer, each with the other wordings the reviewer accepts."""
    answer = case.answer
    names = [
        ("service_provider_name", "Vendor", answer["service_provider_name"]),
        *(("applies_to", "Billing term", term["applies_to"]) for term in answer["billing_terms"]),
        *(("service_name", "Service", price["service_name"]) for price in answer["price_terms"]),
        *(("pricing_unit", "Unit", price["pricing_unit"]) for price in answer["price_terms"]),
    ]
    distinct = {
        (field, normalized_wording(text)): (label, text)
        for field, label, text in names
        if text.strip()  # a new answer's vendor is empty until it is filled in
    }
    saved = case.description.accepted_wordings
    _, facts = show_section("wordings", "Wordings", sum(len(each.accepted) for each in saved))
    with facts, st.expander(f"Accept other wordings for the {len(distinct)} names and units"):
        st.caption(
            "Other ways a model may word a name or unit and still be right. Type one and press "
            "Enter. These are saved in case.toml, not in the answer."
        )
        for (field, normalized), (label, text) in distinct.items():
            accepted = [
                each
                for wording in saved
                if is_wording_for(wording, field, text)
                for each in wording.accepted
            ]
            key = facts_editor.key_for("wordings", field, normalized)
            if key not in state:
                state[key] = accepted
            name, wordings = st.columns([4, 5], gap="small", vertical_alignment="center")
            name.text(f"{label}: {text}")
            wordings.multiselect(
                f"Accepted wordings for {text}",
                accepted,
                key=key,
                accept_new_options=True,
                placeholder="Add a wording",
                label_visibility="collapsed",
                on_change=wordings_edited,
                args=(key, field, text),
            )


@st.cache_data(ttl=60, show_spinner="Looking for models")
def models_to_draft_with() -> AvailableModels:
    """The models on the servers now. Kept for a minute, so that each click does not ask again."""
    try:
        settings = load_contract_evaluation_settings()
    except (FileNotFoundError, ValueError) as error:
        logger.warning("Could not read the models' settings.", exc_info=True)
        return AvailableModels((), (str(error),))
    return available_models(settings)


def show_draft_controls(folder: Path) -> tuple[DraftingModel, DeltaGenerator] | None:
    """The choice of a model and the button that has it draft the answer. Returns the model when
    a draft was asked for, and where to show that it is being made."""
    # Taken once, so a draft that is interrupted is not made, and paid for, a second time.
    request, state.draft_request = state.draft_request, None
    drafting = request is not None and request[0] == folder
    found = models_to_draft_with()
    for problem in found.problems:
        st.text(problem)
    if found.models:
        models = {model.name: model for model in found.models}
        names = list(models)
        name = st.selectbox(
            "Model",
            names,
            # The model that `sunstone contract extract` uses, unless another is chosen.
            index=names.index(DEFAULT_MODEL) if DEFAULT_MODEL in models else 0,
            format_func=lambda name: f"{name} ({where_it_runs(models[name])})",
            key="drafting_model",
            disabled=drafting,
        )
        model = models[name]
        st.button(
            "Draft the answer",
            type="primary",
            disabled=drafting,
            on_click=draft_requested,
            args=(folder, model),
        )
        st.caption(
            "The model reads the contract and fills in the answer, with a quote for each fact. "
            "Correct what is wrong, then mark it as reviewed. "
            + (
                "The Claude API charges your account for this."
                if model.host is ModelHost.CLAUDE_API
                else "This has no API cost, and can take several minutes."
            )
        )
        if model.is_measured:
            st.caption(
                f":material/warning: {name} is one of the two models you evaluate. A mistake of "
                "its own that you miss here would later count as a right answer."
            )
    progress = st.empty()
    return (request[1], progress) if drafting else None


def where_it_runs(model: DraftingModel) -> str:
    return "Claude API" if model.host is ModelHost.CLAUDE_API else "your Ollama server"


def make_draft(folder: Path, model: DraftingModel, progress: DeltaGenerator) -> None:
    """Have the model draft the answer, then show it, or why there is none."""
    with progress, st.spinner(f"{model.name} is reading the contract", show_time=True):
        try:
            settings = load_contract_evaluation_settings()
            answer_draft.draft_answer(
                folder,
                model,
                model_client(model, settings),
                ProvenanceRun.start(Settings.from_env().provenance_events_path),
            )
            facts_editor.select(
                ("price_terms", 0)
            )  # show at once where the first price was read from
        except DRAFTING_ERRORS as error:
            logger.exception("%s did not draft the answer of %s.", model.name, folder)
            state.draft_error = (model.name, str(error))
        except CaseChangedError as error:
            state.notice = str(error)
    st.rerun()


def show_notice() -> None:
    if state.notice:
        st.warning(state.notice)
        state.notice = None
    if state.draft_error:
        model_name, why = state.draft_error
        with st.container(border=True):
            st.error(f"{model_name} did not draft the answer. Nothing was saved.")
            st.text(why)  # shown as written: "$" and "*" are not formatting
        state.draft_error = None


def show_case_without_answer(
    folder: Path, description: CaseDescription, documents: Sequence[ContractDocumentText]
) -> None:
    """The contract, and the ways to start its answer: a model's draft, or by hand."""
    start_column, contract_column = st.columns([1, 1.8], gap="medium")
    with start_column:
        show_notice()
        st.write("This contract has no reviewed answer yet.")
        st.caption("What it tests")
        st.text(description.what_it_tests)
        st.caption("Where it is from")
        st.text(description.source)
        to_draft = show_draft_controls(folder)
        st.button("Fill it in by hand", type="tertiary", on_click=answer_started, args=(folder,))
    with contract_column, st.container(key="contract", gap=None):
        st.iframe(contract_html(documents, []), height=800, alt="The contract")
    if to_draft:
        make_draft(folder, *to_draft)


def open_shown_case(folder: Path) -> None:
    """Read the case when it is newly chosen, or when its files changed since it was read."""
    if state.folder != folder:
        state.folder = folder
        facts_editor.name = folder.name
        state.case = None
        state.saved_at = None
        facts_editor.selected = ("price_terms", 0)
        facts_editor.close_window()
        facts_editor.show_saved_values()
    on_disk = open_case(folder)
    if state.case is None or on_disk.file_sha256 != state.case.file_sha256:
        state.case = on_disk
        facts_editor.show_saved_values()
    facts_editor.facts = state.case.answer
    facts_editor.documents = state.case.documents
    state.draft = answer_draft.read_draft(folder)
    if not facts_editor.selection_exists():
        facts_editor.selected = None


def cases_directory() -> Path:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_DIRECTORY)
    arguments, _ = parser.parse_known_args(sys.argv[1:])
    return arguments.cases.resolve()


st.set_page_config(page_title=APP_TITLE, page_icon=":material/fact_check:", layout="wide")
configure_logging(Settings.from_env().log_dir)
st.html(STYLE_SHEET)
st.html(Path(__file__).with_name("style.css"))
for name, initial in {
    "folder": None,
    "case": None,
    "saved_at": None,
    "notice": None,
    "draft": None,
    "draft_request": None,
    "draft_error": None,
}.items():
    state.setdefault(name, initial)
facts_editor: FactsEditor = state.setdefault("facts_editor", FactsEditor())
facts_editor.save_facts = save_facts

directory = cases_directory()
case_folders = {
    path.name: path for path in sorted(directory.glob(CASE_FOLDER_PATTERN)) if path.is_dir()
}
if not case_folders:
    st.info(f"There are no CASE- folders in {directory}.")
    st.stop()
if state.get("folder_name") not in case_folders:
    state.folder_name = next(iter(case_folders))
try:
    if not has_answer(case_folders[state.folder_name]):
        state.folder = state.case = None  # nothing is open to edit
        contract = read_case_contract(case_folders[state.folder_name])
        show_heading(case_folders)
        show_case_without_answer(case_folders[state.folder_name], *contract)
        st.stop()
    open_shown_case(case_folders[state.folder_name])
except InvalidCaseError as error:
    logger.warning("Could not open %s: %s", case_folders[state.folder_name], error)
    state.case = None
    show_heading(case_folders)
    st.error("This case can't be opened. Correct the file by hand, then reload this page.")
    st.text(f"{state.folder_name}: {error}")
    st.stop()

show_heading(case_folders)
show_notice()
answer_column, contract_column = st.columns([1.8, 1], gap="small")
to_draft = None
if is_blank_answer(state.folder):
    with answer_column, st.container(border=True):
        st.write("This answer is blank.")
        to_draft = show_draft_controls(state.folder)
with answer_column, st.container(key="answer", gap="xsmall"):
    already_broken = broken_rules(
        state.case.answer, state.case.documents, state.case.description.accepted_wordings
    )
    if already_broken:
        with (
            st.container(key="broken"),
            st.expander(f"Rules this file breaks ({len(already_broken)})", expanded=True),
        ):
            show_broken_rules(already_broken)
    facts_editor.show_vendor_and_period()
    facts_editor.show_prices()
    facts_editor.show_billing_terms()
    facts_editor.show_terms_not_found()
    show_accepted_wordings(state.case)
with contract_column:
    facts_editor.show_contract()

if to_draft:
    make_draft(state.folder, *to_draft)

facts_editor.show_open_window()
