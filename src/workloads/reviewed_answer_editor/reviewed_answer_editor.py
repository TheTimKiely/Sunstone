"""Reviewed answer editor: read and edit a contract evaluation case's expected_extraction.json
beside the contract it was read from. A model you choose can write the first draft of an answer.

Run it with scripts/run_reviewed_answer_editor.bat, or:
    streamlit run src/workloads/reviewed_answer_editor/reviewed_answer_editor.py \
        --server.address=127.0.0.1 --server.port=8508 [-- --cases <folder of CASE-* folders>]

Each edit is saved to the file as soon as the field is left. An edit that breaks a rule is not
saved: a window says which rule and why, and the field goes back to its saved value. Fields that
depend on each other, such as an amount and its quote, can be changed together in one edit. The
rules and the saving are in sunstone.contract_evaluation (answer_rules.py and
reviewed_answer_file.py), and the drafting in answer_draft.py; this file is only the page, and
style.css is how it looks.
"""

from __future__ import annotations

import argparse
import html
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import streamlit as st
from contract_pane import contract_html
from streamlit.delta_generator import DeltaGenerator

from sunstone.config import REPO_ROOT, Settings, load_contract_evaluation_settings
from sunstone.contract_evaluation import answer_draft
from sunstone.contract_evaluation.answer_draft import AvailableModels, DraftingModel, ModelHost
from sunstone.contract_evaluation.answer_rules import BrokenRule, broken_rules
from sunstone.contract_evaluation.cases import (
    CASE_FOLDER_PATTERN,
    CaseDescription,
    InvalidCaseError,
    read_case_description,
)
from sunstone.contract_evaluation.reviewed_answer_file import (
    AnswerPath,
    CaseChangedError,
    OpenedCase,
    RulesBrokenError,
    has_answer,
    is_blank_answer,
    mark_reviewed,
    open_case,
    read_case_contract,
    save_accepted_wordings,
    save_answer,
    start_answer,
    with_item_added,
    with_item_removed,
    with_value,
)
from sunstone.contract_evaluation.scoring import AcceptedWording, normalized_wording
from sunstone.contract_extraction import ContractDocumentText, lines_of_quote
from sunstone.contract_ontology import BillingFrequency, KeyTerm, PriceBasis, PriceType
from sunstone.logging_setup import configure_logging
from sunstone.provenance import ProvenanceRun
from sunstone.structured_answers import DEFAULT_MODEL

logger = logging.getLogger("reviewed_answer_editor")

APP_TITLE = "Reviewed answer editor"
DEFAULT_CASES_DIRECTORY = REPO_ROOT / "evals" / "contract_extraction"
CHOICE_LABELS = {
    "unit_price": "one unit",
    "total_price": "the whole quantity",
    "semi_annual": "semi-annual",
    "one_time": "one time",
    "contract_period": "contract period",
    "billing_terms": "billing terms",
    "price_terms": "prices",
}


@dataclass(frozen=True)
class Field:
    """How one field of the answer is shown and edited."""

    name: str
    label: str
    # text, long_text, optional_text, optional_days, date, optional_date or choice
    kind: str = "text"
    choices: tuple[str, ...] = ()
    help: str | None = None
    is_number: bool = False  # lined up at the right of its column

    def shown(self, value: Any) -> Any:
        """The file's value as the widget holds it."""
        if self.kind == "optional_date" and value is None:
            return None
        if self.kind in ("date", "optional_date"):
            try:
                return date.fromisoformat(value)
            except ValueError:
                return None  # not a date in the file; the page lists the broken rule
        if self.kind == "choice":
            return value
        return "" if value is None else str(value)

    def entered(self, value: Any) -> Any:
        """The widget's value as the file holds it. A value of the wrong type is passed on as
        typed, so that the rules refuse it and can say what was entered."""
        if self.kind == "date":
            return value.isoformat() if value else ""
        if self.kind == "optional_date":
            return value.isoformat() if value else None
        if self.kind == "choice":
            return value
        text = " ".join(value.split())
        if self.kind == "optional_text":
            return text or None
        if self.kind == "optional_days":
            return int(text) if text.isdecimal() else (text or None)
        return text


def choices_of(enum: type[Any]) -> tuple[str, ...]:
    return tuple(member.value for member in enum)


SERVICE = Field("service_name", "Service")
PRICE_TYPE = Field(
    "price_type",
    "Price type",
    "choice",
    choices_of(PriceType),
    "contracted: what this customer pays. list: a public price shown for comparison.",
)
AMOUNT = Field("amount", "Amount", is_number=True)
UNIT = Field("pricing_unit", "Unit")
QUANTITY = Field(
    "quantity", "Quantity", "optional_text", help="Empty when none is bought.", is_number=True
)
CURRENCY = Field("billing_currency", "Currency")
PRICE_BASIS = Field("price_basis", "Pays for", "choice", choices_of(PriceBasis))
APPLIES_TO = Field("applies_to", "Applies to")
FREQUENCY = Field("billing_frequency", "Invoiced", "choice", choices_of(BillingFrequency))
DUE_DAYS = Field(
    "payment_due_days",
    "Due (days)",
    "optional_days",
    help="Empty when not stated.",
    is_number=True,
)
FIRST_DAY = Field("first_day", "First day", "date")
LAST_DAY = Field("last_day", "Last day", "date")
PRICE_FIRST_DAY = Field(
    "first_day",
    "Price starts",
    "optional_date",
    help="The first day of this price. Empty when it applies from the contract's first day.",
)
PRICE_LAST_DAY = Field(
    "last_day",
    "Price ends",
    "optional_date",
    help="The last day of this price. Empty when it applies until the contract's last day.",
)
TERM = Field("term", "Term", "choice", choices_of(KeyTerm))
DETAIL = Field("detail", "What is missing", "long_text")


@dataclass(frozen=True)
class FactKind:
    """A kind of fact that has quotes, and its fields in the order the file has them."""

    name: str
    fields: tuple[Field, ...]


FACT_KINDS = {
    "contract_period": FactKind("contract period", (FIRST_DAY, LAST_DAY)),
    "billing_terms": FactKind("billing term", (APPLIES_TO, FREQUENCY, DUE_DAYS)),
    "price_terms": FactKind(
        "price",
        (
            SERVICE,
            PRICE_TYPE,
            PRICE_BASIS,
            AMOUNT,
            CURRENCY,
            UNIT,
            QUANTITY,
            PRICE_FIRST_DAY,
            PRICE_LAST_DAY,
        ),
    ),
}


@dataclass(frozen=True)
class RefusedEdit:
    broken: list[BrokenRule]
    fact_path: AnswerPath | None  # the fact it changed, when its fields can be changed together
    fact: dict[str, Any] | None  # that fact with the refused edit in it


state = st.session_state


# --------------------------------------------------------------------------------------------
# Saving
# --------------------------------------------------------------------------------------------


def show_saved_values() -> None:
    """Give every widget a new key, so each is made again from what the file holds."""
    state.version += 1


def save(
    change: Callable[[OpenedCase], OpenedCase], fact_path: AnswerPath | None = None
) -> RulesBrokenError | None:
    """Make a change to the open case, and remember when it was saved. Returns the refusal when
    the change breaks a rule."""
    try:
        saved = change(state.case)
    except RulesBrokenError as refused:
        return refused
    except CaseChangedError as changed:
        state.notice = str(changed)
        state.case = None  # read it again
        show_saved_values()
        return None
    if saved is not state.case:
        state.case = saved
        state.saved_at = datetime.now()
    if fact_path is not None:
        state.selected = fact_path
    return None


def save_edit(new_answer: dict[str, Any], fact_path: AnswerPath | None = None) -> bool:
    """Save an edit made on the page itself. A refused edit opens the window that explains it."""
    refused = save(lambda case: save_answer(case, new_answer), fact_path)
    if refused is None:
        return True
    fact: Any = None
    if fact_path is not None:
        fact = new_answer
        for part in fact_path:
            fact = fact[part]
    state.refused = RefusedEdit(refused.broken_rules, fact_path if fact else None, fact)
    show_saved_values()
    return False


def field_edited(key: str, path: AnswerPath, field: Field) -> None:
    value = field.entered(state[key])
    saved = save_edit(with_value(state.case.answer, path, value), fact_path_of(path))
    if saved and state[key] != field.shown(value):
        show_saved_values()  # extra spaces were removed


def fact_path_of(path: AnswerPath) -> AnswerPath | None:
    """The fact a field is in: ("price_terms", 0) for ("price_terms", 0, "amount")."""
    if path[0] == "contract_period":
        return path[:1]
    return path[:2] if path[0] in FACT_KINDS else None


def quote_edited(quote_key: str, place_key: str, path: AnswerPath) -> None:
    quote = evidence_quote(state[quote_key], state[place_key])
    save_edit(with_value(state.case.answer, path, quote), fact_path_of(path))


def quote_added(quote_key: str, place_key: str, fact_path: AnswerPath) -> None:
    quote = evidence_quote(state[quote_key], state[place_key])
    save_edit(with_item_added(state.case.answer, (*fact_path, "evidence"), quote), fact_path)
    show_saved_values()


def term_added(term_key: str, detail_key: str) -> None:
    item = {"term": state[term_key], "detail": DETAIL.entered(state[detail_key])}
    save_edit(with_item_added(state.case.answer, ("terms_not_found",), item))
    show_saved_values()


def item_removed(path: AnswerPath) -> None:
    fact_path = fact_path_of(path)
    if path == ("contract_period",):
        new_answer = with_value(state.case.answer, path, None)
    else:
        new_answer = with_item_removed(state.case.answer, path)
    removes_fact = path == fact_path
    if save_edit(new_answer, None if removes_fact else fact_path) and removes_fact:
        state.selected = None
    show_saved_values()


def evidence_quote(quote: str, place: tuple[str, int]) -> dict[str, Any]:
    document_file, page = place
    return {"document_file": document_file, "page": page, "quote": quote.strip()}


def review_marked(name_key: str) -> None:
    name = state[name_key]
    if not name.strip():
        state.notice = "Enter the reviewer's name to mark this case as reviewed."
        return
    state.reviewer = name
    refused = save(lambda case: mark_reviewed(case, name, date.today()))
    if refused:
        state.refused = RefusedEdit(refused.broken_rules, None, None)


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
    refused = save(lambda case: save_accepted_wordings(case, wordings))
    if refused:
        state.refused = RefusedEdit(refused.broken_rules, None, None)
        show_saved_values()


def is_wording_for(wording: AcceptedWording, field: str, reviewed: str) -> bool:
    return wording.field == field and normalized_wording(wording.reviewed) == normalized_wording(
        reviewed
    )


def select(path: AnswerPath | None) -> None:
    state.selected = path


def close_window() -> None:
    state.refused = None
    state.together = None


def edit_together(path: tuple[Any, ...], fact: dict[str, Any] | None) -> None:
    """Open the window that changes all of a fact's fields at once. A path that ends in None is
    a new fact."""
    close_window()
    state.together = (path, fact)
    show_saved_values()


# --------------------------------------------------------------------------------------------
# Widgets
# --------------------------------------------------------------------------------------------


def key_for(*parts: object) -> str:
    return "-".join(str(part) for part in (state.version, state.folder.name, *parts))


def show_field(
    field: Field,
    value: Any,
    key: str,
    *,
    path: AnswerPath | None = None,
    label: str | None = None,
    width: int | None = None,
) -> None:
    """One field's widget. With a path, each change is saved there at once. A label given here is
    only for screen readers, because the field's column has a heading."""
    if key not in state:
        state[key] = field.shown(value)
    options: dict[str, Any] = {
        "key": key,
        "label_visibility": "collapsed" if label else "visible",
        "help": None if label else field.help,
        "width": width or "stretch",
    }
    if path is not None:
        options |= {"on_change": field_edited, "args": (key, path, field)}
    label = label or field.label
    if field.kind in ("date", "optional_date"):
        st.date_input(
            label,
            min_value=date(1990, 1, 1),
            max_value=date(2100, 12, 31),
            format="YYYY-MM-DD",
            **options,
        )
    elif field.kind == "choice":
        choices = list(field.choices)
        if state[key] not in choices:  # not an allowed value; the page lists the broken rule
            choices.append(state[key])
        st.selectbox(label, choices, format_func=lambda c: CHOICE_LABELS.get(c, c), **options)
    elif field.kind == "long_text":
        st.text_area(label, height="content", **options)
    else:
        st.text_input(label, **options)


def show_cell(field: Field, path: AnswerPath, value: Any, row_name: str) -> None:
    """A field in a table row."""
    field_path = (*path, field.name)
    show_field(
        field, value, key_for(*field_path), path=field_path, label=f"{field.label}, {row_name}"
    )


def places(case: OpenedCase) -> list[tuple[str, int]]:
    return [
        (document.document_file, number)
        for document in case.documents
        for number in range(1, len(document.pages) + 1)
    ]


def show_quote_fields(
    case: OpenedCase,
    quote: dict[str, Any] | None,
    quote_key: str,
    place_key: str,
    *,
    in_row: bool = False,
    **options: Any,
) -> None:
    """A quote and where it is found, one above the other or in a row."""
    choices = places(case)
    if quote_key not in state:
        state[quote_key] = quote["quote"] if quote else ""
    if place_key not in state:
        state[place_key] = (quote["document_file"], quote["page"]) if quote else choices[0]
    if state[place_key] not in choices:
        choices.append(state[place_key])
    if in_row:
        place_column, quote_column = st.columns([1.2, 2.65], gap="xsmall")
    else:
        quote_column, place_column = st.container(), st.container()
    quote_column.text_area(
        "Quote, copied exactly from the contract",
        key=quote_key,
        height="content",
        label_visibility="collapsed",
        placeholder="Copy the exact words from the contract",
        **options,
    )
    place_column.selectbox(
        "Found in",
        choices,
        key=place_key,
        format_func=lambda place: f"{place[0]}, page {place[1]}",
        label_visibility="collapsed",
        **options,
    )
    if in_row and quote and (line := line_in_contract(case, quote)):
        place_column.caption(line)


def line_in_contract(case: OpenedCase, quote: dict[str, Any]) -> str | None:
    """Where a quote is on its page, such as Line 23. None when it is not on the page; the page
    lists the broken rule."""
    for document in case.documents:
        page = quote["page"]
        if document.document_file == quote["document_file"] and page <= len(document.pages):
            lines = lines_of_quote(document.pages[page - 1], quote["quote"])
            if lines:
                first, last = lines
                return f"Line {first}" if first == last else f"Lines {first} to {last}"
    return None


def show_remove(path: AnswerPath, what: str, *, icon_only: bool = False) -> None:
    label = ":material/delete:" if icon_only else f"Remove {what}"
    with st.popover(label, type="tertiary", help=f"Remove this {what}" if icon_only else None):
        st.write(f"Remove this {what} from the file?")
        st.button(
            f"Remove {what}",
            key=key_for("remove", *path),
            on_click=item_removed,
            args=(path,),
            type="primary",
        )


def show_select_button(path: AnswerPath, what: str) -> None:
    selected = state.selected == path
    st.button(
        ":material/expand_less:" if selected else ":material/format_quote:",
        key=key_for("select", *path),
        help=f"Hide this {what}'s quotes" if selected else f"Show this {what}'s quotes",
        type="tertiary",
        on_click=select,
        args=(None if selected else path,),
    )


def show_fact_details(case: OpenedCase, path: AnswerPath, fact: dict[str, Any]) -> None:
    """What opens under the chosen fact: its quotes, and the fields that are not in its row."""
    kind = FACT_KINDS[str(path[0])]
    with st.container(key="details", gap="xsmall"):
        for index, quote in enumerate(fact["evidence"]):
            quote_path = (*path, "evidence", index)
            quote_key, place_key = key_for(*quote_path, "quote"), key_for(*quote_path, "place")
            quote_column, remove_column = st.columns([14, 1], gap="xsmall")
            with quote_column:
                show_quote_fields(
                    case,
                    quote,
                    quote_key,
                    place_key,
                    in_row=True,
                    on_change=quote_edited,
                    args=(quote_key, place_key, quote_path),
                )
            with remove_column:
                show_remove(quote_path, "quote", icon_only=True)
        with st.container(
            key="details-fields", horizontal=True, vertical_alignment="center", gap="small"
        ):
            if path[0] == "price_terms":
                for field, width in (
                    (PRICE_BASIS, 205),
                    (CURRENCY, 120),
                    (PRICE_FIRST_DAY, 150),
                    (PRICE_LAST_DAY, 150),
                ):
                    field_path = (*path, field.name)
                    show_field(
                        field,
                        fact.get(field.name),  # an older answer has no dates for a price
                        key_for(*field_path),
                        path=field_path,
                        width=width,
                    )
            with st.popover(":material/add: Quote", type="tertiary", help="Add a quote"):
                quote_key, place_key = key_for(*path, "new quote"), key_for(*path, "new place")
                show_quote_fields(case, None, quote_key, place_key)
                st.button(
                    "Add quote",
                    key=key_for(*path, "add quote"),
                    type="primary",
                    on_click=quote_added,
                    args=(quote_key, place_key, path),
                )
            st.button(
                "Change fields together",
                key=key_for(*path, "together"),
                type="tertiary",
                help="Save several changes as one edit, such as an amount and its quote.",
                on_click=edit_together,
                args=(path, fact),
            )
            show_remove(path, kind.name)


# --------------------------------------------------------------------------------------------
# Windows
# --------------------------------------------------------------------------------------------


def show_broken_rules(broken: list[BrokenRule]) -> None:
    for each in broken:
        with st.container(border=True, gap="xsmall"):
            # Text from the file is shown as written: "$" and "*" are not formatting.
            st.text(each.where)
            for heading, text in (
                ("The rule", each.rule),
                ("How this breaks it", each.explanation),
            ):
                st.caption(heading)
                st.text(text)


@st.dialog(
    "This change breaks a rule, so it wasn't saved",
    width="medium",
    icon=":material/error:",
    on_dismiss=close_window,
)
def show_refused_edit(refused: RefusedEdit) -> None:
    show_broken_rules(refused.broken)
    st.write("The file still has the earlier value.")
    with st.container(horizontal=True):
        if st.button("Keep the saved value", type="primary"):
            close_window()
            st.rerun()
        if refused.fact_path is not None and st.button(
            "Change fields together",
            help="Start from your change, and change the other fields it depends on as well.",
        ):
            edit_together(refused.fact_path, refused.fact)
            st.rerun()


def show_together(case: OpenedCase, path: tuple[Any, ...], fact: dict[str, Any] | None) -> None:
    """The window with all of one fact's fields, saved as one edit, beside the contract to copy
    quotes from. For a new fact, fact is None."""
    kind = FACT_KINDS[path[0]]
    title = f"Add {kind.name}" if fact is None else "Change fields together"

    @st.dialog(title, width="large", icon=":material/edit_note:", on_dismiss=close_window)
    def window() -> None:
        fields_column, contract_column = st.columns([1.4, 1], gap="medium")
        with fields_column:
            show_together_fields(case, path, fact)
        with contract_column:
            evidence = fact["evidence"] if fact else []
            st.iframe(contract_html(case.documents, evidence), height=560, alt="The contract")

    window()


def show_together_fields(
    case: OpenedCase, path: tuple[Any, ...], fact: dict[str, Any] | None
) -> None:
    """The fields, the quotes and the Save button of that window."""
    kind = FACT_KINDS[path[0]]
    st.write(
        f"Fill in the new {kind.name}. It is saved when you select Save."
        if fact is None
        else "These changes are checked and saved as one edit."
    )
    keys = {}
    for start in range(0, len(kind.fields), 3):
        for column, field in zip(st.columns(3), kind.fields[start : start + 3], strict=False):
            keys[field.name] = key_for("together", *path, field.name)
            new_value: Any = field.choices[0] if field.kind == "choice" else ""
            if field.kind == "optional_date":
                new_value = None
            with column:
                value = fact.get(field.name) if fact else new_value
                show_field(field, value, keys[field.name])
    st.caption("Quotes. An empty one is ignored.")
    quote_keys = []
    # One empty quote more than the fact has, so a quote can be added in the same edit.
    for index, quote in enumerate([*(fact["evidence"] if fact else []), None]):
        quote_key = key_for("together", *path, "quote", index)
        place_key = key_for("together", *path, "place", index)
        show_quote_fields(case, quote, quote_key, place_key)
        quote_keys.append((quote_key, place_key))

    if st.button("Save", type="primary"):
        quotes = [evidence_quote(state[quote], state[place]) for quote, place in quote_keys]
        new_fact = {"evidence": [quote for quote in quotes if quote["quote"]]} | {
            field.name: field.entered(state[keys[field.name]]) for field in kind.fields
        }
        if path[-1] is None:
            fact_path = (path[0], len(case.answer[path[0]]))
            new_answer = with_item_added(case.answer, path[:1], new_fact)
        else:
            fact_path = path
            new_answer = with_value(case.answer, path, new_fact)
        refused = save(lambda opened: save_answer(opened, new_answer), fact_path)
        if refused:
            st.error("Nothing was saved, because these changes break a rule.")
            show_broken_rules(refused.broken_rules)
        else:
            close_window()
            show_saved_values()
            st.rerun()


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
        name_key = key_for("reviewer")
        if name_key not in state:
            state[name_key] = state.get("reviewer", "")
        st.text_input("Reviewer's name", key=name_key)
        st.caption(
            "Records your name and today's date in case.toml, so the evaluation uses this "
            "case. Editing the answer later clears it."
        )
        st.button(
            "Mark as reviewed",
            key=key_for("mark reviewed"),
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


def show_section(name: str, title: str, count: int | None = None) -> tuple[DeltaGenerator, ...]:
    """A panel for one kind of fact: the strip at its left with the title, and the space for the
    facts."""
    with st.container(key=f"section-{name}", horizontal=True, gap=None, wrap=False):
        strip = st.container(key=f"rail-{name}", width=104, gap=None)
        facts = st.container(key=f"facts-{name}", gap=None)
    counted = "" if count is None else f'<div class="count">{count}</div>'
    strip.html(f"<h2>{title}</h2>{counted}")
    return strip, facts


def show_column_headings(fields: Sequence[Field], widths: list[float]) -> None:
    for column, field in zip(st.columns(widths, gap=None, wrap=False), fields, strict=False):
        kind = " number" if field.is_number else ""
        column.html(f'<span class="column-heading{kind}">{field.label}</span>')


def show_vendor_and_period(case: OpenedCase) -> None:
    path: AnswerPath = ("contract_period",)
    period = case.answer["contract_period"]
    _, facts = show_section("vendor", "Vendor and period")
    with facts:
        with st.container(key="vendor-fields"):
            vendor, first, last, button = st.columns(
                [4.2, 2.8, 2.8, 0.5], gap="xsmall", vertical_alignment="center"
            )
        with vendor:
            show_field(
                Field("service_provider_name", "Vendor"),
                case.answer["service_provider_name"],
                key_for("service_provider_name"),
                path=("service_provider_name",),
            )
        if period is None:
            with first:
                st.button(
                    ":material/add: Add period",
                    key=key_for("add period"),
                    type="tertiary",
                    on_click=edit_together,
                    args=(path, None),
                )
            return
        for column, field in ((first, FIRST_DAY), (last, LAST_DAY)):
            field_path = (*path, field.name)
            with column:
                show_field(field, period[field.name], key_for(*field_path), path=field_path)
        with button:
            show_select_button(path, "contract period")
        if state.selected == path:
            show_fact_details(case, path, period)


def show_facts(
    case: OpenedCase, list_name: str, title: str, fields: tuple[Field, ...], widths: list[float]
) -> None:
    """A list of facts as a table: one row each, with the chosen fact's details under its row."""
    kind = FACT_KINDS[list_name]
    facts = case.answer[list_name]
    strip, rows = show_section(list_name, title, len(facts))
    with strip:
        st.button(
            ":material/add: Add",
            key=key_for("add", list_name),
            type="tertiary",
            help=f"Add a {kind.name}",
            on_click=edit_together,
            args=((list_name, None), None),
        )
    with rows:
        if facts:
            with st.container(key=f"headings-{list_name}"):
                show_column_headings(fields, widths)
        for index, fact in enumerate(facts):
            path = (list_name, index)
            selected = state.selected == path
            row = f"{'selected-row' if selected else 'row'}-{list_name}-{index}"
            with st.container(key=row, gap=None):
                columns = st.columns(widths, gap=None, vertical_alignment="center", wrap=False)
            for column, field in zip(columns, fields, strict=False):
                with column:
                    show_cell(field, path, fact[field.name], f"{kind.name} {index + 1}")
            with columns[-1]:
                show_select_button(path, kind.name)
            if selected:
                show_fact_details(case, path, fact)


def show_terms_not_found(case: OpenedCase) -> None:
    terms = case.answer["terms_not_found"]
    strip, rows = show_section("terms_not_found", "Not found", len(terms))
    with strip, st.popover(":material/add: Add", type="tertiary", help="Add a term not found"):
        term_key, detail_key = key_for("new term"), key_for("new detail")
        show_field(TERM, TERM.choices[0], term_key)
        show_field(DETAIL, "", detail_key)
        st.button(
            "Add term",
            key=key_for("add term"),
            type="primary",
            on_click=term_added,
            args=(term_key, detail_key),
        )
    with rows:
        for index, item in enumerate(terms):
            path = ("terms_not_found", index)
            with st.container(key=f"row-terms_not_found-{index}", gap=None):
                term, detail, remove = st.columns([1.6, 7, 0.55], gap=None)
            with term:
                show_cell(TERM, path, item["term"], f"term {index + 1}")
            with detail:
                show_cell(DETAIL, path, item["detail"], f"term {index + 1}")
            with remove:
                show_remove(path, "term", icon_only=True)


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
            key = key_for("wordings", field, normalized)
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
    return answer_draft.available_models(settings)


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
                answer_draft.model_client(model, settings),
                ProvenanceRun.start(Settings.from_env().provenance_events_path),
            )
            select(("price_terms", 0))  # show at once where the first price was read from
        except answer_draft.DRAFTING_ERRORS as error:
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


def show_contract(case: OpenedCase) -> None:
    evidence = []
    if state.selected:
        fact: Any = case.answer
        for part in state.selected:
            fact = fact[part]
        evidence = fact["evidence"]
    with st.container(key="contract", gap=None):
        st.iframe(contract_html(case.documents, evidence), height=800, alt="The contract")


def selection_exists(case: OpenedCase) -> bool:
    match state.selected:
        case ("contract_period",):
            return case.answer["contract_period"] is not None
        case (str(list_name), int(index)):
            return index < len(case.answer[list_name])
    return state.selected is None


def open_shown_case(folder: Path) -> None:
    """Read the case when it is newly chosen, or when its files changed since it was read."""
    if state.folder != folder:
        state.folder = folder
        state.case = None
        state.saved_at = None
        state.selected = ("price_terms", 0)
        close_window()
        show_saved_values()
    on_disk = open_case(folder)
    if state.case is None or on_disk.file_sha256 != state.case.file_sha256:
        state.case = on_disk
        show_saved_values()
    state.draft = answer_draft.read_draft(folder)
    if not selection_exists(state.case):
        state.selected = None


def cases_directory() -> Path:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_DIRECTORY)
    arguments, _ = parser.parse_known_args(sys.argv[1:])
    return arguments.cases.resolve()


st.set_page_config(page_title=APP_TITLE, page_icon=":material/fact_check:", layout="wide")
configure_logging(Settings.from_env().log_dir)
st.html(Path(__file__).with_name("style.css"))
for name, initial in {
    "version": 0,
    "folder": None,
    "case": None,
    "saved_at": None,
    "selected": None,
    "refused": None,
    "together": None,
    "notice": None,
    "draft": None,
    "draft_request": None,
    "draft_error": None,
}.items():
    state.setdefault(name, initial)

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
    show_vendor_and_period(state.case)
    show_facts(
        state.case,
        "price_terms",
        "Prices",
        (SERVICE, PRICE_TYPE, AMOUNT, UNIT, QUANTITY),
        [4.35, 1.95, 1.2, 2.2, 1.2, 0.6],
    )
    show_facts(
        state.case,
        "billing_terms",
        "Billing terms",
        (APPLIES_TO, FREQUENCY, DUE_DAYS),
        [7, 2.3, 1.6, 0.6],
    )
    show_terms_not_found(state.case)
    show_accepted_wordings(state.case)
with contract_column:
    show_contract(state.case)

if to_draft:
    make_draft(state.folder, *to_draft)

# Only one window can be open. It stays until it is closed or its changes are saved.
if state.refused:
    show_refused_edit(state.refused)
elif state.together:
    show_together(state.case, *state.together)
