"""Contracts: what the company agreed to pay, read by a model and approved by a person.

The list says which contracts are approved and which ends next. Opening one shows its facts beside
its text. Only an approved contract counts: approving writes its prices to contract_price, where a
bill can be checked against them (docs/contracts_page_plan.md).

What can be done to a contract, and its rules, are in sunstone.stored_contracts. The panels of
facts are in workloads.contract_review, shared with the reviewed answer editor.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any
from uuid import UUID

import contracts_in_words as words
import streamlit as st
from streamlit.delta_generator import DeltaGenerator
from streamlit.elements.lib.mutable_popover_container import PopoverContainer
from viewer_time import viewer_date, viewer_today

from sunstone import db, extraction_models, stored_contracts
from sunstone.config import Settings, load_contract_reading_server
from sunstone.contract_fact_rules import RulesBrokenError, broken_rules
from sunstone.contract_prices import day_in_words
from sunstone.extraction_models import AvailableModels, DraftingModel, ModelHost
from sunstone.provenance import ProvenanceRun
from sunstone.stored_contracts import (
    ContractActionRefusedError,
    ContractChangedError,
    ContractFile,
    FactsVersion,
    LinesToConfirmError,
    StoredContract,
    UnusableFileError,
)
from sunstone.structured_answers import AnswerRefusedError
from workloads.contract_review.contract_pane import contract_html
from workloads.contract_review.facts_editor import STYLE_SHEET, FactsEditor, show_broken_rules
from workloads.contract_review.model_choice import choose_model

logger = logging.getLogger("contracts_page")

FILE_TYPES = ["pdf", "md", "txt"]
# Said beside every model's name, because a contract is confidential.
WHERE_IT_RUNS = {
    ModelHost.CLAUDE_API: "sends the contract to the Claude API",
    ModelHost.OLLAMA: "stays on your own server",
}
HOW_TO_REACH_A_MODEL = (
    "No model can be reached, so contracts can be viewed but not read. For Claude, set "
    "ANTHROPIC_API_KEY in this install's .env. For a model on your own server, add "
    "[contract_reading] to its config.toml, as config.example.toml shows. Then restart the "
    "dashboard."
)
A_NEW_LINE = "No, it is something new"
COLUMN_WIDTHS = [3, 2.4, 2, 2.6]

state = st.session_state
settings = Settings.from_env()


def connection() -> AbstractContextManager[Any]:
    return db.connection(settings)


def provenance_run() -> ProvenanceRun:
    return ProvenanceRun.start(settings.provenance_events_path)


# --- what the buttons do --------------------------------------------------------------------


def do(action: Callable[[Any], None]) -> bool:
    """Do one thing to the stored contracts. When it can't be done, the page says why, and shows
    the contract as it is now."""
    state.contracts_actions += 1
    try:
        with connection() as conn:
            action(conn)
    except (ContractActionRefusedError, ContractChangedError, UnusableFileError) as error:
        state.contracts_notice = str(error)
        return False
    return True


def open_contract(contract_id: UUID | None) -> None:
    state.contracts_open = contract_id
    state.contracts_refused = state.contracts_lines = state.contracts_request = None
    state.contracts_failure = None
    state.contracts_read_again = False
    state.contracts_same_lines = {}
    state.contracts_editor = FactsEditor(selected=("price_terms", 0))


def uploaded(key: str) -> list[ContractFile]:
    return [ContractFile(file.name, file.getvalue()) for file in state[key]]


def files_added(key: str) -> None:
    files = uploaded(key)

    def add(conn: Any) -> None:
        added = stored_contracts.add_contract(conn, files, settings.raw_data_dir, provenance_run())
        open_contract(added.contract_id)
        if not added.is_new:
            state.contracts_notice = "You already have this contract. Here it is."

    if do(add):
        state.contracts_uploads += 1  # a new, empty file chooser


def amendment_added(contract_id: UUID, key: str) -> None:
    files = uploaded(key)
    if do(
        lambda conn: stored_contracts.add_amendment(
            conn, contract_id, files, settings.raw_data_dir, provenance_run()
        )
    ):
        state.contracts_uploads += 1


def reading_requested(contract_id: UUID, model: DraftingModel) -> None:
    state.contracts_request = (contract_id, model)
    state.contracts_read_again = False


def save_facts(new_facts: dict[str, Any]) -> bool:
    """Save an edit made in the facts editor. RulesBrokenError goes back to it."""
    contract: StoredContract = state.contracts_shown

    def save(conn: Any) -> None:
        revision = stored_contracts.save_edit(
            conn, contract.contract_id, contract.draft.revision, new_facts
        )
        editor().facts = new_facts
        state.contracts_revision = (contract.draft.version, revision)

    state.contracts_refused = state.contracts_lines = None
    return do(save)


def approval_asked(contract: StoredContract, name_key: str, line_keys: dict[str, str]) -> None:
    """Approve the draft. line_keys gives, for each new service name, the widget that says which
    line it is."""
    state.contracts_approver = state[name_key]
    # Kept, so that a person who then has to correct a price is not asked about its name again.
    state.contracts_same_lines |= {
        name: None if state[key] == A_NEW_LINE else state[key] for name, key in line_keys.items()
    }
    state.contracts_refused = state.contracts_lines = None
    revision = contract.draft.revision
    try:
        do(
            lambda conn: stored_contracts.approve(
                conn,
                contract.contract_id,
                revision,
                state.contracts_approver,
                provenance_run(),
                state.contracts_same_lines,
            )
        )
    except RulesBrokenError as error:
        state.contracts_refused = error.broken_rules
    except LinesToConfirmError as error:
        state.contracts_lines = error


def change_started(contract_id: UUID) -> None:
    do(lambda conn: stored_contracts.start_change(conn, contract_id))


def changes_discarded(contract_id: UUID) -> None:
    if do(lambda conn: stored_contracts.discard_changes(conn, contract_id, settings.raw_data_dir)):
        open_contract(contract_id)


def contract_removed(contract_id: UUID) -> None:
    if do(lambda conn: stored_contracts.remove_contract(conn, contract_id, settings.raw_data_dir)):
        open_contract(None)


# --- the list -------------------------------------------------------------------------------


def show_list() -> None:
    with connection() as conn:
        contracts = stored_contracts.list_contracts(conn)
    st.markdown(f"#### {words.approved_sentence(contracts, viewer_today())}")
    if waiting := words.waiting_sentence(contracts):
        st.markdown(waiting)
    show_notice()
    if contracts:
        with st.container(border=True, gap="xsmall"):
            for column, heading in zip(
                st.columns(COLUMN_WIDTHS), ("Vendor", "Status", "Ends", "Checked"), strict=True
            ):
                column.caption(heading)
            for contract in contracts:
                name, status, ends, checked = st.columns(
                    COLUMN_WIDTHS, vertical_alignment="center"
                )
                name.button(
                    words.contract_name(contract),
                    key=f"open-{contract.contract_id}",
                    icon=":material/chevron_right:",
                    type="tertiary",
                    help="Open this contract",
                    on_click=open_contract,
                    args=(contract.contract_id,),
                )
                status.text(contract.status)
                ends.text(words.ends_in_words(contract))
                checked.text(words.checked_in_words(contract))
    with st.container(border=True):
        st.markdown("##### Add a contract")
        show_file_chooser(
            "The contract's files: the order form or agreement, and any amendments",
            "Add contract",
            files_added,
        )
        st.caption(
            "The files stay in this install's own folder and database. Nothing is sent to a model "
            "until you choose one."
        )


def show_file_chooser(
    label: str, button: str, on_click: Callable[..., None], *args: object
) -> None:
    key = f"files-{button}-{state.contracts_uploads}"
    st.file_uploader(label, type=FILE_TYPES, accept_multiple_files=True, key=key)
    st.button(
        button, type="primary", on_click=on_click, args=(*args, key), disabled=not state[key]
    )


# --- one contract ---------------------------------------------------------------------------


def editor() -> FactsEditor:
    return state.contracts_editor


def show_contract(contract_id: UUID) -> None:
    with connection() as conn:
        contract = stored_contracts.read_stored_contract(conn, contract_id)
    state.contracts_shown = contract
    # Taken once, so a reading that is interrupted is not made, and paid for, a second time.
    request, state.contracts_request = state.contracts_request, None
    reading = request[1] if request and request[0] == contract_id else None

    st.html(STYLE_SHEET)
    st.html("<style>:root { --contract-top: 68px; }</style>")  # below the dashboard's menu
    facts = contract.draft or contract.approved
    show_top(contract, facts)
    show_notice()
    progress = st.empty()
    unread = contract.documents_not_read
    if reading is None and (unread or state.contracts_read_again):
        show_reading_controls(contract)
    if facts is None:
        with st.container(key="contract", gap=None):
            st.iframe(contract_html(contract.documents, []), height=800, alt="The contract")
    else:
        if contract.draft and not unread and reading is None:
            show_approval(contract)
        show_facts(contract, facts)
    if reading:
        read_contract(contract, reading, progress)


def show_top(contract: StoredContract, facts: FactsVersion | None) -> None:
    """The vendor, the state the contract is in, and what can be done to it."""
    files = ", ".join(document.document_file for document in contract.documents)
    st.button("All contracts", icon=":material/arrow_back:", on_click=open_contract, args=(None,))
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.subheader(facts.facts["service_provider_name"] if facts else files, width="content")
        with st.container(horizontal=True, horizontal_alignment="right", gap="small"):
            if contract.approved and not contract.draft and not contract.documents_not_read:
                st.button("Change", on_click=change_started, args=(contract.contract_id,))
            if contract.draft and not contract.documents_not_read:
                st.button(
                    "Read it again", on_click=lambda: state.update(contracts_read_again=True)
                )
            with pop_up("Add an amendment"):
                show_file_chooser(
                    "Files that change or add to this contract",
                    "Add to this contract",
                    amendment_added,
                    contract.contract_id,
                )
            if contract.approved and (contract.draft or contract.documents_not_read):
                show_confirmed_button(
                    "Discard changes",
                    "Go back to the approved contract? The changes, and any file added since it "
                    "was approved, are deleted.",
                    changes_discarded,
                    contract.contract_id,
                )
            elif not contract.approved:
                show_confirmed_button(
                    "Remove",
                    "Remove this contract and its files? This can't be undone.",
                    contract_removed,
                    contract.contract_id,
                )
    if contract.approved:
        approved = contract.approved
        in_force = ""
        if contract.draft:
            in_force = " It stays in force until you approve the changes below."
        elif contract.documents_not_read:
            in_force = " It stays in force until the added file is read and approved."
        st.text(
            f"Approved by {approved.approved_by} on "
            f"{day_in_words(viewer_date(approved.approved_at))}.{in_force}"
        )
    if contract.draft:
        st.text(
            f"Read by {contract.draft.model}. Check each fact against the contract, correct what "
            "is wrong, then approve it."
            if contract.draft.model
            else "This is a copy of the approved contract. Change what is wrong, then approve it."
        )
    if facts:
        st.caption(files)


def pop_up(label: str) -> PopoverContainer:
    """A button that opens a small window. After each action it is a new one, closed: otherwise
    Streamlit can keep it open as whichever pop-up now has its place, such as "Discard changes"."""
    return st.popover(label, key=f"pop-up-{label}-{state.contracts_actions}", on_change="rerun")


def show_confirmed_button(
    label: str, question: str, on_click: Callable[..., None], *args: object
) -> None:
    with pop_up(label):
        st.write(question)
        st.button(label, key=f"confirm-{label}", type="primary", on_click=on_click, args=args)


def show_notice() -> None:
    if state.contracts_notice:
        st.warning(state.contracts_notice)
        state.contracts_notice = None
    if state.contracts_failure:
        model_name, why = state.contracts_failure
        with st.container(border=True):
            st.error(f"{model_name} did not read the contract. Nothing was saved.")
            st.text(why)  # shown as written: "$" and "*" are not formatting
        state.contracts_failure = None


@st.cache_data(ttl=60, show_spinner="Looking for models")
def models_to_read_with() -> AvailableModels:
    """The models there are now. Kept for a minute, so that each click does not ask again."""
    try:
        return extraction_models.available_models(load_contract_reading_server())
    except ValueError as error:  # a wrong setting in config.toml
        logger.warning("Could not read the model server's settings.", exc_info=True)
        return AvailableModels((), (str(error),))


def show_reading_controls(contract: StoredContract) -> None:
    unread = ", ".join(document.document_file for document in contract.documents_not_read)
    found = models_to_read_with()
    with st.container(border=True):
        if unread:
            st.write(f"Not read yet: {unread}")
        if not found.models:
            st.warning(HOW_TO_REACH_A_MODEL)
            for problem in found.problems:
                st.text(problem)
            return
        model = choose_model(
            found.models, key="contracts_model", disabled=False, where_it_runs=WHERE_IT_RUNS
        )
        st.button(
            "Read the contract",
            type="primary",
            on_click=reading_requested,
            args=(contract.contract_id, model),
        )
        st.caption(
            "The model reads every file and fills in the facts, with a quote for each. "
            + (
                "The Claude API charges your account for this."
                if model.host is ModelHost.CLAUDE_API
                else "This has no API cost, and can take several minutes."
            )
            + (
                " It replaces the facts below, with any corrections you made to them."
                if contract.draft
                else ""
            )
        )


def read_contract(
    contract: StoredContract, model: DraftingModel, progress: DeltaGenerator
) -> None:
    """Have the model read the contract, then show what it found, or why there is nothing."""
    with progress, st.spinner(f"{model.name} is reading the contract", show_time=True):
        try:
            client = extraction_models.model_client(model, load_contract_reading_server())
            stored_contracts.read_with_model(
                settings, contract.contract_id, client, model.host.value, provenance_run()
            )
        except AnswerRefusedError as error:
            # Its words can quote the contract, so the log does not get them. The page does.
            logger.warning("%s's answer broke rules; nothing was saved.", model.name)
            state.contracts_failure = (model.name, str(error))
        except extraction_models.DRAFTING_ERRORS as error:
            logger.exception("%s did not read contract %s.", model.name, contract.contract_id)
            state.contracts_failure = (model.name, str(error))
        except (ContractChangedError, ContractActionRefusedError) as error:
            state.contracts_notice = str(error)
    st.rerun()


def show_approval(contract: StoredContract) -> None:
    """The name and the Approve button, with what stands in the way of approving."""
    with st.container(border=True):
        if state.contracts_refused:
            st.error("This can't be approved yet.")
            show_broken_rules(state.contracts_refused)
        line_keys = show_lines_to_confirm(contract) if state.contracts_lines else {}
        name_key = "contracts_approver_name"
        if name_key not in state:
            state[name_key] = state.contracts_approver
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            st.text_input("Your name", key=name_key, width=280)
            st.button(
                "Approve",
                type="primary",
                on_click=approval_asked,
                args=(contract, name_key, line_keys),
                disabled=any(state[key] is None for key in line_keys.values()),
            )
        st.caption(
            "Approving records your name and today's date, and makes these prices the ones your "
            "bills can be checked against."
        )


def show_lines_to_confirm(contract: StoredContract) -> dict[str, str]:
    """Ask whether each new service name is a thing the contract already prices."""
    asked: LinesToConfirmError = state.contracts_lines
    names = {line.contract_line_id: line.line_name for line in asked.lines}
    st.write(
        "This contract has not used these names before. Is each one something it already prices, "
        "under a new name?"
    )
    keys = {}
    for name in asked.new_names:
        keys[name] = f"line-{contract.contract_id}-{contract.draft.revision}-{name}"
        st.selectbox(
            name,
            [A_NEW_LINE, *names],
            index=None,
            placeholder="Choose",
            format_func=lambda choice: (
                choice if choice == A_NEW_LINE else f"Yes, it is {names[choice]}"
            ),
            key=keys[name],
        )
    return keys


def show_facts(contract: StoredContract, facts: FactsVersion) -> None:
    """The facts beside the contract. Only a draft can be changed."""
    panels = editor()
    panels.name = f"{contract.contract_id}-{facts.version}-{facts.status}"
    panels.facts = facts.facts
    panels.documents = contract.documents
    panels.save_facts = save_facts
    panels.read_only = facts.status != "draft"
    if state.contracts_revision != (facts.version, facts.revision):
        state.contracts_revision = (facts.version, facts.revision)
        panels.show_saved_values()  # someone else changed it, or a model read it again
    if not panels.selection_exists():
        panels.selected = None
    facts_column, contract_column = st.columns([1.8, 1], gap="small")
    with facts_column, st.container(key="answer", gap="xsmall"):
        broken = broken_rules(facts.facts, contract.documents) if contract.draft else []
        if broken:
            with st.expander(f"To correct before approving ({len(broken)})", expanded=True):
                show_broken_rules(broken)
        panels.show_vendor_and_period()
        panels.show_prices()
        panels.show_billing_terms()
        panels.show_terms_not_found()
    with contract_column:
        panels.show_contract()
    if not panels.read_only:
        panels.show_open_window()


# --- the page -------------------------------------------------------------------------------

for name, initial in {
    "contracts_notice": None,
    "contracts_revision": None,
    "contracts_approver": "",
    "contracts_uploads": 0,
    "contracts_actions": 0,
}.items():
    state.setdefault(name, initial)
if "contracts_open" not in state:
    open_contract(None)

try:
    with connection() as conn:
        stored_contracts.check_contract_tables_exist(conn)
except RuntimeError as error:
    st.warning(str(error), icon=":material/database:")
    st.stop()
if state.contracts_open is None:
    show_list()
else:
    try:
        show_contract(state.contracts_open)
    except ContractActionRefusedError as error:  # it was removed in another window
        state.contracts_notice = str(error)
        open_contract(None)
        st.rerun()
